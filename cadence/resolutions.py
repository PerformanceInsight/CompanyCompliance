"""Resolutions (design: Resolutions, including written ones; prototype: WR-2026-07 and the Resolution Register).

- At a meeting: a decision marked "requires a resolution" starts a draft (`from_decision`). In the room whoever runs
  the meeting records each voter's vote (`record_votes`): voters are the key attendees in the room (all attendees
  when none is key), with 1 vote each or their voting rights (the meeting type's vote basis). The threshold counts
  the votes exercised (for + against; abstentions don't count), as the Companies Act (s65) does. Passed or Failed;
  the chair signs a passed one (`sign`): it gets its register number and PDF, and the decision completes.
- Written (round robin): a draft with signatories (`new`, `set_signatories`) is circulated with a deadline
  (`circulate`). Each signatory agrees or disagrees and signs in the app (`sign_written`). The threshold counts
  against every signatory (the prototype: "more than 50% of directors, 3 of 5"). Passed as soon as it is reached;
  more signatures can still come until it is issued (`issue`) or the deadline, when daily jobs issue a passed one
  and lapse the rest (`daily`). A lapsed one can be circulated again (same record, new circulation).
- Ordinary = more than the percentage, special = at least it (company rule from the country pack, or the meeting
  type's own). The rules used are kept on the resolution.
- Register numbers RES-<year>-<nnn> per company, given in order when a resolution is signed; nothing is deleted
  (withdrawn and failed ones stay in the register without a number).
- Signed written resolutions are noted in the minutes of the next meeting of that body (`noted_since`).
- Signing is in the app (name, time, IP), like the minutes, or through Zoho Sign when the company's rule asks for an
  electronic signature and Zoho Sign is connected (cadence/zoho_sign.py): the chair signs a meeting resolution
  there (`sign_zoho`); for a written one each signatory gets a request (sign = agree, decline = disagree).
"""
import io
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cadence import access
from cadence.models import Attendee, Item, Meeting, MeetingType, Resolution, ResolutionVote
from org import rules as org_rules
from org.models import OrgNode, Person, RoleAssignment

DEFAULT_DAYS = 7
REMIND_BEFORE = timedelta(days=2)


# ---------------------------------------------------------------- who may do what

def visible(user, qs=None):
    qs = Resolution.objects.all() if qs is None else qs
    if user.is_superuser or user.has_perm("cadence.view_all_meetings"):
        return qs
    person = access.person_of(user)
    if person is None or not user.has_perm("cadence.view_resolution"):
        return qs.none()
    nodes = access._role_nodes(person, [RoleAssignment.MANAGER, RoleAssignment.COMPANY_ADMIN])
    meetings = access.visible_meetings(user)
    return qs.filter(Q(company__in=nodes) | Q(votes__person=person) | Q(created_by=person)
                     | Q(meeting__in=meetings)).distinct()


def can_see(user, res):
    return visible(user).filter(pk=res.pk).exists()


def can_create(user, company):
    """Company admins and managers, and people who run meetings at the company (chair, secretary ...)."""
    if user.is_superuser:
        return True
    person = access.person_of(user)
    if person is None or not user.has_perm("cadence.add_resolution"):
        return False
    if person.has_role(RoleAssignment.COMPANY_ADMIN, company) or person.has_role(RoleAssignment.MANAGER, company):
        return True
    return Meeting.objects.filter(node__path__startswith=company.path).filter(
        Q(owner=person) | Q(organiser=person) | Q(chair=person) | Q(secretary=person)).exists()


def can_manage(user, res):
    """Change a draft, circulate, issue or withdraw."""
    if user.is_superuser:
        return True
    person = access.person_of(user)
    if person is None or not user.has_perm("cadence.change_resolution"):
        return False
    if res.meeting_id and access.can_run(user, res.meeting):
        return True
    return res.created_by_id == person.pk or access.is_admin_at(person, res.company)


def meeting_types(company):
    return MeetingType.objects.filter(company=company, active=True)


# ---------------------------------------------------------------- rules and counting

def rules_for(meeting_type, kind):
    snap = meeting_type.snapshot()
    percent = snap["special_percent"] if kind == Resolution.SPECIAL else snap["ordinary_percent"]
    return {"body": meeting_type.body, "type": meeting_type.name, "vote_basis": meeting_type.vote_basis,
            "kind": kind, "percent": int(percent), "at_least": kind == Resolution.SPECIAL}


