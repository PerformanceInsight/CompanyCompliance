"""Meeting rules and moves (design: "Workflows and state machines → Meeting lifecycle", "Items").

Views only call these; every move is checked here, written to the audit history by the signals (records/audit.py)
and sends its emails. Lifecycle: Draft → (Awaiting approval) → Agenda sent → Room open → In progress → Closed, with
Adjourned and Cancelled as side exits. Minutes follow in phase 4.
"""
import logging
import math
import threading
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from django_tenants.utils import tenant_context

from cadence.models import (AgendaItem, AgendaVersion, Attendee, Item, ItemShare, Meeting, MeetingSeries,
                            TabledPoint, Topic)
from org import rules
from org.models import ImpactMatrix

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- set-up

def booked_minutes(slot, node):
    """No back-to-back meetings: the slot less the company's gap (a 60-minute slot books 55 with a 5-minute gap)."""
    gap = rules.value("meeting_setup_buffer_minutes", node)
    return max(5, slot - gap) if slot > gap else slot


@transaction.atomic
def new_meeting(*, meeting_type, node, title, start, slot_minutes, user=None, series=None, recurrence="none",
                **fields):
    """A draft meeting with the type's fixed agenda points, its group invited, and the role holders invited."""
    if node.company != meeting_type.company:
        raise ValidationError("This meeting type belongs to another company.")
    if series is None:
        series = MeetingSeries.objects.create(meeting_type=meeting_type, node=node, title=title,
                                              recurrence=recurrence, owner=fields.get("owner"))
    fields.setdefault("purpose", meeting_type.purpose)
    fields.setdefault("objectives", meeting_type.objectives)
    fields.setdefault("recording_on", meeting_type.record_default)
    m = Meeting(series=series, meeting_type=meeting_type, node=node, title=title, start=start,
                slot_minutes=slot_minutes, booked_minutes=booked_minutes(slot_minutes, node), created_by=user,
                **fields)
    m.full_clean(exclude=["series"])
    m.save()
    for i, point in enumerate(meeting_type.fixed_points or []):
        AgendaItem.objects.create(meeting=m, section=AgendaItem.AGENDA, order=i, title=point,
                                  source=AgendaItem.FIXED, kind=AgendaItem.INFORMATION, minutes=10)
    group = meeting_type.default_group
    if group is not None:
        for person in group.members.filter(active=True):
            Attendee.objects.get_or_create(meeting=m, person=person, defaults={
                "key": meeting_type.members_are_key, "reason": f"Member of {group.name}"})
    invite_role_holders(m)
    return m


def invite_role_holders(m):
    reasons = [(m.chair, "Chair"), (m.secretary, "Takes the minutes"), (m.organiser, "Organiser"),
               (m.owner, "Meeting owner")]
    for person, why in reasons:
        if person is not None:
            att, made = Attendee.objects.get_or_create(meeting=m, person=person, defaults={"reason": why})
            if not made and not att.reason:
                att.reason = why
                att.save(update_fields=["reason"])


def reschedule_fields(m):
    m.booked_minutes = booked_minutes(m.slot_minutes, m.node)


def clashes(m):
    """Other live meetings overlapping this one that share attendees: [(meeting, [names])]."""
    people = set(m.attendees.values_list("person_id", flat=True))
    out = []
    others = (Meeting.objects.exclude(pk=m.pk).exclude(status__in=[Meeting.CANCELLED, Meeting.CLOSED,
                                                                    Meeting.ADJOURNED])
              .filter(start__lt=m.end, start__gte=m.start - timedelta(hours=12)))
    for other in others:
        if other.end <= m.start:
            continue
        shared = other.attendees.filter(person_id__in=people).select_related("person")
        if shared:
            out.append((other, [a.person.name for a in shared]))
    return out


def size_limit(m):
    return rules.value("large_meeting_approval_over", m.node)


def needs_chair_approval(m):
    return bool(m.meeting_type.chair_approves_agenda) and m.chair_approved_at is None


def needs_size_approval(m):
    return m.attendees.count() > size_limit(m) and m.size_approved_at is None


def flagged_size(m):
    return m.attendees.count() > m.meeting_type.notify_over


# ---------------------------------------------------------------- agenda

def tree(m, section):
    """Items of a section in order, numbered 1, 1.1, 1.1.1; each with .no and .level."""
    items = list(m.agenda_items.filter(section=section).select_related("presenter", "topic"))
    kids = {}
    for it in items:
        kids.setdefault(it.parent_id, []).append(it)
    out = []

    def walk(parent_id, prefix, level):
        for n, it in enumerate(sorted(kids.get(parent_id, []), key=lambda x: (x.order, x.pk)), start=1):
            it.no, it.level = f"{prefix}{n}", level
            out.append(it)
            walk(it.pk, f"{it.no}.", level + 1)

    walk(None, "", 1)
    return out


def planned_minutes(m):
    return sum(it.minutes or 0 for it in m.agenda_items.filter(section=AgendaItem.AGENDA))


