"""The rules of Company Compliance Insight (design: Compliance requirements and alerts).

- Status of a requirement (its open period), on a given day: Overdue (past the due date), Due Soon (inside the first
  alert window, i.e. the largest "alert days before" of its level), Compliant; an ongoing requirement (no due date)
  is Compliant with evidence, else No Evidence; a once-off requirement that was completed is Done.
  Overdue and No Evidence are non-compliant.
- Roll-up: a level is non-compliant when any active requirement on it or below it is; counts show as "x of y".
- Evidence goes into the open period. Completing a period needs evidence and opens the next one from the frequency
  (counted from the old due date, so the cycle doesn't drift; the person may type another next due date).
- Signed minutes of a meeting type close the open period of every requirement that asks for that type's minutes,
  at the meeting's level or above (`minutes_signed`, called from cadence.minutes.sign).
- Alerts (`send_alerts`, daily job): the most urgent step reached (days before from the level's rule
  alert_days_before), then after the due date daily (-1, -2 ...), once (-1) or not at all (rule alert_after_due);
  to the responsible person, the compliance group of the level (role at the level or above) and the requirement's
  extra group. Never twice for the same period, step and person; one email per person per run.
- Daily snapshot per level and incidents (`record_day`): an incident opens the day a level is non-compliant and
  closes the day it is compliant again.
"""
from collections import defaultdict
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone

from compliance import pack
from compliance.models import AlertSent, ComplianceType, Evidence, Incident, Period, Requirement, Snapshot
from org import rules
from org.models import OrgNode, Person, RoleAssignment

COMPLIANT, DUE_SOON, OVERDUE, MISSING, DONE = "compliant", "due_soon", "overdue", "missing", "done"
STATUS_LABELS = {COMPLIANT: "Compliant", DUE_SOON: "Due Soon", OVERDUE: "Overdue", MISSING: "No Evidence",
                 DONE: "Done"}
STATUS_PILLS = {COMPLIANT: "valid", DUE_SOON: "soon", OVERDUE: "expired", MISSING: "missing", DONE: "valid"}
NON_COMPLIANT = {OVERDUE, MISSING}


def today():
    return timezone.localdate()


# ---------------------------------------------------------------- setup

def create_default_types(company):
    for name in pack.DEFAULT_TYPES:
        ComplianceType.objects.get_or_create(company=company, name=name)


# ---------------------------------------------------------------- status

class _Windows:
    """Due-soon window and alert rules per level, looked up once per level."""

    def __init__(self):
        self._cache = {}

    def get(self, node):
        if node.pk not in self._cache:
            days = rules.value("alert_days_before", node) or []
            self._cache[node.pk] = (sorted(days, reverse=True), rules.value("alert_after_due", node))
        return self._cache[node.pk]

    def window(self, node):
        days = self.get(node)[0]
        return max(days) if days else 0


def status_of(period, has_evidence, window, day):
    if period is None:
        return DONE
    if period.due_date is None:
        return COMPLIANT if has_evidence else MISSING
    if period.due_date < day:
        return OVERDUE
    if (period.due_date - day).days <= window:
        return DUE_SOON
    return COMPLIANT


def with_status(qs, day=None):
    """The requirements with `.period` (open, or None), `.status`, `.status_label`, `.pill`, `.days_left`."""
    day = day or today()
    open_periods = Period.objects.filter(completed_on__isnull=True).annotate(n_evidence=Count("evidence"))
    qs = qs.select_related("node", "compliance_type", "responsible").prefetch_related(
        Prefetch("periods", queryset=open_periods, to_attr="open_periods"))
    windows = _Windows()
    out = []
    for r in qs:
        p = r.open_periods[0] if r.open_periods else None
        r.period = p
        r.status = status_of(p, bool(p and p.n_evidence), windows.window(r.node), day)
        r.status_label, r.pill = STATUS_LABELS[r.status], STATUS_PILLS[r.status]
        r.days_left = (p.due_date - day).days if p and p.due_date else None
        r.overdue_days = -r.days_left if r.days_left is not None and r.days_left < 0 else 0
        r.non_compliant = r.status in NON_COMPLIANT
        out.append(r)
    return out


