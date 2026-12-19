"""Share certificates (Companies Act s51): what needs a certificate, two authorised signatories signing in the app,
numbering after paper certificates, the stored PDF and its content, cancelling on transfer with balance and buyer
certificates prepared, withdrawing, the public verification page, checking a PDF byte for byte, screens, permissions
and account separation."""
import io
from datetime import date

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from pypdf import PdfReader

from compliance import certificate_pdf, certificates
from compliance.models import DirectorEntry, Party, ShareCertificate, ShareTransaction
from compliance.test_registers import RegisterBase
from records.models import Document


class CertificateBase(RegisterBase):
    def setUp(self):
        super().setUp()
        self.johann.person = self.me
        self.johann.save()
        self.thandi_p.person = self.thandi
        self.thandi_p.save()
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        DirectorEntry.objects.create(company=self.company, party=self.thandi_p, appointed=date(2018, 1, 1),
                                     role=DirectorEntry.SECRETARY)

    def issued(self, holder, share_class=None, shares=None):
        share_class = share_class or self.ordinary
        row = next(r for r in certificates.outstanding(self.company)
                   if r["holder"] == holder and r["share_class"] == share_class)
        cert = certificates.prepare(self.company, holder=holder, share_class=share_class,
                                    shares=shares or row["shares"], signers=[self.me, self.thandi],
                                    restriction=certificates.DEFAULT_RESTRICTION, user=self.admin)
        certificates.sign(cert, self.me, ip="10.0.0.1")
        return certificates.sign(cert, self.thandi, ip="10.0.0.2")

    def text(self, doc):
        with doc.file.open("rb") as fh:
            return " ".join(p.extract_text() for p in PdfReader(io.BytesIO(fh.read())).pages)