@transaction.atomic
def save_agenda(m, rows, people):
    """Save the Agenda section from the editor: rows in order, each {id, title, level (1-3), presenter, minutes,
    kind}. Fixed points can't be removed; levels can't skip (a 1.1.1 needs a 1.1 above it)."""
    if not m.editable:
        raise ValidationError("The agenda can't change once the room is open.")
    existing = {it.pk: it for it in m.agenda_items.filter(section=AgendaItem.AGENDA)}
    kept, stack = set(), []
    for order, row in enumerate(rows):
        title = (row.get("title") or "").strip()[:250]
        if not title:
            continue
        level = max(1, min(AgendaItem.MAX_DEPTH, int(row.get("level") or 1)))
        level = min(level, len(stack) + 1)
        stack = stack[:level - 1]
        it = existing.get(int(row["id"])) if str(row.get("id") or "").isdigit() else None
        if it is None:
            it = AgendaItem(meeting=m, section=AgendaItem.AGENDA, source=AgendaItem.ADDED)
        it.title, it.order = title, order
        it.parent = stack[-1] if stack else None
        presenter = row.get("presenter")
        it.presenter = people.get(int(presenter)) if str(presenter or "").isdigit() else None
        minutes = row.get("minutes")
        it.minutes = int(minutes) if str(minutes or "").isdigit() and int(minutes) < 1000 else None
        kind = row.get("kind")
        it.kind = kind if kind in dict(AgendaItem.KINDS) else AgendaItem.DISCUSSION
        it.save()
        kept.add(it.pk)
        stack.append(it)
    for pk, it in existing.items():
        if pk not in kept:
            if it.source == AgendaItem.FIXED:
                raise ValidationError(f"“{it.title}” is a fixed point of the {m.meeting_type} type and stays.")
            if it.items.exists():
                raise ValidationError(f"“{it.title}” has items linked to it and stays.")
    AgendaItem.objects.filter(pk__in=set(existing) - kept).delete()
    if m.status == Meeting.SENT:
        Meeting.objects.filter(pk=m.pk).update(agenda_changed=True)
        m.agenda_changed = True


def ensure_topics(m):
    """Agenda and General items each get a topic in the series (the same title reuses the topic), so what is
    captured on them follows the subject into later meetings."""
    for it in m.agenda_items.filter(topic__isnull=True).exclude(section=AgendaItem.MATTERS):
        topic = Topic.objects.filter(series=m.series, title__iexact=it.title).first()
        it.topic = topic or Topic.objects.create(series=m.series, title=it.title)
        it.save(update_fields=["topic"])


def open_carried_items(m):
    """Open items that carry into this meeting: home meeting earlier in the series, or shared with the series."""
    earlier = Q(home_meeting__series=m.series, home_meeting__start__lt=m.start) & ~Q(home_meeting=m)
    shared = Q(shares__series=m.series, shares__active=True) & ~Q(home_meeting=m)
    return (Item.objects.filter(earlier | shared).exclude(status__in=Item.FINISHED)
            .exclude(home_meeting__status=Meeting.CANCELLED).distinct()
            .select_related("responsible", "home_meeting").prefetch_related("topics"))


def closed_since(m):
    """Items of the series closed since the previous meeting: shown once, then they drop off."""
    prev = m.previous()
    if prev is None:
        return Item.objects.none()
    since = prev.actual_end or prev.start
    until = m.actual_start or timezone.now()
    earlier = Q(home_meeting__series=m.series) | Q(shares__series=m.series, shares__active=True)
    return (Item.objects.filter(earlier).filter(status__in=Item.FINISHED, closed_at__gt=since, closed_at__lte=until)
            .exclude(status=Item.DISMISSED).exclude(home_meeting=m).distinct().select_related("closed_by"))


OTHER_OPEN = "Other Open Items"


@transaction.atomic
def sync_matters(m):
    """Build Matters Arising from the previous meetings: one point per topic with open items (the items show under
    it), plus Other Open Items; points deferred or tabled-and-moved at the previous meeting go onto the Agenda.
    Points the meeting already wrote notes on are kept."""
    if m.finished:
        return
    carried = list(open_carried_items(m))
    topics, loose = {}, False
    for item in carried:
        its = list(item.topics.all())
        if its:
            for t in its:
                topics.setdefault(t.pk, t)
        else:
            loose = True
    current = {it.topic_id if it.topic_id else OTHER_OPEN: it
               for it in m.agenda_items.filter(section=AgendaItem.MATTERS, source=AgendaItem.CARRIED)}
    wanted = set(topics) | ({OTHER_OPEN} if loose else set())
    for key, it in current.items():
        if key not in wanted and not it.notes and not it.items.exists():
            it.delete()
    order = 0
    for key in sorted(wanted, key=lambda k: (k == OTHER_OPEN, topics[k].title.lower() if k in topics else "")):
        it = current.get(key)
        if it is None:
            it = AgendaItem(meeting=m, section=AgendaItem.MATTERS, source=AgendaItem.CARRIED,
                            kind=AgendaItem.DISCUSSION)
            if key == OTHER_OPEN:
                it.title = OTHER_OPEN
            else:
                it.title, it.topic = topics[key].title, topics[key]
        it.order = order
        it.save()
        order += 1
    prev = m.previous()
    if prev is not None:
        base = m.agenda_items.filter(section=AgendaItem.AGENDA, parent__isnull=True).count()
        for it in prev.agenda_items.filter(deferred=True):
            if not it.carried_to.filter(meeting=m).exists():
                AgendaItem.objects.create(meeting=m, section=AgendaItem.AGENDA, order=1000 + base,
                                          title=it.title, presenter=it.presenter, minutes=it.minutes,
                                          kind=it.kind, source=AgendaItem.CARRIED, topic=it.topic, carried_from=it)
                base += 1
        for point in prev.tabled_points.filter(status=TabledPoint.MOVED, agenda_item__isnull=True):
            point.agenda_item = AgendaItem.objects.create(
                meeting=m, section=AgendaItem.AGENDA, order=1000 + base, title=point.title, minutes=point.minutes,
                presenter=point.proposer, source=AgendaItem.TABLED)
            point.save(update_fields=["agenda_item"])
            base += 1


def carried_for(agenda_item, carried):
    """Carried items that belong under a Matters Arising point."""
    if agenda_item.section != AgendaItem.MATTERS:
        return []
    if agenda_item.topic_id:
        return [i for i in carried if agenda_item.topic_id in {t.pk for t in i.topics.all()}]
    if agenda_item.title == OTHER_OPEN:
        return [i for i in carried if not i.topics.all()]
    return []


