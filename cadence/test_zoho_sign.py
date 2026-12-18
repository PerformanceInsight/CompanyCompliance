"""Zoho Sign for minutes and resolutions: the request with its signature field on the app's signature page, advanced
(TrustFactory) only when the rule asks, one route at a time, signed / declined / cancelled results, written
resolutions (sign = agree, decline = disagree, signing in the app cancels the request), polling and the screens."""
import io
from datetime import timedelta
from unittest import mock

from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils import timezone

from cadence import calendars, minutes, resolutions, services, zoho_sign
from cadence.models import CalendarConnection, Item, MinutesVersion, Resolution, SignRequest
from cadence.test_minutes import Media
from org import rules


class FakeZohoSign:
    """Stands in for Zoho Sign's REST API (and the token refresh)."""

    def __init__(self):
        self.calls, self.status, self.n = [], {}, 0

    def token(self, method, url, **kw):
        return {"access_token": "at"}

    def __call__(self, method, url, token, form=None, files=None, raw=False):
        path = url.split("/api/v1", 1)[1]
        self.calls.append((method, path, form, files))
        if method == "POST" and path == "/requests":
            self.n += 1
            rid = f"R{self.n}"
            self.status[rid] = "inprogress"
            return {"requests": {"request_id": rid, "actions": [{"action_id": f"A{self.n}"}],
                                 "document_ids": [{"document_id": f"D{self.n}"}]}}
        rid = path.split("/")[2]
        if path.endswith("/submit"):
            return {"status": "success"}
        if path.endswith("/recall"):
            self.status[rid] = "recalled"
            return {"status": "success"}
        if path.endswith("/pdf"):
            return b"%PDF-1.4 signed"
        if path.endswith("/completioncertificate"):
            return b"%PDF-1.4 certificate"
        st = self.status[rid]
        actions = [{"action_status": st.upper(), "action_time": 1765000000000}]
        if st == "declined":
            actions[0]["decline_reason"] = "I want the bank named."
        return {"requests": {"request_id": rid, "request_status": st, "actions": actions}}

    def submitted(self):
        import json
        return [json.loads(f["data"])["requests"]["actions"][0] for m, p, f, _ in self.calls if p.endswith("/submit")]


class ZohoSignBase(Media):
    def setUp(self):
        super().setUp()
        over = override_settings(ZOHO_CLIENT_ID="cid", ZOHO_CLIENT_SECRET="secret", SIGN_CHECK_SECONDS=300)
        over.enable()
        self.addCleanup(over.disable)
        self.conn = CalendarConnection.objects.create(
            company=self.company, provider=CalendarConnection.ZOHO_SIGN, account_email="sec@x.test",
            token=calendars.encrypt("rt1"), accounts_server="https://accounts.zoho.com")
        self.fake = FakeZohoSign()
        for target, value in ((zoho_sign, self.fake), (calendars, self.fake.token)):
            p = mock.patch.object(target, "_http", value)
            p.start()
            self.addCleanup(p.stop)

    def approved(self):
        v = minutes.current(self.closed())
        minutes.send_for_review(v)
        minutes.approve(v, self.me)
        return v


