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
