"""Transcripts with speakers through AssemblyAI (design: Integrations → Transcript with speakers; spike:
spikes/release1/assemblyai). Performance Insight's own service, the same for every customer.

For each saved recording part: upload the audio to the EU endpoint, start a transcript with speaker labels, poll
until it is done (the office server can't take a webhook from the internet), save the words with the recording
here in SA, then DELETE the transcript at AssemblyAI, which deletes the uploaded audio too. Account settings at
AssemblyAI (paid plan, Data Controls: 1-hour TTL and training opt-out) are a belt-and-braces backstop.

Run by the worker (`manage.py cadence_worker`, always on) and by the daily jobs as a catch-up. Without
ASSEMBLYAI_API_KEY nothing is sent and parts wait ("waiting to be sent"). Standard library only.
"""
import json
import logging
import urllib.error
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from cadence import recording
from cadence.models import Recording

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
GIVE_UP_AFTER = timedelta(hours=6)   # a job still not done after this is sent again


class ServiceError(Exception):
    pass


def configured():
    return bool(settings.ASSEMBLYAI_API_KEY)


def _call(method, path, body=None, raw=None, ctype="application/json", length=None, timeout=60):
    url = settings.ASSEMBLYAI_BASE_URL.rstrip("/") + path
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"authorization": settings.ASSEMBLYAI_API_KEY, "content-type": ctype}
    if length is not None:
        headers["content-length"] = str(length)
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise ServiceError(f"{method} {path}: HTTP {e.code} {detail}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ServiceError(f"{method} {path}: {e}") from None


def request_body(audio_url, attendees=None):
    body = {"audio_url": audio_url, "speaker_labels": True, "punctuate": True, "format_text": True}
    if attendees and 1 < attendees <= 10:
        body["speakers_expected"] = attendees
    if settings.TRANSCRIPT_LANGUAGE:
        body["language_code"] = settings.TRANSCRIPT_LANGUAGE
    else:
        body["language_detection"] = True
    if settings.ASSEMBLYAI_SPEECH_MODELS:
        body["speech_models"] = settings.ASSEMBLYAI_SPEECH_MODELS
    return body


def submit(rec):
    """Upload the part's audio and start its transcript."""
    path = recording.path_of(rec)
    if path is None or not path.exists():
        raise ServiceError("The recording file is missing.")
    size = path.stat().st_size
    with open(path, "rb") as f:
        up = _call("POST", "/v2/upload", raw=f, ctype="application/octet-stream", length=size, timeout=900)
    attendees = rec.meeting.attendees.filter(attendance__in=["present", "late"]).count()
    job = _call("POST", "/v2/transcript", body=request_body(up["upload_url"], attendees))
    Recording.objects.filter(pk=rec.pk).update(t_status=Recording.T_SENT, t_id=job["id"], t_sent=timezone.now(),
                                               t_error="", t_attempts=rec.t_attempts + 1)
    return job["id"]


def _utterances(result):
    out = []
    for u in result.get("utterances") or []:
        out.append({"speaker": str(u.get("speaker") or "?"), "start": int(u.get("start") or 0),
                    "end": int(u.get("end") or 0), "text": (u.get("text") or "").strip()})
    if not out and (result.get("text") or "").strip():
        out.append({"speaker": "A", "start": 0, "end": int((result.get("audio_duration") or 0) * 1000),
                    "text": result["text"].strip()})
    return out


@transaction.atomic
def save_result(rec, result):
    rec = Recording.objects.select_for_update().get(pk=rec.pk)
    rec.utterances = _utterances(result)
    rec.language = (result.get("language_code") or "")[:20]
    rec.t_status, rec.t_done, rec.t_error = Recording.T_DONE, timezone.now(), ""
    if not rec.seconds and result.get("audio_duration"):
        rec.seconds = int(result["audio_duration"])
    rec.save(update_fields=["utterances", "language", "t_status", "t_done", "t_error", "seconds"])
    rec.meeting.bump()
    return rec


def delete_at_provider(rec):
    """DELETE removes the transcript and the uploaded audio at AssemblyAI."""
    _call("DELETE", f"/v2/transcript/{rec.t_id}")
    Recording.objects.filter(pk=rec.pk).update(t_deleted_at_provider=timezone.now())


def _failed(rec, message, final=False):
    status = Recording.T_FAILED if final or rec.t_attempts >= MAX_ATTEMPTS else Recording.T_QUEUED
    Recording.objects.filter(pk=rec.pk).update(t_status=status, t_error=message[:500], t_sent=timezone.now())
    log.warning("Transcription of recording %s: %s", rec.pk, message)


def poll(rec):
    """Check a job; save and delete at the provider when done."""
    try:
        result = _call("GET", f"/v2/transcript/{rec.t_id}")
    except ServiceError as exc:
        Recording.objects.filter(pk=rec.pk).update(t_error=str(exc)[:500])
        return rec.t_status
    state = result.get("status")
    if state == "completed":
        save_result(rec, result)
        try:
            delete_at_provider(rec)
        except ServiceError as exc:
            log.warning("Could not delete transcript %s at the provider: %s", rec.t_id, exc)
        return Recording.T_DONE
    if state == "error":
        _failed(rec, f"The service could not transcribe it: {result.get('error') or 'unknown error'}",
                final=rec.t_attempts >= MAX_ATTEMPTS)
        try:
            delete_at_provider(rec)
        except ServiceError:
            pass
        return Recording.T_FAILED
    if rec.t_sent and timezone.now() - rec.t_sent > GIVE_UP_AFTER:
        _failed(rec, "No result after 6 hours; sending it again.")
    return Recording.T_SENT


def retry_deletes():
    """Copies at the provider that could not be deleted straight away."""
    for rec in Recording.objects.filter(t_status__in=[Recording.T_DONE, Recording.T_FAILED],
                                        t_deleted_at_provider__isnull=True).exclude(t_id=""):
        try:
            delete_at_provider(rec)
        except ServiceError:
            pass


def run_once():
    """One pass in the current account: join stale parts, send waiting ones, check running ones."""
    recording.finish_stale()
    if not configured():
        return {"configured": False}
    sent = checked = 0
    now = timezone.now()
    for rec in Recording.objects.filter(status=Recording.SAVED, t_status=Recording.T_QUEUED).select_related(
            "meeting"):
        if rec.t_attempts and rec.t_sent and now - rec.t_sent < timedelta(minutes=2 * rec.t_attempts):
            continue   # wait a little longer after each failed try
        try:
            submit(rec)
            sent += 1
        except ServiceError as exc:
            Recording.objects.filter(pk=rec.pk).update(t_attempts=rec.t_attempts + 1)
            rec.t_attempts += 1
            _failed(rec, str(exc))
    for rec in Recording.objects.filter(t_status=Recording.T_SENT).select_related("meeting"):
        poll(rec)
        checked += 1
    retry_deletes()
    return {"configured": True, "sent": sent, "checked": checked}


def retry(rec):
    """Send a failed part again (secretary's button)."""
    if rec.status != Recording.SAVED:
        raise ServiceError("Only a saved recording can be transcribed.")
    Recording.objects.filter(pk=rec.pk).update(t_status=Recording.T_QUEUED, t_attempts=0, t_error="", t_id="",
                                               t_deleted_at_provider=None)


# ---------------------------------------------------------------- the meeting's transcript

def lines(m):
    """The whole meeting as [{"at": "0:12:05", "name", "text", "part"}], parts in order, times from the meeting's
    actual start (or the first part's start)."""
    recs = [r for r in m.recordings.order_by("part") if r.t_status == Recording.T_DONE]
    if not recs:
        return []
    zero = m.actual_start or recs[0].started
    out = []
    for r in recs:
        offset = max(0, int((r.started - zero).total_seconds() * 1000))
        for u in r.utterances:
            ms = offset + u["start"]
            s = ms // 1000
            out.append({"at": f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}", "name": r.speaker_name(u["speaker"]),
                        "label": u["speaker"], "part": r.part, "rec": r.pk, "sec": u["start"] // 1000,
                        "text": u["text"]})
    return out


def state(m):
    """A short status for the meeting and minutes pages."""
    recs = list(m.recordings.all())
    if not m.recording_on:
        return {"key": "off", "text": "Recording was switched off for this meeting."}
    if not recs:
        return {"key": "none", "text": "Nothing was recorded."}
    statuses = {r.t_status for r in recs if r.status != Recording.RECORDING}
    if any(r.status == Recording.RECORDING for r in recs):
        return {"key": "recording", "text": "Saving the recording…" if m.finished else "Recording."}
    if statuses <= {Recording.T_DONE}:
        return {"key": "done", "text": "The transcript is ready."}
    if Recording.T_FAILED in statuses:
        return {"key": "failed", "text": "Part of the transcript failed: see the Transcript page."}
    if not configured():
        return {"key": "waiting", "text": "Waiting: the transcription service is not set up on this server yet."}
    return {"key": "busy", "text": "The transcript is being made (usually a few minutes after the meeting)."}


def as_text(m):
    rows = lines(m)
    head = [f"Transcript: {m.title}", timezone.localtime(m.actual_start or m.start).strftime("%d %B %Y"), ""]
    return "\n".join(head + [f"[{r['at']}] {r['name']}: {r['text']}" for r in rows]) + "\n"
