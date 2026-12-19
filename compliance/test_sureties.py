"""Suretyship register: in force from signing until ended, the checks, ending one, the report (reference numbers
restricted) and pack section, files on a suretyship, the screens and permissions."""
import io
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from pypdf import PdfReader

from compliance import attachments, packs, registers, reports
from compliance.models import Pack, Suretyship
from compliance.test_attachments import pdf
from compliance.test_registers import RegisterBase


class SuretyBase(RegisterBase):
    def surety(self, **kw):
        kw.setdefault("surety", self.johann)
        kw.setdefault("creditor", "FNB")
        kw.setdefault("signed", date(2020, 1, 1))
        s = Suretyship(company=self.company, kind=Suretyship.LOAN, reference="FAC-778", **kw)
        registers.check_suretyship(s)
        s.save()
        return s


class SuretyRuleTests(SuretyBase):
    def test_in_force_as_at_and_ending(self):
        s = self.surety(limit=Decimal("500000"))
        self.surety(surety=self.lerato, creditor="Builders Warehouse", signed=date(2023, 5, 1))
        names = lambda at: [x.surety.name for x in registers.suretyships(self.company, at)]  # noqa: E731
        self.assertEqual(names(date(2019, 12, 31)), [])
        self.assertEqual(names(date(2024, 1, 1)), ["Johann Kruger", "Lerato Dlamini"])
        registers.end_suretyship(s, date(2025, 3, 31), Suretyship.RELEASED, "Facility repaid")
        self.assertEqual(names(date(2025, 3, 31)), ["Lerato Dlamini"])          # ended that day
        self.assertEqual(names(date(2025, 3, 30)), ["Johann Kruger", "Lerato Dlamini"])

    def test_checks(self):
        s = self.surety()
        with self.assertRaises(ValidationError):
            registers.end_suretyship(s, date(2019, 1, 1), Suretyship.CANCELLED)   # before signed
        with self.assertRaises(ValidationError):
            registers.end_suretyship(s, date(2021, 1, 1), "")                     # how it ended
        with self.assertRaises(ValidationError):
            registers.check_suretyship(Suretyship(company=self.company, surety=self.johann, creditor="X",
                                                  signed=date(2020, 1, 1), limit=Decimal("-1")))

    def test_report_and_pack(self):
        self.surety(limit=Decimal("500000"))
        self.surety(surety=self.lerato, creditor="Builders Warehouse")
        s = self.surety(surety=self.sipho, creditor="Old Bank")
        registers.end_suretyship(s, date(2022, 1, 1), Suretyship.RELEASED)
        attachments.add("surety", s, pdf("release.pdf"), doc_type="release_letter", title="Release by Old Bank")
        text = lambda details: "".join(p.extract_text() for p in PdfReader(io.BytesIO(  # noqa: E731
            reports.pdf("sureties", self.company, date.today(), can_see_details=details))).pages)
        shown = text(True)
        self.assertIn("Warehouse", shown)
        self.assertIn("Unlimited", shown)
        self.assertIn("FAC-778", shown)
        self.assertIn("Old Bank", shown)                                          # under Ended
        self.assertNotIn("FAC-778", text(False))
        pack = packs.make(self.company, kind=Pack.COMPLIANCE, title="Pack", as_at=date.today(),
                          period_from=date(2026, 1, 1), sections=["sureties"])
        self.assertIn("Suretyship Register", "".join(p.extract_text() for p in PdfReader(
            pack.document.file.path).pages))


class SuretyScreenTests(SuretyBase):
    def test_screens(self):
        c = self.web()
        r = c.post("/compliance/registers/suretyships/", {
            "surety": self.johann.pk, "creditor": "Absa", "kind": "loan", "description": "Overdraft",
            "reference": "ABS-1", "limit": "", "signed": "2024-01-01", "notes": ""})
        self.assertEqual(r.status_code, 302)
        self.back()
        s = Suretyship.objects.get(creditor="Absa")
        page = c.get("/compliance/registers/suretyships/").content.decode()
        self.assertIn("Absa", page)
        self.assertIn("ABS-1", page)
        self.back()
        r = c.post(f"/compliance/registers/files/surety/{s.pk}/", {"doc_type": "signed_suretyship", "file": pdf()})
        self.assertEqual(r.status_code, 302)
        self.back()
        self.assertIn("Signed suretyship", c.get(f"/compliance/registers/suretyships/{s.pk}/").content.decode())
        self.back()
        self.assertEqual(c.get(f"/compliance/registers/suretyships/{s.pk}/edit/").status_code, 200)
        self.back()
        r = c.post(f"/compliance/registers/suretyships/{s.pk}/", {"ended": "2026-06-30", "end_kind": "released",
                                                                  "reason": "Repaid"})
        self.assertEqual(r.status_code, 302)
        self.back()
        s.refresh_from_db()
        self.assertEqual((s.ended, s.end_kind), (date(2026, 6, 30), "released"))

    def test_reference_hidden_and_changes_need_permission(self):
        s = self.surety()
        c = self.web(self.user2)                     # Compliance User: no party details
        page = c.get("/compliance/registers/suretyships/").content.decode()
        self.assertIn("FNB", page)
        self.assertNotIn("FAC-778", page)
        self.assertNotIn("FAC-778", c.get(f"/compliance/registers/suretyships/{s.pk}/").content.decode())
        self.back()
        from access.models import UserGroup
        UserGroup.objects.get(name="Everyone").members.remove(self.user2)
        UserGroup.objects.get(name="Read Only").members.add(self.user2)
        c = self.web(self.user2)
        r = c.post(f"/compliance/registers/suretyships/{s.pk}/", {"ended": "2026-06-30", "end_kind": "released"})
        self.assertEqual(r.status_code, 403)