def threshold_text(res):
    r = res.rules or rules_for(res.meeting_type, res.kind)
    word = "at least" if r.get("at_least") else "more than"
    of = "of all signatories" if res.route == Resolution.WRITTEN else "of the votes cast (for and against)"
    basis = " by voting rights" if r.get("vote_basis") == MeetingType.VOTING_RIGHTS else ""
    return f"{res.get_kind_display()} resolution: {word} {r.get('percent')}% {of}{basis}."


def current_votes(res):
    return res.votes.filter(circulation=res.circulation).select_related("person")


def tally(res, votes=None):
    """Votes for, against and abstaining (weighted), the base the threshold counts against, what is needed, and
    whether it passes."""
    votes = list(current_votes(res)) if votes is None else votes
    w = {k: sum((v.weight for v in votes if v.vote == k), Decimal(0))
         for k in (ResolutionVote.FOR, ResolutionVote.AGAINST, ResolutionVote.ABSTAIN)}
    total = sum((v.weight for v in votes), Decimal(0))
    base = total if res.route == Resolution.WRITTEN else w["for"] + w["against"]
    percent = Decimal(res.rules.get("percent") or 50)
    at_least = bool(res.rules.get("at_least"))
    share = (w["for"] * 100 / base) if base else Decimal(0)
    ok = bool(base) and (share >= percent if at_least else share > percent)
    needed = _needed(base, percent, at_least, all(v.weight == v.weight.to_integral_value() for v in votes))
    return {"for": _n(w["for"]), "against": _n(w["against"]), "abstain": _n(w["abstain"]), "total": _n(total),
            "base": _n(base), "needed": _n(needed), "share": round(float(share), 1),
            "passes": ok, "waiting": sum(1 for v in votes if not v.vote)}


def _needed(base, percent, at_least, whole):
    """The smallest "for" that passes, for the progress line."""
    exact = base * percent / 100
    if whole:
        whole_part = exact.to_integral_value(rounding="ROUND_FLOOR")
        if at_least:
            return whole_part if whole_part == exact else whole_part + 1
        return whole_part + 1
    return exact.quantize(Decimal("0.01")) + (0 if at_least else Decimal("0.01"))


def _n(d):
    d = Decimal(d)
    return int(d) if d == d.to_integral_value() else float(d)


def voters(m):
    """Who votes at a meeting: key attendees in the room, or everyone in the room when none is key. External
    parties never vote."""
    here = [a for a in m.attendees.select_related("person") if a.here and not a.external]
    keys = [a for a in here if a.key]
    return [a.person for a in (keys or here)]


# ---------------------------------------------------------------- drafts

def _wording(title):
    t = title.strip().rstrip(".")
    return f"RESOLVED THAT {t[0].lower() + t[1:] if t else ''}."


@transaction.atomic
def new(*, company, meeting_type, kind, title, wording="", route=Resolution.WRITTEN, person=None, meeting=None,
        decision=None):
    if company.level != OrgNode.COMPANY:
        raise ValidationError("Resolutions belong to a company.")
    if meeting_type.company_id != company.pk:
        raise ValidationError("Pick a meeting type of this company.")
    if kind not in dict(Resolution.KINDS):
        raise ValidationError("Ordinary or special.")
    if not title.strip():
        raise ValidationError("Give the resolution a title.")
    return Resolution.objects.create(
        company=company, meeting_type=meeting_type, kind=kind, route=route, title=title.strip()[:300],
        wording=wording.strip() or _wording(title), rules=rules_for(meeting_type, kind), meeting=meeting,
        decision=decision, created_by=person)


def from_decision(item, person=None):
    """A decision that requires a resolution gets one draft (at its meeting)."""
    existing = item.resolutions.exclude(status=Resolution.WITHDRAWN).first()
    if existing:
        return existing
    m = item.home_meeting
    return new(company=m.node.company, meeting_type=m.meeting_type, kind=Resolution.ORDINARY, title=item.title,
               route=Resolution.MEETING, person=person, meeting=m, decision=item)


