"""Meetings: list and calendar, new meeting, the meeting page (agenda, attendees, tabled items, register, versions),
approval and sending, responses and tabling. The room is in cadence/room.py, items in cadence/item_views.py."""
import calendar as cal_lib
import json
from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from cadence import access, services, transcribe
from cadence.forms import AttendeeAddForm, MeetingForm, TablePointForm
from cadence.models import AgendaItem, AgendaVersion, Attendee, Item, Meeting, MeetingType, TabledPoint
from core import modules
from core.views import account_required
from org.models import Person
from records import documents

MODULE = "cadence"


def module_view(view):
    """Signed in, in an account, and this person uses Cadence Insight here."""
    @wraps(view)
    @account_required
    def wrapper(request, *args, **kwargs):
        if MODULE not in {m.key for m in modules.for_user(request)}:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


def _errors(request, exc):
    messages.error(request, " ".join(exc.messages) if hasattr(exc, "messages") else str(exc))


def get_meeting(request, pk, run=False):
    m = get_object_or_404(Meeting.objects.select_related("meeting_type", "node", "series", "chair", "organiser",
                                                          "owner", "secretary"), pk=pk)
    if not access.can_see(request.user, m):
        raise PermissionDenied
    if run and not access.can_run(request.user, m):
        raise PermissionDenied
    return m


# ---------------------------------------------------------------- list and calendar

STATUS_PILL = {Meeting.DRAFT: "missing", Meeting.AWAITING: "soon", Meeting.SENT: "info", Meeting.ROOM_OPEN: "soon",
               Meeting.IN_PROGRESS: "soon", Meeting.ADJOURNED: "expired", Meeting.CLOSED: "valid",
               Meeting.CANCELLED: "missing"}
EV_CLASS = {Meeting.DRAFT: "draft", Meeting.AWAITING: "review", Meeting.ROOM_OPEN: "prog",
            Meeting.IN_PROGRESS: "prog", Meeting.CLOSED: "signed", Meeting.CANCELLED: "draft"}


@module_view
def meetings(request):
    qs = access.visible_meetings(request.user).select_related("meeting_type", "node", "chair")
    node = request.org_node
    if node is not None and request.GET.get("level") != "all":
        qs = qs.filter(node__path__startswith=node.path)
    types = MeetingType.objects.filter(active=True)
    if request.GET.get("type"):
        qs = qs.filter(meeting_type__name=request.GET["type"])
    mine = request.GET.get("mine") == "1"
    me = access.person_of(request.user)
    if mine and me:
        qs = qs.filter(Q(attendees__person=me) | Q(organiser=me) | Q(chair=me) | Q(secretary=me) | Q(owner=me))
    if request.GET.get("cancelled") != "1":
        qs = qs.exclude(status=Meeting.CANCELLED)
    qs = qs.distinct().annotate(people=Count("attendees", distinct=True))
    view = request.GET.get("view", "list")
    today = timezone.localdate()
    ctx = {"view": view, "types": sorted({t.name for t in types}), "type": request.GET.get("type", ""),
           "mine": mine, "pill": STATUS_PILL, "can_add": request.user.has_perm("cadence.add_meeting"),
           "show_cancelled": request.GET.get("cancelled") == "1", "level_all": request.GET.get("level") == "all"}
    if view == "cal":
        try:
            y, mo = (int(x) for x in request.GET.get("month", f"{today.year}-{today.month}").split("-"))
            first = date(y, mo, 1)
        except ValueError:
            first = today.replace(day=1)
        start = first - timedelta(days=first.weekday())
        by_day = {}
        span_end = start + timedelta(days=42)
        for m in qs.filter(start__date__gte=start, start__date__lt=span_end).order_by("start"):
            by_day.setdefault(timezone.localtime(m.start).date(), []).append(m)
        days = []
        for i in range(42):
            d = start + timedelta(days=i)
            if i >= 35 and d.month != first.month:
                break
            days.append({"d": d, "out": d.month != first.month, "today": d == today, "meetings": by_day.get(d, [])})
        prev_m = (first - timedelta(days=1)).replace(day=1)
        next_m = (first + timedelta(days=32)).replace(day=1)
        ctx.update(days=days, month=first, prev=f"{prev_m.year}-{prev_m.month}", next=f"{next_m.year}-{next_m.month}",
                   ev=EV_CLASS, month_name=cal_lib.month_name[first.month])
    else:
        now = timezone.now()
        ctx.update(upcoming=qs.filter(Q(start__gte=now - timedelta(hours=12)) & ~Q(status__in=[Meeting.CLOSED,
                                                                                               Meeting.ADJOURNED]))
                   .order_by("start"),
                   past=qs.filter(Q(start__lt=now - timedelta(hours=12)) | Q(status__in=[Meeting.CLOSED,
                                                                                         Meeting.ADJOURNED]))
                   .order_by("-start")[:100])
    return render(request, "cadence/meetings.html", ctx)