def agenda_content(m):
    """What an agenda version freezes: details, steps and numbered points per section."""
    def rows(section):
        return [{"id": it.pk, "no": it.no, "level": it.level, "title": it.title,
                 "presenter": it.presenter.name if it.presenter else "", "minutes": it.minutes,
                 "kind": it.get_kind_display(), "source": it.source} for it in tree(m, section)]

    return {"title": m.title, "start": m.start.isoformat(), "booked_minutes": m.booked_minutes,
            "venue": m.get_venue_display(), "location": m.location, "online_link": m.online_link,
            "purpose": m.purpose, "objectives": m.objective_list(),
            "chair": m.chair.name if m.chair else "", "secretary": m.secretary.name if m.secretary else "",
            "agenda": rows(AgendaItem.AGENDA), "general": rows(AgendaItem.GENERAL),
            "matters": rows(AgendaItem.MATTERS)}


def changes_between(old, new):
    """Plain-language list of what changed from one agenda version to the next."""
    out = []
    if old.get("start") != new.get("start") or old.get("booked_minutes") != new.get("booked_minutes"):
        out.append("The date or time changed.")
    if old.get("venue") != new.get("venue") or old.get("location") != new.get("location"):
        out.append("The venue changed.")
    if old.get("purpose") != new.get("purpose") or old.get("objectives") != new.get("objectives"):
        out.append("The purpose or objectives changed.")
    for section, label in (("agenda", "Agenda"), ("matters", "Matters Arising")):
        before = {r["id"]: r for r in old.get(section, [])}
        after = {r["id"]: r for r in new.get(section, [])}
        for pk, r in after.items():
            if pk not in before:
                out.append(f"Added to {label}: {r['no']} {r['title']}.")
            elif before[pk]["title"] != r["title"]:
                out.append(f"Renamed: {r['no']} {r['title']} (was “{before[pk]['title']}”).")
        for pk, r in before.items():
            if pk not in after:
                out.append(f"Removed from {label}: {r['title']}.")
        if [r["id"] for r in old.get(section, [])] != [r["id"] for r in new.get(section, [])] and \
                set(before) == set(after):
            out.append(f"The order of the {label} points changed.")
    return out


# ---------------------------------------------------------------- approval and sending

def check_ready(m):
    problems = []
    if not m.chair_id:
        problems.append("Choose a chair.")
    if not m.attendees.exists():
        problems.append("Invite at least one person.")
    if m.venue == Meeting.OTHER_LINK and not m.online_link:
        problems.append("Type the online meeting link.")
    if m.start <= timezone.now():
        problems.append("The meeting starts in the past.")
    if not m.agenda_items.exists():
        problems.append("Add at least one agenda point.")
    return problems


@transaction.atomic
def submit(m, user, request_account):
    """Finalise: send straight away, or to the chair (and size approver) first."""
    from cadence import mail

    if m.status not in (Meeting.DRAFT,):
        raise ValidationError("Only a draft can be finalised.")
    problems = check_ready(m)
    if problems:
        raise ValidationError(problems)
    me = _person(user)
    if needs_chair_approval(m) and me is not None and m.chair_id == me.pk:
        _approve_chair(m, me)
    if needs_chair_approval(m) or needs_size_approval(m):
        m.status, m.returned_note = Meeting.AWAITING, ""
        m.save(update_fields=["status", "returned_note"])
        mail.approval_requested(request_account, m)
        return "awaiting"
    send(m, user, request_account)
    return "sent"


def _person(user):
    from org.models import Person

    return Person.for_user(user)


def _approve_chair(m, person):
    m.chair_approved_by, m.chair_approved_at = person, timezone.now()
    m.save(update_fields=["chair_approved_by", "chair_approved_at"])


@transaction.atomic
def approve(m, user, request_account):
    from cadence import access

    if m.status != Meeting.AWAITING:
        raise ValidationError("This agenda isn't waiting for approval.")
    me = _person(user)
    did = False
    if needs_chair_approval(m) and access.can_approve_as_chair(user, m):
        _approve_chair(m, me)
        did = True
    if needs_size_approval(m) and access.can_approve_size(user, m):
        m.size_approved_by, m.size_approved_at = me, timezone.now()
        m.save(update_fields=["size_approved_by", "size_approved_at"])
        did = True
    if not did:
        raise ValidationError("You can't approve this agenda.")
    if not needs_chair_approval(m) and not needs_size_approval(m):
        send(m, user, request_account)
        return "sent"
    return "partly"


@transaction.atomic
def send_back(m, user, note, request_account):
    from cadence import access, mail

    if m.status != Meeting.AWAITING:
        raise ValidationError("This agenda isn't waiting for approval.")
    if not (access.can_approve_as_chair(user, m) or access.can_approve_size(user, m)):
        raise ValidationError("You can't send this agenda back.")
    m.status, m.returned_note = Meeting.DRAFT, note.strip()[:2000]
    m.chair_approved_at = m.size_approved_at = None
    m.chair_approved_by = m.size_approved_by = None
    m.save(update_fields=["status", "returned_note", "chair_approved_at", "size_approved_at", "chair_approved_by",
                          "size_approved_by"])
    mail.sent_back(request_account, m, _person(user), m.returned_note)


