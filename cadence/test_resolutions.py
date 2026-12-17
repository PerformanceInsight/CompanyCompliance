"""Resolutions: drafts from decisions, votes at a meeting, written resolutions, thresholds, the register."""
from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.exceptions import ValidationError
from django.utils import timezone

from cadence import minutes, resolutions, services
from cadence.models import Item, MeetingType, Resolution, ResolutionVote
from cadence.tests import Base
from records.models import Document


class ThresholdTests(Base):
    def res(self, route=Resolution.WRITTEN, kind=Resolution.ORDINARY, mtype=None):
        return resolutions.new(company=self.company, meeting_type=mtype or self.board_type, kind=kind,
                               title="Open a call account", route=route, person=self.me)

    def votes(self, res, *pairs):
        return [ResolutionVote(resolution=res, person=self.me, vote=v, weight=Decimal(w)) for v, w in pairs]

    def test_ordinary_is_more_than_special_is_at_least(self):
        r = self.res()
        self.assertEqual(r.rules["percent"], 50)          # ZA country pack
        half = self.votes(r, ("for", 1), ("for", 1), ("against", 1), ("", 1))
        self.assertFalse(resolutions.tally(r, half)["passes"])          # 2 of 4 is not more than 50%
        self.assertEqual(resolutions.tally(r, half)["needed"], 3)
        self.assertTrue(resolutions.tally(r, half + self.votes(r, ("for", 1)))["passes"])
        s = self.res(kind=Resolution.SPECIAL)
        self.assertEqual(s.rules["percent"], 75)
        self.assertTrue(resolutions.tally(s, self.votes(s, ("for", 3), ("against", 1)))["passes"])   # exactly 75%

    def test_meeting_counts_votes_cast_written_counts_everyone(self):
        m = self.res(route=Resolution.MEETING)
        w = self.res()
        pairs = (("for", 2), ("against", 1), ("abstain", 3))
        self.assertTrue(resolutions.tally(m, self.votes(m, *pairs))["passes"])     # 2 of 3 cast
        self.assertFalse(resolutions.tally(w, self.votes(w, *pairs))["passes"])    # 2 of 6 signatories

    def test_voting_rights_weigh_the_votes(self):
        shareholders = MeetingType.objects.get(company=self.company, name="Shareholders")
        r = self.res(mtype=shareholders)
        self.assertEqual(r.rules["vote_basis"], MeetingType.VOTING_RIGHTS)
        self.assertTrue(resolutions.tally(r, self.votes(r, ("for", 600), ("against", 300), ("", 100)))["passes"])
        resolutions.set_signatories(r, [self.me, self.thandi], {self.me.pk: "600", self.thandi.pk: "400"})
        self.assertEqual(sorted(v.weight for v in resolutions.signatories(r)), [400, 600])
        with self.assertRaises(ValidationError):
            resolutions.set_signatories(r, [self.me], {self.me.pk: "-1"})


class WrittenTests(Base):
    def draft(self):
        r = resolutions.new(company=self.company, meeting_type=self.board_type, kind=Resolution.ORDINARY,
                            title="Open a call account for surplus funds", person=self.me)
        resolutions.set_signatories(r, list(self.board.members.all()))
        return r

    def test_circulate_sign_pass_issue(self):
        r = self.draft()
        self.assertTrue(r.wording.startswith("RESOLVED THAT open a call account"))
        self.assertEqual({v.person for v in resolutions.signatories(r)}, {self.me, self.thandi})   # Pieter: no login
        resolutions.circulate(r, self.me, account=self.tenant)
        self.assertEqual(r.status, Resolution.CIRCULATING)
        self.assertEqual(len(mail.outbox), 2)
        with self.assertRaises(ValidationError):
            resolutions.sign_written(r, self.sam, "for")                    # not a signatory
        r = resolutions.sign_written(r, self.me, "for", ip="10.0.0.1")
        self.assertEqual(r.status, Resolution.CIRCULATING)                  # 1 of 2 is not more than half
        with self.assertRaises(ValidationError):
            resolutions.sign_written(r, self.me, "against")                 # signed once, for good
        r = resolutions.sign_written(r, self.thandi, "for", account=self.tenant)
        self.assertEqual(r.status, Resolution.PASSED)
        r = resolutions.issue(r, self.me, user=self.admin)
        self.assertEqual((r.status, r.number), (Resolution.SIGNED, f"RES-{timezone.now().year}-001"))
        self.assertTrue(Document.objects.get(pk=r.pdf_id).file.read().startswith(b"%PDF"))
        with self.assertRaises(ValidationError):
            resolutions.edit(r, title="x", wording="y", kind=Resolution.ORDINARY)

    def test_deadline_lapses_or_issues_and_recirculates(self):
        r = self.draft()
        resolutions.circulate(r, self.me, timezone.now() + timedelta(days=1))
        mail.outbox = []
        resolutions.daily(self.tenant)                                       # within two days: reminder
        self.assertEqual(len(mail.outbox), 2)
        resolutions.daily(self.tenant, now=timezone.now() + timedelta(days=2))
        r.refresh_from_db()
        self.assertEqual(r.status, Resolution.LAPSED)
        resolutions.set_signatories(r, [self.me])
        resolutions.circulate(r, self.me)
        self.assertEqual(r.circulation, 2)
        r = resolutions.sign_written(r, self.me, "for")
        self.assertEqual(r.status, Resolution.PASSED)
        resolutions.daily(self.tenant, now=timezone.now() + timedelta(days=30))
        r.refresh_from_db()
        self.assertEqual(r.status, Resolution.SIGNED)                       # issued by itself at the deadline

    def test_numbers_follow_signing_order_per_company(self):
        year = timezone.now().year
        a, b = self.draft(), self.draft()
        for r in (b, a):
            resolutions.set_signatories(r, [self.me])
            resolutions.circulate(r, self.me)
            resolutions.issue(resolutions.sign_written(r, self.me, "for"))
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((b.number, a.number), (f"RES-{year}-001", f"RES-{year}-002"))

    def test_signed_written_resolution_is_noted_at_the_next_board_meeting(self):
        r = self.draft()
        resolutions.set_signatories(r, [self.me])
        resolutions.circulate(r, self.me)
        resolutions.issue(resolutions.sign_written(r, self.me, "for"))
        m = self.meeting(mtype=self.board_type, start=timezone.now() + timedelta(days=3), title="Board – March")
        self.assertEqual(resolutions.noted_since(m), [Resolution.objects.get(pk=r.pk)])
        self.assertEqual(resolutions.noted_since(self.meeting()), [])        # EXCO is not the board

    def test_only_signatories_and_managers_see_it(self):
        r = self.draft()
        self.assertTrue(resolutions.can_see(self.user2, r))                 # Thandi signs
        self.assertFalse(resolutions.can_see(self.outsider_login, r))
        self.assertTrue(resolutions.can_manage(self.admin, r))
        self.assertFalse(resolutions.can_manage(self.user2, r))