# ---------------------------------------------------------------- new and edit

@module_view
def meeting_new(request):
    if not request.user.has_perm("cadence.add_meeting"):
        raise PermissionDenied
    me = access.person_of(request.user)
    node = request.org_node
    types = MeetingType.objects.filter(active=True)
    if node is not None:
        types = types.filter(company=node.company)
    chosen = types.filter(pk=request.GET.get("type")).first() or types.filter(name="Board").first() or types.first()
    if request.method == "POST":
        form = MeetingForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            fields = {k: d[k] for k in ("purpose", "objectives", "venue", "location", "online_link", "recording_on",
                                        "owner", "organiser", "chair", "secretary")}
            try:
                m = services.new_meeting(meeting_type=d["meeting_type"], node=d["node"], title=d["title"],
                                         start=d["start"], slot_minutes=d["slot_minutes"], user=request.user,
                                         recurrence=d.get("recurrence") or "none", **fields)
            except ValidationError as exc:
                _errors(request, exc)
            else:
                messages.success(request, "Draft saved. Next: the agenda.")
                return redirect(reverse("cadence:meeting", args=[m.pk]) + "?tab=agenda")
    else:
        start = timezone.localtime() + timedelta(days=7)
        initial = {"node": node, "owner": me, "organiser": me, "chair": me, "date": start.date(), "time": "09:00",
                   "slot_minutes": 60}
        if chosen is not None:
            initial.update(meeting_type=chosen, title=f"{chosen.name} Meeting", purpose=chosen.purpose,
                           objectives=chosen.objectives, recording_on=chosen.record_default,
                           slot_minutes=chosen.default_minutes if chosen.default_minutes in dict(
                               MeetingForm.base_fields["slot_minutes"].choices) else 60)
        form = MeetingForm(initial=initial)
    return render(request, "cadence/meeting_form.html", {
        "form": form, "types": types, "chosen": chosen, "title": "New Meeting", "type_rules": type_rules(types),
        "gap": services.rules.value("meeting_setup_buffer_minutes", node) if node else 5})


def type_rules(types):
    out = {}
    for t in types:
        out[str(t.pk)] = {
            "purpose": t.purpose, "objectives": t.objectives, "rec": t.record_default, "minutes": t.default_minutes,
            "text": (f"{t.name} rules: quorum {t.quorum_text()}; if quorum is not met: "
                     f"{t.get_inquorate_rule_display().lower()}; agenda "
                     f"{'approved by the chair before it is sent' if t.chair_approves_agenda else 'sent without approval'}"
                     f"; recording {'on' if t.record_default else 'off'} by default.")}
    return out


@module_view
def meeting_edit(request, pk):
    m = get_meeting(request, pk, run=True)
    if request.method == "POST":
        form = MeetingForm(request.POST, instance=m)
        if form.is_valid() and m.editable:
            d = form.cleaned_data
            moved = d["start"] != m.start or d["slot_minutes"] != m.slot_minutes or \
                form.initial.get("venue") != d["venue"] or form.initial.get("location") != d["location"]
            m = form.save(commit=False)
            m.start, m.slot_minutes = d["start"], d["slot_minutes"]
            services.reschedule_fields(m)
            m.save()
            if d.get("recurrence") and d["recurrence"] != m.series.recurrence:
                m.series.recurrence = d["recurrence"]
                m.series.save(update_fields=["recurrence"])
            services.invite_role_holders(m)
            try:
                services.details_changed(m, request.user, request.account, moved)
            except ValidationError as exc:
                _errors(request, exc)
            if moved and m.status == Meeting.SENT:
                messages.success(request, "Saved. Everyone was sent the new date, time or venue.")
            elif m.status == Meeting.SENT:
                messages.success(request, "Saved. Send the agenda update when you are ready.")
            else:
                messages.success(request, "Saved.")
            return redirect("cadence:meeting", m.pk)
    else:
        form = MeetingForm(instance=m)
    return render(request, "cadence/meeting_form.html", {"form": form, "meeting": m, "title": "Edit Meeting",
                                                         "type_rules": type_rules([m.meeting_type]),
                                                         "gap": services.rules.value("meeting_setup_buffer_minutes",
                                                                                     m.node)})