class MinutesTests(ZohoSignBase):
    def test_sent_to_the_chair_signed_in_zoho_then_signed_here(self):
        v = self.approved()
        self.assertEqual(minutes.signature_rule(v.meeting), "electronic")           # ZA pack
        self.assertTrue(zoho_sign.available(self.company))
        req = zoho_sign.send_minutes(v, self.admin)
        self.assertEqual((req.signer, req.request_id, req.advanced), (self.me, "R1", False))
        action = self.fake.submitted()[0]
        self.assertNotIn("allowed_cloud_provider_ids", action)
        from pypdf import PdfReader
        pages = len(PdfReader(io.BytesIO(req.sent_pdf.file.read())).pages)
        self.assertEqual(action["fields"][0]["page_no"], pages - 1)                 # on the signature page
        with self.assertRaises(ValidationError):
            zoho_sign.send_minutes(v)                                               # one at a time
        with self.assertRaises(ValidationError):
            minutes.sign(v, self.me)                                                # one route at a time
        zoho_sign.check(req)
        v.refresh_from_db()
        self.assertEqual(v.status, MinutesVersion.APPROVED)                         # still waiting
        self.fake.status["R1"] = "completed"
        req = zoho_sign.check(req)
        v.refresh_from_db()
        self.assertEqual((req.status, req.applied), (SignRequest.COMPLETED, True))
        self.assertEqual((v.status, v.sign_method, v.signed_by), (MinutesVersion.SIGNED, "zoho_sign", self.me))
        self.assertEqual(v.pdf_id, req.signed_pdf_id)
        self.assertTrue(req.certificate.file.read().startswith(b"%PDF"))

    def test_advanced_rule_asks_for_trustfactory(self):
        rules.set_value("signature_minutes", self.company, "advanced", self.admin)
        req = zoho_sign.send_minutes(self.approved())
        self.assertTrue(req.advanced)
        self.assertEqual(self.fake.submitted()[0]["allowed_cloud_provider_ids"], [zoho_sign.TRUSTFACTORY])

    def test_declined_or_cancelled_leaves_the_minutes_approved(self):
        v = self.approved()
        req = zoho_sign.send_minutes(v)
        self.fake.status["R1"] = "declined"
        req = zoho_sign.check(req)
        self.assertEqual((req.status, req.reason), (SignRequest.DECLINED, "I want the bank named."))
        v.refresh_from_db()
        self.assertEqual(v.status, MinutesVersion.APPROVED)
        req2 = zoho_sign.send_minutes(v)                                            # a new request may go
        zoho_sign.cancel(req2, "Chair signs in the room")
        self.assertEqual(self.fake.status["R2"], "recalled")
        minutes.sign(v, self.me, ip="10.0.0.1")                                     # in the app after all
        v.refresh_from_db()
        self.assertEqual(v.sign_method, "in_app")

    def test_poll_waits_between_checks_and_needs_the_app_keys(self):
        req = zoho_sign.send_minutes(self.approved())
        self.assertEqual(zoho_sign.poll()["checked"], 1)
        self.assertEqual(zoho_sign.poll()["checked"], 0)                            # checked a moment ago
        SignRequest.objects.filter(pk=req.pk).update(checked_at=timezone.now() - timedelta(minutes=6))
        self.fake.status["R1"] = "completed"
        self.assertEqual(zoho_sign.poll()["finished"], 1)
        with override_settings(ZOHO_CLIENT_ID=""):
            self.assertEqual(zoho_sign.poll(force=True)["checked"], 0)

    def test_signer_needs_an_email_and_no_connection_means_in_app(self):
        v = self.approved()
        self.me.email = ""
        self.me.save()
        with self.assertRaises(ValidationError):
            zoho_sign.send_minutes(v)
        self.conn.delete()
        self.assertFalse(zoho_sign.available(self.company))

    def test_minutes_screen_sends_and_checks(self):
        v = self.approved()
        m = v.meeting
        c = self.web()
        self.assertContains(c.get(f"/meetings/{m.pk}/minutes/"), "Send to Zoho Sign")
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "zoho_send"})
        self.back()
        self.assertEqual(v.sign_requests.count(), 1)
        self.fake.status["R1"] = "completed"
        c = self.web()
        c.post(f"/meetings/{m.pk}/minutes/1/act/", {"act": "zoho_check"})
        self.back()
        v.refresh_from_db()
        self.assertEqual((v.status, v.sign_method), (MinutesVersion.SIGNED, "zoho_sign"))
        c = self.web()
        self.assertContains(c.get(f"/meetings/{m.pk}/minutes/"), "Certificate")


