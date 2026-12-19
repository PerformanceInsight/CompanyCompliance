"""Files on parties and mandates: document types, restricted files (ID copies) only for people who may see party
details, new versions keep the old file, the files show from every register the party is on, the register reports
list them and the compliance pack holds them (a pack with restricted files is restricted too)."""
from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from pypdf import PdfReader

from compliance import attachments, packs, reports
from compliance.models import DirectorEntry, Pack, ShareTransaction
from compliance.test_mandates import MandateBase
from records.models import Document


def pdf(name="file.pdf"):
    import io

    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, f"Attached {name}")
    c.save()
    return SimpleUploadedFile(name, buf.getvalue(), content_type="application/pdf")


class AttachmentRuleTests(MandateBase):
    def test_types_and_always_restricted(self):
        doc = attachments.add("party", self.johann, pdf("id.pdf"), doc_type="id_copy", title="", restricted=False)
        self.assertTrue(doc.restricted)                                  # ID copies always are
        self.assertEqual((doc.title, doc.doc_type, doc.section), ("ID or passport copy", "id_copy", "register"))
        consent = attachments.add("party", self.johann, pdf(), doc_type="consent", title="Consent ACME")
        self.assertFalse(consent.restricted)
        with self.assertRaises(ValueError):
            attachments.add("party", self.johann, pdf(), doc_type="signed_mandate")   # a mandate type
        with self.assertRaises(ValueError):
            attachments.add("party", self.johann, pdf(), doc_type="")
        m = self.bank()
        with self.assertRaises(ValueError):                              # a version of another record's file
            attachments.add("mandate", m, pdf(), doc_type="signed_mandate", replaces=consent)

    def test_new_version_keeps_the_old_file(self):
        m = self.bank()
        v1 = attachments.add("mandate", m, pdf("v1.pdf"), doc_type="signed_mandate")
        v2 = attachments.add("mandate", m, pdf("v2.pdf"), doc_type="signed_mandate", replaces=v1)
        self.assertEqual([d.pk for d in attachments.files(m)], [v2.pk])
        self.assertEqual(len(attachments.files(m, current_only=False)), 2)
        self.assertEqual(v2.version, 2)

    def test_reports_and_pack(self):
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        attachments.add("party", self.johann, pdf("id.pdf"), doc_type="id_copy")
        attachments.add("party", self.johann, pdf("consent.pdf"), doc_type="consent", title="Consent to act 2015")
        attachments.add("party", self.lerato, pdf(), doc_type="consent", title="Not a director")
        m = self.bank()
        self.hold(m, self.johann, date(2020, 1, 1))
        attachments.add("mandate", m, pdf("mandate.pdf"), doc_type="signed_mandate", title="FNB mandate signed")
        self.tx(date(2015, 3, 3), ShareTransaction.ISSUE, to=self.thandi_p, shares=100)
        attachments.add("party", self.thandi_p, pdf(), doc_type="transfer_form", title="CM42 Thandi")
        today = date.today()
        titles = lambda key, details=True: [d.title for _, d in attachments.for_report(  # noqa: E731
            key, self.company, today, details)]
        self.assertEqual(titles("directors"), ["ID or passport copy", "Consent to act 2015"])
        self.assertEqual(titles("directors", False), ["Consent to act 2015"])     # restricted left out
        self.assertEqual(titles("mandates"), ["FNB mandate signed", "ID or passport copy", "Consent to act 2015"])
        self.assertEqual(titles("securities"), ["CM42 Thandi"])
        self.assertEqual(titles("beneficial"), ["CM42 Thandi"])
        self.assertEqual(attachments.for_report("directors", self.company, date(2000, 1, 1)), [])   # not yet
        text = "".join(p.extract_text() for p in PdfReader(__import__("io").BytesIO(
            reports.pdf("directors", self.company, today, can_see_details=False))).pages)
        self.assertIn("Consent to act 2015", text)
        self.assertNotIn("ID or passport copy", text)
        pack = packs.make(self.company, kind=Pack.COMPLIANCE, title="Pack", as_at=today,
                          period_from=date(2026, 1, 1), sections=["register_files"], can_see_details=False)
        self.assertFalse(pack.document.restricted)
        text = "".join(p.extract_text() for p in PdfReader(pack.document.file.path).pages)
        self.assertIn("Consent to act 2015", text)
        self.assertIn("Attached consent.pdf", text)                      # the file itself is in the pack
        self.assertNotIn("Attached id.pdf", text)
        pack = packs.make(self.company, kind=Pack.COMPLIANCE, title="Pack 2", as_at=today,
                          period_from=date(2026, 1, 1), sections=["register_files"], can_see_details=True)
        self.assertTrue(pack.document.restricted)                        # holds an ID copy


class AttachmentScreenTests(MandateBase):
    def test_upload_and_open(self):
        c = self.web()                                                   # Administrator
        r = c.post(f"/compliance/registers/files/party/{self.johann.pk}/",
                   {"doc_type": "id_copy", "title": "", "file": pdf("id.pdf"),
                    "next": f"/compliance/parties/{self.johann.pk}/"})
        self.assertRedirects(r, f"/compliance/parties/{self.johann.pk}/", fetch_redirect_response=False)
        self.back()
        doc = Document.objects.get(doc_type="id_copy")
        self.assertTrue(doc.restricted)
        self.assertEqual(c.get(f"/documents/{doc.pk}/").status_code, 200)
        self.back()
        page = c.get(f"/compliance/registers/files/party/{self.johann.pk}/").content.decode()
        self.assertIn("ID or passport copy", page)
        self.back()
        DirectorEntry.objects.create(company=self.company, party=self.johann, appointed=date(2015, 3, 3))
        self.assertIn("Files (1)", c.get("/compliance/registers/directors/").content.decode())
        self.back()
        m = self.bank()
        r = c.post(f"/compliance/registers/files/mandate/{m.pk}/",
                   {"doc_type": "signed_mandate", "title": "Signed FNB", "file": pdf()})
        self.assertEqual(r.status_code, 302)
        self.back()
        self.assertIn("Signed FNB", c.get(f"/compliance/registers/mandates/{m.pk}/").content.decode())
        self.back()
        self.assertEqual(c.get(f"/compliance/registers/files/nothing/{m.pk}/").status_code, 404)

    def test_restricted_files_and_permissions(self):
        idc = attachments.add("party", self.johann, pdf(), doc_type="id_copy")
        consent = attachments.add("party", self.johann, pdf(), doc_type="consent")
        c = self.web(self.user2)                     # Compliance User: no party details
        page = c.get(f"/compliance/registers/files/party/{self.johann.pk}/").content.decode()
        self.assertIn("Restricted", page)
        self.assertNotIn(f"/documents/{idc.pk}/", page)
        self.assertEqual(c.get(f"/documents/{idc.pk}/").status_code, 403)
        self.assertEqual(c.get(f"/documents/{consent.pk}/").status_code, 200)
        self.back()
        # may add files (change_party), but not a new version of a file they can't open
        r = c.post(f"/compliance/registers/files/party/{self.johann.pk}/",
                   {"doc_type": "id_copy", "file": pdf(), "replaces": idc.pk})
        self.assertEqual(r.status_code, 403)
        self.back()
        from access.models import UserGroup
        UserGroup.objects.get(name="Everyone").members.remove(self.user2)
        UserGroup.objects.get(name="Read Only").members.add(self.user2)
        c = self.web(self.user2)
        r = c.post(f"/compliance/registers/files/party/{self.johann.pk}/", {"doc_type": "consent", "file": pdf()})
        self.assertEqual(r.status_code, 403)
