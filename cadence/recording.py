"""In-app recording (design: "Recording to transcript, step by step"; spike: spikes/release1/recording).

The recorder window (cadence/templates/cadence/recorder.html) records the room microphone and, if added, the online
call's audio, mixed into one track, and uploads a numbered chunk every 5 seconds. A chunk is kept once: a retry of
one already stored is accepted and ignored, so a network drop loses nothing. Stop sends the last chunk number and
the chunks are joined in order into one file (missing numbers are reported, never hidden). A part whose browser
went away without Stop is joined by the worker once no chunk has arrived for a while.

Files live under MEDIA_ROOT/<schema>/recordings/meeting-<id>/part-<n>/ and are only handed out by views that check
the meeting. ffmpeg, when installed, rewrites the joined file so players know its length (MediaRecorder's WebM has
no duration in its header) and measures it.
"""
import json
import logging
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from cadence.models import Meeting, Recording

log = logging.getLogger(__name__)

MAX_CHUNK = 5 * 1024 * 1024        # a 5-second chunk is about 40 KB; anything this big is not a chunk
STALE_AFTER = timedelta(minutes=10)  # no chunk for this long: the browser is gone, join what arrived
EXT = {"webm": ".webm", "mp4": ".m4a", "ogg": ".ogg"}


def _base():
    return Path(settings.MEDIA_ROOT) / connection.schema_name / "recordings"


def folder(rec):
    return _base() / f"meeting-{rec.meeting_id}" / f"part-{rec.part}"


def path_of(rec):
    return Path(settings.MEDIA_ROOT) / rec.file if rec.file else None


def can_record(m):
    return m.recording_on and m.status == Meeting.IN_PROGRESS


@transaction.atomic
def start(m, user, mime=""):
    """A new part (the first, or after a Stop or a reload of the recorder window). An earlier part still marked as
    recording is joined first: only one part records at a time."""
    if not m.recording_on:
        raise ValidationError("Recording is switched off for this meeting.")
    if m.status != Meeting.IN_PROGRESS:
        raise ValidationError("Recording starts once the meeting is in progress (Meeting Starts Now).")
    Meeting.objects.select_for_update().get(pk=m.pk)
    for old in m.recordings.filter(status=Recording.RECORDING):
        finish(old)
    last = m.recordings.order_by("-part").first()
    rec = Recording.objects.create(meeting=m, part=(last.part + 1) if last else 1, started_by=user,
                                   mime=(mime or "")[:80])
    folder(rec).mkdir(parents=True, exist_ok=True)
    m.bump()
    return rec


def store_chunk(rec, seq, data, mime=""):
    """Keep chunk `seq` once. Returns True when it was new."""
    if rec.status != Recording.RECORDING:
        raise ValidationError("This recording has been stopped.")
    if seq < 0 or seq > 100000:
        raise ValidationError("Not a chunk number.")
    if not data:
        raise ValidationError("Empty chunk.")
    if len(data) > MAX_CHUNK:
        raise ValidationError("Chunk too big.")
    d = folder(rec)
    d.mkdir(parents=True, exist_ok=True)
    target = d / f"{seq:06d}.part"
    new = not target.exists()
    if new:
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    fields = {"last_chunk_at": timezone.now()}
    if new:
        fields["chunks"] = F("chunks") + 1
    if mime and not rec.mime:
        fields["mime"] = mime[:80]
    Recording.objects.filter(pk=rec.pk).update(**fields)   # no audit entry per chunk
    return new


def _ext(mime):
    return next((v for k, v in EXT.items() if k in (mime or "")), ".webm")


def _ffmpeg_fix(raw, out):
    """Remux (no re-encoding) so the file has its length; returns seconds or None. Leaves `raw` if it fails."""
    if not shutil.which("ffmpeg"):
        return None
    tmp = out.with_name("fixed" + out.suffix)
    try:
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-fflags", "+genpts", "-i", str(raw), "-c", "copy",
                            str(tmp)], capture_output=True, timeout=600)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size:
            tmp.replace(out)
        else:
            tmp.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        tmp.unlink(missing_ok=True)
    return duration(out)


def duration(path):
    if not shutil.which("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=120)
        value = json.loads(r.stdout or "{}").get("format", {}).get("duration")
        return int(float(value)) if value not in (None, "N/A") else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def retention_until(m, day=None):
    from org import rules

    months = int(rules.value("recording_retention_months", m.node) or 12)
    day = day or timezone.localdate()
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    import calendar

    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


@transaction.atomic
def finish(rec, last_seq=None):
    """Join the chunks in order into one file. A part with no chunks at all is removed (nothing was recorded)."""
    rec = Recording.objects.select_for_update().get(pk=rec.pk)
    if rec.status != Recording.RECORDING:
        return rec
    d = folder(rec)
    parts = sorted(d.glob("*.part")) if d.exists() else []
    if not parts:
        shutil.rmtree(d, ignore_errors=True)
        rec.delete()
        return None
    have = {int(p.stem) for p in parts}
    last = max(int(last_seq) if last_seq is not None else -1, max(have))
    out = d / f"recording{_ext(rec.mime)}"
    raw = d / f"joined{out.suffix}"
    with open(raw, "wb") as f:
        for p in parts:
            f.write(p.read_bytes())
    shutil.copyfile(raw, out)
    seconds = _ffmpeg_fix(raw, out)
    raw.unlink(missing_ok=True)
    for p in parts:
        p.unlink(missing_ok=True)
    rec.status, rec.last_seq = Recording.SAVED, last
    rec.missing = [n for n in range(0, last + 1) if n not in have][:500]
    rec.file = str(out.relative_to(Path(settings.MEDIA_ROOT)))
    rec.bytes, rec.seconds, rec.saved = out.stat().st_size, seconds, timezone.now()
    rec.keep_until = retention_until(rec.meeting)
    rec.t_status = Recording.T_QUEUED
    rec.save()
    rec.meeting.bump()
    return rec


def finish_stale(now=None):
    """Join parts whose browser went away (no chunk for a while, or the meeting finished a few minutes ago)."""
    now = now or timezone.now()
    done = 0
    for rec in Recording.objects.filter(status=Recording.RECORDING).select_related("meeting"):
        last = rec.last_chunk_at or rec.started
        quiet = now - last
        if quiet > STALE_AFTER or (rec.meeting.finished and quiet > timedelta(minutes=2)):
            finish(rec)
            done += 1
    return done


def delete_expired(today=None):
    """The retention period is over: delete the audio. The transcript stays with the minutes."""
    today = today or timezone.localdate()
    count = 0
    for rec in Recording.objects.filter(status=Recording.SAVED, keep_until__lt=today):
        shutil.rmtree(folder(rec), ignore_errors=True)
        rec.status, rec.deleted, rec.file, rec.bytes = Recording.DELETED, timezone.now(), "", 0
        rec.save(update_fields=["status", "deleted", "file", "bytes"])
        count += 1
    return count


def status(m):
    """For the room and the recorder: is audio arriving now?"""
    recs = list(m.recordings.all())
    live = next((r for r in recs if r.live), None)
    return {"recording": bool(live), "parts": len(recs),
            "seconds": sum(r.seconds or 0 for r in recs if r.status == Recording.SAVED),
            "last_chunk": live.last_chunk_at.isoformat() if live else None}
