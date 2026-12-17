"""Mandates register: mandates and holders as at any day, pending until the resolution is signed, the checks, ending
a mandate, the report (reference numbers restricted), report as evidence, the pack section, the screens and
permissions."""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from pypdf import PdfReader

from cadence.models import Resolution
from compliance import packs, registers, reports
from compliance.models import Mandate, MandateHolder, Pack, Party, Requirement
from compliance.test_registers import RegisterBase
import io


class MandateBase(RegisterBase):
    def bank(self, **kw):
        kw.setdefault("name", "FNB business cheque account")
        kw.setdefault("granted", date(2020, 1, 1))
        m = Mandate(company=self.company, kind=Mandate.BANK, institution="FNB", reference="62001234567",
                    limit=Decimal("250000"), rule=Mandate.ANY_TWO, **kw)
        registers.check_mandate(m)
        m.save()
        return m

    def hold(self, m, party, added, removed=None, **kw):
        h = MandateHolder(mandate=m, party=party, added=added, removed=removed, **kw)
        registers.check_holder(h)
        h.save()
        return h


class MandateRuleTests(MandateBase):
    def test_as_at_any_day(self):
        m = self.bank()
        self.hold(m, self.johann, date(2020, 1, 1))
        self.hold(m, self.sipho, date(2020, 1, 1), removed=date(2024, 6, 30))
        self.hold(m, self.lerato, date(2024, 7, 1), group="B")
        names = lambda at: [h.party.name for h in registers.mandates(self.company, at)[0][0].current]  # noqa: E731
        self.assertEqual(names(date(2021, 1, 1)), ["Johann Kruger", "Sipho Nkosi"])
        self.assertEqual(names(date(2024, 6, 30)), ["Johann Kruger"])            # removed that day
        self.assertEqual(names(date(2025, 1, 1)), ["Johann Kruger", "Lerato Dlamini"])
        self.assertEqual(registers.mandates(self.company, date(2019, 12, 31)), ([], []))

    def test_pending_until_the_resolution_is_signed(self):
        res = Resolution.objects.create(company=self.company, meeting_type=self.board_type, title="New mandate",
                                        wording="RESOLVED THAT ...", status=Resolution.CIRCULATING)
        m = self.bank(granted=date(2026, 12, 1), resolution=res)
        in_force, pending = registers.mandates(self.company, date(2026, 12, 17))
        self.assertEqual((in_force, pending), ([], [m]))
        Resolution.objects.filter(pk=res.pk).update(status=Resolution.SIGNED, number="RES-2026-002")
        in_force, pending = registers.mandates(self.company, date(2026, 12, 17))
        self.assertEqual([x.pk for x in in_force], [m.pk])
        h = self.hold(m, self.thandi_p, date(2026, 12, 10), resolution=Resolution.objects.create(
            company=self.company, meeting_type=self.board_type, title="Add Thandi", wording="x",
            status=Resolution.CIRCULATING))
        in_force, _ = registers.mandates(self.company, date(2026, 12, 17))
        self.assertEqual((in_force[0].current, [x.pk for x in in_force[0].pending_holders]), ([], [h.pk]))

    def test_checks(self):
        m = self.bank()
        with self.assertRaises(ValidationError):            # holders are natural persons
            self.hold(m, self.trust, date(2021, 1, 1))
        with self.assertRaises(ValidationError):            # before the mandate is in force
            self.hold(m, self.johann, date(2019, 1, 1))
        self.hold(m, self.johann, date(2020, 1, 1))
        with self.assertRaises(ValidationError):            # already holds it then
            self.hold(m, self.johann, date(2022, 1, 1))
        with self.assertRaises(ValidationError):            # groups need a description
            registers.check_mandate(Mandate(company=self.company, name="x", granted=date(2020, 1, 1),
                                            rule=Mandate.GROUPS))
        m.granted = date(2021, 1, 1)
        with self.assertRaises(ValidationError):            # a holder is on it before then
            registers.check_mandate(m)

    def test_ending_a_mandate_ends_its_holders(self):
        m = self.bank()
        self.hold(m, self.johann, date(2020, 1, 1))
        registers.end_mandate(m, date(2025, 3, 31), "Account closed")
        self.assertEqual(m.holders.get().removed, date(2025, 3, 31))
        self.assertEqual(registers.mandates(self.company, date(2025, 3, 31)), ([], []))
        self.assertEqual(len(registers.mandates(self.company, date(2025, 3, 30))[0]), 1)
        with self.assertRaises(ValidationError):            # nobody added after it ended
            self.hold(m, self.lerato, date(2025, 4, 1))


