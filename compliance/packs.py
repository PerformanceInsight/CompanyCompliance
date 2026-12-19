"""Compliance and filing packs (design: report library and packs; like SCI's safety file).

A compliance pack is one combined PDF: cover, contents, then each chosen section (register reports as at the pack's
date, the files on the parties and mandates in those registers (restricted ones only for people who may see party
details), signed resolutions and minutes since `period_from`, and the current evidence of each requirement), every page
stamped with the pack's title and page number. A filing pack (CIPC) is the same sections as separate PDFs in a zip
file. Evidence that is not a PDF or a picture is left out of the combined PDF and named in the pack's notes (the zip
holds the original file). A pack is stored as a Document and remembered with its choices, so it can be made again
for a later date.
"""
import io
import zipfile
from xml.sax.saxutils import escape

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.formats import date_format

from compliance import reports, services
from compliance.models import Evidence, Pack

SECTIONS = [
    ("status", "Compliance Status", "report"),
    ("directors", "Directors Register", "report"),
    ("securities", "Securities Register", "report"),
    ("beneficial", "Beneficial Ownership Register", "report"),
    ("organogram", "Ownership Organogram", "report"),
    ("mandates", "Mandates Register", "report"),
    ("sureties", "Suretyship Register", "report"),
    ("resolutions", "Resolution Register", "report"),
    ("register_files", "Register Files", "files"),
    ("signed_resolutions", "Signed Resolutions", "files"),
    ("signed_minutes", "Signed Minutes", "files"),
    ("evidence", "Current Evidence", "files"),
]
SECTION_TITLES = {k: t for k, t, _ in SECTIONS}
DEFAULTS = {Pack.COMPLIANCE: [k for k, _, _ in SECTIONS],
            Pack.FILING: ["beneficial", "securities", "directors"]}


def _files(key, company, as_at, period_from, can_see_details=True):
    """[(title, Document)] for a files section."""
    from cadence.models import MinutesVersion, Resolution

    if key == "register_files":
        from compliance import attachments

        return attachments.for_pack(company, as_at, can_see_details)
    if key == "signed_resolutions":
        qs = Resolution.objects.filter(company=company, status=Resolution.SIGNED, pdf__isnull=False,
                                       signed_at__date__gte=period_from, signed_at__date__lte=as_at)
        return [(str(r), r.pdf) for r in qs.select_related("pdf").order_by("signed_at")]
    if key == "signed_minutes":
        qs = MinutesVersion.objects.filter(status=MinutesVersion.SIGNED, pdf__isnull=False,
                                           meeting__node__path__startswith=company.path,
                                           signed_at__date__gte=period_from, signed_at__date__lte=as_at)
        return [(str(v.meeting), v.pdf) for v in qs.select_related("pdf", "meeting").order_by("meeting__start")]
    out = []
    reqs = services.in_subtree(company).order_by("name")
    for req in reqs:
        ev = (Evidence.objects.filter(period__requirement=req, document__isnull=False, added__date__lte=as_at)
              .select_related("document").order_by("-added").first())
        if ev:
            out.append((f"{req.name}: {ev.document}", ev.document))
    return out


def _bytes(doc):
    with doc.file.open("rb") as fh:
        return fh.read()


def _image_pdf(data, title):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    img = ImageReader(io.BytesIO(data))
    w, h = img.getSize()
    pw, ph = A4
    scale = min((pw - 80) / w, (ph - 120) / h, 1)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, ph - 50, title[:100])
    c.drawImage(img, 40, ph - 70 - h * scale, w * scale, h * scale)
    c.save()
    return buf.getvalue()


def _divider(title, lines=()):
    from reportlab.platypus import Paragraph, Spacer

    from cadence.minutes import _doc

    st = reports._styles()
    buf = io.BytesIO()
    _doc(buf, title).build([Spacer(1, 200), Paragraph(escape(title), st["title"]),
                            *[Paragraph(escape(x), st["small"]) for x in lines]])
    return buf.getvalue()


def _report_pdf(key, company, as_at, can_see_details):
    from cadence.minutes import _doc

    buf = io.BytesIO()
    _doc(buf, reports.title(key)).build(reports.flowables(key, company, as_at, can_see_details=can_see_details))
    return buf.getvalue()


def _parts(key, company, as_at, period_from, notes, can_see_details):
    """[(title, pdf bytes or None, Document or None)] for one section."""
    kind = dict((k, kd) for k, _, kd in SECTIONS)[key]
    if kind == "report":
        return [(SECTION_TITLES[key], _report_pdf(key, company, as_at, can_see_details), None)]
    out = []
    for title, doc in _files(key, company, as_at, period_from, can_see_details):
        ctype = (doc.content_type or "").lower()
        name = doc.original_name.lower()
        data = None
        try:
            if ctype == "application/pdf" or name.endswith(".pdf"):
                data = _bytes(doc)
            elif ctype.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg")):
                data = _image_pdf(_bytes(doc), title)
            else:
                notes.append(f"{title} ({doc.original_name}) is not a PDF or picture: open it in the app.")
        except Exception:
            notes.append(f"{title} could not be read.")
            data = None
        out.append((title, data, doc))
    if not out:
        notes.append(f"{SECTION_TITLES[key]}: nothing for this period.")
    return out