def status(requirement, day=None):
    return with_status(Requirement.objects.filter(pk=requirement.pk), day)[0]


def mine_needing_attention(person, days=30, day=None):
    """The person's requirements that are non-compliant or due within `days`, most urgent first."""
    if person is None:
        return []
    day = day or today()
    rows = with_status(Requirement.objects.filter(active=True, responsible=person), day)
    rows = [r for r in rows if r.non_compliant or (r.days_left is not None and r.days_left <= days)]
    return sorted(rows, key=lambda r: (not r.non_compliant, r.days_left if r.days_left is not None else -1))


def in_subtree(node):
    qs = Requirement.objects.filter(active=True)
    return qs.filter(node__path__startswith=node.path) if node is not None else qs


def rollup(node, day=None, rows=None):
    """{"total", "non_compliant", "compliant", "rows"} for a level and everything below it."""
    rows = with_status(in_subtree(node), day) if rows is None else rows
    bad = [r for r in rows if r.non_compliant]
    return {"node": node, "total": len(rows), "non_compliant": len(bad), "compliant": len(rows) - len(bad),
            "bad": bad, "rows": rows}


def by_level(node, rows):
    """The level itself (its own requirements) and each level below it, with "x of y"."""
    if node is None:
        return []
    out = []
    for n in [node, *OrgNode.objects.filter(parent=node, active=True)]:
        mine = [r for r in rows if (r.node_id == n.pk if n.pk == node.pk else r.node.path.startswith(n.path))]
        bad = sum(1 for r in mine if r.non_compliant)
        out.append({"node": n, "own": n.pk == node.pk, "total": len(mine), "non_compliant": bad})
    return out


# ---------------------------------------------------------------- requirements

def _check(req, first_due=None, creating=False):
    errors = {}
    if req.node.level not in (OrgNode.COMPANY, OrgNode.BUSINESS_UNIT):
        errors["node"] = "Choose a company or business unit."
    company = req.node.company
    if req.compliance_type_id and req.compliance_type.company_id != getattr(company, "pk", None):
        errors["compliance_type"] = "Choose a compliance type of this company."
    if req.responsible_id and (req.responsible.kind != Person.USER or not req.responsible.active):
        errors["responsible"] = "The responsible person must be an active user."
    if req.notify_group_id and req.notify_group.node_id not in req.node.ancestor_ids():
        errors["notify_group"] = "Choose a group of this level or one above it."
    if req.evidence_kind == Requirement.MINUTES:
        if not req.meeting_type_id:
            errors["meeting_type"] = "Choose the meeting type whose signed minutes close it."
        elif req.meeting_type.company_id != getattr(company, "pk", None):
            errors["meeting_type"] = "Choose a meeting type of this company."
    if req.evidence_kind == Requirement.REPORT and not req.report:
        errors["report"] = "Choose the register report that is the evidence."
    if creating and req.frequency != Requirement.ONGOING and first_due is None:
        errors["due_date"] = "Type the next due date."
    if errors:
        raise ValidationError(errors)


@transaction.atomic
def create(req, first_due=None, user=None):
    """Save a new requirement with its first open period."""
    _check(req, first_due, creating=True)
    if req.evidence_kind != Requirement.MINUTES:
        req.meeting_type = None
    if req.evidence_kind != Requirement.REPORT:
        req.report = ""
    req.created_by = user
    req.save()
    Period.objects.create(requirement=req, due_date=None if req.frequency == Requirement.ONGOING else first_due)
    return req


@transaction.atomic
def update(req, next_due=None):
    """Save changes; the open period's due date follows the frequency (ongoing = none) or the date typed."""
    _check(req)
    if req.evidence_kind != Requirement.MINUTES:
        req.meeting_type = None
    if req.evidence_kind != Requirement.REPORT:
        req.report = ""
    period = req.open_period
    if period is not None:
        if req.frequency == Requirement.ONGOING:
            due = None
        else:
            due = next_due or period.due_date
            if due is None:
                raise ValidationError({"due_date": "Type the next due date."})
        if due != period.due_date:
            period.due_date = due
            period.save(update_fields=["due_date"])
    req.save()
    return req


def next_due_after(req, period):
    months = Requirement.MONTHS.get(req.frequency)
    if not months or period.due_date is None:
        return None
    return pack.add_months(period.due_date, months)