def editable(res):
    if res.route == Resolution.WRITTEN:
        return res.status in (Resolution.DRAFT, Resolution.LAPSED)
    return res.status == Resolution.DRAFT or (res.status in (Resolution.PASSED, Resolution.FAILED) and
                                              res.meeting and res.meeting.status == Meeting.IN_PROGRESS)


@transaction.atomic
def edit(res, *, title, wording, kind, person=None):
    """Change the wording (amendments keep the earlier wording as a version) or the kind."""
    if not editable(res):
        raise ValidationError("The resolution can't be changed now.")
    if not title.strip() or not wording.strip():
        raise ValidationError("Give the title and the wording.")
    if kind not in dict(Resolution.KINDS):
        raise ValidationError("Ordinary or special.")
    if wording.strip() != res.wording:
        res.wording_versions = [*res.wording_versions, {
            "text": res.wording, "until": timezone.now().isoformat(), "by": str(person or "")}]
    res.title, res.wording, res.kind = title.strip()[:300], wording.strip(), kind
    res.rules = rules_for(res.meeting_type, kind)
    if res.route == Resolution.MEETING and res.status in (Resolution.PASSED, Resolution.FAILED):
        res.status, res.result, res.passed_at = Resolution.DRAFT, {}, None   # amended: vote again
        res.votes.all().delete()
    res.save()
    return res


@transaction.atomic
def set_signatories(res, people, weights=None):
    """Written: the people asked to sign (directors, or shareholders with their voting rights)."""
    if res.route != Resolution.WRITTEN or res.status not in (Resolution.DRAFT, Resolution.LAPSED):
        raise ValidationError("Signatories are set before the resolution is circulated.")
    people = [p for p in people if p.kind == Person.USER and p.active and p.user_id]   # signing needs a login
    weights = weights or {}
    nxt = res.circulation + 1
    res.votes.filter(circulation=nxt).delete()
    for p in people:
        ResolutionVote.objects.create(resolution=res, person=p, circulation=nxt,
                                      weight=_weight(res, weights.get(p.pk)))
    return people


def _weight(res, value):
    if res.rules.get("vote_basis") != MeetingType.VOTING_RIGHTS or value in (None, ""):
        return Decimal(1)
    try:
        w = Decimal(str(value))
    except Exception:
        raise ValidationError("Voting rights must be a number.")
    if w <= 0:
        raise ValidationError("Voting rights must be more than 0.")
    return w


def signatories(res):
    """The list being prepared (next circulation) while a draft or lapsed, else the current one."""
    n = res.circulation + 1 if res.status in (Resolution.DRAFT, Resolution.LAPSED) else res.circulation
    return list(res.votes.filter(circulation=n).select_related("person"))


# ---------------------------------------------------------------- written route

@transaction.atomic
def circulate(res, person, deadline=None, account=None, zoho=False):
    from cadence import mail

    if res.route != Resolution.WRITTEN or res.status not in (Resolution.DRAFT, Resolution.LAPSED):
        raise ValidationError("Only a draft or lapsed written resolution can be circulated.")
    nxt = res.circulation + 1
    people = list(res.votes.filter(circulation=nxt).select_related("person"))
    if not people:
        raise ValidationError("Add the signatories first.")
    deadline = deadline or timezone.now() + timedelta(days=DEFAULT_DAYS)
    if deadline <= timezone.now():
        raise ValidationError("The deadline must be in the future.")
    res.circulation, res.status, res.circulated_at, res.deadline = nxt, Resolution.CIRCULATING, timezone.now(), deadline
    res.reminded_at, res.passed_at, res.result = None, None, {}
    res.rules = rules_for(res.meeting_type, res.kind)
    res.save()
    if account is not None:
        mail.resolution_circulated(account, res, [v.person for v in people], zoho=zoho)
    return res