@transaction.atomic
def send(m, user, request_account):
    """Send the agenda: version 1 with the invites, or a new version with "what changed" to everyone. The emails
    and calendar invite go out after the page answers (`queue_delivery`)."""
    first = not m.agenda_versions.exists()
    if first:
        m.rules = m.meeting_type.snapshot()
    ensure_topics(m)
    sync_matters(m)
    content = agenda_content(m)
    last = m.agenda_versions.first()
    changes = changes_between(last.content, content) if last else []
    moved = bool(last) and (last.content.get("start") != content["start"]
                            or last.content.get("booked_minutes") != content["booked_minutes"])
    version = AgendaVersion.objects.create(meeting=m, number=(last.number + 1) if last else 1, content=content,
                                           changes=changes, sent_by=user, moved=moved,
                                           delivery=AgendaVersion.PENDING)
    m.status, m.agenda_changed = Meeting.SENT, False
    if moved:
        m.ics_sequence += 1
    m.save(update_fields=["status", "agenda_changed", "rules", "ics_sequence"])
    queue_delivery(m, request_account)
    return version


# ---------------------------------------------------------------- delivery (emails and calendar invite)

DELIVERY_GRACE = timedelta(minutes=1)      # the worker leaves a fresh version to the request's own thread
DELIVERY_STUCK = timedelta(minutes=15)     # "going out" this long = the process stopped half-way


def queue_delivery(m, request_account):
    """The calendar invite (Zoho / Microsoft) and one email per attendee take seconds, so they go out after the
    page has answered: in a thread once the save is committed. The worker catches anything a restart dropped
    (`deliver_waiting`). With DELIVER_IN_BACKGROUND off (tests) it happens straight away."""
    if not settings.DELIVER_IN_BACKGROUND:
        deliver(m.pk, request_account)
        return
    meeting_id = m.pk
    transaction.on_commit(lambda: _start_thread(meeting_id, request_account))


def _start_thread(meeting_id, account):
    def run():
        try:
            with tenant_context(account):
                deliver(meeting_id, account)
        except Exception:
            log.exception("Sending the agenda of meeting %s failed", meeting_id)
        finally:
            connection.close()   # the thread's own connection

    threading.Thread(target=run, name=f"agenda-{account.schema_name}-{meeting_id}", daemon=True).start()


def deliver(meeting_id, account):
    """Send every waiting agenda version of the meeting, oldest first: create or move the calendar event, then the
    invitations (version 1) or "agenda updated" emails. One version at a time per meeting (the meeting row is
    locked while one is claimed), so two threads never both send it or create two calendar events."""
    from cadence import mail

    while True:
        with transaction.atomic():
            m = Meeting.objects.select_for_update().get(pk=meeting_id)
            if m.agenda_versions.filter(delivery=AgendaVersion.SENDING).exists():
                return   # another thread is busy with this meeting; it picks up the rest
            v = m.agenda_versions.filter(delivery=AgendaVersion.PENDING).order_by("number").first()
            if v is None:
                return
            v.delivery, v.delivery_started = AgendaVersion.SENDING, timezone.now()
            v.save(update_fields=["delivery", "delivery_started"])
        try:
            if m.status != Meeting.CANCELLED:   # cancelled before it went out: the cancel email says enough
                first = v.number == 1
                calendar_sync(m, account, first=first, moved=v.moved)
                if first:
                    mail.invitations(account, m)
                else:
                    mail.agenda_updated(account, m, v, v.moved)
            v.delivery = AgendaVersion.DONE
        except Exception:
            log.exception("Sending agenda version %s of meeting %s failed", v.number, meeting_id)
            v.delivery = AgendaVersion.FAILED
        v.delivered = timezone.now()
        v.save(update_fields=["delivery", "delivered"])


def deliver_waiting(account):
    """Worker catch-up: versions still waiting a minute after they were saved (the process restarted before its
    thread ran) go out now; one stuck "going out" is marked Failed so the organiser sees it and can send again."""
    now = timezone.now()
    AgendaVersion.objects.filter(delivery=AgendaVersion.SENDING, delivery_started__lt=now - DELIVERY_STUCK).update(
        delivery=AgendaVersion.FAILED, delivered=now)
    waiting = (AgendaVersion.objects.filter(delivery=AgendaVersion.PENDING, sent__lt=now - DELIVERY_GRACE)
               .values_list("meeting_id", flat=True).distinct())
    for meeting_id in list(waiting):
        deliver(meeting_id, account)


def send_again(m, request_account):
    """The organiser's Send Again after a failed delivery: the failed version goes out again (some people may
    get it twice)."""
    v = m.agenda_versions.filter(delivery=AgendaVersion.FAILED).order_by("-number").first()
    if v is None:
        raise ValidationError("Nothing is waiting to be sent again.")
    v.delivery, v.delivered = AgendaVersion.PENDING, None
    v.save(update_fields=["delivery", "delivered"])
    queue_delivery(m, request_account)


def calendar_sync(m, request_account, *, first=False, moved=False):
    """Create or move the calendar event through the company's connection. A failure never stops the meeting:
    it is kept on the meeting (shown to the organiser) and the email invite carries an .ics instead."""
    from cadence import calendars
    from cadence.mail import meeting_path
    from records.notify import deep_link

    adapter = calendars.adapter_for(m)
    if adapter is None:
        return False
    try:
        if not m.calendar_event_id:
            event_id, join = adapter.create(m, deep_link(request_account, meeting_path(m)))
            m.calendar_event_id, m.calendar_provider = event_id, adapter.conn.provider
            if join:
                m.online_link = join
            m.online_host_link = getattr(adapter, "host_link", "")
        elif moved or first:
            adapter.move(m)
        m.calendar_error = ""
    except calendars.CalendarError as exc:
        m.calendar_error = str(exc)[:500]
    m.save(update_fields=["calendar_event_id", "calendar_provider", "online_link", "online_host_link", "calendar_error"])
    return not m.calendar_error


