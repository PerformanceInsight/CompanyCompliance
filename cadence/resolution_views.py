"""Screens for resolutions (rules in cadence/resolutions.py): the register, a new written resolution, and one
resolution's page (wording, signatories, circulate, sign, vote at the meeting, issue, PDF)."""
from datetime import datetime, time

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from cadence import access, resolutions, zoho_sign
from cadence.minutes_views import _check
from cadence.models import MeetingType, Resolution, ResolutionVote, SignRequest
from cadence.views import _errors, module_view
from org.models import OrgNode, Person

STEPS = {Resolution.WRITTEN: ["Draft", "Circulating", "Passed", "Signed"],
         Resolution.MEETING: ["Draft", "Voted", "Passed", "Signed"]}
STATUS_PILL = {Resolution.DRAFT: "missing", Resolution.CIRCULATING: "soon", Resolution.PASSED: "info",
               Resolution.FAILED: "expired", Resolution.LAPSED: "expired", Resolution.SIGNED: "valid",
               Resolution.WITHDRAWN: "missing"}


def _company(request):
    node = getattr(request, "org_node", None)
    return node.company if node is not None else OrgNode.companies().first()


def _ip(request):
    return request.META.get("REMOTE_ADDR") or None


@module_view
def register(request):
    qs = resolutions.visible(request.user).select_related("company", "meeting_type", "meeting")
    status = request.GET.get("status", "")
    if status in dict(Resolution.STATUSES):
        qs = qs.filter(status=status)
    company = _company(request)
    rows = sorted(qs, key=lambda r: (r.status != Resolution.SIGNED, r.number or "", r.created), reverse=False)
    signed = sorted([r for r in rows if r.number], key=lambda r: r.number, reverse=True)
    others = [r for r in rows if not r.number]
    return render(request, "cadence/resolutions.html", {
        "rows": others + signed, "status": status, "statuses": Resolution.STATUSES, "pill": STATUS_PILL,
        "can_create": company is not None and resolutions.can_create(request.user, company), "company": company,
        "companies": len({r.company_id for r in rows}) > 1})


@module_view
def resolution_new(request):
    company = _company(request)
    if company is None or not resolutions.can_create(request.user, company):
        raise PermissionDenied
    types = list(resolutions.meeting_types(company).exclude(body=MeetingType.OTHER)) or \
        list(resolutions.meeting_types(company))
    form = {"title": "", "wording": "", "kind": Resolution.ORDINARY, "type": ""}
    if request.method == "POST":
        form = {k: request.POST.get(k, "") for k in form}
        try:
            mt = next((t for t in types if str(t.pk) == form["type"]), None)
            if mt is None:
                raise ValidationError("Pick the body (meeting type).")
            res = resolutions.new(company=company, meeting_type=mt, kind=form["kind"], title=form["title"],
                                  wording=form["wording"], route=Resolution.WRITTEN,
                                  person=access.person_of(request.user))
            group = mt.default_group
            if group is not None:
                resolutions.set_signatories(res, [p for p in group.members.all()])
            messages.success(request, "Draft saved. Check the signatories, then circulate it.")
            return redirect("cadence:resolution", res.pk)
        except ValidationError as exc:
            _errors(request, exc)
    return render(request, "cadence/resolution_new.html", {"company": company, "types": types, "form": form,
                                                           "kinds": Resolution.KINDS})


def _get(request, pk):
    res = get_object_or_404(Resolution.objects.select_related("company", "meeting_type", "meeting", "decision"),
                            pk=pk)
    if not resolutions.can_see(request.user, res):
        raise PermissionDenied
    return res


@module_view
def resolution(request, pk):
    res = _get(request, pk)
    person = access.person_of(request.user)
    manage = resolutions.can_manage(request.user, res)
    votes = resolutions.current_votes(res) if res.circulation or res.route == Resolution.MEETING else []
    mine = next((v for v in votes if person and v.person_id == person.pk), None)
    steps = STEPS[res.route]
    at = {Resolution.DRAFT: 0, Resolution.LAPSED: 1, Resolution.CIRCULATING: 1, Resolution.FAILED: 1,
          Resolution.PASSED: 2, Resolution.SIGNED: 3, Resolution.WITHDRAWN: 0}[res.status]
    m = res.meeting
    can_vote = (res.route == Resolution.MEETING and m is not None and m.status == "in_progress"
                and access.can_run(request.user, m) and res.status in (Resolution.DRAFT, Resolution.PASSED,
                                                                       Resolution.FAILED))
    voters = []
    if can_vote:
        recorded = {v.person_id: v for v in res.votes.all()}
        voters = [(p, recorded.get(p.pk)) for p in resolutions.voters(m)]
    people = []
    if manage and res.route == Resolution.WRITTEN and res.status in (Resolution.DRAFT, Resolution.LAPSED):
        chosen = {v.person_id: v for v in resolutions.signatories(res)}
        people = [(p, chosen.get(p.pk)) for p in Person.objects.filter(kind=Person.USER, active=True, user__isnull=False)]
    deadline = timezone.localtime(timezone.now() + timezone.timedelta(days=resolutions.DEFAULT_DAYS))
    return render(request, "cadence/resolution.html", {
        "r": res, "manage": manage, "votes": votes, "mine": mine, "tally": resolutions.tally(res) if votes else None,
        "threshold": resolutions.threshold_text(res), "steps": [(l, i < at, i == at) for i, l in enumerate(steps)],
        "pill": STATUS_PILL.get(res.status), "editable": manage and resolutions.editable(res),
        "can_vote": can_vote, "voters": voters, "people": people, "default_deadline": deadline.date(),
        "weighted": res.rules.get("vote_basis") == MeetingType.VOTING_RIGHTS, "vote_choices": ResolutionVote.VOTES[1:],
        "is_chair": m is not None and person is not None and m.chair_id == person.pk,
        "signature_rule": resolutions.signature_rule(res),
        "zoho": zoho_sign.available(res.company), "zoho_wanted": zoho_sign.wanted(resolutions.signature_rule(res)),
        "sign_requests": list(res.sign_requests.select_related("certificate", "signed_pdf")),
        "zoho_by_vote": {q.vote_id: q for q in reversed(list(res.sign_requests.filter(
            circulation=res.circulation, kind=SignRequest.WRITTEN_VOTE)))},
        "waiting_zoho": zoho_sign.open_requests(res).filter(kind=SignRequest.RESOLUTION).first(),
        "open_zoho": zoho_sign.open_requests(res).count(),
        "versions": list(reversed(res.wording_versions)), "next_up": resolutions.signatories(res) if people else []})


