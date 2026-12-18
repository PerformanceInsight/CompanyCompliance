"""Screens for recording, the transcript and the minutes (rules in cadence/recording.py, transcribe.py and
minutes.py).

- Recording: the recorder lives in the meeting room's outer page (`cadence/room_shell.html`, see `room.room`) and
  starts with Meeting Starts Now. Chunks go to `recording_chunk`, Stop or Pause to `recording_finish`.
- Transcript (`transcript`): everyone who may see the meeting; the people who run it name the speakers and can send
  a failed part again. PDF and text downloads.
- Minutes (`minutes`): the draft for the people who run the meeting; reviewers (attendees, chair) from In review
  on; everyone who may see the meeting once signed.
"""
import re

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from cadence import access, minutes, recording, transcribe, zoho_sign
from cadence.calendars import CalendarError
from cadence.models import Meeting, MinutesComment, MinutesVersion, Recording, SignRequest
from cadence.views import _errors, get_meeting, module_view


def _ip(request):
    return request.META.get("REMOTE_ADDR") or None


# ---------------------------------------------------------------- recording

@module_view
@require_POST
def recording_start(request, pk):
    m = get_meeting(request, pk, run=True)
    try:
        rec = recording.start(m, request.user, request.POST.get("mime", ""))
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=409)
    return JsonResponse({"ok": True, "id": rec.pk, "part": rec.part})


def _rec(request, pk, rid):
    m = get_meeting(request, pk, run=True)
    return m, get_object_or_404(Recording, pk=rid, meeting=m)


@module_view
@require_POST
def recording_chunk(request, pk, rid, seq):
    m, rec = _rec(request, pk, rid)
    try:
        new = recording.store_chunk(rec, seq, request.body, request.headers.get("Content-Type", ""))
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=409)
    return JsonResponse({"ok": True, "seq": seq, "stored": new, "meeting": m.status})


@module_view
@require_POST
def recording_finish(request, pk, rid):
    m, rec = _rec(request, pk, rid)
    try:
        last = int(request.POST.get("last_seq", "-1"))
    except ValueError:
        last = -1
    rec = recording.finish(rec, last)
    if rec is None:
        return JsonResponse({"ok": True, "saved": False})
    return JsonResponse({"ok": True, "saved": True, "part": rec.part, "bytes": rec.bytes, "seconds": rec.seconds,
                         "missing": rec.missing})


@module_view
def recording_status(request, pk):
    m = get_meeting(request, pk)
    return JsonResponse({**recording.status(m), "status": m.status})


RANGE = re.compile(r"bytes=(\d*)-(\d*)$")
AUDIO_TYPES = {".webm": "audio/webm", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".ogg": "audio/ogg"}
MAX_PIECE = 4 * 1024 * 1024


@module_view
def recording_file(request, pk, rid):
    """Download a saved part, or (?play=1) stream it to the player on the Transcript page. Byte ranges are honoured:
    Safari needs them to play and every browser needs them to jump to a point."""
    m, rec = _rec(request, pk, rid)
    path = recording.path_of(rec)
    if rec.status != Recording.SAVED or path is None or not path.exists():
        raise Http404
    if "play" not in request.GET:
        return FileResponse(open(path, "rb"), as_attachment=True,
                            filename=f"{m.title} - part {rec.part}{path.suffix}".replace("/", "-"))
    size, ctype = path.stat().st_size, AUDIO_TYPES.get(path.suffix, rec.mime.split(";")[0] or "audio/webm")
    r = RANGE.match(request.headers.get("Range", ""))
    if r and (r.group(1) or r.group(2)):
        if r.group(1):
            start = int(r.group(1))
            end = min(int(r.group(2)), size - 1) if r.group(2) else size - 1
        else:   # the last N bytes
            start, end = max(size - int(r.group(2)), 0), size - 1
        if start > end or start >= size:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{size}"
            return resp
        end = min(end, start + MAX_PIECE - 1)
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        resp = HttpResponse(data, status=206, content_type=ctype)
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
    else:
        resp = FileResponse(open(path, "rb"), content_type=ctype)
    resp["Accept-Ranges"] = "bytes"
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


# ---------------------------------------------------------------- transcript