@transaction.atomic
def details_changed(m, user, request_account, moved):
    """After the set-up form changed a sent meeting: re-send the agenda if anything an attendee sees changed."""
    if m.status == Meeting.SENT:
        m.agenda_changed = True
        m.save(update_fields=["agenda_changed"])
        if moved:
            send(m, user, request_account)


@transaction.atomic
def cancel(m, user, reason, request_account):
    from cadence import calendars, mail

    if m.status not in (Meeting.DRAFT, Meeting.AWAITING, Meeting.SENT, Meeting.ROOM_OPEN):
        raise ValidationError("A meeting that has started can't be cancelled.")
    was_sent = m.agenda_versions.exists()
    m.status, m.cancelled_reason = Meeting.CANCELLED, reason.strip()[:300]
    m.ics_sequence += 1
    m.save(update_fields=["status", "cancelled_reason", "ics_sequence"])
    if m.calendar_event_id:
        adapter = calendars.adapter_for(m)
        try:
            if adapter is not None:
                adapter.cancel(m, m.cancelled_reason)
        except calendars.CalendarError as exc:
            m.calendar_error = str(exc)[:500]
            m.save(update_fields=["calendar_error"])
    if was_sent:
        mail.cancelled(request_account, m)


def respond(attendee, response, note=""):
    if response not in dict(Attendee.RESPONSES) or response == Attendee.PENDING:
        raise ValidationError("Choose a response.")
    attendee.response, attendee.response_note = response, note.strip()[:300]
    attendee.responded, attendee.response_via = timezone.now(), Attendee.APP
    attendee.save(update_fields=["response", "response_note", "responded", "response_via"])


# ---------------------------------------------------------------- calendar replies into the app

REPLY_STATUSES = (Meeting.SENT, Meeting.ROOM_OPEN, Meeting.IN_PROGRESS)


def sync_replies(m):
    """Read the attendees' Accept / Tentative / Decline from the organiser's calendar event into their response, so
    either route counts. A calendar reply is taken when it is new: different from the one read last time (and, where
    Microsoft gives its time, later than the app's answer). So the latest answer wins, whichever route it came by.
    Returns the number of responses changed; a calendar failure is kept on the meeting, never raised."""
    from cadence import calendars

    if not m.calendar_event_id:
        return 0
    adapter = calendars.adapter_for(m)
    if adapter is None or adapter.conn.provider != m.calendar_provider:
        return 0
    try:
        replies = adapter.replies(m)
    except calendars.CalendarError as exc:
        log.warning("Reading calendar replies of meeting %s failed: %s", m.pk, exc)
        Meeting.objects.filter(pk=m.pk).update(replies_checked=timezone.now())
        return 0
    changed = 0
    for a in m.attendees.select_related("person"):
        found = replies.get((a.person.email or "").lower())
        if found is None:
            continue
        answer, when = found
        if answer == a.calendar_response:
            continue
        fields = ["calendar_response"]
        a.calendar_response = answer
        newer = when is None or a.responded is None or when > a.responded
        if answer != Attendee.PENDING and answer != a.response and newer:
            a.response, a.response_note, a.response_via = answer, "", Attendee.CALENDAR
            a.responded = when or timezone.now()
            fields += ["response", "response_note", "response_via", "responded"]
            changed += 1
        a.save(update_fields=fields)
    Meeting.objects.filter(pk=m.pk).update(replies_checked=timezone.now())
    return changed


def sync_replies_due(force=False):
    """Worker (every REPLIES_CHECK_SECONDS per meeting) and daily jobs (force): meetings with a calendar event whose
    agenda is out and that haven't ended."""
    now = timezone.now()
    qs = Meeting.objects.filter(status__in=REPLY_STATUSES, start__gte=now - timedelta(days=1)).exclude(
        calendar_event_id="")
    if not force:
        due = now - timedelta(seconds=settings.REPLIES_CHECK_SECONDS)
        qs = qs.filter(Q(replies_checked__isnull=True) | Q(replies_checked__lte=due))
    changed = 0
    for m in qs.select_related("node"):
        changed += sync_replies(m)
    return changed


# ---------------------------------------------------------------- tabling before the meeting

def tabling_open(m):
    if m.status not in (Meeting.DRAFT, Meeting.AWAITING, Meeting.SENT):
        return False
    return timezone.now() <= m.start - timedelta(hours=m.meeting_type.tabling_cutoff_hours)


@transaction.atomic
def table_point(m, person, title, details="", minutes=None):
    if not tabling_open(m):
        raise ValidationError("Tabling for this meeting has closed.")
    return TabledPoint.objects.create(meeting=m, proposer=person, title=title.strip()[:250], details=details,
                                      minutes=minutes)


@transaction.atomic
def table_item(m, person, kind, title, description="", agenda_item=None, user=None):
    """A risk, issue, decision or action tabled before the meeting: the meeting rates it and gives it an owner and
    date the first time it is recorded (not the person tabling)."""
    if not tabling_open(m):
        raise ValidationError("Tabling for this meeting has closed.")
    item = Item.objects.create(kind=kind, home_meeting=m, agenda_item=agenda_item, title=title.strip()[:300],
                               description=description, status=Item.TABLED, tabled_by=person, created_by=user)
    if agenda_item is not None and agenda_item.topic_id:
        item.topics.add(agenda_item.topic)
    return item


