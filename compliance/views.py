"""Company Compliance Insight's screens: the compliance page (status of the level chosen in the top bar, "x of y",
by level, requirements, incident log), New/Edit Requirement and the requirement page (evidence, Mark Complete,
history, alerts). Admin › Compliance (types and the country pack's templates) is in compliance/admin_views.py.

Everyone with the module sees every requirement. Adding and changing requirements needs compliance.add_requirement /
change_requirement; evidence and Mark Complete need compliance.add_evidence, or being the responsible person."""
from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from compliance import pack, services
from compliance.forms import CompleteForm, EvidenceUploadForm, RequirementForm
from compliance.models import AlertSent, ComplianceType, Evidence, Requirement
from core import modules
from core.views import account_required
from org.models import OrgNode, Person
from records import documents

MODULE = "compliance"


def module_view(view):
    """Signed in, in an account, and this person uses Company Compliance Insight here."""
    @wraps(view)
    @account_required
    def wrapper(request, *args, **kwargs):
        if MODULE not in {m.key for m in modules.for_user(request)}:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


def _errors(request, exc):
    if hasattr(exc, "message_dict"):
        messages.error(request, " ".join(m for ms in exc.message_dict.values() for m in ms))
    else:
        messages.error(request, " ".join(exc.messages) if hasattr(exc, "messages") else str(exc))


def _level(request):
    return request.org_node or OrgNode.companies().first()


def can_work(user, req):
    if user.is_superuser or user.has_perm("compliance.add_evidence"):
        return True
    me = Person.for_user(user)
    return me is not None and req.responsible_id == me.pk


# ---------------------------------------------------------------- the compliance page

PERIODS = [("12", "Last 12 months"), ("year", "This year")]
SHOW = [("all", "All requirements"), ("attention", "Overdue, due soon or no evidence"),
        ("non_compliant", "Non-compliant"), ("mine", "Mine")]


@module_view
def landing(request):
    level = _level(request)
    day = timezone.localdate()
    rows = services.with_status(services.in_subtree(level), day) if level else []
    summary = services.rollup(level, day, rows)
    show = request.GET.get("show", "all")
    ctype = request.GET.get("type", "")
    listed = rows
    if ctype:
        listed = [r for r in listed if r.compliance_type.name == ctype]
    if show == "attention":
        listed = [r for r in listed if r.status in (services.OVERDUE, services.MISSING, services.DUE_SOON)]
    elif show == "non_compliant":
        listed = [r for r in listed if r.non_compliant]
    elif show == "mine":
        me = Person.for_user(request.user)
        listed = [r for r in listed if me and r.responsible_id == me.pk]
    order = {services.OVERDUE: 0, services.MISSING: 1, services.DUE_SOON: 2, services.COMPLIANT: 3,
             services.DONE: 4}
    listed = sorted(listed, key=lambda r: (order[r.status], r.period.due_date if r.period and r.period.due_date
                                           else date.max, r.name.lower()))
    tab = request.GET.get("tab", "req")
    period = request.GET.get("period", "12")
    if period not in dict(PERIODS):
        period = "12"
    company = level.company if level else None
    ctx = {"level": level, "summary": summary, "rows": listed, "show": show, "shows": SHOW, "type": ctype,
           "types": sorted({r.compliance_type.name for r in rows}), "tab": tab,
           "by_level": services.by_level(level, rows),
           "due30": len(services.upcoming(rows, 30, day)), "due60": len(services.upcoming(rows, 60, day)),
           "days_compliant": services.days_compliant(level, day) if level else None,
           "today": day, "company": company, "period": period, "periods": PERIODS,
           "can_add": request.user.has_perm("compliance.add_requirement") and company is not None}
    if level:
        since = date(day.year, 1, 1) if period == "year" else pack.add_months(day.replace(day=1), -11)
        ctx["dash"] = services.dashboard(level, since, day)
        ctx["incidents"] = ctx["dash"]["incidents"]
    return render(request, "compliance/landing.html", ctx)


# ---------------------------------------------------------------- new and edit

@module_view
def requirement_new(request):
    if not request.user.has_perm("compliance.add_requirement"):
        raise PermissionDenied
    level = _level(request)
    company = level.company if level else None
    if company is None:
        messages.error(request, "Add a company first (Admin › Organisation).")
        return redirect("compliance:landing")
    template = None
    initial = {"node": level.pk, "responsible": getattr(Person.for_user(request.user), "pk", None)}
    key = request.GET.get("template") or request.POST.get("template")
    if key:
        profile = getattr(company, "profile", None)
        template = pack.get(profile.country if profile else "ZA", key)
    if template:
        ctype = ComplianceType.objects.filter(company=company, name=template.type_name).first()
        from cadence.models import MeetingType

        mtype = MeetingType.objects.filter(company=company, name=template.meeting_type).first() \
            if template.meeting_type else None
        profile = getattr(company, "profile", None)
        initial.update({"name": template.name, "description": template.description, "frequency": template.frequency,
                        "evidence_kind": template.evidence, "compliance_type": getattr(ctype, "pk", None),
                        "meeting_type": getattr(mtype, "pk", None), "node": company.pk, "report": template.report,
                        "due_date": pack.suggest_due(template, timezone.localdate(),
                                                     profile.financial_year_end if profile else None)})
    form = RequirementForm(request.POST or None, initial=initial, company=company)
    if request.method == "POST" and form.is_valid():
        req = form.save(commit=False)
        req.template = template.key if template else ""
        try:
            services.create(req, form.cleaned_data.get("due_date"), request.user)
            messages.success(request, f"Added {req.name}.")
            return redirect("compliance:requirement", req.pk)
        except ValidationError as exc:
            _form_errors(form, exc)
    return render(request, "compliance/requirement_form.html", {"form": form, "template": template,
                                                                "company": company})