class MandateReportTests(MandateBase):
    def text(self, data):
        return "".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)

    def test_report_restricts_the_reference(self):
        m = self.bank()
        self.hold(m, self.johann, date(2020, 1, 1), group="A")
        full = self.text(reports.pdf("mandates", self.company, date(2026, 12, 17)))
        self.assertIn("Mandates Register", full)
        self.assertIn("62001234567", full)
        self.assertIn("Johann Kruger", full)
        self.assertIn("R 250 000", full)
        hidden = self.text(reports.pdf("mandates", self.company, date(2026, 12, 17), can_see_details=False))
        self.assertNotIn("62001234567", hidden)

    def test_as_evidence_and_in_packs(self):
        self.bank()
        req = self.req("Mandates Register Up to Date", evidence_kind=Requirement.REPORT, report="mandates",
                       frequency=Requirement.ONGOING, due=None)
        ev = reports.as_evidence(req, date(2026, 12, 17), self.me, self.admin)
        self.assertTrue(ev.document.title.startswith("Mandates Register"))
        self.assertIn("mandates", packs.DEFAULTS[Pack.COMPLIANCE])
        pack = packs.make(self.company, kind=Pack.COMPLIANCE, title="Pack", as_at=date(2026, 12, 17),
                          period_from=date(2026, 1, 1), sections=["mandates"])
        self.assertIn("FNB business cheque account", "".join(
            p.extract_text() for p in PdfReader(pack.document.file.path).pages))


class MandateScreenTests(MandateBase):
    def test_screens(self):
        c = self.web()
        r = c.post("/compliance/registers/mandates/", {
            "kind": "bank", "name": "Nedbank savings", "institution": "Nedbank", "reference": "1009", "limit": "",
            "rule": "any_one", "rule_note": "", "granted": "2024-01-01", "notes": ""})
        self.assertEqual(r.status_code, 302)
        self.back()
        m = Mandate.objects.get(name="Nedbank savings")
        r = c.post(f"/compliance/registers/mandates/{m.pk}/", {
            "form": "holder", "party": self.johann.pk, "group": "", "capacity": "Director", "added": "2024-01-01",
            "removed": "", "notes": ""})
        self.assertEqual(r.status_code, 302)
        page = c.get("/compliance/registers/mandates/").content.decode()
        self.assertIn("Nedbank savings", page)
        self.assertIn("Johann Kruger", page)
        self.assertIn("1009", page)                                    # Administrators see the reference
        self.assertEqual(c.get(f"/compliance/registers/mandates/{m.pk}/").status_code, 200)
        self.assertEqual(c.get(f"/compliance/registers/mandates/{m.pk}/edit/").status_code, 200)
        self.back()
        h = MandateHolder.objects.get()
        self.assertEqual(c.get(f"/compliance/registers/mandates/holders/{h.pk}/").status_code, 200)
        r = c.post(f"/compliance/registers/mandates/{m.pk}/", {"form": "end", "revoked": "2026-06-30",
                                                               "reason": "Closed"})
        self.assertEqual(r.status_code, 302)
        self.back()
        m.refresh_from_db()
        self.assertEqual(m.revoked, date(2026, 6, 30))

    def test_reference_hidden_and_changes_need_permission(self):
        m = self.bank()
        c = self.web(self.user2)      # Everyone: Compliance User, no party details
        page = c.get("/compliance/registers/mandates/").content.decode()
        self.assertIn("FNB business cheque account", page)
        self.assertFalse("62001234567" in page)
        self.assertFalse("62001234567" in c.get(f"/compliance/registers/mandates/{m.pk}/").content.decode())
        r = c.get("/compliance/registers/mandates/")
        self.assertEqual(r.status_code, 200)
        c3 = self.web(self.outsider_login)
        self.back()
        from access.models import UserGroup
        UserGroup.objects.get(name="Everyone").members.remove(self.outsider_login)
        UserGroup.objects.get(name="Read Only").members.add(self.outsider_login)
        r = c3.post(f"/compliance/registers/mandates/{m.pk}/", {"form": "end", "revoked": "2026-06-30"})
        self.assertEqual(r.status_code, 403)