# ---------------------------------------------------------------- the meeting page

TABS = [("agenda", "Agenda"), ("people", "Attendees"), ("tabled", "Tabled Items"), ("register", "Register"),
        ("versions", "Versions")]


@module_view
def meeting(request, pk):
    m = get_meeting(request, pk)
    me = access.person_of(request.user)
    run = access.can_run(request.user, m)
    tab = request.GET.get("tab") or ("agenda" if run and m.status == Meeting.DRAFT else "agenda")
    if tab not in dict(TABS):
        tab = "agenda"
    attendees = list(m.attendees.select_related("person"))
    mine = next((a for a in attendees if me and a.person_id == me.pk), None)
    sections = [(key, label, services.tree(m, key)) for key, label in AgendaItem.SECTIONS]
    agenda_flat = [it for _, _, rows in sections for it in rows]
    for it in agenda_flat:
        it.docs = list(documents.for_record(it))
    carried = list(services.open_carried_items(m)) if tab in ("agenda", "register") else []
    ctx = {
        "m": m, "tab": tab, "tabs": TABS, "run": run, "me": me, "mine": mine, "attendees": attendees,
        "sections": sections, "pill": STATUS_PILL,
        "key_count": sum(1 for a in attendees if a.key), "planned": services.planned_minutes(m),
        "fixed_minutes": 15, "can_chair_approve": m.status == Meeting.AWAITING and services.needs_chair_approval(m)
        and access.can_approve_as_chair(request.user, m),
        "can_size_approve": m.status == Meeting.AWAITING and services.needs_size_approval(m)
        and access.can_approve_size(request.user, m),
        "needs_chair": services.needs_chair_approval(m), "needs_size": services.needs_size_approval(m),
        "size_limit": services.size_limit(m), "flagged": services.flagged_size(m),
        "tabling_open": services.tabling_open(m), "versions": m.agenda_versions.all(),
        "delivery": m.agenda_versions.exclude(delivery=AgendaVersion.DONE).order_by("-number").first(),
        "problems": services.check_ready(m) if m.status == Meeting.DRAFT else [],
        "clashes": services.clashes(m) if m.editable and run else [],
        "tabled_points": m.tabled_points.select_related("proposer"),
        "tabled_items": m.home_items.filter(Q(tabled_by__isnull=False)).select_related("tabled_by", "agenda_item"),
        "register": m.home_items.exclude(status=Item.DISMISSED).select_related("responsible"),
        "carried": carried, "people": Person.objects.filter(active=True),
        "add_form": AttendeeAddForm(meeting=m), "can_see_rates": request.user.has_perm("org.view_rates"),
        "table_form": TablePointForm(agenda=agenda_flat),
        "quorum": m.meeting_type.quorum_text(),
        "reply_statuses": services.REPLY_STATUSES,
        "minutes_v": m.minutes_versions.order_by("-number").first() if m.finished else None,
        "t_state": transcribe.state(m) if m.finished else None,
    }
    if ctx["can_see_rates"]:
        rate = sum((a.person.hourly_rate or 0) for a in attendees)
        ctx["cost_estimate"] = round(rate * m.booked_minutes / 60)
    if tab == "agenda" and run and m.editable:
        ctx["editor_rows"] = json.dumps([
            {"id": it.pk, "title": it.title, "level": it.level, "presenter": it.presenter_id or "",
             "minutes": it.minutes or "", "kind": it.kind, "fixed": it.source == AgendaItem.FIXED,
             "locked": it.items.exists()} for it in services.tree(m, AgendaItem.AGENDA)])
        ctx["editor_people"] = json.dumps([{"id": p.pk, "name": p.name} for p in ctx["people"]])
        ctx["editor_kinds"] = json.dumps(AgendaItem.KINDS)
    return render(request, "cadence/meeting.html", ctx)