@transaction.atomic
def sign_written(res, person, vote, ip=None, account=None, via_zoho=False):
    """A signatory agrees (for) or disagrees (against) and signs in the app (or in Zoho Sign: `via_zoho`). Once
    given it can't be changed."""
    from cadence import mail, zoho_sign

    res = Resolution.objects.select_for_update().get(pk=res.pk)
    if not res.open_for_signing:
        raise ValidationError("The resolution isn't open for signing.")
    if vote not in (ResolutionVote.FOR, ResolutionVote.AGAINST):
        raise ValidationError("Agree or disagree.")
    v = res.votes.filter(circulation=res.circulation, person=person).first()
    if v is None:
        raise ValidationError("You are not a signatory of this resolution.")
    if v.vote:
        raise ValidationError("You have already signed.")
    v.vote, v.signed_at, v.signed_ip, v.recorded_by = vote, timezone.now(), ip, person
    v.save()
    if not via_zoho:
        zoho_sign.cancel_written(res, "Signed in the app instead.", vote=v)
    t = tally(res)
    res.result = t
    if res.status == Resolution.CIRCULATING and t["passes"]:
        res.status, res.passed_at = Resolution.PASSED, timezone.now()
        res.save()
        if account is not None:
            mail.resolution_passed(account, res)
    else:
        res.save(update_fields=["result"])
    return res


# ---------------------------------------------------------------- meeting route

@transaction.atomic
def record_votes(res, votes, person=None):
    """At the meeting: {person_pk: (vote, weight)} for the voters in the room. Can be corrected while the meeting is
    in progress; the result follows."""
    m = res.meeting
    if res.route != Resolution.MEETING or m is None:
        raise ValidationError("This resolution isn't voted at a meeting.")
    if m.status != Meeting.IN_PROGRESS:
        raise ValidationError("Votes are recorded while the meeting is in progress.")
    if m.inquorate:
        raise ValidationError("The meeting is not quorate: no votes can be recorded.")
    if res.status not in (Resolution.DRAFT, Resolution.PASSED, Resolution.FAILED):
        raise ValidationError("The resolution can't be voted on now.")
    eligible = {p.pk: p for p in voters(m)}
    if not eligible:
        raise ValidationError("Nobody in the room can vote yet: finish the roll call.")
    res.votes.all().delete()
    rows = []
    for pk, p in eligible.items():
        vote, weight = votes.get(pk, ("", None))
        if vote not in dict(ResolutionVote.VOTES):
            raise ValidationError("For, against or abstain.")
        rows.append(ResolutionVote(resolution=res, person=p, circulation=0, vote=vote,
                                   weight=_weight(res, weight), recorded_by=person,
                                   signed_at=timezone.now() if vote else None))
    if not any(r.vote for r in rows):
        raise ValidationError("Record at least one vote.")
    ResolutionVote.objects.bulk_create(rows)
    res.rules = rules_for(res.meeting_type, res.kind)
    t = tally(res, rows)
    res.result = t
    res.status = Resolution.PASSED if t["passes"] else Resolution.FAILED
    res.passed_at = timezone.now() if t["passes"] else None
    res.save()
    m.bump()
    return res


# ---------------------------------------------------------------- signing and the register

def signature_rule(res):
    return org_rules.value("signature_resolutions", res.company)


@transaction.atomic
def sign(res, person, ip=None, user=None):
    """A resolution passed at a meeting is signed by the chair of that meeting."""
    if res.route != Resolution.MEETING or res.status != Resolution.PASSED:
        raise ValidationError("Only a passed resolution can be signed.")
    if res.meeting is None or res.meeting.chair_id != getattr(person, "pk", None):
        raise ValidationError("The chair of the meeting signs the resolution.")
    if res.sign_requests.filter(status="sent").exists():
        raise ValidationError("A Zoho Sign request is waiting for the chair. Cancel it first to sign in the app.")
    return _finalise(res, person, ip, user)


@transaction.atomic
def sign_zoho(res, req):
    """The chair signed a meeting resolution through Zoho Sign (cadence/zoho_sign.check)."""
    if res.route != Resolution.MEETING or res.status != Resolution.PASSED:
        raise ValidationError("Only a passed resolution can be signed.")
    return _finalise(res, req.signer, None, None, method="zoho_sign_advanced" if req.advanced else "zoho_sign",
                     when=req.signed_at)


@transaction.atomic
def issue(res, person=None, ip=None, user=None):
    """A passed written resolution is issued (closes the circulation); daily jobs do it at the deadline."""
    if res.route != Resolution.WRITTEN or res.status != Resolution.PASSED:
        raise ValidationError("Only a passed written resolution can be issued.")
    return _finalise(res, person, ip, user)