def _open_period(req):
    period = Period.objects.select_for_update().filter(requirement=req, completed_on__isnull=True).first()
    if period is None:
        raise ValidationError("This requirement is done: there is no open period for evidence.")
    return period


@transaction.atomic
def add_evidence(req, person, *, document=None, minutes=None, resolution=None, note="", report=False):
    period = _open_period(req)
    if document is not None:
        kind = Requirement.REPORT if report else Requirement.DOCUMENT
    elif minutes is not None:
        if minutes.status != minutes.SIGNED:
            raise ValidationError("Only signed minutes count as evidence.")
        kind = Requirement.MINUTES
    elif resolution is not None:
        if resolution.status != resolution.SIGNED:
            raise ValidationError("Only a signed resolution counts as evidence.")
        kind = Requirement.RESOLUTION
    else:
        if not note.strip():
            raise ValidationError("Write what was done.")
        kind = Requirement.CONFIRMATION
    return Evidence.objects.create(period=period, kind=kind, document=document, minutes=minutes,
                                   resolution=resolution, note=note.strip(), added_by=person)


@transaction.atomic
def complete(req, person, *, completed_on=None, next_due=None, note=""):
    """Close the open period (it must hold evidence) and open the next one. Returns the new period or None."""
    period = _open_period(req)
    if req.frequency == Requirement.ONGOING:
        raise ValidationError("An ongoing requirement stays open: add new evidence whenever it changes.")
    if not period.evidence.exists():
        raise ValidationError("Add the evidence first.")
    completed_on = completed_on or today()
    if completed_on > today():
        raise ValidationError("The completion date can't be in the future.")
    period.completed_on, period.completed_by = completed_on, person
    period.note = (period.note + "\n" + note).strip() if note else period.note
    period.save(update_fields=["completed_on", "completed_by", "note"])
    if req.frequency == Requirement.ONCE:
        return None
    due = next_due or next_due_after(req, period)
    return Period.objects.create(requirement=req, due_date=due)


def minutes_signed(version, person=None):
    """Signed minutes close the open period of every requirement asking for minutes of that meeting type at the
    meeting's level or above. Minutes of a meeting already used for a requirement are not used again (a reopened
    and signed again version would otherwise close the next period too)."""
    meeting = version.meeting
    reqs = Requirement.objects.filter(active=True, evidence_kind=Requirement.MINUTES,
                                      meeting_type_id=meeting.meeting_type_id,
                                      node_id__in=meeting.node.ancestor_ids())
    done = []
    for req in reqs:
        if Evidence.objects.filter(period__requirement=req, minutes__meeting=meeting).exists():
            continue
        if not req.periods.filter(completed_on__isnull=True).exists():
            continue
        add_evidence(req, person, minutes=version)
        if req.frequency != Requirement.ONGOING:
            complete(req, person, completed_on=timezone.localtime(version.signed_at).date()
                     if version.signed_at else today(), note=f"Closed by the signed minutes of {meeting}.")
        done.append(req)
    return done


# ---------------------------------------------------------------- alerts

def recipients(req):
    people = {}
    if req.responsible.active and req.responsible.email:
        people[req.responsible.pk] = req.responsible
    for ra in RoleAssignment.objects.filter(role=RoleAssignment.COMPLIANCE_GROUP,
                                            node_id__in=req.node.ancestor_ids()).select_related("person"):
        if ra.person.active and ra.person.email:
            people.setdefault(ra.person.pk, ra.person)
    if req.notify_group_id:
        for p in req.notify_group.members.filter(active=True).exclude(email=""):
            people.setdefault(p.pk, p)
    return list(people.values())


def alert_rule_text(node):
    days = rules.value("alert_days_before", node) or []
    after = {"daily": "then daily after the due date", "once": "then once after the due date",
             "none": "nothing after the due date"}.get(rules.value("alert_after_due", node), "")
    if not days:
        return f"No alerts before the due date, {after}."
    listed = [str(d) for d in days]
    words = listed[0] if len(listed) == 1 else ", ".join(listed[:-1]) + " and " + listed[-1]
    return f"{words} day{'s' if days != [1] else ''} before, {after}. Set in Admin › Rules."