class MeetingRouteTests(Base):
    def started(self, m=None, everyone="present"):
        m = m or self.sent()
        m.attendees.update(key=True)                    # the decision makers, so the meeting is quorate
        return super().started(m, everyone)

    def decision(self, m):
        return services.save_item(m, kind=Item.DECISION, title="Appoint new auditors", requires_resolution=True,
                                  user=self.admin)

    def test_decision_vote_sign_completes_the_decision(self):
        m = self.started()
        d = self.decision(m)
        r = d.resolutions.get()
        self.assertEqual((r.route, r.status, r.meeting), (Resolution.MEETING, Resolution.DRAFT, m))
        voters = resolutions.voters(m)
        self.assertNotIn(self.auditor, voters)
        votes = {p.pk: ("for", None) for p in voters}
        r = resolutions.record_votes(r, votes, self.me)
        self.assertEqual(r.status, Resolution.PASSED)
        with self.assertRaises(ValidationError):
            resolutions.sign(r, self.thandi)                                # only the chair
        r = resolutions.sign(r, self.me, ip="10.0.0.9", user=self.admin)
        d.refresh_from_db()
        self.assertEqual((r.status, d.status), (Resolution.SIGNED, Item.COMPLETED))
        self.assertIn("Appoint new auditors", minutes.build(m)["resolutions"][0]["title"])

    def test_amending_after_the_vote_means_voting_again_and_unticking_withdraws(self):
        m = self.started()
        d = self.decision(m)
        r = resolutions.record_votes(d.resolutions.get(), {p.pk: ("against", None) for p in resolutions.voters(m)})
        self.assertEqual(r.status, Resolution.FAILED)
        r = resolutions.edit(r, title=r.title, wording="RESOLVED THAT X Inc. are appointed.", kind=r.kind,
                             person=self.me)
        self.assertEqual((r.status, len(r.wording_versions)), (Resolution.DRAFT, 1))
        services.save_item(m, item=d, title=d.title, requires_resolution=False, user=self.admin)
        r.refresh_from_db()
        self.assertEqual(r.status, Resolution.WITHDRAWN)

    def test_votes_only_while_the_meeting_runs(self):
        m = self.started()
        d = self.decision(m)
        r = d.resolutions.get()
        services.defer_item(m, d)
        services.confirm_purpose(m)
        services.close(m)
        m.refresh_from_db()
        with self.assertRaises(ValidationError):
            resolutions.record_votes(r, {self.me.pk: ("for", None)})


class ScreenTests(Base):
    def test_register_new_written_and_sign_on_screen(self):
        c = self.web()
        self.assertContains(c.get("/meetings/resolutions/"), "New Written Resolution")
        r = c.post("/meetings/resolutions/new/", {"type": self.board_type.pk, "kind": "ordinary",
                                                  "title": "Open a call account"})
        self.back()
        res = Resolution.objects.get()
        self.assertRedirects(r, f"/meetings/resolutions/{res.pk}/", fetch_redirect_response=False)
        c = self.web()
        self.assertContains(c.get(f"/meetings/resolutions/{res.pk}/"), "Circulate for Signature")
        day = (timezone.localdate() + timedelta(days=5)).isoformat()
        c.post(f"/meetings/resolutions/{res.pk}/act/", {"act": "circulate", "deadline": day})
        c = self.web(self.user2)
        self.assertContains(c.get(f"/meetings/resolutions/{res.pk}/"), "Agree and Sign")
        c.post(f"/meetings/resolutions/{res.pk}/act/", {"act": "sign_written", "vote": "for"})
        c = self.web()
        c.post(f"/meetings/resolutions/{res.pk}/act/", {"act": "sign_written", "vote": "for"})
        c.post(f"/meetings/resolutions/{res.pk}/act/", {"act": "issue"})
        self.back()
        res.refresh_from_db()
        self.assertEqual(res.status, Resolution.SIGNED)
        c = self.web()
        self.assertContains(c.get("/meetings/resolutions/"), res.number)
        self.assertEqual(c.get(f"/meetings/resolutions/{res.pk}/pdf/").status_code, 302)     # the stored PDF
        c = self.web(self.outsider_login)
        self.assertEqual(c.get(f"/meetings/resolutions/{res.pk}/").status_code, 403)