def _finalise(res, person, ip, user, method="in_app", when=None):
    from cadence import zoho_sign
    from records import documents

    res = Resolution.objects.select_for_update().get(pk=res.pk)
    OrgNode.objects.select_for_update().get(pk=res.company_id)       # one number at a time per company
    now = when or timezone.now()
    res.number = next_number(res.company, timezone.localtime(now).year)
    res.status, res.signed_by, res.signed_at, res.signed_ip = Resolution.SIGNED, person, now, ip
    res.sign_method = method if res.route == Resolution.MEETING else ""
    if res.route == Resolution.WRITTEN:
        zoho_sign.cancel_written(res, "The resolution was issued.")
    res.result = tally(res)
    upload = ContentFile(resolution_pdf(res), name=f"Resolution {res.number} - {res.title}.pdf".replace("/", "-"))
    upload.content_type = "application/pdf"
    res.pdf = documents.store(upload, title=f"Resolution {res.number}: {res.title}", user=user, node=res.company,
                              attached_to=res, section="resolution")
    res.save()
    if res.decision_id and res.decision.status == Item.AWAITING_RESOLUTION:
        res.decision.status, res.decision.closed_by, res.decision.closed_at = Item.COMPLETED, person, now
        res.decision.save()
    return res


def next_number(company, year):
    prefix = f"RES-{year}-"
    used = Resolution.objects.filter(company=company, number__startswith=prefix).values_list("number", flat=True)
    n = max((int(x[len(prefix):]) for x in used if x[len(prefix):].isdigit()), default=0) + 1
    return f"{prefix}{n:03d}"


@transaction.atomic
def withdraw(res, person=None):
    from cadence import zoho_sign

    if res.status in (Resolution.SIGNED, Resolution.WITHDRAWN):
        raise ValidationError("A signed or withdrawn resolution can't be withdrawn.")
    res.status = Resolution.WITHDRAWN
    res.save(update_fields=["status"])
    for req in zoho_sign.open_requests(res):
        zoho_sign.cancel(req, "The resolution was withdrawn.")
    if res.decision_id and res.decision.status == Item.AWAITING_RESOLUTION:
        pass   # the decision stays open: the meeting decides what next
    return res


# ---------------------------------------------------------------- daily jobs

def daily(account=None, now=None):
    """Remind signatories two days before the deadline; at the deadline issue a passed written resolution and
    lapse the rest."""
    from cadence import mail

    now = now or timezone.now()
    done = {"reminded": 0, "issued": 0, "lapsed": 0}
    for res in Resolution.objects.filter(route=Resolution.WRITTEN, status=Resolution.CIRCULATING,
                                         reminded_at__isnull=True, deadline__gt=now, deadline__lte=now + REMIND_BEFORE):
        waiting = [v.person for v in current_votes(res) if not v.vote]
        if waiting and account is not None:
            mail.resolution_reminder(account, res, waiting)
        res.reminded_at = now
        res.save(update_fields=["reminded_at"])
        done["reminded"] += 1
    for res in Resolution.objects.filter(route=Resolution.WRITTEN, deadline__lte=now,
                                         status__in=[Resolution.CIRCULATING, Resolution.PASSED]):
        if res.status == Resolution.PASSED:
            issue(res)
            done["issued"] += 1
        else:
            res.status, res.result = Resolution.LAPSED, tally(res)
            res.save(update_fields=["status", "result"])
            from cadence import zoho_sign
            zoho_sign.cancel_written(res, "The deadline passed.")
            if account is not None:
                mail.resolution_lapsed(account, res)
            done["lapsed"] += 1
    return done


# ---------------------------------------------------------------- next meeting

def noted_since(m):
    """Written resolutions signed since the last meeting of the same body (board or shareholders) of this company,
    to be noted in this meeting's minutes."""
    body = m.meeting_type.body
    if body == MeetingType.OTHER:
        return []
    company = m.node.company
    until = m.actual_start or m.start
    before = (Meeting.objects.filter(meeting_type__company=company, meeting_type__body=body,
                                     start__lt=m.start).exclude(pk=m.pk)
              .exclude(status__in=[Meeting.CANCELLED, Meeting.DRAFT]).order_by("-start").first())
    qs = Resolution.objects.filter(company=company, route=Resolution.WRITTEN, status=Resolution.SIGNED,
                                   meeting_type__body=body, signed_at__lte=until)
    if before is not None:
        qs = qs.filter(signed_at__gt=before.actual_start or before.start)
    return list(qs.order_by("signed_at"))