class ResolutionTests(ZohoSignBase):
    def test_meeting_resolution_signed_by_the_chair_in_zoho(self):
        m = self.sent()
        m.attendees.update(key=True)                    # the decision makers, so the meeting is quorate
        m = self.started(m)
        d = services.save_item(m, kind=Item.DECISION, title="Appoint new auditors", requires_resolution=True,
                               user=self.admin)
        r = resolutions.record_votes(d.resolutions.get(), {p.pk: ("for", None) for p in resolutions.voters(m)})
        req = zoho_sign.send_resolution(r, self.admin)
        with self.assertRaises(ValidationError):
            resolutions.sign(r, self.me)
        self.fake.status[req.request_id] = "completed"
        zoho_sign.check(req)
        r.refresh_from_db()
        d.refresh_from_db()
        self.assertEqual((r.status, r.sign_method, d.status), (Resolution.SIGNED, "zoho_sign", Item.COMPLETED))
        self.assertTrue(r.number.startswith("RES-"))

    def written(self):
        r = resolutions.new(company=self.company, meeting_type=self.board_type, kind=Resolution.ORDINARY,
                            title="Open a call account", person=self.me)
        resolutions.set_signatories(r, list(self.board.members.all()))             # me and Thandi (with logins)
        resolutions.circulate(r, self.me, timezone.now() + timedelta(days=3), zoho=True)
        sent, problems = zoho_sign.send_written(r, self.admin)
        self.assertEqual((len(sent), problems), (2, []))
        return r, {q.signer: q for q in sent}

    def test_written_sign_is_agree_decline_is_disagree(self):
        r, reqs = self.written()
        self.fake.status[reqs[self.me].request_id] = "completed"
        self.fake.status[reqs[self.thandi].request_id] = "declined"
        zoho_sign.poll(self.tenant, force=True)
        r.refresh_from_db()
        votes = {v.person: v.vote for v in resolutions.current_votes(r)}
        self.assertEqual(votes, {self.me: "for", self.thandi: "against"})
        self.assertEqual(r.status, Resolution.CIRCULATING)                          # 1 of 2: not more than half
        self.assertIn(b"%PDF", resolutions.resolution_pdf(r)[:10])
        page = self.web().get(f"/meetings/resolutions/{r.pk}/")
        self.assertContains(page, "Zoho Sign: declined (I want the bank named.)")

    def test_signing_in_the_app_cancels_the_request_and_issue_cancels_the_rest(self):
        r, reqs = self.written()
        resolutions.sign_written(r, self.thandi, "for", ip="10.0.0.2")
        reqs[self.thandi].refresh_from_db()
        self.assertEqual(reqs[self.thandi].status, SignRequest.RECALLED)
        self.fake.status[reqs[self.me].request_id] = "completed"
        zoho_sign.check(reqs[self.me])
        r.refresh_from_db()
        self.assertEqual(r.status, Resolution.PASSED)
        r = resolutions.issue(r, self.me)
        self.assertEqual(r.status, Resolution.SIGNED)
        self.assertFalse(zoho_sign.open_requests(r).exists())

    def test_lapse_cancels_open_requests(self):
        r, reqs = self.written()
        resolutions.daily(self.tenant, now=timezone.now() + timedelta(days=4))
        r.refresh_from_db()
        self.assertEqual(r.status, Resolution.LAPSED)
        self.assertEqual({q.status for q in r.sign_requests.all()}, {SignRequest.RECALLED})


class ConnectTests(ZohoSignBase):
    def test_zoho_sign_uses_the_zoho_redirect_and_its_own_scopes(self):
        self.assertEqual(calendars.redirect_uri("zoho_sign"), calendars.redirect_uri("zoho"))
        url = calendars.oauth_url("zoho_sign", "state")
        self.assertIn("ZohoSign.documents.ALL", url)
        self.assertNotIn("ZohoCalendar", url)
        c = self.web()
        self.assertContains(c.get("/admin/integrations/"), "Zoho Sign")