@module_view
def transcript(request, pk):
    m = get_meeting(request, pk)
    run = access.can_run(request.user, m)
    recs = list(m.recordings.order_by("part"))
    if request.method == "POST":
        if not run:
            raise PermissionDenied
        act = request.POST.get("act")
        if act == "speakers":
            for rec in recs:
                names = {}
                for label in sorted({u["speaker"] for u in rec.utterances}):
                    value = request.POST.get(f"s-{rec.pk}-{label}", "").strip()[:100]
                    if value:
                        names[label] = value
                rec.speakers = names
                rec.save(update_fields=["speakers"])
            messages.success(request, "Speaker names saved.")
        elif act == "retry":
            rec = get_object_or_404(Recording, pk=request.POST.get("rec"), meeting=m)
            try:
                transcribe.retry(rec)
                messages.success(request, f"Part {rec.part} goes to the transcription service again.")
            except transcribe.ServiceError as exc:
                messages.error(request, str(exc))
        return redirect("cadence:transcript", pk)
    people = [a.person for a in m.attendees.select_related("person")]
    parts = []
    for rec in recs:
        labels = sorted({u["speaker"] for u in rec.utterances})
        parts.append({"rec": rec, "labels": [(lb, rec.speakers.get(lb, ""), _sample(rec, lb)) for lb in labels]})
    return render(request, "cadence/transcript.html", {
        "m": m, "run": run, "parts": parts, "lines": transcribe.lines(m), "state": transcribe.state(m),
        "people": people, "configured": transcribe.configured(),
        "playable": [r for r in recs if r.status == Recording.SAVED and recording.path_of(r) is not None
                     and recording.path_of(r).exists()]})


def _sample(rec, label):
    said = [u["text"] for u in rec.utterances if u["speaker"] == label]
    text = max(said, key=len) if said else ""
    return text[:160] + ("…" if len(text) > 160 else "")


