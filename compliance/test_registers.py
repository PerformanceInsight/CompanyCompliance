"""Registers, ownership, reports and packs: directors as at a date and pending a resolution, securities (holdings,
no negative holdings, authorised limit), effective ownership through trusts and companies, beneficial owners at the
threshold, register reports as evidence, packs (combined PDF and zip), screens, the restricted ID numbers and
account separation."""
import io
import zipfile
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection
from django.utils import timezone
from django_tenants.utils import get_tenant_model, schema_context
from pypdf import PdfReader

from access.models import UserGroup
from cadence.models import Resolution
from compliance import packs, registers, reports, services
from compliance.models import (DirectorEntry, Evidence, OwnershipLink, Pack, Party, Requirement, ShareClass,
                               ShareTransaction)
from compliance.tests import ComplianceBase
from org import rules


class RegisterBase(ComplianceBase):
    def setUp(self):
        super().setUp()
        self.johann = Party.objects.create(name="Johann Kruger", id_number="7001015000080")
        self.thandi_p = Party.objects.create(name="Thandi Mokoena")
        self.lerato = Party.objects.create(name="Lerato Dlamini")
        self.sipho = Party.objects.create(name="Sipho Nkosi")
        self.trust = Party.objects.create(kind=Party.TRUST, name="Kruger Family Trust")
        self.phoenix = Party.objects.create(kind=Party.COMPANY, name="Phoenix Ventures (Pty) Ltd")
        self.ordinary = ShareClass.objects.create(company=self.company, name="Ordinary shares", authorised=1000)

    def tx(self, day, kind, to=None, frm=None, shares=100, share_class=None):
        return registers.record(ShareTransaction(company=self.company, share_class=share_class or self.ordinary,
                                                 date=day, kind=kind, to_party=to, from_party=frm, shares=shares))

    def shareholding(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=750)
        self.tx(date(2018, 7, 1), ShareTransaction.ISSUE, to=self.thandi_p, shares=250)
        self.tx(date(2022, 2, 1), ShareTransaction.TRANSFER, frm=self.trust, to=self.phoenix, shares=150)
        OwnershipLink.objects.create(owner=self.johann, owned=self.trust, percent=100, basis="Beneficiary",
                                     valid_from=date(2014, 1, 1))
        OwnershipLink.objects.create(owner=self.lerato, owned=self.phoenix, percent=70, valid_from=date(2020, 1, 1))
        OwnershipLink.objects.create(owner=self.sipho, owned=self.phoenix, percent=30, valid_from=date(2020, 1, 1))


class DirectorTests(RegisterBase):
    def test_as_at_any_date_and_pending_a_resolution(self):
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        DirectorEntry.objects.create(company=self.company, party=self.sipho, appointed=date(2019, 1, 1),
                                     ceased=date(2024, 6, 30))
        res = Resolution.objects.create(company=self.company, meeting_type=self.board_type, title="Appoint Lerato",
                                        wording="RESOLVED THAT ...", status=Resolution.CIRCULATING)
        DirectorEntry.objects.create(company=self.company, party=self.lerato, appointed=date(2026, 12, 1),
                                     resolution=res)
        names = lambda at: [e.party.name for e in registers.directors(self.company, at)[0]]   # noqa: E731
        self.assertEqual(names(date(2020, 1, 1)), ["Johann Kruger", "Sipho Nkosi"])
        self.assertEqual(names(date(2024, 6, 30)), ["Johann Kruger"])                       # ceased that day
        current, pending = registers.directors(self.company, date(2026, 12, 17))
        self.assertEqual([e.party.name for e in pending], ["Lerato Dlamini"])
        Resolution.objects.filter(pk=res.pk).update(status=Resolution.SIGNED, number="RES-2026-001")
        self.assertIn("Lerato Dlamini", names(date(2026, 12, 17)))                           # live once signed

    def test_checks(self):
        with self.assertRaises(ValidationError):                       # directors are natural persons
            registers.check_director(DirectorEntry(company=self.company, party=self.trust, appointed=date(2020, 1, 1)))
        with self.assertRaises(ValidationError):
            registers.check_director(DirectorEntry(company=self.company, party=self.johann, appointed=date(2020, 1, 1),
                                                   ceased=date(2019, 1, 1)))
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        with self.assertRaises(ValidationError):                       # already a director then
            registers.check_director(DirectorEntry(company=self.company, party=self.johann, appointed=date(2020, 1, 1)))