class CertificateRules(CertificateBase):
    def test_signatories_are_directors_or_the_secretary_with_a_login(self):
        self.assertEqual({p for p, _ in certificates.signatories(self.company)}, {self.me, self.thandi})
        DirectorEntry.objects.create(company=self.company, party=self.sipho, appointed=date(2020, 1, 1))
        self.assertEqual(len(certificates.signatories(self.company)), 2)        # Sipho has no login
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=200)
        for signers in ([self.me, self.me], [self.me, self.sam]):
            with self.assertRaises(ValidationError):
                certificates.prepare(self.company, holder=self.trust, share_class=self.ordinary, shares=200,
                                     signers=signers)

    def test_two_signatures_number_store_and_cover_the_holding(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        self.assertEqual([r["shares"] for r in certificates.outstanding(self.company)], [205])
        cert = certificates.prepare(self.company, holder=self.trust, share_class=self.ordinary, shares=205,
                                    signers=[self.me, self.thandi], restriction="As in the MOI.", user=self.admin)
        self.assertEqual(certificates.outstanding(self.company), [])          # a draft covers it
        with self.assertRaises(ValidationError):
            certificates.sign(cert, self.sam)                                   # not a chosen signatory
        certificates.sign(cert, self.me, ip="10.0.0.1")
        cert.refresh_from_db()
        self.assertEqual((cert.status, cert.number), (ShareCertificate.DRAFT, None))
        with self.assertRaises(ValidationError):
            certificates.sign(cert, self.me)                                    # once each
        certificates.sign(cert, self.thandi, ip="10.0.0.2")
        cert.refresh_from_db()
        self.assertEqual((cert.status, cert.number), (ShareCertificate.ISSUED, 1))
        self.assertTrue(cert.document.intact())
        text = self.text(cert.document)
        for words in ("SIMPOLOGY (PTY) LTD", "Kruger Family Trust", "two hundred and five (205)", "Ordinary shares",
                      "Restriction on transfer: As in the MOI.", "Johann Kruger", "Thandi Mokoena", "No. 0001",
                      "Company secretary", cert.code_display):
            self.assertIn(words, text)
        self.assertEqual(ShareTransaction.objects.get(to_party=self.trust).certificate, "0001")   # on the register

    def test_numbers_follow_paper_certificates(self):
        registers_tx = self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=100)
        ShareTransaction.objects.filter(pk=registers_tx.pk).update(certificate="SC 12")
        self.tx(date(2016, 3, 3), ShareTransaction.ISSUE, to=self.phoenix, shares=50)
        self.assertEqual(self.issued(self.phoenix).number, 13)

    def test_a_transfer_cancels_and_prepares_the_buyer_and_the_balance(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        first = self.issued(self.trust)
        mail.outbox = []
        self.tx(date(2026, 12, 1), ShareTransaction.TRANSFER, frm=self.trust, to=self.phoenix, shares=55)
        first.refresh_from_db()
        self.assertEqual(first.status, ShareCertificate.CANCELLED)
        self.assertIn("Transferred: 55 Ordinary shares on 1 Dec 2026 to Phoenix", first.cancelled_reason)
        self.assertEqual(first.document.version, 2)                            # cancelled copy, original kept
        self.assertIn("CANCELLED", self.text(first.document))
        self.assertFalse(Document.objects.get(pk=first.document.replaces_id).current)
        drafts = {c.holder: c.shares for c in ShareCertificate.objects.filter(status=ShareCertificate.DRAFT)}
        self.assertEqual(drafts, {self.trust: 150, self.phoenix: 55})        # balance and buyer
        self.assertEqual(certificates.outstanding(self.company), [])
        for cert in ShareCertificate.objects.filter(status=ShareCertificate.DRAFT):
            certificates.sign(cert, self.me)
            certificates.sign(cert, self.thandi)
        self.assertEqual(sorted(ShareCertificate.objects.filter(status="issued").values_list("number", flat=True)),
                         [2, 3])

    def test_a_buy_back_withdraws_a_draft_and_a_signature_rechecks_the_holding(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=100)
        cert = certificates.prepare(self.company, holder=self.trust, share_class=self.ordinary, shares=100,
                                    signers=[self.me, self.thandi])
        self.tx(date(2026, 1, 1), ShareTransaction.CANCEL, frm=self.trust, shares=100)
        cert.refresh_from_db()
        self.assertEqual(cert.status, ShareCertificate.WITHDRAWN)
        with self.assertRaises(ValidationError):
            certificates.sign(cert, self.me)
        with self.assertRaises(ValidationError):
            certificates.withdraw(cert)                                         # already withdrawn

    def test_a_signatory_who_left_the_board_cannot_sign(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=100)
        cert = certificates.prepare(self.company, holder=self.trust, share_class=self.ordinary, shares=100,
                                    signers=[self.me, self.thandi])
        DirectorEntry.objects.filter(party=self.thandi_p).update(ceased=date(2020, 1, 1))
        with self.assertRaises(ValidationError):
            certificates.sign(cert, self.thandi)

    def test_amounts_in_words(self):
        self.assertEqual(certificate_pdf.in_words(205), "two hundred and five")
        self.assertEqual(certificate_pdf.in_words(1000), "one thousand")
        self.assertEqual(certificate_pdf.in_words(1_250_042), "one million two hundred and fifty thousand and forty-two")


class CertificateScreens(CertificateBase):
    def test_prepare_sign_and_check(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        c = self.web()
        page = c.get("/compliance/registers/certificates/")
        self.assertContains(page, "Prepare Certificate")
        url = f"/compliance/registers/certificates/new/?holder={self.trust.pk}&class={self.ordinary.pk}"
        self.assertEqual(c.get(url).status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            resp = c.post(url, {"shares": "205", "signatory_1": self.me.pk, "signatory_2": self.thandi.pk,
                                "restriction": "As in the MOI."})
        self.back()
        cert = ShareCertificate.objects.get()
        self.assertRedirects(resp, f"/compliance/registers/certificates/{cert.pk}/", fetch_redirect_response=False)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["johann@simpology.test", "thandi@simpology.test"])
        c = self.web()
        self.assertEqual(c.get(f"/compliance/registers/certificates/{cert.pk}/pdf/")["Content-Type"],
                         "application/pdf")                                     # specimen
        c.post(f"/compliance/registers/certificates/{cert.pk}/", {"action": "sign"})
        c2 = self.web(self.user2)
        c2.post(f"/compliance/registers/certificates/{cert.pk}/", {"action": "sign"})
        self.back()
        cert.refresh_from_db()
        self.assertEqual(cert.status, ShareCertificate.ISSUED)
        with cert.document.file.open("rb") as fh:
            stored = fh.read()
        c = self.web()
        self.assertContains(c.get(f"/compliance/registers/certificates/{cert.pk}/"), "Issued")
        page = c.post("/compliance/registers/certificates/check/",
                      {"file": SimpleUploadedFile("c.pdf", stored, content_type="application/pdf")})
        self.assertContains(page, "Valid")
        page = c.post("/compliance/registers/certificates/check/",
                      {"file": SimpleUploadedFile("c.pdf", stored + b"%", content_type="application/pdf")})
        self.assertContains(page, "not a certificate stored here")
        self.assertContains(c.post("/compliance/registers/certificates/check/", {"code": cert.code_display}), "Valid")

    def test_only_the_chosen_signatories_sign_and_preparing_needs_permission(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=10)
        cert = certificates.prepare(self.company, holder=self.trust, share_class=self.ordinary, shares=10,
                                    signers=[self.me, self.thandi])
        c = self.web(self.outsider_login)
        self.assertEqual(c.post(f"/compliance/registers/certificates/{cert.pk}/", {"action": "sign"}).status_code, 403)
        self.back()
        from access.models import UserGroup

        UserGroup.objects.get(name="Everyone").members.remove(self.outsider_login)
        UserGroup.objects.get(name="Read Only").members.add(self.outsider_login)
        c = self.web(self.outsider_login)
        url = f"/compliance/registers/certificates/new/?holder={self.trust.pk}&class={self.ordinary.pk}"
        self.assertEqual(c.get(url).status_code, 403)

    def test_public_verification(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        cert = self.issued(self.trust)
        schema = self.tenant.schema_name
        connection.set_schema_to_public()
        from django.test import Client

        anon = Client()
        page = anon.get(f"/verify/{schema}/{cert.code}/")
        self.assertContains(page, "Valid")
        self.assertContains(page, "Kruger Family Trust")
        self.assertNotContains(page, "7001015000080")
        self.assertEqual(anon.get(f"/verify/{schema}/{cert.code_display.lower()}/").status_code, 200)
        self.assertEqual(anon.get(f"/verify/{schema}/WRONGCODE/").status_code, 404)
        self.assertEqual(anon.get(f"/verify/public/{cert.code}/").status_code, 404)
        self.back()
        self.tx(date(2026, 12, 1), ShareTransaction.TRANSFER, frm=self.trust, to=self.phoenix, shares=5)
        connection.set_schema_to_public()
        self.assertContains(anon.get(f"/verify/{schema}/{cert.code}/"), "Cancelled")
        self.back()

    def test_accounts_are_separate(self):
        from django.test import Client
        from django_tenants.utils import get_tenant_model, schema_context

        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        cert = self.issued(self.trust)
        with schema_context("public"):
            other = get_tenant_model()(schema_name="cert_other", name="Other")
            other.save()
        try:
            connection.set_tenant(other)
            self.assertIsNone(certificates.find(cert.code))
            self.assertFalse(ShareCertificate.objects.exists())
            connection.set_schema_to_public()
            self.assertEqual(Client().get(f"/verify/cert_other/{cert.code}/").status_code, 404)
        finally:
            connection.set_tenant(self.tenant)
            with schema_context("public"):
                other.delete(force_drop=True)
            self.back()


class ApprovalTests(CertificateBase):
    """Every issue and transfer is approved by a resolution: pending (not on the register, but reserving its shares)
    until it is signed, void once it fails or is withdrawn."""

    def resolution(self, title="Approve"):
        from cadence.models import Resolution

        return Resolution.objects.create(company=self.company, meeting_type=self.board_type, title=title,
                                         wording="RESOLVED THAT ...", status=Resolution.CIRCULATING)

    def test_pending_until_signed_then_certificates_follow(self):
        from cadence.models import Resolution
        from compliance import registers

        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        first = self.issued(self.trust)
        res = self.resolution()
        t = registers.record(ShareTransaction(company=self.company, share_class=self.ordinary, date=date(2026, 12, 1),
                                              kind=ShareTransaction.TRANSFER, from_party=self.trust,
                                              to_party=self.phoenix, shares=55, resolution=res))
        self.assertTrue(t.pending)
        self.assertEqual(registers.holdings(self.company, date(2027, 1, 1)), {(self.trust.pk, self.ordinary.pk): 205})
        self.assertEqual(list(registers.pending_transactions(self.company)), [t])
        first.refresh_from_db()
        self.assertEqual(first.status, ShareCertificate.ISSUED)               # nothing happens yet
        with self.assertRaises(ValidationError):                                # the 55 are reserved
            self.tx(date(2026, 12, 2), ShareTransaction.TRANSFER, frm=self.trust, to=self.sipho, shares=151)
        res.status, res.number = Resolution.SIGNED, "RES-2026-001"
        res.save()
        first.refresh_from_db()
        self.assertEqual(first.status, ShareCertificate.CANCELLED)
        self.assertEqual(registers.holdings(self.company, date(2027, 1, 1))[(self.phoenix.pk, self.ordinary.pk)], 55)
        drafts = {c.holder: c.shares for c in ShareCertificate.objects.filter(status=ShareCertificate.DRAFT)}
        self.assertEqual(drafts, {self.trust: 150, self.phoenix: 55})
        res.save()                                                              # saved again: nothing twice
        self.assertEqual(ShareCertificate.objects.filter(status=ShareCertificate.DRAFT).count(), 2)

    def test_authorised_shares_count_pending_issues_and_a_failed_resolution_voids(self):
        from cadence.models import Resolution
        from compliance import registers

        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)       # Simpology: 205 of 1000
        res = self.resolution("Issue 795")
        registers.record(ShareTransaction(company=self.company, share_class=self.ordinary, date=date(2026, 12, 1),
                                          kind=ShareTransaction.ISSUE, to_party=self.phoenix, shares=795,
                                          resolution=res))
        self.assertEqual(registers.issued(self.company, date(2027, 1, 1), self.ordinary), 205)
        with self.assertRaises(ValidationError):
            self.tx(date(2026, 12, 2), ShareTransaction.ISSUE, to=self.sipho, shares=1)
        Resolution.objects.filter(pk=res.pk).update(status=Resolution.WITHDRAWN)
        self.tx(date(2026, 12, 2), ShareTransaction.ISSUE, to=self.sipho, shares=1)        # room again
        self.assertEqual(list(registers.pending_transactions(self.company)), [])

    def test_the_screen_asks_for_a_resolution_or_drafts_one(self):
        from cadence.models import Resolution

        c = self.web()
        post = {"form": "tx", "t-kind": "issue", "t-date": "2026-12-01", "t-share_class": self.ordinary.pk,
                "t-to_party": self.sipho.pk, "t-shares": "50", "t-consideration": "5000"}
        page = c.post("/compliance/registers/shares/", post)
        self.assertContains(page, "needs an approving resolution")
        c.post("/compliance/registers/shares/", {**post, "t-draft_resolution": "on"})
        self.back()
        t = ShareTransaction.objects.get()
        self.assertTrue(t.pending)
        self.assertEqual(t.resolution.title, "Issue of 50 Ordinary shares to Sipho Nkosi")
        self.assertIn("RESOLVED THAT the company issue 50 Ordinary shares to Sipho Nkosi for a consideration of "
                      "R5,000.00", t.resolution.wording)
        self.assertEqual(t.resolution.meeting_type, self.board_type)
        c = self.web()
        page = c.get("/compliance/registers/shares/")
        self.assertContains(page, "Waiting for a Resolution")
        self.back()
        self.assertEqual(Resolution.objects.count(), 1)

    def test_authorised_can_change_but_not_below_issued(self):
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.trust, shares=205)
        c = self.web()
        url = f"/compliance/registers/shares/classes/{self.ordinary.pk}/"
        self.assertEqual(c.get(url).status_code, 200)
        self.assertContains(c.post(url, {"name": "Ordinary shares", "authorised": "200", "voting": "on"}),
                            "can&#x27;t be less")
        c.post(url, {"name": "Ordinary shares", "authorised": "2000", "voting": "on"})
        self.back()
        self.ordinary.refresh_from_db()
        self.assertEqual(self.ordinary.authorised, 2000)


class PaperCertificateTests(CertificateBase):
    def test_reissuing_old_paper_certificates(self):
        from compliance import registers

        old = registers.record(ShareTransaction(company=self.company, share_class=self.ordinary, date=date(2015, 3, 3),
                                                kind=ShareTransaction.ISSUE, to_party=self.trust, shares=205,
                                                certificate="3", prior_record=True))
        row = certificates.outstanding(self.company)[0]
        self.assertEqual((row["shares"], row["paper"]), (205, ["3"]))
        c = self.web()
        url = f"/compliance/registers/certificates/new/?holder={self.trust.pk}&class={self.ordinary.pk}"
        self.assertContains(c.get(url), 'value="3"')                           # prefilled
        post = {"shares": "205", "signatory_1": self.me.pk, "signatory_2": self.thandi.pk, "replaces_paper": "3",
                "restriction": ""}
        self.assertContains(c.post(url, post), "needs an authorising resolution")
        c.post(url, {**post, "draft_resolution": "on",
                     "old_scan": SimpleUploadedFile("old.pdf", b"%PDF-1.4 scan", content_type="application/pdf")})
        self.back()
        cert = ShareCertificate.objects.get()
        self.assertEqual(cert.replaces_paper, "3")
        self.assertEqual(cert.resolution.title, "Replacement of share certificate No. 3 of Kruger Family Trust")
        self.assertEqual(Document.objects.filter(section="old certificate", attached_id=str(cert.pk)).count(), 1)
        self.assertEqual(mail.outbox, [])                                        # not yet: resolution unsigned
        with self.assertRaises(ValidationError):
            certificates.sign(cert, self.me)
        res = cert.resolution
        res.status, res.number = "signed", "RES-2026-002"
        with self.captureOnCommitCallbacks(execute=True):
            res.save()
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["johann@simpology.test", "thandi@simpology.test"])
        cert.refresh_from_db()
        certificates.sign(cert, self.me)
        certificates.sign(cert, self.thandi)
        cert.refresh_from_db()
        self.assertEqual(cert.number, 4)                                         # after the paper numbers
        self.assertIn("Replaces certificate No. 3, which is cancelled.", self.text(cert.document))
        old.refresh_from_db()
        self.assertEqual(old.certificate, "3")                                   # the register keeps the old number
        self.assertEqual(certificates.outstanding(self.company), [])
        c = self.web()
        self.assertContains(c.get(f"/compliance/registers/certificates/{cert.pk}/"), "Scan of the old certificate")
        self.back()