@module_view
@require_POST
def agenda_save(request, pk):
    m = get_meeting(request, pk, run=True)
    try:
        rows = json.loads(request.POST.get("rows", "[]"))
        if not isinstance(rows, list):
            raise ValueError
    except ValueError:
        messages.error(request, "The agenda could not be read. Please try again.")
        return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=agenda")
    people = {p.pk: p for p in Person.objects.filter(active=True)}
    try:
        services.save_agenda(m, rows, people)
        messages.success(request, "Agenda saved." + (" Send the update when you are ready."
                                                     if m.status == Meeting.SENT else ""))
    except ValidationError as exc:
        _errors(request, exc)
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=agenda")


@module_view
@require_POST
def agenda_attach(request, pk, item_pk):
    m = get_meeting(request, pk, run=True)
    it = get_object_or_404(AgendaItem, pk=item_pk, meeting=m)
    upload = request.FILES.get("file")
    if not upload or not request.user.has_perm("records.add_document"):
        messages.error(request, "Choose a file.")
    else:
        try:
            doc = documents.store(upload, title=upload.name, user=request.user, node=m.node, attached_to=it,
                                  section=it.title[:100])
            messages.success(request, f"Attached {doc} to “{it.title}”.")
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect(request.POST.get("next") or reverse("cadence:meeting", args=[pk]) + "?tab=agenda")


# ---------------------------------------------------------------- attendees

@module_view
@require_POST
def attendee_add(request, pk):
    m = get_meeting(request, pk, run=True)
    form = AttendeeAddForm(request.POST, meeting=m)
    if not m.editable:
        messages.error(request, "Attendees can't change once the room is open.")
    elif form.is_valid():
        d = form.cleaned_data
        people = [d["person"]] if d["person"] else list(d["group"].members.filter(active=True))
        added = 0
        for p in people:
            _, made = Attendee.objects.get_or_create(meeting=m, person=p, defaults={
                "key": d["key"] and p.kind == Person.USER,
                "reason": d["reason"] or (f"Member of {d['group'].name}" if d["group"] else "")})
            added += made
        if m.status == Meeting.SENT and added:
            Meeting.objects.filter(pk=m.pk).update(agenda_changed=True)
        messages.success(request, f"Added {added} {'person' if added == 1 else 'people'}.")
    else:
        messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=people")


@module_view
@require_POST
def attendee_change(request, pk, att_pk):
    m = get_meeting(request, pk, run=True)
    a = get_object_or_404(Attendee, pk=att_pk, meeting=m)
    if not m.editable:
        messages.error(request, "Attendees can't change once the room is open.")
    elif request.POST.get("remove"):
        if a.person in m.people_in_roles():
            messages.error(request, f"{a.person} holds a role in this meeting; change the role first.")
        else:
            a.delete()
            messages.success(request, f"Removed {a.person}.")
    else:
        if "key" in request.POST:
            a.key = request.POST["key"] == "1" and a.person.kind == Person.USER
        if "reason" in request.POST:
            a.reason = request.POST["reason"].strip()[:200]
        a.save(update_fields=["key", "reason"])
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=people")


# ---------------------------------------------------------------- approval and sending

