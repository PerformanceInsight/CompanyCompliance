"""What Home shows from Cadence Insight: what waits on me, my open items, my next meetings."""
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from cadence import access, services
from cadence.models import Attendee, Item, Meeting, TabledPoint


def waiting_on(user, person):
    if person is None:
        return []
    out = []
    for m in Meeting.objects.filter(status=Meeting.AWAITING).select_related("chair", "node"):
        why = ""
        if services.needs_chair_approval(m) and m.chair_id == person.pk:
            why = "As chair, before it goes to everyone"
        elif services.needs_size_approval(m) and access.can_approve_size(user, m):
            why = f"More than {services.size_limit(m)} attendees"
        if why:
            out.append({"kind": "Approve the agenda", "title": m.title, "detail": why, "due": m.start,
                        "url": reverse("cadence:meeting", args=[m.pk]), "button": "Approve"})
    for a in Attendee.objects.filter(person=person, response=Attendee.PENDING, meeting__status=Meeting.SENT,
                                     meeting__start__gt=timezone.now()).select_related("meeting"):
        out.append({"kind": "Respond to the invitation", "title": a.meeting.title,
                    "detail": a.reason or a.meeting.get_venue_display(), "due": a.meeting.start,
                    "url": reverse("cadence:respond", args=[a.meeting.pk]), "button": "Respond"})
    mine = Q(organiser=person) | Q(secretary=person) | Q(owner=person)
    for m in Meeting.objects.filter(mine, status=Meeting.DRAFT, start__gt=timezone.now()):
        out.append({"kind": "Send the agenda", "title": m.title, "detail": m.returned_note or "Still a draft",
                    "due": m.start, "url": reverse("cadence:meeting", args=[m.pk]), "button": "Open"})
    for m in Meeting.objects.filter(mine, status=Meeting.SENT, agenda_changed=True):
        out.append({"kind": "Send the agenda update", "title": m.title, "detail": "The agenda changed after it was sent",
                    "due": m.start, "url": reverse("cadence:meeting", args=[m.pk]), "button": "Open"})
    points = TabledPoint.objects.filter(status=TabledPoint.TABLED, meeting__status__in=[
        Meeting.DRAFT, Meeting.AWAITING, Meeting.SENT]).filter(
        Q(meeting__organiser=person) | Q(meeting__secretary=person)).select_related("meeting", "proposer")
    for p in points:
        out.append({"kind": "Tabled agenda point", "title": p.title, "detail": f"{p.proposer} · {p.meeting.title}",
                    "due": p.meeting.start, "url": reverse("cadence:meeting", args=[p.meeting.pk]) + "?tab=tabled",
                    "button": "Decide"})
    return sorted(out, key=lambda x: x["due"])


def my_items(person):
    if person is None:
        return Item.objects.none()
    return (Item.objects.filter(responsible=person).exclude(status__in=Item.FINISHED)
            .select_related("home_meeting").order_by("due_date")[:15])


def my_meetings(user):
    return (access.visible_meetings(user).filter(start__gte=timezone.now() - timezone.timedelta(hours=4))
            .exclude(status__in=[Meeting.CANCELLED, Meeting.CLOSED, Meeting.ADJOURNED]).order_by("start")[:6])


# ---------------------------------------------------------------- manager view (design: Home, managers)

MANAGER_SHOW = [("overdue", "Overdue"), ("open", "All open"), ("high", "Extreme and high risks")]


def manager_level(user, node):
    """The level the manager view shows: the level chosen in the top bar when the user manages it, else the highest
    level they manage. None when they manage nothing."""
    managed = access.managed_nodes(user)
    if node is not None and managed.filter(pk=node.pk).exists():
        return node
    return managed.order_by("depth", "name").first()


def manager_view(user, node, show="overdue", kind="", person_pk="", day=None, rates=False):
    """Figures and a filtered list of open items for a level and everything below it."""
    from datetime import date as _date
    from decimal import Decimal

    from org.models import Person

    day = day or timezone.localdate()
    meetings = access.visible_meetings(user).filter(node__path__startswith=node.path)
    items = Item.objects.filter(home_meeting__in=meetings).exclude(status__in=Item.FINISHED).exclude(
        status=Item.TABLED)
    actions = items.filter(kind=Item.ACTION)
    risks = list(items.filter(kind=Item.RISK).only("rating"))
    bands = {}
    for r in risks:
        band = (r.rating or {}).get("band")
        if band:
            bands[band] = bands.get(band, 0) + 1
    first = _date(day.year, day.month, 1)
    last_first = _date(day.year - (day.month == 1), 12 if day.month == 1 else day.month - 1, 1)
    held = meetings.filter(status=Meeting.CLOSED, actual_start__isnull=False)
    this_month = [m for m in held.filter(actual_start__date__gte=first)]
    last_month = [m for m in held.filter(actual_start__date__gte=last_first, actual_start__date__lt=first)]

    def total(ms, field):
        return sum((getattr(m, field) or Decimal(0) for m in ms), Decimal(0))

    stats = {
        "open_actions": actions.count(),
        "overdue_actions": actions.filter(due_date__lt=day).count(),
        "overdue_items": items.filter(due_date__lt=day, kind__in=[Item.ACTION, Item.RISK, Item.ISSUE]).count(),
        "open_risks": len(risks),
        "risk_bands": ", ".join(f"{n} {b.lower()}" for b, n in sorted(bands.items(), key=lambda x: _band_order(x[0]))
                                if b in ("Extreme", "High")),
        "decisions_month": Item.objects.filter(home_meeting__in=meetings, kind=Item.DECISION,
                                               created__date__gte=first).count(),
        "month": first,
        "cost_month": total(this_month, "cost") if rates else None,
        "cost_last": total(last_month, "cost") if rates else None,
        "hours_month": round(float(total(this_month, "man_minutes")) / 60, 1),
        "hours_last": round(float(total(last_month, "man_minutes")) / 60, 1),
    }
    listed = items.select_related("responsible", "home_meeting")
    if show == "high":
        listed = listed.filter(kind=Item.RISK, rating__band__in=["Extreme", "High"])
    elif show == "overdue":
        listed = listed.filter(due_date__lt=day)
    if kind in dict(Item.KINDS) and show != "high":
        listed = listed.filter(kind=kind)
    if str(person_pk).isdigit():
        listed = listed.filter(responsible_id=int(person_pk))
    people = Person.objects.filter(pk__in=items.values("responsible_id")).order_by("first_name", "last_name")
    return {"node": node, "stats": stats, "items": listed.order_by("due_date", "kind", "number")[:50],
            "count": listed.count(), "people": people, "show": show, "kind": kind, "person": str(person_pk),
            "shows": MANAGER_SHOW, "kinds": Item.KINDS, "levels": access.managed_nodes(user).order_by("path")}


def _band_order(name):
    return {"Extreme": 0, "High": 1, "Medium": 2, "Low": 3}.get(name, 9)