class SecuritiesTests(RegisterBase):
    def test_holdings_as_at_and_percentages(self):
        self.shareholding()
        rows = {r["party"].name: r for r in registers.holders(self.company, date(2026, 1, 1))}
        self.assertEqual(rows["Kruger Family Trust"]["shares"], 600)
        self.assertEqual(rows["Kruger Family Trust"]["percent"], Decimal(60))
        self.assertEqual(rows["Phoenix Ventures (Pty) Ltd"]["percent"], Decimal(15))
        self.assertEqual({r["party"].name for r in registers.holders(self.company, date(2016, 1, 1))},
                         {"Kruger Family Trust"})
        self.assertEqual(registers.issued(self.company, date(2026, 1, 1)), 1000)

    def test_no_negative_holdings_and_no_more_than_authorised(self):
        self.tx(date(2020, 1, 1), ShareTransaction.ISSUE, to=self.trust, shares=100)
        with self.assertRaises(ValidationError):
            self.tx(date(2021, 1, 1), ShareTransaction.TRANSFER, frm=self.trust, to=self.phoenix, shares=101)
        with self.assertRaises(ValidationError):                        # before the shares were issued
            self.tx(date(2019, 1, 1), ShareTransaction.TRANSFER, frm=self.trust, to=self.phoenix, shares=10)
        with self.assertRaises(ValidationError):
            self.tx(date(2021, 1, 1), ShareTransaction.ISSUE, to=self.phoenix, shares=901)
        self.tx(date(2021, 1, 1), ShareTransaction.CANCEL, frm=self.trust, shares=50)
        self.assertEqual(registers.issued(self.company, date(2022, 1, 1)), 50)
        with self.assertRaises(ValidationError):                        # transfer needs both parties
            self.tx(date(2021, 1, 1), ShareTransaction.TRANSFER, to=self.phoenix)

    def test_non_voting_shares_dont_count_for_ownership(self):
        prefs = ShareClass.objects.create(company=self.company, name="Preference shares", voting=False)
        self.tx(date(2020, 1, 1), ShareTransaction.ISSUE, to=self.thandi_p, shares=100)
        self.tx(date(2020, 1, 1), ShareTransaction.ISSUE, to=self.lerato, shares=900, share_class=prefs)
        owners = dict(registers.effective_owners(self.company, date(2021, 1, 1)))
        self.assertEqual(owners, {self.thandi_p: Decimal(100)})


