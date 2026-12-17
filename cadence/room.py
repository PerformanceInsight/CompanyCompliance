"""The meeting room (prototype: Meeting Room). Steps and agenda on the left, the current step in the middle, items
linked to the current topic on the right. The chair or secretary drives it; everyone else invited can follow along
(the page refreshes itself when the room changes, via `room_state`). Every change is a POST to `room_act`."""
from datetime import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from cadence import access, recording, services, transcribe
from cadence.models import AgendaItem, Attendee, Item, Meeting
from cadence.views import _errors, get_meeting, module_view
from org.models import ImpactMatrix, Person
from records import documents


def _room_url(m, key=None):
    url = reverse("cadence:room", args=[m.pk])
    return f"{url}?at={key}" if key else url


@module_view
def room(request, pk):
    m = get_meeting(request, pk)
    run = access.can_run(request.user, m)
    if m.status in (Meeting.DRAFT, Meeting.AWAITING, Meeting.CANCELLED):
        messages.info(request, "The meeting room opens once the agenda is sent.")
        return redirect("cadence:meeting", pk)
    if m.status == Meeting.SENT:
        if not run:
            messages.info(request, "The room isn't open yet.")
            return redirect("cadence:meeting", pk)
        return render(request, "cadence/room_open.html", {"m": m})
    if run and m.recording_on and m.live and not _in_frame(request):
        return _shell(request, m)
    order = services.room_order(m)
    key = request.GET.get("at") or m.current or (order[0] if order else "close")
    if key not in order:
        key = m.current if m.current in order else order[0]
    if m.status == Meeting.IN_PROGRESS and not services.unlocked(m, key):
        key = next(s for s in services.opening_steps(m) if not services.gate_done(m, s))
    sections = [(s, label, services.tree(m, s)) for s, label in AgendaItem.SECTIONS]
    by_key = {f"item:{it.pk}": it for _, _, rows in sections for it in rows}
    current_item = by_key.get(key)
    carried = list(services.open_carried_items(m))
    closed_since = list(services.closed_since(m))
    attendees = list(m.attendees.select_related("person"))
    quorum = services.quorum(m)
    problems = services.close_problems(m)
    matrix = ImpactMatrix.for_node(m.node)
    own_items = list(m.home_items.exclude(status=Item.DISMISSED).select_related("responsible", "tabled_by")
                     .prefetch_related("topics"))
    linked, here_items = [], []
    if current_item is not None:
        topic = current_item.topic_id
        here_items = [i for i in own_items if i.agenda_item_id == current_item.pk
                      or (topic and topic in {t.pk for t in i.topics.all()} and i.agenda_item_id is None)]
        linked = [i for i in carried if topic and topic in {t.pk for t in i.topics.all()}]
    ctx = {
        "m": m, "run": run, "key": key, "order": order, "sections": sections, "current_item": current_item,
        "opening": [(s, services.STEP_LABELS[s], services.unlocked(m, s), services.gate_done(m, s))
                    for s in services.opening_steps(m)],
        "closing": [(s, services.STEP_LABELS[s], services.unlocked(m, s)) for s in
                    services.closing_steps(m, bool(closed_since))],
        "unlocked_items": services.unlocked(m, "close") if m.status == Meeting.IN_PROGRESS else True,
        "next_key": services.next_key(m, key), "labels": services.STEP_LABELS,
        "attendees": attendees, "quorum": quorum, "problems": problems, "problem_ids": {i.pk for i, _ in problems},
        "carried": carried, "closed_since": closed_since, "here_items": here_items, "linked": linked,
        "carried_here": services.carried_for(current_item, carried) if current_item else [],
        "own_items": own_items, "matrix": matrix, "grid": matrix.grid() if matrix else [],
        "people": Person.objects.filter(active=True), "kinds": Item.KINDS,
        "docs": list(documents.for_record(current_item)) if current_item else [],
        "previous": m.previous(), "adjourn_rule": m.rule("inquorate_rule") == "adjourn",
        "elapsed": int((timezone.now() - m.actual_start).total_seconds()) if m.actual_start and
        m.status == Meeting.IN_PROGRESS else 0,
        "actual_minutes": int((m.actual_end - m.actual_start).total_seconds() // 60) if m.actual_end and
        m.actual_start else None,
        "man_hours": f"{(m.man_minutes or 0) / 60:.1f}",
        "suggest_next": _suggest_next(m), "can_see_rates": request.user.has_perm("org.view_rates"),
        "edit_item": next((i for i in own_items + carried if str(i.pk) == request.GET.get("edit")), None),
        "capture": request.GET.get("capture") if request.GET.get("capture") in dict(Item.KINDS) else "",
        "rec": recording.status(m) if m.recording_on else {"recording": False},
        "t_state": transcribe.state(m) if m.finished else None,
    }
    return render(request, "cadence/room.html", ctx)


def _in_frame(request):
    return request.GET.get("in") == "1" or request.headers.get("Sec-Fetch-Dest") == "iframe"


def _shell(request, m):
    """Whoever runs a recorded meeting gets the room inside a frame: the recorder lives in the outer page, so it keeps
    recording while the room's forms and links load new pages. No extra window."""
    q = request.GET.copy()
    q["in"] = "1"
    return render(request, "cadence/room_shell.html", {"m": m, "frame_src": f"{request.path}?{q.urlencode()}"})


def _suggest_next(m):
    base = timezone.localtime(m.start)
    nxt = m.series.next_start(base)
    return nxt


@module_view
def room_state(request, pk):
    """For people following along: the page reloads when this changes."""
    m = get_meeting(request, pk)
    return JsonResponse({"stamp": m.room_stamp, "status": m.status, "current": m.current})


def _person(request):
    return access.person_of(request.user)


def _date(value):
    return parse_date(value) if value else None


@module_view
@require_POST
def room_act(request, pk):
    m = get_meeting(request, pk, run=True)
    act = request.POST.get("act", "")
    at = request.POST.get("at") or m.current
    go = None
    try:
        if act == "open":
            services.open_room(m)
            return redirect(_room_url(m))
        elif act == "start":
            services.start(m)
            go = m.current
        elif act == "notice":
            services.give_notice(m)
            go = "roll"
        elif act == "roll":
            a = get_object_or_404(Attendee, pk=request.POST.get("attendee"), meeting=m)
            services.set_attendance(m, a, request.POST.get("status", ""), request.POST.get("late") or 0)
            go = "roll"
        elif act == "roll_done":
            services.roll_call_complete(m)
            go = "purpose" if services.quorum(m)["ok"] or m.rule("inquorate_rule") != "adjourn" else "roll"
        elif act == "arrived":
            services.arrived(m, get_object_or_404(Attendee, pk=request.POST.get("attendee"), meeting=m))
        elif act == "left":
            services.left(m, get_object_or_404(Attendee, pk=request.POST.get("attendee"), meeting=m))
        elif act == "back":
            services.came_back(m, get_object_or_404(Attendee, pk=request.POST.get("attendee"), meeting=m))
        elif act == "purpose":
            changed = request.POST.get("changed") == "1"
            services.confirm_purpose(m, request.POST.get("purpose") if changed else None,
                                     request.POST.get("objectives") if changed else None)
            go = m.current
        elif act == "previous":
            services.note_previous(m)
            go = m.current
        elif act == "go":
            services.go_to(m, request.POST.get("to", ""))
            go = m.current
        elif act == "notes":
            it = get_object_or_404(AgendaItem, pk=request.POST.get("item"), meeting=m)
            services.save_notes(m, it, request.POST.get("notes", ""))
            if request.headers.get("x-requested-with") == "fetch":
                return JsonResponse({"ok": True, "saved": timezone.localtime().strftime("%H:%M")})
        elif act == "done_next":
            it = get_object_or_404(AgendaItem, pk=request.POST.get("item"), meeting=m)
            if "notes" in request.POST:
                services.save_notes(m, it, request.POST.get("notes", ""))
            AgendaItem.objects.filter(pk=it.pk).update(done=True)
            nxt = services.next_key(m, f"item:{it.pk}")
            if nxt:
                services.go_to(m, nxt)
            go = m.current
        elif act == "general":
            it = services.raise_general(m, request.POST.get("title", ""))
            go = f"item:{it.pk}"
        elif act == "defer_point":
            it = get_object_or_404(AgendaItem, pk=request.POST.get("item"), meeting=m)
            services.defer_point(m, it, request.POST.get("deferred") == "1")
        elif act == "item":
            _save_item(request, m)
        elif act == "defer_item":
            item = get_object_or_404(Item, pk=request.POST.get("item"))
            services.defer_item(m, item, request.POST.get("deferred") == "1")
        elif act == "dismiss_item":
            item = get_object_or_404(Item, pk=request.POST.get("item"), home_meeting=m)
            services.dismiss_item(m, item, _person(request))
        elif act == "carried_status":
            item = get_object_or_404(Item, pk=request.POST.get("item"))
            services.update_item(item, _person(request), status=request.POST.get("status"),
                                 progress=request.POST.get("progress"))
            m.bump()
        elif act == "next_meeting":
            local = datetime.combine(_date(request.POST.get("date")), datetime.strptime(
                request.POST.get("time", "09:00"), "%H:%M").time())
            nxt = services.schedule_next(m, timezone.make_aware(local), request.user, request.account)
            messages.success(request, f"Next meeting set as a draft: {nxt.title}. Send its agenda from its page.")
            go = "next"
        elif act == "no_next":
            services.no_next(m, request.POST.get("reason", ""))
            go = "next"
        elif act == "adjourn":
            services.adjourn(m, request.POST.get("reason", ""))
            messages.success(request, "The meeting is adjourned.")
            return redirect("cadence:room", pk)
        elif act == "close":
            services.close(m)
            messages.success(request, "Meeting closed. The minutes come next.")
            go = "close"
        else:
            raise ValidationError("Unknown step.")
    except (ValidationError, ValueError, TypeError) as exc:
        if isinstance(exc, ValidationError):
            _errors(request, exc)
        else:
            messages.error(request, "Some details were missing or not valid.")
        go = at
    return redirect(_room_url(m, go or at))


def _save_item(request, m):
    p = request.POST
    item = None
    if p.get("item"):
        item = get_object_or_404(Item, pk=p["item"])
        if item.home_meeting_id != m.pk:
            raise PermissionDenied
    agenda_item = AgendaItem.objects.filter(pk=p.get("agenda_item"), meeting=m).first()
    responsible = Person.objects.filter(pk=p.get("responsible"), active=True).first() if p.get("responsible") \
        else None
    services.save_item(m, item=item, kind=p.get("kind"), agenda_item=agenda_item, title=p.get("title", ""),
                       description=p.get("description", ""), responsible=responsible,
                       due_date=_date(p.get("due_date")), probability=p.get("probability"),
                       impact=p.get("impact"), requires_resolution=p.get("requires_resolution") == "1",
                       user=request.user, request_account=request.account)