@module_view
@require_POST
def resolution_act(request, pk):
    res = _get(request, pk)
    person = access.person_of(request.user)
    act = request.POST.get("act", "")
    url = reverse("cadence:resolution", args=[res.pk])
    try:
        if act in ("edit", "signatories", "circulate", "issue", "withdraw") and not \
                resolutions.can_manage(request.user, res):
            raise PermissionDenied
        if act == "edit":
            resolutions.edit(res, title=request.POST.get("title", ""), wording=request.POST.get("wording", ""),
                             kind=request.POST.get("kind", ""), person=person)
            messages.success(request, "Saved.")
        elif act == "signatories":
            chosen = set(request.POST.getlist("people"))
            people = [p for p in Person.objects.filter(pk__in=chosen)]
            weights = {p.pk: request.POST.get(f"w-{p.pk}", "") for p in people}
            resolutions.set_signatories(res, people, weights)
            messages.success(request, f"{len(people)} signator{'y' if len(people) == 1 else 'ies'}.")
        elif act == "circulate":
            day = request.POST.get("deadline", "")
            try:
                d = datetime.strptime(day, "%Y-%m-%d").date()
            except ValueError:
                raise ValidationError("Pick the deadline date.")
            deadline = timezone.make_aware(datetime.combine(d, time(17, 0)))
            use_zoho = bool(request.POST.get("zoho")) and zoho_sign.available(res.company)
            resolutions.circulate(res, person, deadline, request.account, zoho=use_zoho)
            if use_zoho:
                sent, problems = zoho_sign.send_written(res, request.user)
                messages.success(request, f"Circulated: every signatory has been emailed a link, and {len(sent)} "
                                          f"got a Zoho Sign request.")
                for p in problems:
                    messages.error(request, f"No Zoho Sign request for {p}. They can sign in the app.")
            else:
                messages.success(request, "Circulated: every signatory has been emailed a link to sign.")
        elif act == "sign_written":
            resolutions.sign_written(res, person, request.POST.get("vote", ""), _ip(request), request.account)
            messages.success(request, "Signed. Thank you.")
        elif act == "votes":
            if res.meeting is None or not access.can_run(request.user, res.meeting):
                raise PermissionDenied
            votes = {}
            for p in resolutions.voters(res.meeting):
                votes[p.pk] = (request.POST.get(f"v-{p.pk}", ""), request.POST.get(f"w-{p.pk}", ""))
            res = resolutions.record_votes(res, votes, person)
            messages.success(request, f"Votes recorded: the resolution {res.get_status_display().lower()}.")
        elif act == "sign":
            resolutions.sign(res, person, _ip(request), request.user)
            messages.success(request, "Signed. The resolution is numbered and stored in the register.")
        elif act in ("zoho_send", "zoho_cancel", "zoho_resend"):
            is_chair = res.meeting is not None and person is not None and res.meeting.chair_id == person.pk
            if not (resolutions.can_manage(request.user, res) or is_chair):
                raise PermissionDenied
            if act == "zoho_send":
                req = zoho_sign.send_resolution(res, request.user)
                messages.success(request, f"Sent to Zoho Sign: {req.signer_name} gets an email from Zoho to sign.")
            elif act == "zoho_resend":
                sent, problems = zoho_sign.send_written(res, request.user)
                messages.success(request, f"{len(sent)} Zoho Sign request{'' if len(sent) == 1 else 's'} sent.")
                for p in problems:
                    messages.error(request, f"No Zoho Sign request for {p}.")
            else:
                req = get_object_or_404(SignRequest, pk=request.POST.get("req"), resolution=res)
                zoho_sign.cancel(req, "Cancelled by " + str(person or request.user), request.user)
                messages.success(request, "Zoho Sign request cancelled.")
        elif act == "zoho_check":
            for req in zoho_sign.open_requests(res):
                _check(request, req)
        elif act == "issue":
            res = resolutions.issue(res, person, _ip(request), request.user)
            messages.success(request, f"Issued as {res.number}.")
        elif act == "withdraw":
            resolutions.withdraw(res, person)
            messages.success(request, "Withdrawn. It stays in the register without a number.")
        else:
            raise ValidationError("Unknown step.")
    except ValidationError as exc:
        _errors(request, exc)
    back = request.POST.get("back", "")
    return redirect(back if back.startswith("/meetings/") else url)


@module_view
def resolution_pdf(request, pk):
    res = _get(request, pk)
    if res.pdf_id:
        return redirect("document", res.pdf_id)
    resp = HttpResponse(resolutions.resolution_pdf(res), content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="Resolution draft - {res.title}.pdf"'.replace("/", "-")
    return resp