class OwnershipTests(RegisterBase):
    def test_effective_ownership_through_trusts_and_companies(self):
        self.shareholding()
        at = date(2026, 12, 17)
        owners = dict(registers.effective_owners(self.company, at))
        self.assertEqual(owners[self.johann], Decimal(60))
        self.assertEqual(owners[self.thandi_p], Decimal(25))
        self.assertEqual(owners[self.lerato], Decimal("10.5"))
        self.assertEqual(owners[self.sipho], Decimal("4.5"))
        bo = registers.beneficial_owners(self.company, at)
        self.assertEqual([p.name for p, _, _ in bo], ["Johann Kruger", "Thandi Mokoena", "Lerato Dlamini"])
        self.assertEqual(bo[0][2], ["100% of Kruger Family Trust, which holds 60% of Simpology (Pty) Ltd"])
        rules.set_value("beneficial_ownership_percent", self.company, "25")
        self.assertEqual(len(registers.beneficial_owners(self.company, at)), 2)

    def test_paths_add_up_and_loops_stop(self):
        self.tx(date(2020, 1, 1), ShareTransaction.ISSUE, to=self.trust, shares=500)
        self.tx(date(2020, 1, 1), ShareTransaction.ISSUE, to=self.johann, shares=500)
        OwnershipLink.objects.create(owner=self.johann, owned=self.trust, percent=50, valid_from=date(2020, 1, 1))
        OwnershipLink.objects.create(owner=self.phoenix, owned=self.trust, percent=50, valid_from=date(2020, 1, 1))
        OwnershipLink.objects.create(owner=self.trust, owned=self.phoenix, percent=100, valid_from=date(2020, 1, 1))
        owners = dict(registers.effective_owners(self.company, date(2021, 1, 1)))
        self.assertEqual(owners[self.johann], Decimal(75))             # 50% direct + 50% of the trust's 50%

    def test_links_are_dated_and_checked(self):
        self.shareholding()
        OwnershipLink.objects.filter(owner=self.lerato).update(valid_to=date(2025, 1, 1))
        self.assertNotIn(self.lerato, dict(registers.effective_owners(self.company, date(2026, 1, 1))))
        self.assertIn(self.lerato, dict(registers.effective_owners(self.company, date(2024, 1, 1))))
        own = registers.party_for_company(self.company)
        with self.assertRaises(ValidationError):                        # own companies use the register
            registers.check_link(OwnershipLink(owner=self.johann, owned=own, percent=10, valid_from=date(2020, 1, 1)))
        with self.assertRaises(ValidationError):
            registers.check_link(OwnershipLink(owner=self.johann, owned=self.trust, percent=120,
                                               valid_from=date(2020, 1, 1)))


class ReportTests(RegisterBase):
    def test_every_report_makes_a_pdf_and_ids_can_be_hidden(self):
        self.shareholding()
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        for key in reports.REPORTS:
            data = reports.pdf(key, self.company, date(2026, 12, 17))
            self.assertTrue(data.startswith(b"%PDF"), key)
        text = PdfReader(io.BytesIO(reports.pdf("directors", self.company, date(2026, 12, 17)))).pages[0].extract_text()
        self.assertIn("7001015000080", text)
        text = PdfReader(io.BytesIO(reports.pdf("directors", self.company, date(2026, 12, 17),
                                                can_see_details=False))).pages[0].extract_text()
        self.assertNotIn("7001015000080", text)

    def test_register_report_as_evidence(self):
        req = self.req("Directors Register Up to Date", frequency=Requirement.ONGOING, due=None,
                       evidence_kind=Requirement.REPORT, report="directors")
        self.assertEqual(services.status(req).status, services.MISSING)
        ev = reports.as_evidence(req, date(2026, 12, 17), self.thandi)
        self.assertEqual(ev.kind, Requirement.REPORT)
        self.assertEqual(services.status(req).status, services.COMPLIANT)
        with self.assertRaises(ValidationError):
            self.req("No report chosen", evidence_kind=Requirement.REPORT)


class PackTests(RegisterBase):
    def test_combined_pdf_with_contents_and_page_numbers(self):
        self.shareholding()
        req = self.req()
        services.add_evidence(req, self.thandi, document=self.doc(req))
        from records import documents
        from django.core.files.uploadedfile import SimpleUploadedFile

        word = documents.store(SimpleUploadedFile("letter.docx", b"PK..", content_type="application/msword"),
                               title="letter", node=self.company, attached_to=req)
        req2 = self.req("Other")
        services.add_evidence(req2, self.thandi, document=word)
        # as at today: the evidence was added today, and a pack only takes evidence added by its date
        pack = packs.make(self.company, kind=Pack.COMPLIANCE, title="Compliance pack 2026",
                          as_at=timezone.localdate(), period_from=date(2026, 1, 1),
                          sections=[k for k, _, _ in packs.SECTIONS])
        reader = PdfReader(pack.document.file.path)
        self.assertGreater(len(reader.pages), 8)
        self.assertIn("Contents", reader.pages[1].extract_text())
        last = reader.pages[-1].extract_text()
        self.assertIn(f"Page {len(reader.pages)} of {len(reader.pages)}", last)
        self.assertTrue(any("letter.docx" in n for n in pack.notes))          # not a PDF: named, left out

    def test_filing_pack_is_a_zip_and_can_run_again(self):
        self.shareholding()
        pack = packs.make(self.company, kind=Pack.FILING, title="CIPC 2026", as_at=date(2026, 12, 17),
                          period_from=date(2026, 1, 1), sections=packs.DEFAULTS[Pack.FILING], separate_files=True)
        names = zipfile.ZipFile(pack.document.file.path).namelist()
        self.assertEqual(len(names), 3)
        self.assertTrue(all(n.endswith(".pdf") for n in names))
        with self.assertRaises(ValueError):
            packs.make(self.company, kind=Pack.FILING, title="x", as_at=date(2026, 1, 1), period_from=date(2026, 2, 1),
                       sections=["directors"])
        c = self.web()
        page = c.get(f"/compliance/reports/?again={pack.pk}")
        self.assertContains(page, "CIPC 2026")