@module_view
def transcript_download(request, pk, fmt):
    m = get_meeting(request, pk)
    name = f"Transcript - {m.title}".replace("/", "-")
    if fmt == "pdf":
        resp = HttpResponse(minutes.transcript_pdf(m), content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
    elif fmt == "txt":
        resp = HttpResponse(transcribe.as_text(m), content_type="text/plain; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{name}.txt"'
    else:
        raise Http404
    return resp


# ---------------------------------------------------------------- minutes

def _version(request, m, number=None):
    qs = m.minutes_versions.all()
    v = qs.filter(number=number).first() if number else qs.order_by("-number").first()
    if v is None:
        raise Http404
    run = access.can_run(request.user, m)
    person = access.person_of(request.user)
    if v.status == MinutesVersion.DRAFT and not run and not (person and m.chair_id == person.pk):
        raise PermissionDenied
    if v.status == MinutesVersion.REVIEW and not (run or minutes.can_comment(request.user, v)
                                                   or (person and person in minutes.reviewers(m))):
        raise PermissionDenied
    return v


STEPS = [MinutesVersion.DRAFT, MinutesVersion.REVIEW, MinutesVersion.APPROVED, MinutesVersion.SIGNED]


@module_view
def minutes_page(request, pk):
    m = get_meeting(request, pk)
    if not m.minutes_versions.exists():
        if m.status in (Meeting.CLOSED, Meeting.ADJOURNED) and access.can_run(request.user, m):
            minutes.start(m, request.user)
        else:
            messages.info(request, "The minutes start once the meeting closes.")
            return redirect("cadence:meeting", pk)
    v = _version(request, m, request.GET.get("v"))
    run = access.can_run(request.user, m)
    person = access.person_of(request.user)
    is_chair = person is not None and m.chair_id == person.pk
    comments = v.comments.select_related("person", "decided_by")
    see_all = run or minutes.comments_visible_to_all(m)
    if not see_all:
        comments = comments.filter(person=person) if person else comments.none()
    status_index = STEPS.index(v.status) if v.status in STEPS else 3
    return render(request, "cadence/minutes.html", {
        "m": m, "v": v, "c": v.content, "run": run, "is_chair": is_chair, "steps": [
            (label, i < status_index, i == status_index) for i, label in
            enumerate(["Draft", "In Review", "Approved", "Signed"])],
        "comments": comments, "open_comments": v.comments.filter(status=MinutesComment.OPEN).count(),
        "to_do": sum(1 for x in v.comments.all() if x.to_do), "edit_key": request.GET.get("edit", ""),
        "edit_comment": request.GET.get("for", ""),
        "can_comment": minutes.can_comment(request.user, v), "can_reopen": minutes.can_reopen(request.user, v),
        "versions": m.minutes_versions.all(), "transcript": transcribe.lines(m), "t_state": transcribe.state(m),
        "recipients": minutes.recipients(m), "signature_rule": minutes.signature_rule(m),
        "zoho": zoho_sign.available(m.node.company), "zoho_wanted": zoho_sign.wanted(minutes.signature_rule(m)),
        "sign_requests": v.sign_requests.select_related("certificate", "signed_pdf"),
        "waiting_zoho": zoho_sign.open_requests(v).first(),
        "reviewers": minutes.reviewers(m), "comments_all": minutes.comments_visible_to_all(m),
    })


@module_view
@require_POST
def minutes_act(request, pk, number):
    m = get_meeting(request, pk)
    v = _version(request, m, number)
    run = access.can_run(request.user, m)
    person = access.person_of(request.user)
    act = request.POST.get("act", "")
    base = reverse("cadence:minutes", args=[m.pk])
    url = f"{base}?v={v.number}"
    try:
        if act in ("save", "review", "refresh", "edit", "done", "decide", "send") and not run:
            raise PermissionDenied
        if act in ("save", "review"):
            texts = {k[5:]: val for k, val in request.POST.items() if k.startswith("text:")}
            minutes.save_text(v, texts, request.POST.get("opening", ""), request.POST.get("closing", ""))
            if act == "review":
                minutes.send_for_review(v, request.account)
                messages.success(request, "Sent for review: the attendees and the chair have been emailed.")
            else:
                messages.success(request, "Minutes saved.")
        elif act == "refresh":
            minutes.refresh(v)
            messages.success(request, "Facts refreshed from the meeting; your text is kept.")
        elif act == "edit":
            c = None
            if request.POST.get("comment"):
                c = get_object_or_404(MinutesComment, pk=request.POST["comment"], version=v)
            minutes.edit(v, request.POST.get("section", ""), request.POST.get("text", ""), person, c)
            messages.success(request, "Change made in the minutes." + (" The comment is marked done." if c else ""))
        elif act == "done":
            minutes.mark_done(get_object_or_404(MinutesComment, pk=request.POST.get("comment"), version=v), person)
        elif act == "comment":
            if not minutes.can_comment(request.user, v):
                raise PermissionDenied
            minutes.comment(v, person, request.POST.get("text", ""), request.POST.get("section", ""),
                            request.POST.get("suggestion", "") if request.POST.get("suggest") else "")
            messages.success(request, "Comment sent to the secretary.")
        elif act == "decide":
            c = get_object_or_404(MinutesComment, pk=request.POST.get("comment"), version=v)
            minutes.decide(c, request.POST.get("decision", ""), person, request.POST.get("answer", ""))
        elif act == "approve":
            minutes.approve(v, person)
            messages.success(request, "Approved: the text is locked. Sign them to issue the PDF.")
        elif act == "sign":
            minutes.sign(v, person, ip=_ip(request), user=request.user)
            messages.success(request, "Signed. The PDF is stored; send the minutes out when ready.")
        elif act in ("zoho_send", "zoho_cancel"):
            if not (run or (person is not None and m.chair_id == person.pk)):
                raise PermissionDenied
            if act == "zoho_send":
                req = zoho_sign.send_minutes(v, request.user)
                messages.success(request, f"Sent to Zoho Sign: {req.signer_name} gets an email from Zoho to sign. "
                                          "The minutes are signed here as soon as Zoho reports it.")
            else:
                req = get_object_or_404(SignRequest, pk=request.POST.get("req"), minutes=v)
                zoho_sign.cancel(req, "Cancelled by " + str(person or request.user), request.user)
                messages.success(request, "Zoho Sign request cancelled.")
        elif act == "zoho_check":
            for req in zoho_sign.open_requests(v):
                _check(request, req)
        elif act == "send":
            chosen = set(request.POST.getlist("to"))
            people = [p for p in minutes.recipients(m) if str(p.pk) in chosen]
            sent = minutes.send_out(v, people, request.user, request.account, request.POST.get("note", ""))
            failed = [p.name for p in people if p not in sent]
            if sent:
                messages.success(request, f"Minutes sent to {len(sent)} {'person' if len(sent) == 1 else 'people'}.")
            if failed:
                messages.error(request, f"Not sent to {', '.join(failed)}: the email failed. Try again later.")
        elif act == "reopen":
            if not minutes.can_reopen(request.user, v):
                raise PermissionDenied
            new = minutes.reopen(v, person, request.POST.get("reason", ""), request.user)
            messages.success(request, f"Version {new.number} started as a draft.")
            return redirect(f"{base}?v={new.number}")
        else:
            raise ValidationError("Unknown step.")
    except ValidationError as exc:
        _errors(request, exc)
    return redirect(url)


def _check(request, req):
    try:
        req = zoho_sign.check(req, request.account)
    except CalendarError as exc:
        messages.error(request, f"Could not check with Zoho Sign: {exc}")
        return
    if req.open:
        messages.info(request, f"Zoho Sign: still waiting for {req.signer_name}"
                               f"{' (' + req.zoho_status + ')' if req.zoho_status else ''}.")
    else:
        messages.success(request, f"Zoho Sign: {req.get_status_display().lower()} by {req.signer_name}.")


@module_view
def minutes_pdf(request, pk, number):
    m = get_meeting(request, pk)
    v = _version(request, m, number)
    if v.pdf_id:
        return redirect("document", v.pdf_id)
    resp = HttpResponse(minutes.minutes_pdf(v), content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="Minutes - {m.title} - draft v{v.number}.pdf"'.replace("/", "-")
    return resp