@transaction.atomic
def decide_point(point, decision, reason=""):
    """accept → onto the agenda; moved → next meeting's agenda; declined → with a reason."""
    m = point.meeting
    if point.status != TabledPoint.TABLED:
        raise ValidationError("This point has been dealt with.")
    if decision == TabledPoint.ACCEPTED:
        if not m.editable:
            raise ValidationError("The agenda can't change once the room is open.")
        last = m.agenda_items.filter(section=AgendaItem.AGENDA, parent__isnull=True).order_by("-order").first()
        point.agenda_item = AgendaItem.objects.create(
            meeting=m, section=AgendaItem.AGENDA, order=(last.order + 1) if last else 0, title=point.title,
            presenter=point.proposer, minutes=point.minutes, source=AgendaItem.TABLED)
        if m.status == Meeting.SENT:
            Meeting.objects.filter(pk=m.pk).update(agenda_changed=True)
    elif decision == TabledPoint.DECLINED and not reason.strip():
        raise ValidationError("Say why it is declined.")
    elif decision not in (TabledPoint.MOVED, TabledPoint.DECLINED):
        raise ValidationError("Choose what happens to it.")
    point.status, point.reason = decision, reason.strip()[:300]
    point.save(update_fields=["status", "reason", "agenda_item"])


# ---------------------------------------------------------------- the room

def quorum(m):
    """{"present", "of", "need", "ok", "text"} from the roll call (people here now), by the meeting's rules."""
    basis, value, of = m.rule("quorum_basis"), m.rule("quorum_value"), m.rule("quorum_of")
    pool = list(m.attendees.all())
    if of == "key":
        pool = [a for a in pool if a.key]
    total = len(pool)
    present = sum(1 for a in pool if a.here)
    need = value if basis == "count" else math.ceil(total * value / 100) if total else 1
    need = max(need, 1)
    who = "key attendees" if of == "key" else "attendees"
    return {"present": present, "of": total, "need": need, "ok": present >= need,
            "text": f"{present} of {total} {who} present (needs {need})"}


STEP_LABELS = {"notice": "Recording Notice", "roll": "Roll Call", "purpose": "Purpose and Objectives",
               "previous": "Previous Minutes", "closed_since": "Closed Since Last Meeting",
               "next": "Next Meeting", "close": "Close Meeting"}
GATED = ("notice", "roll", "purpose")


def opening_steps(m):
    steps = []
    if m.recording_on:
        steps.append("notice")
    steps += ["roll", "purpose"]
    if m.rule("previous_minutes_step") and m.previous() is not None:
        steps.append("previous")
    return steps


def closing_steps(m, has_closed_since):
    steps = ["closed_since"] if has_closed_since else []
    if m.rule("next_meeting_step"):
        steps.append("next")
    return steps + ["close"]


def gate_done(m, step):
    return {"notice": bool(m.notice_given), "roll": bool(m.roll_call_done),
            "purpose": bool(m.purpose_confirmed), "previous": bool(m.previous_minutes_noted)}.get(step, False)


def unlocked(m, key):
    """Gated steps must be done in order before anything after them opens."""
    if m.status != Meeting.IN_PROGRESS and m.status != Meeting.CLOSED:
        return False
    for step in [s for s in opening_steps(m) if s in GATED]:
        if key == step:
            return True
        if not gate_done(m, step):
            return False
    return True


def _touch(m, **fields):
    for k, v in fields.items():
        setattr(m, k, v)
    m.save(update_fields=list(fields))
    m.bump()


def _require(m, *statuses):
    if m.status not in statuses:
        raise ValidationError("The meeting isn't at that stage.")


@transaction.atomic
def open_room(m):
    _require(m, Meeting.SENT)
    if m.agenda_changed:
        raise ValidationError("The agenda changed after it was sent: send the update first.")
    sync_matters(m)
    _touch(m, status=Meeting.ROOM_OPEN, room_opened=timezone.now(), current="")


@transaction.atomic
def start(m):
    """Meeting starts now: the actual start; apologies come from declined invitations."""
    _require(m, Meeting.ROOM_OPEN)
    m.attendees.filter(response=Attendee.DECLINED, attendance="").update(attendance=Attendee.APOLOGY)
    first = opening_steps(m)[0]
    _touch(m, status=Meeting.IN_PROGRESS, actual_start=timezone.now(), current=first)


@transaction.atomic
def give_notice(m):
    _require(m, Meeting.IN_PROGRESS)
    _touch(m, notice_given=timezone.now(), current="roll")


@transaction.atomic
def set_attendance(m, attendee, status, minutes_late=0):
    _require(m, Meeting.IN_PROGRESS)
    if status not in dict(Attendee.ATTENDANCE):
        raise ValidationError("Choose present, late, absent or apology.")
    if status == Attendee.LATE:
        minutes_late = int(minutes_late or 5)
        if minutes_late <= 0 or minutes_late % 5:
            raise ValidationError("Late is counted in steps of 5 minutes.")
    else:
        minutes_late = 0
    attendee.attendance, attendee.minutes_late = status, minutes_late
    attendee.save(update_fields=["attendance", "minutes_late"])
    if m.roll_call_done:
        _check_quorum(m)
    m.bump()


@transaction.atomic
def arrived(m, attendee):
    """Someone marked absent comes in: late, by the time since the start rounded up to 5 minutes."""
    _require(m, Meeting.IN_PROGRESS)
    late = (timezone.now() - m.actual_start).total_seconds() / 60
    attendee.attendance = Attendee.LATE
    attendee.minutes_late = max(5, int(math.ceil(late / 5) * 5))
    attendee.save(update_fields=["attendance", "minutes_late"])
    _check_quorum(m)
    m.bump()


@transaction.atomic
def left(m, attendee):
    _require(m, Meeting.IN_PROGRESS)
    if not attendee.here:
        raise ValidationError("Only someone in the meeting can leave it.")
    attendee.left_at = timezone.now()
    attendee.save(update_fields=["left_at"])
    _check_quorum(m)
    m.bump()


@transaction.atomic
def came_back(m, attendee):
    _require(m, Meeting.IN_PROGRESS)
    attendee.left_at = None
    attendee.save(update_fields=["left_at"])
    _check_quorum(m)
    m.bump()