def _page_count(data):
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def _cover_and_contents(title, company, as_at, period_from, entries, offset):
    from reportlab.platypus import PageBreak, Paragraph, Spacer, Table

    from cadence.minutes import _doc

    st = reports._styles()
    buf = io.BytesIO()
    profile = getattr(company, "profile", None)
    name = profile.registered_name if profile and profile.registered_name else company.name
    flow = [Spacer(1, 160), Paragraph(escape(title), st["title"]), Paragraph(escape(name), st["sub"]),
            Paragraph(escape(f"As at {date_format(as_at, 'j F Y')} · minutes and resolutions from "
                             f"{date_format(period_from, 'j F Y')}"), st["sub"]), PageBreak(),
            Paragraph("Contents", st["h2"])]
    rows = [[Paragraph(("&nbsp;" * 6 if sub else "") + escape(t), st["small"] if sub else st["p"]),
             str(page + offset)] for t, page, sub in entries]
    flow.append(Table(rows, colWidths=[400, 60]) if rows else Paragraph("Empty.", st["p"]))
    _doc(buf, title).build(flow)
    return buf.getvalue()


def _stamp(data, title):
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas

    reader = PdfReader(io.BytesIO(data))
    writer = PdfWriter()
    total = len(reader.pages)
    for n, page in enumerate(reader.pages, start=1):
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(w, h))
        c.setFont("Helvetica", 7.5)
        c.setFillGray(0.35)
        c.drawString(28, 14, title[:100])
        c.drawRightString(w - 28, 14, f"Page {n} of {total}")
        c.save()
        page.merge_page(PdfReader(io.BytesIO(buf.getvalue())).pages[0])
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def combined(title, company, as_at, period_from, sections, can_see_details=True):
    """(pdf bytes, notes)."""
    from pypdf import PdfReader, PdfWriter

    notes, blocks, entries, page = [], [], [], 0
    for key in sections:
        parts = _parts(key, company, as_at, period_from, notes, can_see_details)
        kind = dict((k, kd) for k, _, kd in SECTIONS)[key]
        if kind == "files":
            divider = _divider(SECTION_TITLES[key], [t for t, _, _ in parts] or ["Nothing for this period."])
            entries.append((SECTION_TITLES[key], page, False))
            blocks.append(divider)
            page += _page_count(divider)
            for t, data, _ in parts:
                if data is None:
                    continue
                try:
                    n = _page_count(data)
                except Exception:
                    notes.append(f"{t} could not be read as a PDF.")
                    continue
                entries.append((t, page, True))
                blocks.append(data)
                page += n
        else:
            for t, data, _ in parts:
                entries.append((t, page, False))
                blocks.append(data)
                page += _page_count(data)
    front = _cover_and_contents(title, company, as_at, period_from, entries, 0)
    offset = _page_count(front) + 1
    front = _cover_and_contents(title, company, as_at, period_from, entries, offset)
    writer = PdfWriter()
    for data in [front, *blocks]:
        for p in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(p)
    buf = io.BytesIO()
    writer.write(buf)
    return _stamp(buf.getvalue(), f"{title} · {company.name}"), notes


def separate(title, company, as_at, period_from, sections, can_see_details=True):
    """(zip bytes, notes): one PDF per report, the original files of the file sections."""
    notes = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, key in enumerate(sections, start=1):
            for i, (t, data, doc) in enumerate(_parts(key, company, as_at, period_from, notes, can_see_details), 1):
                safe = "".join(ch if ch.isalnum() or ch in " .-_()" else "-" for ch in t)[:90]
                if doc is not None:
                    ext = doc.original_name.rsplit(".", 1)[-1] if "." in doc.original_name else "bin"
                    z.writestr(f"{n:02d} {SECTION_TITLES[key]}/{i:02d} {safe}.{ext}", _bytes(doc))
                elif data is not None:
                    z.writestr(f"{n:02d} {safe}.pdf", data)
    notes = [x for x in notes if "not a PDF" not in x]     # the zip holds the original files
    return buf.getvalue(), notes


@transaction.atomic
def make(company, *, kind, title, as_at, period_from, sections, separate_files=False, user=None,
         can_see_details=True):
    from records import documents

    sections = [k for k, _, _ in SECTIONS if k in sections]
    if not sections:
        raise ValueError("Choose at least one section.")
    if period_from > as_at:
        raise ValueError("The period can't start after the as-at date.")
    if separate_files:
        data, notes = separate(title, company, as_at, period_from, sections, can_see_details)
        name, ctype = f"{title}.zip", "application/zip"
    else:
        data, notes = combined(title, company, as_at, period_from, sections, can_see_details)
        name, ctype = f"{title}.pdf", "application/pdf"
    upload = ContentFile(data, name=name.replace("/", "-"))
    upload.content_type = ctype
    # a pack holding restricted files (ID copies ...) is itself restricted
    restricted = "register_files" in sections and can_see_details and any(
        d.restricted for _, d in _files("register_files", company, as_at, period_from, can_see_details))
    doc = documents.store(upload, title=title, user=user, node=company, section="pack", restricted=restricted)
    return Pack.objects.create(company=company, kind=kind, title=title, as_at=as_at, period_from=period_from,
                               sections=sections, separate=separate_files, document=doc, notes=notes,
                               created_by=user)


def missing(company, sections, day=None):
    """Requirements that are non-compliant, to warn about before a pack is made."""
    if "evidence" not in sections and "status" not in sections:
        return []
    return [r for r in services.rollup(company, day)["rows"] if r.non_compliant]