def step_for(days_left, days_before, after_due):
    """The alert step reached, or None. Before or on the due date: the smallest "days before" not yet passed."""
    if days_left >= 0:
        reached = [d for d in days_before if days_left <= d]
        return min(reached) if reached else None
    if after_due == "daily":
        return days_left
    if after_due == "once":
        return -1
    return None


def due_alerts(day=None):
    """[(person, period, step, days_left)] not sent yet."""
    day = day or today()
    windows = _Windows()
    out = []
    periods = (Period.objects.filter(completed_on__isnull=True, due_date__isnull=False, requirement__active=True)
               .select_related("requirement__node", "requirement__responsible", "requirement__notify_group"))
    for period in periods:
        req = period.requirement
        days_before, after_due = windows.get(req.node)
        left = (period.due_date - day).days
        step = step_for(left, days_before, after_due)
        if step is None:
            continue
        sent = set(AlertSent.objects.filter(period=period, step=step).values_list("person_id", flat=True))
        for person in recipients(req):
            if person.pk not in sent:
                out.append((person, period, step, left))
    return out


def _when(left):
    if left > 1:
        return f"due in {left} days"
    if left == 1:
        return "due tomorrow"
    if left == 0:
        return "due today"
    return f"{-left} day{'s' if left < -1 else ''} overdue"


def send_alerts(account, day=None):
    """Send what is due; returns the number of emails."""
    from django.urls import reverse

    from records import notify
    from records.models import Notification

    by_person = defaultdict(list)
    people = {}
    for person, period, step, left in due_alerts(day):
        by_person[person.pk].append((period, step, left))
        people[person.pk] = person
    sent = 0
    for pk, rows in by_person.items():
        person = people[pk]
        rows.sort(key=lambda x: x[2])
        lines = []
        for period, step, left in rows:
            req = period.requirement
            lines.append(f"{req.name} ({req.node}): {_when(left)}, due {period.due_date:%-d %b %Y}."
                         + (" You are responsible." if req.responsible_id == person.pk else ""))
        overdue = any(left < 0 for _, _, left in rows)
        if len(rows) == 1:
            req, left = rows[0][0].requirement, rows[0][2]
            subject = f"{'Overdue' if left < 0 else 'Due soon'}: {req.name}"
            link = reverse("compliance:requirement", args=[req.pk])
            extra = ()
        else:
            subject = f"Compliance: {len(rows)} requirements {'overdue or due soon' if overdue else 'due soon'}"
            link = reverse("compliance:landing") + "?show=attention"
            extra = tuple((r[0].requirement.name, reverse("compliance:requirement", args=[r[0].requirement.pk]))
                          for r in rows[:20])
        note = notify.send(
            account=account, email=person.email, person=person, kind="compliance_alert", subject=subject,
            heading="Compliance requirements need attention" if overdue else "Compliance requirements are due soon",
            greeting=f"Good day {person.first_name},",
            paragraphs=[*lines, "Add the evidence and mark the requirement complete in Company Compliance Insight."],
            link=link, button_text="Open the Requirement" if len(rows) == 1 else "Open Compliance",
            extra_links=extra)
        if note.status == Notification.SENT:
            AlertSent.objects.bulk_create([AlertSent(period=p, step=s, person=person) for p, s, _ in rows],
                                          ignore_conflicts=True)
            sent += 1
    return sent


# ---------------------------------------------------------------- daily status, snapshots and incidents

@transaction.atomic
def record_day(day=None):
    """Write today's snapshot per active level and open or close incidents."""
    day = day or today()
    rows = with_status(Requirement.objects.filter(active=True), day)
    for node in OrgNode.objects.filter(active=True):
        mine = [r for r in rows if r.node.path.startswith(node.path)]
        bad = [r for r in mine if r.non_compliant]
        Snapshot.objects.update_or_create(node=node, date=day,
                                          defaults={"total": len(mine), "non_compliant": len(bad)})
        incident = Incident.objects.filter(node=node, end__isnull=True).first()
        if bad:
            if incident is None:
                incident = Incident.objects.create(node=node, start=day)
            incident.most_items = max(incident.most_items, len(bad))
            incident.save(update_fields=["most_items"])
            incident.requirements.add(*bad)
        elif incident is not None:
            incident.end = day
            incident.save(update_fields=["end"])


