"""The report library (starter set): registers and compliance status as PDF, "as at" any day. The same rows feed the
screens. Keys are stored on requirements (`Requirement.report`) and packs (`Pack.sections`): never rename one.

`pdf(key, company, at)` → bytes; `flowables(key, company, at, styles)` for the packs, which put several in one PDF.
"""
import io

from django.db import transaction
from xml.sax.saxutils import escape

from django.utils.formats import date_format

from compliance import registers, services
from compliance.models import DirectorEntry, Requirement


def _styles():
    from cadence.minutes import _styles as minutes_styles

    return minutes_styles()


def _x(text):
    return escape(str(text or "")).replace("\n", "<br/>")


def _d(value):
    return date_format(value, "j M Y") if value else "–"


class Raw(str):
    """A table cell that is already reportlab markup."""


def _table(head, rows, widths=None):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Table, TableStyle

    cell = ParagraphStyle("cell", fontName="Helvetica", fontSize=8.5, leading=10.5)
    bold = ParagraphStyle("cellb", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    data = [[Paragraph(_x(h), bold) for h in head]]
    data += [[Paragraph(c if isinstance(c, Raw) else _x(c), cell) for c in r] for r in rows]
    if len(data) == 1:
        data.append([Paragraph("None.", cell)] + [""] * (len(head) - 1))
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#14324a")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f6f9")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#d5dde5")),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def _head(title, company, at, st, note=""):
    from reportlab.platypus import Paragraph, Spacer

    profile = getattr(company, "profile", None)
    name = profile.registered_name if profile and profile.registered_name else company.name
    reg = f" · Registration number {profile.registration_number}" if profile and profile.registration_number else ""
    out = [Paragraph(_x(title), st["title"]), Paragraph(_x(f"{name}{reg}"), st["sub"]),
           Paragraph(_x(f"As at {date_format(at, 'j F Y')}"), st["sub"])]
    if note:
        out.append(Paragraph(_x(note), st["small"]))
    out.append(Spacer(1, 8))
    return out


def _directors(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    current, pending = registers.directors(company, at)
    rows = [[e.party.name, e.get_role_display(), e.get_designation_display() or "–",
             e.party.id_number if can_see_details else "(restricted)", _d(e.appointed),
             e.resolution.number if e.resolution_id and e.resolution.number else "–"] for e in current]
    out = [_table(["Name", "Role", "Designation", "ID or Passport", "Appointed", "Resolution"], rows)]
    ended = DirectorEntry.objects.filter(company=company, ceased__isnull=False, ceased__lte=at).select_related(
        "party").order_by("-ceased")
    if ended:
        out.append(Paragraph("Former Directors and Officers", st["h2"]))
        out.append(_table(["Name", "Role", "Appointed", "Ceased", "Reason"],
                          [[e.party.name, e.get_role_display(), _d(e.appointed), _d(e.ceased),
                            e.ceased_reason or "–"] for e in ended]))
    if pending:
        out.append(Paragraph("Pending a Resolution", st["h2"]))
        out.append(_table(["Name", "Role", "From", "Resolution"],
                          [[e.party.name, e.get_role_display(), _d(e.appointed), str(e.resolution)]
                           for e in pending]))
    return out


def _securities(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    from compliance.models import ShareClass, ShareTransaction

    out = []
    classes = ShareClass.objects.filter(company=company)
    out.append(_table(["Share Class", "Authorised", "Issued", "Par Value", "Voting"],
                      [[c.name, f"{c.authorised:,}".replace(",", " ") if c.authorised else "Not limited",
                        f"{registers.issued(company, at, c):,}".replace(",", " "),
                        f"R {c.par_value}" if c.par_value is not None else "No par value",
                        "Yes" if c.voting else "No"] for c in classes]))
    out.append(Paragraph("Holders", st["h2"]))
    out.append(_table(["Holder", "Kind", "ID or Registration", "Class", "Shares", "Of Class", "Of Voting",
                       "Certificates"],
                      [[r["party"].name, r["party"].get_kind_display(),
                        r["party"].id_number if can_see_details else "(restricted)", r["share_class"].name,
                        f"{r['shares']:,}".replace(",", " "), registers.pct(r["class_percent"]),
                        registers.pct(r["percent"]), r["certificates"] or "–"] for r in registers.holders(company, at)]))
    out.append(Paragraph("Issues and Transfers", st["h2"]))
    tx = ShareTransaction.objects.filter(company=company, date__lte=at).select_related(
        "share_class", "from_party", "to_party", "resolution")
    out.append(_table(["Date", "Kind", "Class", "From", "To", "Shares", "Consideration", "Certificate"],
                      [[_d(t.date), t.get_kind_display(), t.share_class.name, t.from_party or "–", t.to_party or "–",
                        f"{t.shares:,}".replace(",", " "), f"R {t.consideration:,.2f}" if t.consideration else "–",
                        t.certificate or "–"] for t in tx]))
    return out


def _beneficial(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    limit = registers.threshold(company)
    rows = registers.beneficial_owners(company, at)
    out = [Paragraph(_x(f"Natural persons who hold {registers.pct(limit)} or more of the company, directly or "
                        "through other entities (all paths added up)."), st["p"])]
    out.append(_table(["Name", "ID or Passport", "Nationality", "Address", "Effective", "How"],
                      [[p.name, p.id_number if can_see_details else "(restricted)", p.nationality or "–",
                        p.address if can_see_details else "(restricted)", registers.pct(v), "; ".join(paths)]
                       for p, v, paths in rows]))
    return out


def _organogram(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    limit = registers.threshold(company)
    root = registers.tree(registers.party_for_company(company), at)
    rows = []

    def walk(node, depth):
        for o in node["owners"]:
            name = _x(o["party"].name)
            if o["party"].is_natural and o["effective"] >= limit:
                name = f"<b>{name}</b>"
            cell = Raw("&nbsp;" * 5 * depth + ("– " if depth else "") + name)
            rows.append([cell, o["party"].get_kind_display(), o["basis"] or "–", registers.pct(o["percent"]),
                         registers.pct(o["effective"]) + (" (loop)" if o["loop"] else "")])
            if not o["loop"]:
                walk(o, depth + 1)
    walk(root, 0)
    return [Paragraph(_x(f"Owners of {root['party'].name}, upward. Bold: natural persons at or above "
                         f"{registers.pct(limit)} effective ownership."), st["p"]),
            _table(["Owner", "Kind", "Basis", "Direct", "Effective"], rows)]


def _money(value):
    return "R " + f"{value:,.0f}".replace(",", " ") if value is not None else "No limit"


def _mandates(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    in_force, pending = registers.mandates(company, at)
    out = []
    if not in_force:
        out.append(_table(["Mandate", "Holders"], []))
    for m in in_force:
        ref = (f" · {m.reference}" if can_see_details else " · (reference restricted)") if m.reference else ""
        out.append(Paragraph(_x(f"{m.name}"), st["h2"]))
        rule = m.get_rule_display() + (f": {m.rule_note}" if m.rule_note else "")
        out.append(Paragraph(_x(f"{m.get_kind_display()}{' · ' + m.institution if m.institution else ''}{ref}. "
                                f"In force from {_d(m.granted)}. Limit: {_money(m.limit)}. Who must sign: {rule}."
                                + (f" Covers: {m.scope}" if m.scope else "")
                                + (f" Resolution {m.resolution.number}." if m.resolution_id and m.resolution.number
                                   else "")), st["p"]))
        out.append(_table(["Holder", "Group", "Capacity", "From", "Until"],
                          [[h.party.name, h.group or "–", h.capacity or "–", _d(h.added), _d(h.removed)]
                           for h in m.current]))
    if pending:
        out.append(Paragraph("Pending a Resolution", st["h2"]))
        out.append(_table(["Mandate", "Kind", "From", "Resolution"],
                          [[m.name, m.get_kind_display(), _d(m.granted), str(m.resolution)] for m in pending]))
    return out


def _sureties(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    rows = registers.suretyships(company, at)
    total = sum((s.limit for s in rows if s.limit is not None), 0)
    unlimited = [s for s in rows if s.limit is None]
    out = [Paragraph(_x(f"{len(rows)} in force. Limits add up to {_money(total)}"
                        + (f", and {len(unlimited)} {'is' if len(unlimited) == 1 else 'are'} unlimited." if unlimited
                           else ".")), st["p"])] if rows else []
    out.append(_table(["Given By", "In Favour Of", "Secures", "Reference", "Limit", "Signed"],
                      [[s.surety.name, s.creditor, s.get_kind_display() + (f": {s.description}" if s.description
                                                                            else ""),
                        (s.reference or "–") if can_see_details else ("(restricted)" if s.reference else "–"),
                        "Unlimited" if s.limit is None else _money(s.limit), _d(s.signed)] for s in rows]))
    from compliance.models import Suretyship

    ended = Suretyship.objects.filter(company=company, ended__isnull=False, ended__lte=at).select_related("surety")
    if ended:
        out.append(Paragraph("Ended", st["h2"]))
        out.append(_table(["Given By", "In Favour Of", "Signed", "Ended", "How"],
                          [[s.surety.name, s.creditor, _d(s.signed), _d(s.ended),
                            s.get_end_kind_display() + (f": {s.ended_reason}" if s.ended_reason else "")]
                           for s in ended]))
    return out


def _status(company, at, st, can_see_details=True):
    from reportlab.platypus import Paragraph

    summary = services.rollup(company, at)
    head = (f"{summary['non_compliant']} of {summary['total']} requirements non-compliant." if summary["non_compliant"]
            else f"{summary['total']} of {summary['total']} requirements compliant.")
    rows = sorted(summary["rows"], key=lambda r: (r.node.path, r.name.lower()))
    return [Paragraph(f"<b>{_x(head)}</b>", st["p"]),
            _table(["Requirement", "Type", "Level", "Responsible", "Due", "Status"],
                   [[r.name, r.compliance_type.name, r.node.name, r.responsible.name,
                     _d(r.period.due_date) if r.period and r.period.due_date else ("Ongoing" if r.period else "Done"),
                     r.status_label] for r in rows])]


def _resolutions(company, at, st, can_see_details=True):
    from cadence.models import Resolution

    qs = Resolution.objects.filter(company=company, status=Resolution.SIGNED, signed_at__date__lte=at).order_by(
        "signed_at")
    return [_table(["Number", "Resolution", "Kind", "Route", "Signed"],
                   [[r.number, r.title, r.get_kind_display(), r.get_route_display(), _d(r.signed_at)] for r in qs])]


REPORTS = {
    "directors": ("Directors Register", _directors, "Directors, alternates, prescribed officers and the company "
                                                    "secretary, as at any date."),
    "securities": ("Securities Register", _securities, "Share classes, holders and every issue and transfer."),
    "beneficial": ("Beneficial Ownership Register", _beneficial, "Natural persons at or above the threshold, for the "
                                                                 "CIPC filing."),
    "mandates": ("Mandates Register", _mandates, "Bank mandates, delegations of authority and powers of attorney, "
                                                 "with who may sign."),
    "sureties": ("Suretyship Register", _sureties, "Suretyships signed for the company's debts: who, in favour of "
                                                   "whom and the limit."),
    "organogram": ("Ownership Organogram", _organogram, "Who owns the company, upward, with effective ownership."),
    "status": ("Compliance Status", _status, "Every requirement with its due date and status."),
    "resolutions": ("Resolution Register", _resolutions, "Signed resolutions with their numbers."),
}


def title(key):
    return REPORTS[key][0]


def _files(key, company, at, st, can_see_details):
    """The files on the parties (and mandates) of a register, as a list at the end of its report. The files
    themselves go into the compliance pack's Register Files section."""
    from reportlab.platypus import Paragraph

    from compliance import attachments

    if key not in attachments.REPORT_KEYS:
        return []
    rows = attachments.for_report(key, company, at, can_see_details)
    if not rows:
        return []
    return [Paragraph("Supporting Documents", st["h2"]),
            _table(["For", "Document", "Type", "File", "Uploaded"],
                   [[label, d.title, attachments.type_label("", d.doc_type), d.original_name, _d(d.uploaded)]
                    for label, d in rows], widths=[110, 130, 110, 110, 55])]


def flowables(key, company, at, st=None, can_see_details=True):
    st = st or _styles()
    name, build, _ = REPORTS[key]
    return _head(name, company, at, st) + build(company, at, st, can_see_details) + _files(
        key, company, at, st, can_see_details)


def pdf(key, company, at, can_see_details=True):
    from cadence.minutes import _doc, _footer

    name = REPORTS[key][0]
    buf = io.BytesIO()
    doc = _doc(buf, f"{name} - {company.name}")
    footer = _footer(f"{name} · {company.name} · as at {date_format(at, 'j F Y')}")
    doc.build(flowables(key, company, at, can_see_details=can_see_details), onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


@transaction.atomic
def as_evidence(req, at, person=None, user=None):
    """Make the requirement's register report and add it to its open period as evidence."""
    from django.core.files.base import ContentFile

    from records import documents

    if req.evidence_kind != Requirement.REPORT or req.report not in REPORTS:
        raise ValueError("This requirement has no register report.")
    services._open_period(req)   # refused before a file is made when there is no open period
    company = req.node.company
    name = f"{title(req.report)} - {company.name} - {at:%Y-%m-%d}.pdf".replace("/", "-")
    upload = ContentFile(pdf(req.report, company, at), name=name)
    upload.content_type = "application/pdf"
    doc = documents.store(upload, title=f"{title(req.report)} as at {date_format(at, 'j F Y')}", user=user,
                          node=req.node, attached_to=req, section="evidence")
    return services.add_evidence(req, person, document=doc, report=True)
