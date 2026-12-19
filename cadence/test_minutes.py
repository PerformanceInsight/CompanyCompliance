"""Recording, transcripts and minutes: chunks kept once and joined in order, retention, transcription with the
copy deleted at the service, speaker names, the minutes from draft to signed and sent with the transcript, reopen,
who may see and do what, and account separation."""
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from cadence import minutes, recording, services, transcribe
from cadence.models import Item, Meeting, MinutesComment, MinutesVersion, Recording
from cadence.tests import Base
from org import rules
from records.models import Document


class Media(Base):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        over = override_settings(MEDIA_ROOT=Path(self.tmp), ASSEMBLYAI_API_KEY="test-key")
        over.enable()
        self.addCleanup(over.disable)
        super().setUp()

    def recorded(self, m=None, chunks=(b"aa", b"bb", b"cc")):
        m = m or self.started()
        rec = recording.start(m, self.admin, "audio/webm;codecs=opus")
        for n, data in enumerate(chunks):
            recording.store_chunk(rec, n, data)
        return m, recording.finish(rec, len(chunks) - 1)

    def closed(self, m=None):
        m = m or self.started()
        services.confirm_purpose(m)
        services.close(m)
        m.refresh_from_db()
        return m


class FakeAssembly:
    """Stands in for AssemblyAI's REST calls."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "status": "completed", "language_code": "en", "audio_duration": 95,
            "utterances": [{"speaker": "A", "start": 1000, "end": 4000, "text": "Welcome everyone."},
                           {"speaker": "B", "start": 5000, "end": 9000, "text": "Thank you, chair."}]}

    def __call__(self, method, path, body=None, raw=None, ctype=None, length=None, timeout=60):
        self.calls.append((method, path, body))
        if path == "/v2/upload":
            raw.read()
            return {"upload_url": "https://cdn.example/upload/1"}
        if method == "POST" and path == "/v2/transcript":
            return {"id": "tr-1", "status": "queued"}
        if method == "GET":
            return self.result
        if method == "DELETE":
            return {"status": "completed", "text": None}
        raise AssertionError(path)


class RecordingTests(Media):
    def test_chunks_are_kept_once_and_joined_in_order(self):
        m = self.started()
        rec = recording.start(m, self.admin, "audio/webm")
        self.assertTrue(recording.store_chunk(rec, 1, b"22"))
        self.assertTrue(recording.store_chunk(rec, 0, b"11"))
        self.assertFalse(recording.store_chunk(rec, 1, b"XX"))     # a retry of a chunk already stored
        recording.store_chunk(rec, 3, b"44")                        # 2 never arrives
        rec = recording.finish(rec, 3)
        self.assertEqual(rec.status, Recording.SAVED)
        self.assertEqual(rec.missing, [2])
        self.assertEqual(Path(self.tmp, rec.file).read_bytes()[:6], b"112244")
        self.assertTrue(rec.file.startswith(f"{connection.schema_name}/recordings/meeting-{m.pk}/"))
        self.assertEqual(rec.t_status, Recording.T_QUEUED)
        self.assertEqual(rec.keep_until.year, timezone.localdate().year + 1)   # 12 months by default
        with self.assertRaises(ValidationError):
            recording.store_chunk(rec, 4, b"55")                    # stopped

    def test_only_while_in_progress_and_switched_on(self):
        m = self.sent()
        with self.assertRaises(ValidationError):
            recording.start(m, self.admin)
        off = self.started(self.sent(recording_on=False, title="Off"))
        with self.assertRaises(ValidationError):
            recording.start(off, self.admin)

    def test_a_new_part_finishes_the_one_before_and_empty_parts_go(self):
        m = self.started()
        first = recording.start(m, self.admin)
        recording.store_chunk(first, 0, b"aa")
        second = recording.start(m, self.admin)
        first.refresh_from_db()
        self.assertEqual((first.status, second.part), (Recording.SAVED, 2))
        self.assertIsNone(recording.finish(second))                 # nothing recorded in it
        self.assertFalse(Recording.objects.filter(pk=second.pk).exists())

    def test_a_part_whose_browser_went_away_is_joined_later(self):
        m = self.started()
        rec = recording.start(m, self.admin)
        recording.store_chunk(rec, 0, b"aa")
        self.assertEqual(recording.finish_stale(), 0)
        self.assertEqual(recording.finish_stale(timezone.now() + timedelta(minutes=11)), 1)
        rec.refresh_from_db()
        self.assertEqual(rec.status, Recording.SAVED)

    def test_retention_deletes_the_audio_and_keeps_the_transcript(self):
        rules.set_value("recording_retention_months", self.company, "18")
        m, rec = self.recorded()
        self.assertEqual(rec.keep_until.year, timezone.localdate().year + 1 + (timezone.localdate().month > 6))
        Recording.objects.filter(pk=rec.pk).update(utterances=[{"speaker": "A", "start": 0, "end": 1, "text": "Hi"}],
                                                   t_status=Recording.T_DONE)
        path = recording.path_of(rec)
        self.assertEqual(recording.delete_expired(rec.keep_until), 0)
        self.assertEqual(recording.delete_expired(rec.keep_until + timedelta(days=1)), 1)
        rec.refresh_from_db()
        self.assertEqual(rec.status, Recording.DELETED)
        self.assertFalse(path.exists())
        self.assertEqual(transcribe.lines(m)[0]["text"], "Hi")


class TranscriptionTests(Media):
    def test_upload_transcribe_save_and_delete_at_the_service(self):
        m, rec = self.recorded()
        fake = FakeAssembly()
        with mock.patch.object(transcribe, "_call", fake):
            transcribe.run_once()                                   # sent, checked, saved, deleted there
        self.assertEqual([c[:2] for c in fake.calls], [("POST", "/v2/upload"), ("POST", "/v2/transcript"),
                                                      ("GET", "/v2/transcript/tr-1"),
                                                      ("DELETE", "/v2/transcript/tr-1")])
        self.assertTrue(fake.calls[1][2]["speaker_labels"])
        rec.refresh_from_db()
        self.assertEqual(rec.t_status, Recording.T_DONE)
        self.assertEqual(len(rec.utterances), 2)
        self.assertIsNotNone(rec.t_deleted_at_provider)
        self.assertIn(("DELETE", "/v2/transcript/tr-1", None), fake.calls)
        rec.speakers = {"A": "Johann Kruger"}
        rec.save()
        rows = transcribe.lines(m)
        self.assertEqual(rows[0]["name"], "Johann Kruger")
        self.assertEqual(rows[1]["name"], "Speaker B")
        self.assertIn("Johann Kruger: Welcome everyone.", transcribe.as_text(m))
        self.assertEqual(transcribe.state(m)["key"], "done")

    def test_without_a_key_nothing_is_sent(self):
        m, rec = self.recorded()
        with override_settings(ASSEMBLYAI_API_KEY=""), mock.patch.object(transcribe, "_call") as call:
            self.assertEqual(transcribe.run_once(), {"configured": False})
            call.assert_not_called()
            self.assertEqual(transcribe.state(m)["key"], "waiting")

    def test_a_failure_is_tried_again_then_shown(self):
        m, rec = self.recorded()
        fake = FakeAssembly({"status": "error", "error": "no speech"})
        with mock.patch.object(transcribe, "_call", fake):
            for _ in range(transcribe.MAX_ATTEMPTS + 1):
                Recording.objects.filter(pk=rec.pk).update(t_sent=timezone.now() - timedelta(hours=1))
                transcribe.run_once()
        rec.refresh_from_db()
        self.assertEqual(rec.t_status, Recording.T_FAILED)
        self.assertIn("no speech", rec.t_error)
        transcribe.retry(rec)
        rec.refresh_from_db()
        self.assertEqual(rec.t_status, Recording.T_QUEUED)

    def test_a_network_failure_waits_before_trying_again(self):
        m, rec = self.recorded()

        def down(*a, **k):
            raise transcribe.ServiceError("no network")
        with mock.patch.object(transcribe, "_call", down):
            transcribe.run_once()
            transcribe.run_once()                                   # too soon to try again
        rec.refresh_from_db()
        self.assertEqual((rec.t_status, rec.t_attempts), (Recording.T_QUEUED, 1))


class MinutesTests(Media):
    def test_closing_starts_a_draft_laid_out_from_the_meeting(self):
        m = self.started()
        services.confirm_purpose(m)
        point = m.agenda_items.first()
        services.save_notes(m, point, "We went through the report.")
        services.save_item(m, kind=Item.ACTION, agenda_item=point, title="Get three quotes", responsible=self.thandi,
                           due_date=timezone.localdate() + timedelta(days=7), probability=2, impact=2)
        services.close(m)
        v = m.minutes_versions.get()
        self.assertEqual((v.number, v.status), (1, MinutesVersion.DRAFT))
        sec = next(s for s in v.content["sections"] if s["key"] == f"item:{point.pk}")
        self.assertEqual(sec["text"], "We went through the report.")
        self.assertEqual(sec["items"][0]["title"], "Get three quotes")
        self.assertIn("Johann Kruger (Chair)", v.content["present"])
        self.assertTrue(v.content["notice"])

    def test_refresh_keeps_the_secretarys_text(self):
        m = self.closed()
        v = minutes.current(m)
        key = v.content["sections"][0]["key"]
        minutes.save_text(v, {key: "Tidied text."}, opening="Opened with a prayer.")
        minutes.refresh(v)
        v.refresh_from_db()
        self.assertEqual(v.content["sections"][0]["text"], "Tidied text.")
        self.assertEqual(v.content["opening"], "Opened with a prayer.")

    def test_review_approve_sign_send_and_reopen(self):
        m, rec = self.recorded()
        m = self.closed(m)
        with mock.patch.object(transcribe, "_call", FakeAssembly()):
            transcribe.run_once()
            transcribe.run_once()
        v = minutes.current(m)
        mail.outbox = []
        minutes.send_for_review(v, self.tenant)
        self.assertEqual(v.status, MinutesVersion.REVIEW)
        self.assertEqual({e.to[0] for e in mail.outbox}, {p.email for p in minutes.reviewers(m)})
        self.assertIn(self.me.email, {e.to[0] for e in mail.outbox})       # the chair too
        with self.assertRaises(ValidationError):
            minutes.save_text(v, {})                                # locked in review
        c = minutes.comment(v, self.thandi, "Spell my name right.", v.content["sections"][0]["key"])
        with self.assertRaises(ValidationError):
            minutes.approve(v, self.me)                             # open comment
        minutes.decide(c, MinutesComment.ACCEPTED, self.thandi, "Done")
        with self.assertRaises(ValidationError):
            minutes.approve(v, self.me)                             # accepted, change not made yet
        minutes.edit(v, c.section, "Thandi Mokoena opened.", self.thandi, c)
        with self.assertRaises(ValidationError):
            minutes.approve(v, self.thandi)                         # only the chair
        minutes.approve(v, self.me)
        minutes.sign(v, self.me, ip="10.0.0.5", user=self.admin)
        v.refresh_from_db()
        self.assertEqual(v.status, MinutesVersion.SIGNED)
        self.assertTrue(Document.objects.get(pk=v.pdf_id).file.read().startswith(b"%PDF"))
        mail.outbox = []
        sent = minutes.send_out(v, minutes.recipients(m), self.admin, self.tenant, note="Thanks all.")
        self.assertEqual(len(sent), len(mail.outbox))
        names = [a[0] for a in mail.outbox[0].attachments if isinstance(a, tuple)]
        self.assertTrue(any(n.startswith("Minutes") for n in names))
        self.assertTrue(any(n.startswith("Transcript") for n in names))
        v.refresh_from_db()
        self.assertIn(self.thandi.email, v.sent_to)
        with self.assertRaises(ValidationError):
            minutes.reopen(v, self.me, "")
        v2 = minutes.reopen(v, self.me, "Wrong date", self.admin)
        v.refresh_from_db()
        self.assertEqual((v.status, v2.number, v2.status), (MinutesVersion.SUPERSEDED, 2, MinutesVersion.DRAFT))

    def test_changes_are_made_during_the_review(self):
        v = minutes.current(self.closed())
        minutes.save_text(v, {v.content["sections"][0]["key"]: "First wording."})
        minutes.send_for_review(v)
        key = v.content["sections"][0]["key"]
        # a suggestion goes into the text the moment it is accepted; the comment is then done
        s = minutes.comment(v, self.thandi, "", key, suggestion="Better wording.")
        with self.assertRaises(ValidationError):
            minutes.comment(v, self.thandi, "", "", suggestion="No point picked")
        minutes.decide(s, MinutesComment.ACCEPTED, self.me)
        v.refresh_from_db(); s.refresh_from_db()
        self.assertEqual(minutes.section_text(v, key), "Better wording.")
        self.assertEqual((s.old_text, s.new_text, s.to_do), ("First wording.", "Better wording.", False))
        sec = v.content["sections"][0]
        self.assertEqual((sec["review_was"], sec["changed"]), ("First wording.", True))
        # decided comments are locked; a rejection needs a reason
        with self.assertRaises(ValidationError):
            minutes.decide(s, MinutesComment.REJECTED, self.me, "Changed my mind")
        r = minutes.comment(v, self.thandi, "Leave out the jokes.", key)
        with self.assertRaises(ValidationError):
            minutes.decide(r, MinutesComment.REJECTED, self.me)
        minutes.decide(r, MinutesComment.REJECTED, self.me, "There were none.")
        # an accepted plain comment waits until its change is made or marked done
        p = minutes.comment(v, self.thandi, "Add who presented.", key)
        minutes.decide(p, MinutesComment.ACCEPTED, self.me)
        self.assertEqual(minutes.waiting(v), [p])
        with self.assertRaises(ValidationError):
            minutes.approve(v, self.me)
        minutes.mark_done(p, self.me)
        minutes.approve(v, self.me)
        self.assertEqual(v.status, MinutesVersion.APPROVED)
        with self.assertRaises(ValidationError):
            minutes.edit(v, key, "Too late", self.me)              # approved = locked

    def test_comments_only_while_the_review_is_open(self):
        v = minutes.current(self.closed())
        with self.assertRaises(ValidationError):
            minutes.comment(v, self.thandi, "Too early")
        minutes.send_for_review(v)
        MinutesVersion.objects.filter(pk=v.pk).update(review_deadline=timezone.now() - timedelta(minutes=1))
        v.refresh_from_db()
        with self.assertRaises(ValidationError):
            minutes.comment(v, self.thandi, "Too late")

    def test_adjourned_meeting_gets_minutes_too(self):
        m = self.started()
        services.adjourn(m, "Quorum was not met.")
        self.assertEqual(minutes.current(m).content["adjourned"], "Quorum was not met.")


class MinutesScreenTests(Media):
    def test_recorder_upload_and_screens(self):
        m = self.started()
        c = self.web()
        # whoever runs a recorded meeting gets the room inside a frame; the recorder lives in the outer page
        r = c.get(f"/meetings/{m.pk}/room/?at=roll")
        self.assertContains(r, 'id="room" src="/meetings/%d/room/?at=roll&amp;in=1"' % m.pk)
        self.assertContains(r, "cadenceRec")
        self.assertContains(r, "function release()")  # gives the microphone back after the meeting
        self.assertContains(c.get(f"/meetings/{m.pk}/room/?in=1"), 'id="recUi"')
        # the recorder only updates its own meeting's room, never another meeting opened in the same frame
        self.assertContains(c.get(f"/meetings/{m.pk}/room/?in=1"), "window.recMeeting = %d;" % m.pk)
        self.assertContains(c.get(f"/meetings/{m.pk}/room/", headers={"Sec-Fetch-Dest": "iframe"}), 'id="recUi"')
        r = c.post(f"/meetings/{m.pk}/recording/start/", {"mime": "audio/webm"})
        rid = r.json()["id"]
        for n in range(3):
            r = c.post(f"/meetings/{m.pk}/recording/{rid}/chunk/{n}/", data=b"xx" * 10,
                       content_type="audio/webm")
            self.assertTrue(r.json()["stored"])
        self.assertTrue(c.get(f"/meetings/{m.pk}/recording/").json()["recording"])
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/").status_code, 200)
        r = c.post(f"/meetings/{m.pk}/recording/{rid}/finish/", {"last_seq": "2"})
        self.assertEqual(r.json()["missing"], [])
        self.assertEqual(c.get(f"/meetings/{m.pk}/recording/{rid}/file/").status_code, 200)
        r = c.get(f"/meetings/{m.pk}/recording/{rid}/file/?play=1", headers={"Range": "bytes=2-4"})
        self.assertEqual((r.status_code, r["Content-Range"], r.content), (206, "bytes 2-4/60", b"xxx"))
        self.assertEqual(c.get(f"/meetings/{m.pk}/recording/{rid}/file/?play=1",
                               headers={"Range": "bytes=99-"}).status_code, 416)
        # someone invited but not running the meeting can't record or download the audio
        c2 = self.web(self.outsider_login)
        self.back()
        services.respond(m.attendees.first(), "accepted")
        self.assertIn(c2.post(f"/meetings/{m.pk}/recording/start/").status_code, (403, 404))
        self.back()
        self.closed(m)
        c = self.web()
        self.assertEqual(c.get(f"/meetings/{m.pk}/").status_code, 200)
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/?at=close").status_code, 200)
        self.assertContains(c.get(f"/meetings/{m.pk}/transcript/"), 'id="audio"')
        self.assertEqual(c.get(f"/meetings/{m.pk}/transcript.txt").status_code, 200)
        self.assertEqual(c.get(f"/meetings/{m.pk}/transcript.pdf").status_code, 200)
        r = c.get(f"/meetings/{m.pk}/minutes/")
        self.assertContains(r, "Save and Send for Review")
        self.assertEqual(c.get(f"/meetings/{m.pk}/minutes/1/pdf/").status_code, 200)
        self.back()
        key = minutes.current(m).content["sections"][0]["key"]
        c = self.web()
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "review", f"text:{key}": "Agreed."})
        self.back()
        v = minutes.current(m)
        self.assertEqual((v.status, v.content["sections"][0]["text"]), (MinutesVersion.REVIEW, "Agreed."))
        c = self.web(self.user2)                                    # Thandi, an attendee, comments
        self.assertContains(c.get(f"/meetings/{m.pk}/minutes/"), "Send Comment")
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "comment", "text": "Add the budget figure."})
        self.back()
        comment = v.comments.get()
        c = self.web()
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "decide", "comment": comment.pk, "decision": "rejected",
                                                    "answer": "It was not discussed."})
        key = v.content["sections"][0]["key"]
        self.assertContains(c.get(f"/meetings/{m.pk}/minutes/?edit={key}"), 'value="edit"')
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "edit", "section": key, "text": "Tidied in review."})
        self.back()
        v.refresh_from_db()
        self.assertEqual(minutes.section_text(v, key), "Tidied in review.")
        c = self.web()
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "approve"})
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "sign"})
        self.back()
        v.refresh_from_db()
        self.assertEqual(v.status, MinutesVersion.SIGNED)
        mail.outbox = []
        c = self.web()
        self.assertContains(c.get(f"/meetings/{m.pk}/minutes/"), "Send the Minutes")
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "send", "to": [self.thandi.pk, self.me.pk]})
        self.assertEqual(sorted(e.to[0] for e in mail.outbox), [self.me.email, self.thandi.email])

    def test_draft_minutes_are_only_for_the_people_running_the_meeting(self):
        m = self.closed()
        Meeting.objects.filter(pk=m.pk).update(secretary=None)
        c = self.web(self.user2)
        self.assertEqual(c.get(f"/meetings/{m.pk}/minutes/").status_code, 403)
        self.assertEqual(c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "save"}).status_code, 403)

    def test_accounts_stay_separate(self):
        m, rec = self.recorded()
        from django_tenants.utils import get_tenant_model, schema_context

        with schema_context("public"):
            other = get_tenant_model()(schema_name="rec_other", name="Other")
            other.save()
        try:
            connection.set_tenant(other)
            self.assertFalse(Recording.objects.exists())
            self.assertFalse(MinutesVersion.objects.exists())
        finally:
            connection.set_tenant(self.tenant)
            with schema_context("public"):
                other.delete(force_drop=True)