@module_view
@require_POST
def meeting_submit(request, pk):
    m = get_meeting(request, pk, run=True)
    try:
        result = services.submit(m, request.user, request.account)
        messages.success(request, "Agenda finalised. The invitations are going out to everyone now." if result == "sent"
                         else "Sent for approval. It goes out to everyone once approved.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect("cadence:meeting", pk)


@module_view
@require_POST
def meeting_approve(request, pk):
    m = get_meeting(request, pk)
    try:
        result = services.approve(m, request.user, request.account)
        messages.success(request, "Approved. The invitations are going out to everyone now." if result == "sent" else
                         "Approved. It still needs the other approval.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect("cadence:meeting", pk)


@module_view
@require_POST
def meeting_send_back(request, pk):
    m = get_meeting(request, pk)
    try:
        services.send_back(m, request.user, request.POST.get("note", ""), request.account)
        messages.success(request, "Sent back to the organiser with your comment.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect("cadence:meeting", pk)


@module_view
@require_POST
def meeting_send_update(request, pk):
    m = get_meeting(request, pk, run=True)
    if m.status != Meeting.SENT:
        messages.error(request, "Only a sent agenda gets updates.")
    else:
        v = services.send(m, request.user, request.account)
        messages.success(request, f"Agenda version {v.number} is going out to everyone now.")
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=versions")


@module_view
@require_POST
def meeting_cancel(request, pk):
    m = get_meeting(request, pk, run=True)
    try:
        services.cancel(m, request.user, request.POST.get("reason", ""), request.account)
        messages.success(request, "Meeting cancelled." + (" Everyone was told." if m.agenda_versions.exists()
                                                          else ""))
    except ValidationError as exc:
        _errors(request, exc)
    return redirect("cadence:meeting", pk)


@module_view
def delivery_state(request, pk):
    """For the meeting page while the invitations go out: busy until every agenda version is sent (or failed)."""
    m = get_meeting(request, pk)
    busy = m.agenda_versions.filter(delivery__in=[AgendaVersion.PENDING, AgendaVersion.SENDING]).exists()
    return JsonResponse({"busy": busy})


@module_view
@require_POST
def delivery_retry(request, pk):
    m = get_meeting(request, pk, run=True)
    try:
        services.send_again(m, request.account)
        messages.success(request, "Sending again.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect("cadence:meeting", pk)


@module_view
@require_POST
def calendar_retry(request, pk):
    m = get_meeting(request, pk, run=True)
    if services.calendar_sync(m, request.account, first=True):
        messages.success(request, "The calendar invite is in place.")
    else:
        messages.error(request, m.calendar_error or "No calendar is connected for this company.")
    return redirect("cadence:meeting", pk)


@module_view
@require_POST
def calendar_replies(request, pk):
    m = get_meeting(request, pk, run=True)
    changed = services.sync_replies(m)
    messages.success(request, f"Calendar replies read: {changed} response(s) changed." if changed
                     else "Calendar replies read: nothing new.")
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=people")


# ---------------------------------------------------------------- responses and tabling

@module_view
def respond(request, pk):
    m = get_meeting(request, pk)
    me = access.person_of(request.user)
    a = m.attendees.filter(person=me).first() if me else None
    if a is None:
        messages.error(request, "You are not on this meeting's invitation list.")
        return redirect("cadence:meeting", pk)
    if request.method == "POST":
        try:
            services.respond(a, request.POST.get("response", ""), request.POST.get("note", ""))
            messages.success(request, f"Thank you: {a.get_response_display().lower()}.")
            return redirect("cadence:meeting", pk)
        except ValidationError as exc:
            _errors(request, exc)
    return render(request, "cadence/respond.html", {"m": m, "a": a, "choice": request.GET.get("r", a.response),
                                                    "responses": Attendee.RESPONSES[1:]})


@module_view
@require_POST
def table(request, pk):
    m = get_meeting(request, pk)
    me = access.person_of(request.user)
    agenda = [it for key, _ in AgendaItem.SECTIONS for it in services.tree(m, key)]
    form = TablePointForm(request.POST, agenda=agenda)
    if me is None or not (m.attendees.filter(person=me).exists() or access.can_run(request.user, m)):
        raise PermissionDenied
    if form.is_valid():
        d = form.cleaned_data
        try:
            if d["what"] == "point":
                services.table_point(m, me, d["title"], d["details"], d["minutes"])
            else:
                it = next((x for x in agenda if x.pk == d["agenda_item"]), None)
                services.table_item(m, me, d["what"], d["title"], d["details"], it, request.user)
            messages.success(request, "Tabled. The organiser and the meeting take it from here.")
        except ValidationError as exc:
            _errors(request, exc)
    else:
        messages.error(request, "Type what you are tabling.")
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=tabled")


@module_view
@require_POST
def tabled_decide(request, pk, point_pk):
    m = get_meeting(request, pk, run=True)
    point = get_object_or_404(TabledPoint, pk=point_pk, meeting=m)
    try:
        services.decide_point(point, request.POST.get("decision", ""), request.POST.get("reason", ""))
        messages.success(request, f"“{point.title}”: {point.get_status_display().lower()}.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect(reverse("cadence:meeting", args=[pk]) + "?tab=tabled")


@module_view
def version(request, pk, number):
    m = get_meeting(request, pk)
    v = get_object_or_404(m.agenda_versions, number=number)
    return render(request, "cadence/version.html", {"m": m, "v": v, "c": v.content})


@module_view
def people_json(request):
    """People for pickers (active, by name)."""
    return JsonResponse({"people": [{"id": p.pk, "name": p.name} for p in Person.objects.filter(active=True)]})
