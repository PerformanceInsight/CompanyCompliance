"""The meeting emails. Each goes through records.notify.send (logged, deep-linked to the exact meeting or item)."""
from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from records import notify


def meeting_path(m):
    return reverse("cadence:meeting", args=[m.pk])


def when(m):
    start = timezone.localtime(m.start)
    return f"{date_format(start, 'l j F Y')}, {start:%H:%M} ({m.booked_minutes} minutes)"


def where(m):
    place = m.location or m.get_venue_display()
    if m.online and m.location:
        place = f"{m.location} and {m.get_venue_display()}"
    return place


def _people(m):
    return [a.person for a in m.attendees.select_related("person") if a.person.email]


def _ics(account, m, method="REQUEST"):
    from cadence import calendars

    link = notify.deep_link(account, meeting_path(m))
    return [("invite.ics", calendars.ics(m, account.schema_name, link, method), f"text/calendar; method={method}")]


def approval_requested(account, m):
    from cadence import services
    from org.models import RoleAssignment

    to = []
    if services.needs_chair_approval(m) and m.chair:
        to.append((m.chair, "as chair"))
    if services.needs_size_approval(m):
        approvers = {ra.person for ra in RoleAssignment.objects.filter(
            role__in=[RoleAssignment.MANAGER, RoleAssignment.COMPANY_ADMIN], node_id__in=m.node.ancestor_ids())
            .select_related("person")}
        to += [(p, f"because it has more than {services.size_limit(m)} attendees") for p in approvers]
    seen = set()
    for person, why in to:
        if not person.email or person.pk in seen:
            continue
        seen.add(person.pk)
        notify.send(account=account, email=person.email, person=person, kind="agenda_approval",
                    subject=f"Approve the agenda: {m.title}", heading="An agenda is waiting for your approval",
                    greeting=f"Good day {person.first_name},",
                    paragraphs=[f"The agenda of {m.title} on {when(m)} needs your approval {why} before it is sent.",
                                f"Organiser: {m.organiser.name if m.organiser else '–'}."],
                    link=meeting_path(m), button_text="Open the Agenda")


def sent_back(account, m, by, note):
    for person in {p for p in (m.organiser, m.secretary) if p and p.email}:
        notify.send(account=account, email=person.email, person=person, kind="agenda_returned",
                    subject=f"Agenda sent back: {m.title}", heading="The agenda was sent back",
                    greeting=f"Good day {person.first_name},",
                    paragraphs=[f"{by.name if by else 'The approver'} sent the agenda of {m.title} back.",
                                f"Comment: {note or '(none)'}"],
                    link=meeting_path(m), button_text="Open the Meeting")


def invitations(account, m):
    """Version 1: the invitation. Without a calendar event the email carries an .ics invite."""
    attach = [] if m.calendar_event_id else _ics(account, m)
    path = meeting_path(m)
    for person in _people(m):
        lines = [f"You are invited to {m.title}.", f"When: {when(m)}", f"Where: {where(m)}"]
        if m.online_link:
            lines.append(f"Online meeting link: {m.online_link}")
        if m.chair:
            lines.append(f"Chair: {m.chair.name}.")
        if m.recording_on:
            lines.append("The meeting is recorded and transcribed for the minutes.")
        if m.calendar_event_id:
            lines.append("The calendar invite comes separately from the organiser's calendar.")
        notify.send(account=account, email=person.email, person=person, kind="meeting_invitation",
                    subject=f"Invitation: {m.title}, {timezone.localtime(m.start):%d %b %Y %H:%M}",
                    heading=m.title, greeting=f"Good day {person.first_name},", paragraphs=lines,
                    link=path, button_text="Open the Agenda", attachments=attach,
                    extra_links=[("Accept", f"{path}respond/?r=accepted"),
                                 ("Send an apology", f"{path}respond/?r=declined")])


def agenda_updated(account, m, version, moved):
    attach = _ics(account, m) if moved and not m.calendar_event_id else []
    for person in _people(m):
        lines = [f"The agenda of {m.title} changed (version {version.number}).", f"When: {when(m)}",
                 f"Where: {where(m)}"]
        lines += version.changes or ["Details were updated."]
        notify.send(account=account, email=person.email, person=person, kind="agenda_updated",
                    subject=f"Agenda updated: {m.title}", heading="Agenda updated",
                    greeting=f"Good day {person.first_name},", paragraphs=lines, link=meeting_path(m),
                    button_text="Open the Agenda", attachments=attach)


def cancelled(account, m):
    attach = [] if m.calendar_event_id else _ics(account, m, "CANCEL")
    for person in _people(m):
        notify.send(account=account, email=person.email, person=person, kind="meeting_cancelled",
                    subject=f"Cancelled: {m.title}", heading="Meeting cancelled",
                    greeting=f"Good day {person.first_name},",
                    paragraphs=[f"{m.title} on {when(m)} is cancelled.",
                                f"Reason: {m.cancelled_reason or '(none given)'}"],
                    link=meeting_path(m), button_text="Open the Meeting", attachments=attach)