def _check_quorum(m):
    """Recalculated on every roll-call change. Discussion only: the inquorate flag disables decisions. Adjourn: the
    room shows the adjourn panel (the chair adjourns)."""
    inq = not quorum(m)["ok"]
    if inq != m.inquorate:
        m.inquorate = inq
        m.save(update_fields=["inquorate"])


@transaction.atomic
def roll_call_complete(m):
    _require(m, Meeting.IN_PROGRESS)
    if m.attendees.filter(attendance="").exists():
        raise ValidationError("Everyone needs a status first.")
    m.roll_call_done = timezone.now()
    m.save(update_fields=["roll_call_done"])
    _check_quorum(m)
    _touch(m, current="purpose")


@transaction.atomic
def confirm_purpose(m, purpose=None, objectives=None):
    _require(m, Meeting.IN_PROGRESS)
    if not m.roll_call_done:
        raise ValidationError("Finish the roll call first.")
    if m.inquorate and m.rule("inquorate_rule") == "adjourn":
        raise ValidationError("Quorum is not met: the meeting adjourns under its rules.")
    fields = {"purpose_confirmed": timezone.now()}
    if purpose is not None:
        fields["purpose"] = purpose
    if objectives is not None:
        fields["objectives"] = objectives
    steps = room_order(m)
    after = steps[steps.index("purpose") + 1] if "purpose" in steps and steps.index("purpose") + 1 < len(steps) \
        else "close"
    _touch(m, current=after, **fields)


@transaction.atomic
def note_previous(m):
    _require(m, Meeting.IN_PROGRESS)
    steps = room_order(m)
    i = steps.index("previous") if "previous" in steps else -1
    _touch(m, previous_minutes_noted=timezone.now(), current=steps[i + 1] if 0 <= i < len(steps) - 1 else "close")


def room_order(m):
    keys = list(opening_steps(m))
    for section in (AgendaItem.AGENDA, AgendaItem.GENERAL, AgendaItem.MATTERS):
        keys += [f"item:{it.pk}" for it in tree(m, section)]
    keys += closing_steps(m, closed_since(m).exists())
    return keys


def go_to(m, key):
    if key not in room_order(m):
        raise ValidationError("That isn't part of this meeting.")
    if not unlocked(m, key) and m.status == Meeting.IN_PROGRESS:
        raise ValidationError("Complete the opening steps first.")
    _touch(m, current=key)


def next_key(m, key):
    order = room_order(m)
    if key in order and order.index(key) + 1 < len(order):
        return order[order.index(key) + 1]
    return None


@transaction.atomic
def save_notes(m, agenda_item, notes):
    if m.status != Meeting.IN_PROGRESS:
        raise ValidationError("Notes are typed while the meeting is in progress.")
    agenda_item.notes = notes
    agenda_item.save(update_fields=["notes"])


@transaction.atomic
def raise_general(m, title):
    _require(m, Meeting.IN_PROGRESS)
    if not title.strip():
        raise ValidationError("Type the item raised.")
    last = m.agenda_items.filter(section=AgendaItem.GENERAL, parent__isnull=True).order_by("-order").first()
    it = AgendaItem.objects.create(meeting=m, section=AgendaItem.GENERAL, title=title.strip()[:250],
                                   order=(last.order + 1) if last else 0, source=AgendaItem.RAISED)
    it.topic = Topic.objects.filter(series=m.series, title__iexact=it.title).first() or \
        Topic.objects.create(series=m.series, title=it.title)
    it.save(update_fields=["topic"])
    _touch(m, current=f"item:{it.pk}")
    return it


@transaction.atomic
def defer_point(m, agenda_item, deferred=True):
    _require(m, Meeting.IN_PROGRESS)
    agenda_item.deferred = deferred
    agenda_item.save(update_fields=["deferred"])
    m.bump()


def rate(m, probability, impact):
    matrix = ImpactMatrix.for_node(m.node)
    if matrix is None:
        raise ValidationError("This level has no impact matrix.")
    p, i = int(probability), int(impact)
    if not (1 <= p <= matrix.size and 1 <= i <= matrix.size):
        raise ValidationError("Choose a cell of the impact matrix.")
    return matrix.rate(p, i)


@transaction.atomic
def save_item(m, *, item=None, kind=None, agenda_item=None, title, description="", responsible=None,
              due_date=None, probability=None, impact=None, requires_resolution=False, user=None,
              request_account=None):
    """Capture a new item in the room, or confirm / change one (also a tabled one: the meeting rates it, names the
    owner and the date). Actions notify their owner at once."""
    from cadence import mail

    if m.status != Meeting.IN_PROGRESS:
        raise ValidationError("Items are captured while the meeting is in progress.")
    kind = item.kind if item else kind
    if kind == Item.DECISION and m.inquorate:
        raise ValidationError("The meeting is not quorate: no decisions can be recorded.")
    if not title.strip():
        raise ValidationError("Type what it is.")
    rating = rate(m, probability, impact) if probability and impact else (item.rating if item else None)
    new = item is None
    old_owner = None if new else item.responsible_id
    if new:
        item = Item(kind=kind, home_meeting=m, agenda_item=agenda_item, created_by=user)
    if responsible is not None and responsible.kind == "external" and kind in (Item.ACTION, Item.RISK):
        raise ValidationError("An external party can't be responsible for an action or risk.")
    item.title, item.description = title.strip()[:300], description
    item.responsible, item.due_date, item.rating = responsible, due_date, rating
    if kind == Item.DECISION:
        item.requires_resolution = bool(requires_resolution)
        if item.status in (Item.TABLED, Item.OPEN, Item.RECORDED, Item.AWAITING_RESOLUTION):
            item.status = Item.AWAITING_RESOLUTION if item.requires_resolution else Item.RECORDED
    elif item.status == Item.TABLED or new:
        item.status = Item.OPEN
    item.deferred = False
    item.save()
    if new and agenda_item is not None and agenda_item.topic_id:
        item.topics.add(agenda_item.topic)
    if kind == Item.DECISION:
        from cadence import access, resolutions
        from cadence.models import Resolution

        if item.requires_resolution:
            resolutions.from_decision(item, access.person_of(user) if user else None)
        else:
            for res in item.resolutions.filter(status=Resolution.DRAFT):
                resolutions.withdraw(res)
    if kind == Item.ACTION and item.responsible_id and item.responsible_id != old_owner and request_account:
        mail.action_assigned(request_account, item)
    m.bump()
    return item