def _form_errors(form, exc):
    for field, msgs in getattr(exc, "message_dict", {"__all__": exc.messages}).items():
        form.add_error(field if field in form.fields else None, msgs)


@module_view
def requirement_edit(request, pk):
    if not request.user.has_perm("compliance.change_requirement"):
        raise PermissionDenied
    req = get_object_or_404(Requirement.objects.select_related("node"), pk=pk)
    form = RequirementForm(request.POST or None, instance=req, company=req.node.company)
    if request.method == "POST" and form.is_valid():
        req = form.save(commit=False)
        try:
            services.update(req, form.cleaned_data.get("due_date"))
            messages.success(request, f"Saved {req.name}.")
            return redirect("compliance:requirement", req.pk)
        except ValidationError as exc:
            _form_errors(form, exc)
    return render(request, "compliance/requirement_form.html", {"form": form, "req": req,
                                                                "company": req.node.company})


# ---------------------------------------------------------------- the requirement page

@module_view
def requirement(request, pk):
    req = get_object_or_404(Requirement.objects.select_related("node", "responsible", "compliance_type",
                                                               "meeting_type", "notify_group"), pk=pk)
    req = services.status(req)
    work = can_work(request.user, req) and req.active
    me = Person.for_user(request.user)
    period = req.period
    if request.method == "POST":
        if not work:
            raise PermissionDenied
        action = request.POST.get("action")
        try:
            if action == "upload":
                upload = EvidenceUploadForm(request.POST, request.FILES)
                if not upload.is_valid():
                    raise ValidationError("Choose a file.")
                doc = documents.store(upload.cleaned_data["file"], title=upload.cleaned_data["title"],
                                      user=request.user, node=req.node, attached_to=req, section="evidence")
                services.add_evidence(req, me, document=doc)
                messages.success(request, f"Evidence added: {doc}.")
            elif action == "confirm":
                services.add_evidence(req, me, note=request.POST.get("note", ""))
                messages.success(request, "Confirmation added.")
            elif action == "minutes":
                from cadence.models import MinutesVersion

                v = get_object_or_404(MinutesVersion, pk=request.POST.get("minutes"))
                services.add_evidence(req, me, minutes=v)
                messages.success(request, f"Linked {v}.")
            elif action == "resolution":
                from cadence.models import Resolution

                res = get_object_or_404(Resolution, pk=request.POST.get("resolution"))
                services.add_evidence(req, me, resolution=res)
                messages.success(request, f"Linked {res}.")
            elif action == "report":
                from compliance import reports

                ev = reports.as_evidence(req, timezone.localdate(), me, request.user)
                messages.success(request, f"Evidence added: {ev}.")
            elif action == "complete":
                form = CompleteForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Type the date it was done.")
                d = form.cleaned_data
                nxt = services.complete(req, me, completed_on=d["completed_on"], next_due=d["next_due"],
                                        note=d["note"])
                messages.success(request, f"Complete. Next due {nxt.due_date:%-d %B %Y}." if nxt and nxt.due_date
                                 else "Complete.")
            else:
                raise ValidationError("Unknown action.")
        except ValueError as exc:   # documents.store: file too big
            messages.error(request, str(exc))
        except ValidationError as exc:
            _errors(request, exc)
        return redirect("compliance:requirement", pk)
    periods = req.periods.prefetch_related("evidence__document", "evidence__minutes__meeting",
                                           "evidence__resolution", "evidence__added_by").select_related(
        "completed_by")
    complete_form = None
    if period is not None and req.frequency != Requirement.ONGOING:
        complete_form = CompleteForm(initial={"completed_on": timezone.localdate(),
                                              "next_due": services.next_due_after(req, period)})
    minutes_choices, resolution_choices = _links(req) if work and period else ([], [])
    alerts = AlertSent.objects.filter(period=period).select_related("person")[:30] if period else []
    from records.models import AuditEvent

    history = AuditEvent.objects.filter(table__iexact="requirement", object_id=str(req.pk)).order_by("-at")[:20]
    return render(request, "compliance/requirement.html", {
        "req": req, "period": period, "periods": periods, "work": work, "complete_form": complete_form,
        "upload_form": EvidenceUploadForm(), "minutes_choices": minutes_choices,
        "resolution_choices": resolution_choices, "alerts": alerts, "history": history,
        "recipients": services.recipients(req), "alert_rule": services.alert_rule_text(req.node), "has_evidence": bool(period and period.evidence.exists()),
        "can_edit": request.user.has_perm("compliance.change_requirement"),
        "template": pack.get(getattr(getattr(req.node.company, "profile", None), "country", "ZA"), req.template)
        if req.template else None})


def _links(req):
    """Signed minutes and resolutions of the requirement's company that aren't evidence of it yet."""
    from cadence.models import MinutesVersion, Resolution

    company = req.node.company
    used = Evidence.objects.filter(period__requirement=req)
    minutes = (MinutesVersion.objects.filter(status=MinutesVersion.SIGNED, meeting__node__path__startswith=company.path)
               .exclude(pk__in=used.exclude(minutes=None).values("minutes"))
               .select_related("meeting").order_by("-signed_at")[:40])
    resolutions = (Resolution.objects.filter(status=Resolution.SIGNED, company=company)
                   .exclude(pk__in=used.exclude(resolution=None).values("resolution")).order_by("-signed_at")[:40])
    if req.evidence_kind == Requirement.MINUTES and req.meeting_type_id:
        minutes = [m for m in minutes if m.meeting.meeting_type_id == req.meeting_type_id]
    return list(minutes), list(resolutions)


def requirement_url(req):
    return reverse("compliance:requirement", args=[req.pk])