class ScreenTests(RegisterBase):
    def test_register_screens(self):
        self.shareholding()
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        c = self.web()
        for url in ["/compliance/registers/directors/", "/compliance/registers/directors/?history=1&at=2020-01-01",
                    "/compliance/registers/shares/", "/compliance/registers/beneficial-ownership/",
                    "/compliance/registers/organogram/", "/compliance/parties/", "/compliance/parties/new/",
                    "/compliance/reports/", "/compliance/reports/securities/pdf/?at=2026-01-01"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        page = c.get("/compliance/registers/beneficial-ownership/")
        self.assertContains(page, "60%")
        self.assertContains(page, "7001015000080")                           # Administrators see ID numbers
        c.post("/compliance/registers/directors/", {"party": self.lerato.pk, "role": "director",
                                                    "appointed": "2026-12-01"})
        c.post("/compliance/registers/shares/", {"form": "tx", "t-kind": "transfer", "t-date": "2026-12-01",
                                                 "t-share_class": self.ordinary.pk, "t-to_party": self.sipho.pk,
                                                 "t-from_party": self.thandi_p.pk, "t-shares": "10",
                                                 "t-prior_record": "on"})
        c.post("/compliance/reports/", {"kind": "compliance", "title": "Pack", "as_at": "2026-12-17",
                                        "period_from": "2026-01-01", "sections": ["directors", "status"]})
        self.back()
        self.assertTrue(DirectorEntry.objects.filter(party=self.lerato).exists())
        self.assertTrue(ShareTransaction.objects.filter(to_party=self.sipho).exists())
        self.assertTrue(Pack.objects.filter(title="Pack").exists())

    def test_id_numbers_are_restricted_and_changes_need_permissions(self):
        self.shareholding()
        c = self.web(self.user2)                                              # Everyone: Compliance User
        page = c.get("/compliance/registers/beneficial-ownership/")
        self.assertNotContains(page, "7001015000080")
        self.back()
        UserGroup.objects.get(name="Everyone").members.remove(self.user2)
        UserGroup.objects.get(name="Read Only").members.add(self.user2)
        c = self.web(self.user2)
        self.assertEqual(c.post("/compliance/registers/directors/", {"party": self.lerato.pk, "role": "director",
                                                                     "appointed": "2026-12-01"}).status_code, 403)
        self.assertEqual(c.post("/compliance/reports/", {"kind": "compliance"}).status_code, 403)

    def test_accounts_stay_separate(self):
        self.shareholding()
        with schema_context("public"):
            other = get_tenant_model()(schema_name="reg_other", name="Other")
            other.save()
        try:
            connection.set_tenant(other)
            self.assertFalse(Party.objects.exists())
            self.assertFalse(ShareTransaction.objects.exists())
            self.assertFalse(Evidence.objects.exists())
        finally:
            connection.set_tenant(self.tenant)
            with schema_context("public"):
                other.delete(force_drop=True)