def action_assigned(account, item):
    person = item.responsible
    if person is None or not person.email:
        return
    due = date_format(item.due_date, "j F Y") if item.due_date else "no date yet"
    notify.send(account=account, email=person.email, person=person, kind="action_assigned",
                subject=f"Action for you: {item.code} {item.title}", heading="An action was assigned to you",
                greeting=f"Good day {person.first_name},",
                paragraphs=[f"{item.code}: {item.title}", f"Due: {due}.",
                            f"From: {item.home_meeting.title}.",
                            f"Update it in {settings.CADENCE_NAME} when it moves on or is done."],
                link=reverse("cadence:item", args=[item.pk]), button_text="Open the Action")


def minutes_path(m):
    return reverse("cadence:minutes", args=[m.pk])


def minutes_review(account, version, people):
    m = version.meeting
    deadline = timezone.localtime(version.review_deadline)
    for person in people:
        if not person.email:
            continue
        chair = m.chair_id == person.pk
        lines = [f"The draft minutes of {m.title} ({date_format(timezone.localtime(m.actual_start or m.start), 'j F Y')})"
                 f" are ready for your review.",
                 f"Please comment by {date_format(deadline, 'l j F Y')} at {deadline:%H:%M}."]
        if chair:
            lines.append("As chair you approve and sign them once the secretary has dealt with the comments.")
        notify.send(account=account, email=person.email, person=person, kind="minutes_review",
                    subject=f"Review the minutes: {m.title}", heading="Draft minutes for your review",
                    greeting=f"Good day {person.first_name},", paragraphs=lines, link=minutes_path(m),
                    button_text="Review the Minutes")


def minutes_out(account, version, people, attachments, note="", has_transcript=True):
    """The signed minutes with the transcript attached. Returns the people it was sent to."""
    from records.models import Notification

    m = version.meeting
    day = date_format(timezone.localtime(m.actual_start or m.start), "j F Y")
    sent = []
    for person in people:
        if not person.email:
            continue
        lines = [f"Attached are the signed minutes of {m.title} held on {day} (version {version.number})"
                 + (", with the full transcript of the meeting." if has_transcript else ".")]
        if note.strip():
            lines.append(note.strip())
        if has_transcript:
            lines.append("The transcript is made automatically from the recording; the signed minutes are the "
                         "official record.")
        note_row = notify.send(account=account, email=person.email, person=person, kind="minutes_sent",
                               subject=f"Minutes: {m.title}, {day}", heading=f"Minutes: {m.title}",
                               greeting=f"Good day {person.first_name},", paragraphs=lines,
                               link=minutes_path(m) if person.user_id else "", button_text="Open the Minutes",
                               attachments=attachments)
        if note_row.status == Notification.SENT:
            sent.append(person)
    return sent


# ---------------------------------------------------------------- resolutions

def resolution_path(res):
    return reverse("cadence:resolution", args=[res.pk])


def _deadline(res):
    d = timezone.localtime(res.deadline)
    return f"{date_format(d, 'l j F Y')} at {d:%H:%M}"


def resolution_circulated(account, res, people, zoho=False):
    how = ("Zoho Sign also emails you the document: sign it there to agree or decline it to disagree, or use the "
           "button below to do it in the app." if zoho else "Open it to read the wording, then agree or disagree and sign.")
    for person in people:
        if not person.email:
            continue
        notify.send(account=account, email=person.email, person=person, kind="resolution_circulated",
                    subject=f"Please sign: {res.title}", heading="A written resolution for your signature",
                    greeting=f"Good day {person.first_name},",
                    paragraphs=[f"{res.company.name}: {res.title}.",
                                f"{res.get_kind_display()} resolution, circulated for signature by "
                                f"{_deadline(res)}.", how],
                    link=resolution_path(res), button_text="Read and Sign")


def resolution_reminder(account, res, people):
    for person in people:
        if not person.email:
            continue
        notify.send(account=account, email=person.email, person=person, kind="resolution_reminder",
                    subject=f"Reminder, please sign: {res.title}", heading="A resolution still needs your signature",
                    greeting=f"Good day {person.first_name},",
                    paragraphs=[f"{res.company.name}: {res.title}.", f"The deadline is {_deadline(res)}."],
                    link=resolution_path(res), button_text="Read and Sign")


def _creator(res):
    p = res.created_by
    return p if p is not None and p.email else None


def resolution_passed(account, res):
    p = _creator(res)
    if p is None:
        return
    notify.send(account=account, email=p.email, person=p, kind="resolution_passed",
                subject=f"Passed: {res.title}", heading="A written resolution has passed",
                greeting=f"Good day {p.first_name},",
                paragraphs=[f"{res.company.name}: {res.title} has reached its threshold.",
                            "Issue it to give it its register number and PDF; at the deadline it is issued by itself."],
                link=resolution_path(res), button_text="Open the Resolution")


def resolution_lapsed(account, res):
    p = _creator(res)
    if p is None:
        return
    notify.send(account=account, email=p.email, person=p, kind="resolution_lapsed",
                subject=f"Lapsed: {res.title}", heading="A written resolution lapsed",
                greeting=f"Good day {p.first_name},",
                paragraphs=[f"{res.company.name}: {res.title} did not reach its threshold by the deadline.",
                            "You can circulate it again or table it at a meeting."],
                link=resolution_path(res), button_text="Open the Resolution")