def days_compliant(node, day=None):
    """Days in a row the level has been compliant (None when there is no history yet)."""
    day = day or today()
    if Incident.objects.filter(node=node, end__isnull=True).exists():
        return 0
    last = Incident.objects.filter(node=node, end__isnull=False).order_by("-end").first()
    if last is not None:
        return (day - last.end).days
    first = Snapshot.objects.filter(node=node).order_by("date").first()
    return (day - first.date).days if first else None


def incidents(node, since=None):
    qs = Incident.objects.filter(node=node).prefetch_related("requirements__compliance_type")
    if since:
        qs = qs.filter(Q(end__isnull=True) | Q(end__gte=since))
    return qs


def daily(account, day=None):
    """Daily job: snapshots and incidents, then alerts. Alerts pause while the module is read-only."""
    from core import modules, plan

    record_day(day)
    if modules.COMPLIANCE not in {m.key for m in modules.available(account)}:
        return 0
    if plan.read_only(account, modules.COMPLIANCE):
        return 0
    return send_alerts(account, day)


def upcoming(rows, days, day=None):
    day = day or today()
    return [r for r in rows if r.period and r.period.due_date and 0 <= (r.period.due_date - day).days <= days]


# ---------------------------------------------------------------- dashboard (design: compliance metrics)

def _incident_days(incident, day):
    """The days a level was non-compliant during an incident: from its start up to (not including) the day it was
    compliant again, or up to today; at least its first day (the same count as Incident.days)."""
    from datetime import timedelta

    end = incident.end or day
    if end <= incident.start:
        return [incident.start]
    return [incident.start + timedelta(days=i) for i in range((end - incident.start).days)]


def runs(node, day=None):
    """Compliant runs, oldest first: [{"start", "end" (None = still running), "days"}]. A run starts when the history
    starts (first snapshot) or an incident ends, and lasts until the next incident starts."""
    day = day or today()
    first = Snapshot.objects.filter(node=node).order_by("date").first()
    incs = list(Incident.objects.filter(node=node).order_by("start", "id"))
    starts = [first.date] if first else []
    if incs and starts and incs[0].start <= starts[0]:
        starts = []
    out = []
    begin = starts[0] if starts else None
    for inc in incs:
        if begin is not None and inc.start > begin:
            out.append({"start": begin, "end": inc.start, "days": (inc.start - begin).days})
        begin = inc.end
    if begin is not None and (not incs or incs[-1].end is not None):
        out.append({"start": begin, "end": None, "days": (day - begin).days})
    return out


def dashboard(node, since, day=None):
    """Compliance metrics for a level since a day: incidents (with the items each held), days non-compliant per
    month, average days to get compliant again, compliant runs and the longest one."""
    day = day or today()
    incs = list(incidents(node, since))
    months = []
    m = since.replace(day=1)
    while m <= day:
        months.append(m)
        m = pack.add_months(m, 1)
    per_month = {mm: {"label": mm.strftime("%b"), "month": mm, "days": 0, "incidents": 0} for mm in months}
    total = 0
    for inc in incs:
        for d in _incident_days(inc, day):
            if since <= d <= day:
                per_month[d.replace(day=1)]["days"] += 1
                total += 1
        if inc.start >= since and inc.start.replace(day=1) in per_month:
            per_month[inc.start.replace(day=1)]["incidents"] += 1
        inc.item_count = len(inc.requirements.all())
    rows = list(per_month.values())
    top = max([r["days"] for r in rows] + [0])
    for r in rows:
        r["h"] = round(r["days"] / top * 100) if top else 0
    closed = [i for i in incs if i.end is not None]
    all_runs = runs(node, day)
    return {"incidents": incs, "incident_count": len(incs), "days_non_compliant": total, "months": rows,
            "avg_days_to_resolve": round(sum(i.days(day) for i in closed) / len(closed), 1) if closed else None,
            "runs": all_runs[-5:], "longest": max([r["days"] for r in all_runs] + [0]),
            "current_run": all_runs[-1] if all_runs and all_runs[-1]["end"] is None else None,
            "ongoing": next((i for i in incs if i.end is None), None)}