def for_meeting(m):
    return list(m.resolutions.exclude(status=Resolution.WITHDRAWN).select_related("decision"))


# ---------------------------------------------------------------- PDF

def resolution_pdf(res):
    from reportlab.platypus import Paragraph, Spacer

    from cadence.minutes import _doc, _footer, _styles, _x

    st = _styles()
    buf = io.BytesIO()
    title = f"Resolution {res.number or '(draft)'}"
    doc = _doc(buf, title)
    company = res.company
    profile = getattr(company, "profile", None)
    body = dict(MeetingType.BODIES).get(res.body, "")
    story = [Paragraph(_x(company.name), st["title"])]
    if profile is not None and getattr(profile, "registration_number", ""):
        story.append(Paragraph(f"Registration number {_x(profile.registration_number)}", st["sub"]))
    story += [Spacer(1, 6),
              Paragraph(f"{_x(title)}: {_x(res.title)}", st["h2"]),
              Paragraph(f"{res.get_kind_display()} resolution of the {_x(body.lower())} · "
                        f"{'written (round robin)' if res.route == Resolution.WRITTEN else 'passed at a meeting'}",
                        st["sub"])]
    if res.meeting_id:
        when = timezone.localtime(res.meeting.actual_start or res.meeting.start)
        story.append(Paragraph(f"Meeting: {_x(res.meeting.title)}, {when:%d %B %Y}", st["sub"]))
    story += [Spacer(1, 8), Paragraph(_x(res.wording), st["p"]), Spacer(1, 6),
              Paragraph(_x(threshold_text(res)), st["small"])]
    t = res.result or tally(res)
    story.append(Paragraph(f"For {t['for']}, against {t['against']}, abstained {t['abstain']} "
                           f"(of {t['total']}).", st["small"]))
    story.append(Paragraph("Votes and signatures" if res.route == Resolution.WRITTEN else "Votes", st["h3"]))
    labels = dict(ResolutionVote.VOTES)
    by_zoho = set(res.sign_requests.filter(applied=True, vote__isnull=False).values_list("vote_id", flat=True)) \
        if res.pk else set()
    for v in current_votes(res):
        when = f", {timezone.localtime(v.signed_at):%d %b %Y %H:%M}" if v.signed_at else ""
        word = {"for": "Agreed", "against": "Disagreed"}.get(v.vote, "Did not sign") \
            if res.route == Resolution.WRITTEN else (labels.get(v.vote) or "Did not vote")
        weight = f" ({_n(v.weight)} votes)" if res.rules.get("vote_basis") == MeetingType.VOTING_RIGHTS else ""
        if v.pk in by_zoho:
            sig = " · signed in Zoho Sign" if v.vote == ResolutionVote.FOR else " · declined in Zoho Sign"
        else:
            sig = " · signed in the app" + (f" from {v.signed_ip}" if v.signed_ip else "") \
                if res.route == Resolution.WRITTEN and v.signed_at else ""
        story.append(Paragraph(f"{_x(v.person.name)}{weight}: {word}{when}{sig}", st["item"]))
    if res.signed_at:
        story.append(Spacer(1, 10))
        if res.route == Resolution.MEETING and res.signed_by:
            how = {"zoho_sign": "through Zoho Sign (the signed copy and certificate are kept with the resolution)",
                   "zoho_sign_advanced": "through Zoho Sign with an advanced electronic signature (TrustFactory)"
                   }.get(res.sign_method, "in-app sign-off" + (f", IP {res.signed_ip}" if res.signed_ip else ""))
            story.append(Paragraph(f"Signed by {_x(res.signed_by.name)} (chair), "
                                   f"{timezone.localtime(res.signed_at):%d %B %Y at %H:%M}, {how}.", st["p"]))
        else:
            story.append(Paragraph(f"Issued {timezone.localtime(res.signed_at):%d %B %Y at %H:%M}"
                                   + (f" by {_x(res.signed_by.name)}" if res.signed_by else "") + ".", st["p"]))
    doc.build(story, onFirstPage=_footer(title), onLaterPages=_footer(title))
    return buf.getvalue()