@transaction.atomic
def defer_item(m, item, deferred=True):
    item.deferred = deferred
    item.save(update_fields=["deferred"])
    m.bump()


@transaction.atomic
def dismiss_item(m, item, person):
    if item.status != Item.TABLED:
        raise ValidationError("Only a tabled item that the meeting hasn't taken up can be dismissed.")
    item.status, item.closed_by, item.closed_at = Item.DISMISSED, person, timezone.now()
    item.save(update_fields=["status", "closed_by", "closed_at"])
    m.bump()


@transaction.atomic
def update_item(item, person, *, status=None, due_date=None, progress=None, responsible=None):
    """Updates outside the meeting (Home, email link, register): status, date (no approval, kept in the audit
    history), latest update, responsible person (reassigning)."""
    if status and status != item.status:
        allowed = {s for s, _ in item.status_choices()}
        if status not in allowed:
            raise ValidationError("That status isn't possible for this item.")
        item.status = status
        if status in Item.FINISHED:
            item.closed_by, item.closed_at = person, timezone.now()
        else:
            item.closed_by = item.closed_at = None
    if due_date is not None:
        item.due_date = due_date
    if progress is not None:
        item.progress = progress
    if responsible is not None:
        item.responsible = responsible
    item.save()
    return item


def close_problems(m):
    """Items of this meeting still missing something (deferred ones left out)."""
    items = m.home_items.exclude(status=Item.DISMISSED).select_related("responsible")
    return [(i, i.missing()) for i in items if i.missing()]


@transaction.atomic
def schedule_next(m, start, user, request_account):
    """The Next Meeting step: a draft in the same series (type, level, people, roles, slot copied); unfinished
    topics and open items carry onto its agenda when it is sent."""
    if m.next_meeting_id:
        raise ValidationError("The next meeting is already set.")
    if start <= (m.actual_start or m.start):
        raise ValidationError("The next meeting must be after this one.")
    nxt = new_meeting(meeting_type=m.meeting_type, node=m.node, title=next_title(m, start), start=start,
                      slot_minutes=m.slot_minutes, user=user, series=m.series, purpose=m.purpose,
                      objectives=m.objectives, venue=m.venue, location=m.location,
                      online_link=m.online_link if m.venue == Meeting.OTHER_LINK else "",
                      recording_on=m.recording_on, owner=m.owner, organiser=m.organiser, chair=m.chair,
                      secretary=m.secretary)
    for a in m.attendees.all():
        Attendee.objects.get_or_create(meeting=nxt, person=a.person, defaults={"key": a.key, "reason": a.reason})
    _touch(m, next_meeting=nxt, no_next_reason="")
    return nxt


def next_title(m, start):
    import re

    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]
    pattern = r"(" + "|".join(months) + r") \d{4}"
    if re.search(pattern, m.title):
        return re.sub(pattern, f"{months[start.month - 1]} {start.year}", m.title)
    return m.series.title


@transaction.atomic
def no_next(m, reason):
    if not reason.strip():
        raise ValidationError("Say why there is no next meeting.")
    _touch(m, no_next_reason=reason.strip()[:200])


@transaction.atomic
def adjourn(m, reason):
    _require(m, Meeting.IN_PROGRESS, Meeting.ROOM_OPEN)
    now = timezone.now()
    _touch(m, status=Meeting.ADJOURNED, adjourned_reason=reason.strip()[:300] or "Quorum was not met.",
           actual_end=now)
    if m.actual_start:
        from cadence import minutes

        minutes.start(m)


@transaction.atomic
def close(m):
    """Close meeting: blocked while an item misses something; stamps the end and works out man-hours and cost from
    the actual time each person was there."""
    _require(m, Meeting.IN_PROGRESS)
    if not unlocked(m, "close"):
        raise ValidationError("Complete the opening steps first.")
    if close_problems(m):
        raise ValidationError("Some items still miss a responsible person, date or rating.")
    end = timezone.now()
    total_min = Decimal(0)
    cost = Decimal(0)
    for a in m.attendees.select_related("person"):
        if a.attendance not in (Attendee.PRESENT, Attendee.LATE):
            a.attended_minutes, a.rate = 0, a.person.hourly_rate
        else:
            until = a.left_at or end
            mins = max(0, int((until - m.actual_start).total_seconds() // 60) - a.minutes_late)
            a.attended_minutes, a.rate = mins, a.person.hourly_rate
            total_min += mins
            if a.rate:
                cost += Decimal(mins) / 60 * a.rate
        a.save(update_fields=["attended_minutes", "rate"])
    _touch(m, status=Meeting.CLOSED, actual_end=end, man_minutes=int(total_min), cost=cost.quantize(Decimal("0.01")),
           current="close")
    from cadence import minutes

    minutes.start(m)   # the draft minutes start now (design: Minutes in progress automatically after close)


def share_item(item, series, person):
    share, _ = ItemShare.objects.update_or_create(item=item, series=series, defaults={"active": True,
                                                                                      "shared_by": person})
    return share
