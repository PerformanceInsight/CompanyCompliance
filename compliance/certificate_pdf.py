"""The share certificate PDF (A4 landscape), drawn with reportlab.

Made to be hard to copy convincingly and easy to check:
- guilloche border (interwoven sine bands along the frame) and corner rosettes, in two inks;
- a fine-line background pattern and a central rosette whose phases come from the certificate's own code, so no two
  certificates have the same background;
- microtext lines (company, number and code at 2 pt) along the frame and as the signature lines: a scan or
  photocopy blurs them into a plain line;
- the number in red, an emblem with the company's name around it, and a QR code to the verification page with the
  printed verification code;
- the PDF may be printed but not changed or copied from (permissions); the stored file's SHA-256 is kept, so an
  uploaded copy can be checked byte for byte (Check a Certificate).
A draft is stamped SPECIMEN, a cancelled certificate CANCELLED (with the date and reason).
"""
import hashlib
import io
import math
import secrets
from xml.sax.saxutils import escape

from django.db import connection
from django.utils import timezone
from django.utils.formats import date_format

W, H = 842, 595            # A4 landscape
NAVY = "#14324a"
TEAL = "#1f5f8b"
GOLD = "#a8843a"
RED = "#9b1c1c"
PAPER = "#fbf8ef"

ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def in_words(n):
    """1250 → "one thousand two hundred and fifty" (South African / British style)."""
    if n == 0:
        return "zero"

    def under_1000(x):
        words = []
        if x >= 100:
            words.append(f"{ONES[x // 100]} hundred")
            x %= 100
            if x:
                words.append("and")
        if x >= 20:
            words.append(TENS[x // 10] + (f"-{ONES[x % 10]}" if x % 10 else ""))
        elif x:
            words.append(ONES[x])
        return " ".join(words)

    parts = []
    for size, name in ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"),
                       (1, "")):
        if n >= size:
            chunk, n = divmod(n, size)
            text = under_1000(chunk)
            parts.append(f"{text} {name}".strip())
            if size == 1000 and 0 < n < 100:
                parts.append("and")
    return " ".join(parts)


def _seed(cert):
    digest = hashlib.sha256(cert.code.encode()).digest()
    return [b / 255 for b in digest]


def _path_lines(c, points, width, colour, close=False):
    from reportlab.lib import colors

    p = c.beginPath()
    p.moveTo(*points[0])
    for pt in points[1:]:
        p.lineTo(*pt)
    if close:
        p.close()
    c.setLineWidth(width)
    c.setStrokeColor(colors.HexColor(colour) if isinstance(colour, str) else colour)
    c.drawPath(p, stroke=1, fill=0)


def _background(c, seed):
    """Fine wavy lines over the paper; their phase and frequency come from the certificate's code."""
    from reportlab.lib import colors

    c.setFillColor(colors.HexColor(PAPER))
    c.rect(0, 0, W, H, stroke=0, fill=1)
    phase, f1, f2 = seed[0] * 6.28, 0.018 + seed[1] * 0.01, 0.05 + seed[2] * 0.02
    y = 60
    i = 0
    while y < H - 60:
        pts = [(x, y + 2.2 * math.sin(x * f1 + phase + i * 0.11) + 0.8 * math.sin(x * f2 - i * 0.07))
               for x in range(60, W - 59, 6)]
        _path_lines(c, pts, 0.22, "#e3d8bd" if i % 2 else "#d6e2e6")
        y += 3.1
        i += 1


def _rosette(c, cx, cy, r, seed, colour, loops=None, lines=14, width=0.3, steps=420):
    """An epitrochoid rosette (guilloche medallion)."""
    k = loops or (7 + int(seed[3] * 5))
    for j in range(lines):
        rot = j * math.pi / lines
        a, b = r * 0.62, r * 0.62 / k
        d = r * (0.30 + 0.05 * math.sin(j + seed[4] * 6))
        pts = []
        for s in range(0, steps + 1):
            t = s * 2 * math.pi / steps
            x = (a + b) * math.cos(t) - d * math.cos((a + b) / b * t)
            yv = (a + b) * math.sin(t) - d * math.sin((a + b) / b * t)
            scale = r / (a + b + d)
            xr = (x * math.cos(rot) - yv * math.sin(rot)) * scale
            yr = (x * math.sin(rot) + yv * math.cos(rot)) * scale
            pts.append((cx + xr, cy + yr))
        _path_lines(c, pts, width, colour, close=True)


def _frame_point(s, inset):
    """Point on the rectangle at `inset` from the page edge, `s` points along its perimeter, and its outward
    normal."""
    w, h = W - 2 * inset, H - 2 * inset
    s %= 2 * (w + h)
    if s < w:
        return (inset + s, inset), (0, -1)
    s -= w
    if s < h:
        return (W - inset, inset + s), (1, 0)
    s -= h
    if s < w:
        return (W - inset - s, H - inset), (0, 1)
    s -= w
    return (inset, H - inset - s), (-1, 0)


def _guilloche_border(c, seed):
    inset, amp = 36, 11
    w, h = W - 2 * inset, H - 2 * inset
    length = 2 * (w + h)
    for colour, wave, count, ph in ((TEAL, 21.0, 6, seed[5]), (GOLD, 13.0, 5, seed[6])):
        for k in range(count):
            pts = []
            s = 0.0
            while s <= length:
                (x, y), (nx, ny) = _frame_point(s, inset)
                off = amp * math.sin(2 * math.pi * s / wave + k * 2 * math.pi / count + ph * 6.28) \
                    * (0.75 + 0.25 * math.cos(2 * math.pi * s / (wave * 7)))
                pts.append((x + nx * off, y + ny * off))
                s += 2.2
            _path_lines(c, pts, 0.32, colour, close=True)
    c.setStrokeColorRGB(0.08, 0.2, 0.29)
    c.setLineWidth(2.2)
    c.rect(18, 18, W - 36, H - 36)
    c.setLineWidth(0.6)
    c.rect(22, 22, W - 44, H - 44)
    c.setLineWidth(1.1)
    c.rect(52, 52, W - 104, H - 104)
    c.setLineWidth(0.4)
    c.rect(55.5, 55.5, W - 111, H - 111)
    from reportlab.lib import colors

    for cx, cy in ((36, 36), (W - 36, 36), (36, H - 36), (W - 36, H - 36)):
        c.setFillColor(colors.HexColor(PAPER))
        c.circle(cx, cy, 17, stroke=0, fill=1)
        _rosette(c, cx, cy, 16, seed, NAVY, loops=9, lines=8, width=0.25, steps=240)
        c.setLineWidth(0.6)
        c.circle(cx, cy, 17, stroke=1, fill=0)


def _microtext_line(c, x1, x2, y, text, size=2.1, colour=NAVY):
    """A line that is text: legible under a loupe, a plain rule once copied."""
    from reportlab.lib import colors
    from reportlab.pdfbase.pdfmetrics import stringWidth

    unit = text + "  \u2022  "
    one = stringWidth(unit, "Helvetica", size)
    reps = int((x2 - x1) / one) + 1
    line = unit * reps
    while stringWidth(line, "Helvetica", size) > x2 - x1:
        line = line[:-1]
    c.setFont("Helvetica", size)
    c.setFillColor(colors.HexColor(colour))
    c.drawString(x1, y, line)


def _text_on_circle(c, cx, cy, r, text, size, font="Times-Bold", colour=NAVY):
    from reportlab.lib import colors
    from reportlab.pdfbase.pdfmetrics import stringWidth

    c.setFillColor(colors.HexColor(colour))
    total = sum(stringWidth(ch, font, size) for ch in text)
    angle = math.pi / 2 + (total / r) / 2
    for ch in text:
        cw = stringWidth(ch, font, size)
        angle -= cw / 2 / r
        x, y = cx + r * math.cos(angle), cy + r * math.sin(angle)
        c.saveState()
        c.translate(x, y)
        c.rotate(math.degrees(angle) - 90)
        c.setFont(font, size)
        c.drawCentredString(0, 0, ch)
        c.restoreState()
        angle -= cw / 2 / r


def _emblem(c, cx, cy, company_name, number, seed):
    from reportlab.lib import colors

    c.setFillColor(colors.HexColor(PAPER))
    c.circle(cx, cy, 46, stroke=0, fill=1)
    _rosette(c, cx, cy, 30, seed, GOLD, lines=16, width=0.28, steps=300)
    c.setFillColor(colors.HexColor(PAPER))
    c.circle(cx, cy, 13, stroke=0, fill=1)
    c.setStrokeColor(colors.HexColor(NAVY))
    c.setLineWidth(1.2)
    c.circle(cx, cy, 46)
    c.setLineWidth(0.5)
    c.circle(cx, cy, 33)
    name = company_name.upper()
    if len(name) > 34:
        name = name[:33] + "…"
    _text_on_circle(c, cx, cy, 37, f"\u2022 {name} \u2022", 6.6)
    c.setFillColor(colors.HexColor(RED))
    c.setFont("Times-Bold", 11)
    c.drawCentredString(cx, cy - 4, f"{number:04d}" if number else "––––")


def _qr(c, url, x, y, size):
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors

    w = QrCodeWidget(url, barLevel="M")
    w.barFillColor = colors.HexColor(NAVY)
    x1, y1, x2, y2 = w.getBounds()
    d = Drawing(size, size, transform=[size / (x2 - x1), 0, 0, size / (y2 - y1), 0, 0])
    d.add(w)
    c.setFillColor(colors.white)
    c.rect(x - 2, y - 2, size + 4, size + 4, stroke=0, fill=1)
    renderPDF.draw(d, c, x, y)


def _stamp(c, text, sub, colour):
    from reportlab.lib import colors

    c.saveState()
    c.translate(W / 2, H / 2)
    c.rotate(24)
    c.setFillColor(colors.HexColor(colour))
    c.setFillAlpha(0.28)
    c.setStrokeColor(colors.HexColor(colour))
    c.setStrokeAlpha(0.55)
    c.setLineWidth(3)
    c.setFont("Helvetica-Bold", 78)
    tw = max(c.stringWidth(text, "Helvetica-Bold", 78), c.stringWidth(sub, "Helvetica-Bold", 12))
    c.roundRect(-tw / 2 - 22, -30, tw + 44, 104, 10, stroke=1, fill=0)
    c.drawCentredString(0, 0, text)
    c.setFillAlpha(0.75)
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(0, -20, sub)
    c.restoreState()


def _par(cls):
    if cls.par_value is None:
        return "of no par value"
    value = f"{cls.par_value:,.4f}".rstrip("0")
    value = value + "00" if value.endswith(".") else value
    if len(value.split(".")[1]) == 1:
        value += "0"
    return f"with a par value of R{value} each"


def render(cert, schema=None):
    """The certificate as PDF bytes, as it stands (draft = SPECIMEN, cancelled = CANCELLED)."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph

    from compliance.certificates import verify_url
    from compliance.models import ShareCertificate

    schema = schema or getattr(connection, "schema_name", "public")
    company = cert.company
    profile = getattr(company, "profile", None)
    company_name = (profile.registered_name if profile and profile.registered_name else company.name)
    reg_no = profile.registration_number if profile else ""
    seed = _seed(cert)
    url = verify_url(schema, cert.code)
    number = cert.number

    buf = io.BytesIO()
    enc = StandardEncryption("", ownerPassword=secrets.token_hex(16), canPrint=1, canModify=0, canCopy=0,
                             canAnnotate=0, strength=128)
    c = canvas.Canvas(buf, pagesize=(W, H), encrypt=enc, pageCompression=1)
    c.setTitle(f"Share certificate {cert.label} - {company_name}")
    c.setAuthor(company_name)
    c.setSubject(f"{cert.shares:,} {cert.share_class} held by {cert.holder}")
    c.setCreator("Company Compliance Insight")

    _background(c, seed)
    _rosette(c, W / 2, H / 2 + 10, 150, seed, "#e7dcc0", lines=22, width=0.3)
    _guilloche_border(c, seed)
    micro = f"{company_name.upper()}  SHARE CERTIFICATE No {number or 0:04d}  {cert.code_display}"
    _microtext_line(c, 60, W - 60, H - 64.5, micro)
    _microtext_line(c, 60, W - 60, 62.5, micro)

    # number and shares
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor(NAVY))
    c.setLineWidth(0.8)
    c.roundRect(72, H - 118, 150, 40, 4, stroke=1, fill=1)
    c.roundRect(W - 222, H - 118, 150, 40, 4, stroke=1, fill=1)
    c.setFillColor(colors.HexColor(NAVY))
    c.setFont("Helvetica", 7)
    c.drawCentredString(147, H - 89, "CERTIFICATE NUMBER")
    c.drawCentredString(W - 147, H - 89, "NUMBER OF SHARES")
    c.setFillColor(colors.HexColor(RED))
    c.setFont("Courier-Bold", 17)
    c.drawCentredString(147, H - 109, f"No. {number:04d}" if number else "SPECIMEN")
    c.setFillColor(colors.HexColor(NAVY))
    c.drawCentredString(W - 147, H - 109, f"{cert.shares:,}".replace(",", " "))

    # company and title
    c.setFillColor(colors.HexColor(NAVY))
    name_size = 25
    while name_size > 12 and c.stringWidth(company_name.upper(), "Times-Bold", name_size) > 380:
        name_size -= 0.5
    c.setFont("Times-Bold", name_size)
    c.drawCentredString(W / 2, H - 112, company_name.upper())
    c.setFont("Times-Roman", 10.5)
    line = "Incorporated in the Republic of South Africa"
    if reg_no:
        line = f"Registration number {reg_no}  \u2022  {line}"
    c.drawCentredString(W / 2, H - 130, line)
    c.setFillColor(colors.HexColor(TEAL))
    title = "SHARE CERTIFICATE"
    c.saveState()
    t = c.beginText()
    t.setFont("Times-Bold", 34)
    t.setCharSpace(5)
    tw = c.stringWidth(title, "Times-Bold", 34) + 5 * (len(title) - 1)
    t.setTextOrigin(W / 2 - tw / 2, H - 178)
    t.textOut(title)
    c.drawText(t)
    c.restoreState()
    c.setStrokeColor(colors.HexColor(GOLD))
    c.setLineWidth(0.8)
    c.line(W / 2 - 150, H - 190, W / 2 + 150, H - 190)

    # the statement (s51(1)(a): company, holder, number and class, restriction)
    body = ParagraphStyle("b", fontName="Times-Roman", fontSize=15, leading=23, alignment=TA_CENTER,
                          textColor=colors.HexColor("#1d2a33"))
    small = ParagraphStyle("s", parent=body, fontName="Times-Italic", fontSize=11, leading=14.5)
    words = in_words(cert.shares)
    text = (f"This is to certify that <b>{escape(cert.holder.name)}</b> is the registered holder of "
            f"<b>{words} ({cert.shares:,})</b> fully paid <b>{escape(str(cert.share_class))}</b> "
            f"{_par(cert.share_class)} in the share capital of the above-named company, subject to its "
            f"Memorandum of Incorporation.")
    p = Paragraph(text, body)
    _, ph = p.wrap(600, 200)
    top = H - 218
    p.drawOn(c, W / 2 - 300, top - ph)
    y = top - ph - 10
    if cert.restriction:
        r = Paragraph(f"Restriction on transfer: {escape(cert.restriction)}", small)
        _, rh = r.wrap(560, 100)
        r.drawOn(c, W / 2 - 280, y - rh)
        y -= rh + 8
    issued = date_format(cert.issued_on, "j F Y") if cert.issued_on else "–"
    line = f"Issued on {issued} under the authority of the board of directors."
    if cert.replaces_paper:
        line += f" Replaces certificate No. {escape(cert.replaces_paper)}, which is cancelled."
    g = Paragraph(line, small)
    _, gh = g.wrap(560, 40)
    g.drawOn(c, W / 2 - 280, y - gh)

    # signatures (s51(1)(b): two persons authorised by the board; electronic signatures, s51(2))
    _emblem(c, W / 2, 140, company_name, number, seed)
    for i, (person, capacity, signed) in enumerate(cert.signatories()):
        cx = 262 if i == 0 else W - 262
        if signed:
            c.setFillColor(colors.HexColor("#1b3a6b"))
            c.setFont("Times-BoldItalic", 19)
            c.drawCentredString(cx, 148, person.name)
        _microtext_line(c, cx - 105, cx + 105, 140, f"SIGNED {person.name.upper()} {capacity.upper()} "
                                                     f"{cert.code_display}", size=2.0)
        c.setFillColor(colors.HexColor("#1d2a33"))
        c.setFont("Helvetica-Bold", 8.5)
        c.drawCentredString(cx, 128, person.name)
        c.setFont("Helvetica", 8)
        c.drawCentredString(cx, 117, capacity)
        c.setFont("Helvetica", 6.3)
        c.setFillColor(colors.HexColor("#555555"))
        c.drawCentredString(cx, 107, ("Signed electronically " + date_format(timezone.localtime(signed), "j M Y H:i"))
                            if signed else "Not signed yet")

    # verification
    _qr(c, url, 72, 70, 50)
    c.setFillColor(colors.HexColor("#333333"))
    c.setFont("Helvetica", 6.2)
    c.drawString(128, 86, "Scan to check this certificate")
    c.setFont("Courier-Bold", 7.4)
    c.drawString(128, 76, cert.code_display)
    c.setFont("Helvetica", 6.2)
    c.drawRightString(W - 70, 76, "Issued in terms of section 51 of the Companies Act 71 of 2008. "
                                  "The securities register is the record of ownership.")

    if cert.status == ShareCertificate.CANCELLED:
        when = date_format(cert.cancelled_on, "j F Y") if cert.cancelled_on else ""
        _stamp(c, "CANCELLED", f"{when}  \u2022  {cert.cancelled_reason}"[:110], RED)
    elif cert.status != ShareCertificate.ISSUED:
        _stamp(c, "SPECIMEN", "Not valid: waiting for signatures" if cert.status == ShareCertificate.DRAFT
               else "Not valid: withdrawn", RED)
    c.showPage()
    c.save()
    return buf.getvalue()
