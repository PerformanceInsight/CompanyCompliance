"""Minutes (design: Minutes approval and versioning; prototype: Minutes).

- `build(m)` lays the minutes out from the meeting: who was there, quorum, recording notice, purpose and
  objectives, every agenda point in its three sections with the notes typed in the room and the decisions,
  actions, risks and issues captured on it, matters arising, closed since last meeting, next meeting, close.
- Version 1 starts as a Draft when the meeting closes (or adjourns). The secretary edits the text of each point
  (the facts come from the meeting and can be refreshed while it is a draft), then sends it for review.
- Review: attendees and the chair comment until the deadline (type's review days), optionally with new wording
  for a point. The secretary accepts (a suggestion goes into the text at once) or rejects (with a reason) each
  comment; a decided comment is locked. The secretary changes the text during the review itself (`edit`), marking
  accepted comments done; there is no going back to draft. Points changed in review keep `review_was`.
- Approve (chair, no open comments and no accepted change still to make): the text is locked. Sign (chair): in the
  app (name, time and IP; the PDF is made and stored as a Document) or, when the company's rule asks for an
  electronic signature and Zoho Sign is connected, through Zoho Sign (cadence/zoho_sign.py: `sign_zoho` keeps Zoho's
  signed PDF and its completion certificate). One route at a time.
- Send out: the signed PDF and the full transcript (PDF) go to the attendees by email.
- Reopen (the meeting's owner, or a company admin) on a signed version: the next version starts as a draft copy;
  the old one is Superseded. Nothing is ever deleted.
"""
import io
from datetime import timedelta
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format

from cadence import access, resolutions, services, transcribe
from cadence.models import AgendaItem, Attendee, Item, Meeting, MinutesComment, MinutesVersion
from org import rules

SECTION_TITLES = {AgendaItem.AGENDA: "Agenda", AgendaItem.GENERAL: "General",
                  AgendaItem.MATTERS: "Matters Arising"}


def _d(value, fmt="j F Y"):
    return date_format(timezone.localtime(value) if hasattr(value, "tzinfo") and value.tzinfo else value, fmt) \
        if value else ""


def _t(value):
    return timezone.localtime(value).strftime("%H:%M") if value else ""


def _item(i):
    rating = i.rating or {}
    return {"code": i.code, "kind": i.kind, "kind_label": i.get_kind_display(), "title": i.title,
            "description": i.description, "responsible": i.responsible.name if i.responsible else "",
            "due": _d(i.due_date, "j M Y") if i.due_date else "",
            "rating": f"{rating.get('band', '')} {rating.get('score', '')}".strip() if rating else "",
            "status": i.get_status_display(), "deferred": i.deferred, "progress": i.progress,
            "resolution": i.requires_resolution}


def _carried(m):
    """Items carried into the meeting: still open, or closed during it."""
    earlier = (Q(home_meeting__series=m.series, home_meeting__start__lt=m.start)
               | Q(shares__series=m.series, shares__active=True)) & ~Q(home_meeting=m)
    during = Q(closed_at__gte=m.actual_start) if m.actual_start else Q(pk__in=[])
    if m.actual_end:
        during &= Q(closed_at__lte=m.actual_end)
    return list(Item.objects.filter(earlier).filter(~Q(status__in=Item.FINISHED) | during)
                .exclude(status=Item.DISMISSED).exclude(home_meeting__status=Meeting.CANCELLED).distinct()
                .select_related("responsible").prefetch_related("topics"))


def build(m):
    """The minutes' content from the meeting (facts only; `text` of each point starts as the room's notes)."""
    attendees = list(m.attendees.select_related("person"))

    def who(a):
        bits = []
        if m.chair_id == a.person_id:
            bits.append("Chair")
        if m.secretary_id == a.person_id:
            bits.append("Secretary")
        if a.attendance == Attendee.LATE and a.minutes_late:
            bits.append(f"late, {a.minutes_late} min")
        if a.left_at:
            bits.append(f"left {_t(a.left_at)}")
        if a.external and a.person.organisation:
            bits.append(a.person.organisation)
        return a.person.name + (f" ({', '.join(bits)})" if bits else "")

    here = [a for a in attendees if a.attendance in (Attendee.PRESENT, Attendee.LATE)]
    own = [i for i in m.home_items.exclude(status=Item.DISMISSED).select_related("responsible", "agenda_item")]
    carried = _carried(m)
    sections = []
    used = set()
    for section, label in AgendaItem.SECTIONS:
        for it in services.tree(m, section):
            items = [_item(i) for i in own if i.agenda_item_id == it.pk]
            used.update(i.pk for i in own if i.agenda_item_id == it.pk)
            carried_here = [_item(i) for i in services.carried_for(it, carried)] if section == AgendaItem.MATTERS \
                else []
            sections.append({"key": f"item:{it.pk}", "section": section, "section_title": label, "no": it.no,
                             "level": it.level, "title": it.title, "text": it.notes.strip(), "items": items,
                             "carried": carried_here, "deferred": it.deferred,
                             "presenter": it.presenter.name if it.presenter else ""})
    loose = [_item(i) for i in own if i.pk not in used]
    if loose:
        sections.append({"key": "other", "section": "other", "section_title": "Other Items", "no": "",
                         "level": 1, "title": "Captured During the Meeting", "text": "", "items": loose,
                         "carried": [], "deferred": False, "presenter": ""})
    q = services.quorum(m)
    nxt = m.next_meeting
    company = m.node.company if hasattr(m.node, "company") else m.node
    return {
        "title": m.title, "company": str(company or m.node), "level": str(m.node), "type": str(m.meeting_type),
        "date": _d(m.actual_start or m.start, "l j F Y"), "venue": m.location or m.get_venue_display(),
        "online": m.get_venue_display() if m.online else "",
        "started": _t(m.actual_start), "closed": _t(m.actual_end), "status": m.status,
        "adjourned": m.adjourned_reason if m.status == Meeting.ADJOURNED else "",
        "chair": m.chair.name if m.chair else "", "secretary": m.secretary.name if m.secretary else "",
        "present": [who(a) for a in here if not a.external],
        "in_attendance": [who(a) for a in here if a.external],
        "apologies": [a.person.name for a in attendees if a.attendance == Attendee.APOLOGY],
        "absent": [a.person.name for a in attendees if a.attendance == Attendee.ABSENT],
        "quorum": ("Quorum met: " if q["ok"] else "Quorum not met: ") + q["text"] if m.roll_call_done else "",
        "inquorate_note": "Discussion only: no decisions could be taken." if m.inquorate else "",
        "recording": m.recording_on, "notice": _t(m.notice_given),
        "purpose": m.purpose, "objectives": m.objective_list(),
        "previous": (f"The minutes of the previous meeting ({m.previous().title}, "
                     f"{_d(m.previous().actual_start or m.previous().start)}) were noted as a true record."
                     if m.previous_minutes_noted and m.previous() else ""),
        "sections": sections,
        "closed_since": [_item(i) for i in services.closed_since(m)] if m.actual_start else [],
        "resolutions": [_resolution(r) for r in resolutions.for_meeting(m)],
        "written_resolutions": [_resolution(r) for r in resolutions.noted_since(m)],
        "next": (f"{_d(nxt.start, 'l j F Y')} at {_t(nxt.start)}" if nxt
                 else f"None ({m.no_next_reason})" if m.no_next_reason else "To be set"),
        "opening": "", "closing": "",
    }


def _resolution(r):
    t = r.result or {}
    votes = f"for {t.get('for', 0)}, against {t.get('against', 0)}, abstained {t.get('abstain', 0)}" if t else ""
    return {"number": r.number, "title": r.title, "wording": r.wording, "kind": r.get_kind_display(),
            "status": r.get_status_display(), "votes": votes,
            "signed": _d(r.signed_at) if r.signed_at else ""}


def _merge(new, old):
    """Keep the secretary's text when the facts are refreshed."""
    texts = {s["key"]: s["text"] for s in old.get("sections", [])}
    for s in new["sections"]:
        if s["key"] in texts:
            s["text"] = texts[s["key"]]
    new["opening"], new["closing"] = old.get("opening", ""), old.get("closing", "")
    return new


def current(m):
    return m.minutes_versions.order_by("-number").first()


@transaction.atomic
def start(m, user=None):
    """Version 1, a draft, when the meeting closes or adjourns (once)."""
    if m.minutes_versions.exists():
        return current(m)
    return MinutesVersion.objects.create(meeting=m, number=1, content=build(m), created_by=user)


def _need(v, *statuses):
    if v.status not in statuses:
        raise ValidationError("The minutes aren't at that stage.")


@transaction.atomic
def save_text(v, texts, opening="", closing=""):
    _need(v, MinutesVersion.DRAFT)
    content = dict(v.content)
    for s in content.get("sections", []):
        if s["key"] in texts:
            s["text"] = texts[s["key"]].strip()
    content["opening"], content["closing"] = opening.strip(), closing.strip()
    v.content = content
    v.save(update_fields=["content"])


@transaction.atomic
def refresh(v):
    _need(v, MinutesVersion.DRAFT)
    v.content = _merge(build(v.meeting), v.content)
    v.save(update_fields=["content"])


def reviewers(m):
    """Attendees who were there, plus the chair: the people asked to review."""
    people = [a.person for a in m.attendees.select_related("person")
              if a.attendance in (Attendee.PRESENT, Attendee.LATE)]
    if m.chair and m.chair not in people:
        people.append(m.chair)
    return people


@transaction.atomic
def send_for_review(v, request_account=None):
    from cadence import mail

    _need(v, MinutesVersion.DRAFT)
    m = v.meeting
    days = m.rule("review_days")
    v.status, v.review_sent = MinutesVersion.REVIEW, timezone.now()
    v.review_deadline = v.review_sent + timedelta(days=int(days or 3))
    v.save(update_fields=["status", "review_sent", "review_deadline"])
    if request_account is not None:
        mail.minutes_review(request_account, v, reviewers(m))


def can_comment(user, v):
    person = access.person_of(user)
    return (person is not None and v.review_open
            and (person in reviewers(v.meeting) or access.can_run(user, v.meeting)))


@transaction.atomic
def comment(v, person, text, section="", suggestion=""):
    """A reviewer's comment, optionally with new wording for one section (applied if the secretary accepts it)."""
    if not v.review_open:
        raise ValidationError("The review is closed.")
    text, suggestion = text.strip(), suggestion.strip()
    titles = {s["key"]: f"{s['no']} {s['title']}".strip() for s in v.content.get("sections", [])}
    if section and section not in titles:
        section = ""
    if suggestion and not section:
        raise ValidationError("Pick the point the new wording is for.")
    if suggestion and suggestion == section_text(v, section):
        suggestion = ""
    if not text and not suggestion:
        raise ValidationError("Type your comment.")
    return MinutesComment.objects.create(version=v, person=person, text=text or "Suggested new wording.",
                                         suggestion=suggestion, section=section,
                                         section_title=titles.get(section, "")[:260])


def section_text(v, key):
    return next((s.get("text", "") for s in v.content.get("sections", []) if s["key"] == key), "")


def _set_section(v, key, text):
    """Change one point's text while the minutes are in review; the text at the start of the review is kept so
    reviewers can see what changed."""
    content = dict(v.content)
    for s in content.get("sections", []):
        if s["key"] == key:
            if "review_was" not in s:
                s["review_was"] = s.get("text", "")
            s["text"] = text.strip()
            s["changed"] = s["text"] != s["review_was"]
            break
    else:
        raise ValidationError("That point isn't in the minutes.")
    v.content = content
    v.save(update_fields=["content"])


@transaction.atomic
def decide(c, decision, person, answer=""):
    """Accept or reject once; a decided comment is locked. Accepting a suggestion puts its wording into the minutes
    straight away; accepting a plain comment leaves a change for the secretary to make (`edit`, `mark_done`)."""
    if c.version.status != MinutesVersion.REVIEW:
        raise ValidationError("The review is over.")
    if c.status != MinutesComment.OPEN:
        raise ValidationError("That comment was already dealt with.")
    if decision not in (MinutesComment.ACCEPTED, MinutesComment.REJECTED):
        raise ValidationError("Accept or reject.")
    answer = answer.strip()[:500]
    if decision == MinutesComment.REJECTED and not answer:
        raise ValidationError("Say why the comment is rejected.")
    c.status, c.decided_by, c.decided_at, c.answer = decision, person, timezone.now(), answer
    if decision == MinutesComment.ACCEPTED and c.suggestion:
        v = c.version
        c.old_text = section_text(v, c.section)
        _set_section(v, c.section, c.suggestion)
        c.new_text, c.done_by, c.done_at = section_text(v, c.section), person, timezone.now()
    c.save()


@transaction.atomic
def edit(v, key, text, person, comment=None):
    """The secretary changes a point's text during the review (no going back to draft). With an accepted comment,
    that comment is marked done with the change it led to."""
    _need(v, MinutesVersion.REVIEW)
    if comment is not None and not comment.to_do:
        raise ValidationError("That comment has no change waiting.")
    old = section_text(v, key)
    _set_section(v, key, text)
    if comment is not None:
        comment.old_text, comment.new_text = old, section_text(v, key)
        comment.done_by, comment.done_at = person, timezone.now()
        comment.save(update_fields=["old_text", "new_text", "done_by", "done_at"])


@transaction.atomic
def mark_done(c, person):
    """An accepted comment whose change was made some other way (for example in several points)."""
    _need(c.version, MinutesVersion.REVIEW)
    if not c.to_do:
        raise ValidationError("That comment has no change waiting.")
    c.done_by, c.done_at = person, timezone.now()
    c.save(update_fields=["done_by", "done_at"])


def waiting(v):
    """Comments that still hold up approval: open ones and accepted ones whose change isn't made."""
    return [c for c in v.comments.all() if c.status == MinutesComment.OPEN or c.to_do]


def comments_visible_to_all(m):
    return bool(rules.value("minutes_comments_visible_to_all", m.node))


@transaction.atomic
def approve(v, person):
    _need(v, MinutesVersion.REVIEW)
    if v.meeting.chair_id != getattr(person, "pk", None):
        raise ValidationError("Only the chair approves the minutes.")
    if v.comments.filter(status=MinutesComment.OPEN).exists():
        raise ValidationError("Accept or reject every comment first.")
    if any(c.to_do for c in v.comments.all()):
        raise ValidationError("Some accepted comments still need their change made in the minutes.")
    v.status, v.approved_by, v.approved_at = MinutesVersion.APPROVED, person, timezone.now()
    v.save(update_fields=["status", "approved_by", "approved_at"])


def signature_rule(m):
    return rules.value("signature_minutes", m.node)


@transaction.atomic
def sign(v, person, ip=None, user=None):
    """In-app sign-off by the chair: name, time and IP are kept, the PDF is made and stored."""
    from records import documents

    _need(v, MinutesVersion.APPROVED)
    if v.meeting.chair_id != getattr(person, "pk", None):
        raise ValidationError("Only the chair signs the minutes.")
    if v.sign_requests.filter(status="sent").exists():
        raise ValidationError("A Zoho Sign request is waiting for the chair. Cancel it first to sign in the app.")
    v.status, v.signed_by, v.signed_at, v.signed_ip, v.sign_method = (
        MinutesVersion.SIGNED, person, timezone.now(), ip, "in_app")
    pdf = minutes_pdf(v)
    name = f"Minutes - {v.meeting.title} - v{v.number}.pdf".replace("/", "-")
    upload = ContentFile(pdf, name=name)
    upload.content_type = "application/pdf"
    v.pdf = documents.store(upload, title=f"Minutes: {v.meeting.title} (version {v.number})", user=user,
                            node=v.meeting.node, attached_to=v, section="minutes")
    v.save(update_fields=["status", "signed_by", "signed_at", "signed_ip", "sign_method", "pdf"])
    from compliance.services import minutes_signed

    minutes_signed(v, person)   # requirements asking for this meeting type's signed minutes close themselves
    return v


@transaction.atomic
def sign_zoho(v, req):
    """The chair signed through Zoho Sign (cadence/zoho_sign.check): Zoho's signed PDF is the minutes PDF."""
    _need(v, MinutesVersion.APPROVED)
    v.status, v.signed_by, v.signed_at, v.signed_ip = MinutesVersion.SIGNED, req.signer, req.signed_at, None
    v.sign_method = "zoho_sign_advanced" if req.advanced else "zoho_sign"
    v.pdf = req.signed_pdf
    v.save(update_fields=["status", "signed_by", "signed_at", "signed_ip", "sign_method", "pdf"])
    from compliance.services import minutes_signed

    minutes_signed(v, req.signer)
    return v


def can_reopen(user, v):
    person = access.person_of(user)
    m = v.meeting
    return user.is_superuser or (person is not None and (m.owner_id == person.pk or access.is_admin_at(person, m.node)))


@transaction.atomic
def reopen(v, person, reason, user=None):
    _need(v, MinutesVersion.SIGNED)
    if not reason.strip():
        raise ValidationError("Say why the minutes are reopened.")
    v.status, v.reopened_by, v.reopened_at, v.reopen_reason = (
        MinutesVersion.SUPERSEDED, person, timezone.now(), reason.strip()[:300])
    v.save(update_fields=["status", "reopened_by", "reopened_at", "reopen_reason"])
    content = _merge(build(v.meeting), v.content)
    return MinutesVersion.objects.create(meeting=v.meeting, number=v.number + 1, content=content, created_by=user)


def recipients(m):
    """Everyone invited with an email (attendees and the people in roles), once each."""
    seen, out = set(), []
    for p in [a.person for a in m.attendees.select_related("person")] + m.people_in_roles():
        if p.email and p.pk not in seen:
            seen.add(p.pk)
            out.append(p)
    return out


def send_out(v, people, user, request_account, note=""):
    """Email the signed minutes PDF and the full transcript (PDF) to the people chosen."""
    from cadence import mail

    _need(v, MinutesVersion.SIGNED)
    if not people:
        raise ValidationError("Choose who gets the minutes.")
    attachments = [(v.pdf.original_name, v.pdf.file.open("rb").read(), "application/pdf")]
    rows = transcribe.lines(v.meeting)
    if rows:
        attachments.append((f"Transcript - {v.meeting.title}.pdf".replace("/", "-"), transcript_pdf(v.meeting),
                            "application/pdf"))
    sent = mail.minutes_out(request_account, v, people, attachments, note=note, has_transcript=bool(rows))
    v.sent_out, v.sent_out_by = timezone.now(), user
    v.sent_to = sorted(set(v.sent_to) | {p.email for p in sent})
    v.save(update_fields=["sent_out", "sent_out_by", "sent_to"])
    return sent


# ---------------------------------------------------------------- PDFs

def _styles():
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    base = getSampleStyleSheet()
    navy = colors.HexColor("#14324a")
    return {
        "title": ParagraphStyle("t", parent=base["Title"], fontSize=17, leading=21, textColor=navy, alignment=0,
                                spaceAfter=4),
        "sub": ParagraphStyle("s", parent=base["Normal"], fontSize=9.5, leading=13, textColor=colors.HexColor("#555")),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=12.5, leading=16, textColor=navy,
                             spaceBefore=10, spaceAfter=3),
        "h3": ParagraphStyle("h3", parent=base["Heading3"], fontSize=10.5, leading=14, spaceBefore=7, spaceAfter=2),
        "p": ParagraphStyle("p", parent=base["Normal"], fontSize=10, leading=14, spaceAfter=4),
        "item": ParagraphStyle("i", parent=base["Normal"], fontSize=9.5, leading=13, leftIndent=12, spaceAfter=2),
        "small": ParagraphStyle("sm", parent=base["Normal"], fontSize=8.5, leading=11,
                                textColor=colors.HexColor("#555")),
        "line": ParagraphStyle("l", parent=base["Normal"], fontSize=9.5, leading=13, leftIndent=58,
                               firstLineIndent=-58, spaceAfter=3),
    }


def _x(text):
    return escape(text or "").replace("\n", "<br/>")


def _footer(title):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillGray(0.4)
        canvas.drawString(doc.leftMargin, 12 * 2.83, title[:110])
        canvas.drawRightString(doc.pagesize[0] - doc.rightMargin, 12 * 2.83, f"Page {doc.page}")
        canvas.restoreState()
    return draw


def _doc(buf, title):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate

    return SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                             bottomMargin=20 * mm, title=title)


def _item_line(i):
    bits = [f"<b>{escape(i['kind_label'].upper())}</b> {escape(i['code'])} {_x(i['title'])}"]
    if i["responsible"]:
        bits.append(escape(i["responsible"]))
    if i["due"]:
        bits.append(escape(i["due"]))
    if i["rating"]:
        bits.append(escape(i["rating"]))
    if i.get("resolution"):
        bits.append("requires a resolution")
    if i["deferred"]:
        bits.append("deferred to the next meeting")
    return " · ".join(bits)


def minutes_pdf(v):
    from reportlab.platypus import Paragraph, Spacer

    c, st = v.content, _styles()
    title = f"Minutes: {c.get('title', v.meeting.title)}"
    buf = io.BytesIO()
    doc = _doc(buf, title)
    out = [Paragraph(_x(title), st["title"]),
           Paragraph(_x(f"{c.get('company')} · {c.get('type')} · {c.get('date')}"), st["sub"]),
           Paragraph(_x(f"Venue: {c.get('venue')}" + (f" and {c['online']}" if c.get("online")
                                                       and c.get("online") != c.get("venue") else "")
                        + (f" · Started {c['started']}" if c.get("started") else "")
                        + (f" · Closed {c['closed']}" if c.get("closed") else "")), st["sub"]),
           Paragraph(_x(f"Version {v.number}"), st["sub"]), Spacer(1, 8)]
    out.append(Paragraph("Attendance", st["h2"]))
    out.append(Paragraph(f"<b>Present:</b> {_x(', '.join(c.get('present') or []) or 'none recorded')}", st["p"]))
    if c.get("in_attendance"):
        out.append(Paragraph(f"<b>In attendance:</b> {_x(', '.join(c['in_attendance']))}", st["p"]))
    out.append(Paragraph(f"<b>Apologies:</b> {_x(', '.join(c.get('apologies') or []) or 'none')}", st["p"]))
    if c.get("absent"):
        out.append(Paragraph(f"<b>Absent:</b> {_x(', '.join(c['absent']))}", st["p"]))
    for key in ("quorum", "inquorate_note"):
        if c.get(key):
            out.append(Paragraph(_x(c[key]), st["p"]))
    if c.get("recording") and c.get("notice"):
        out.append(Paragraph(_x(f"The chair gave notice at {c['notice']} that the meeting is recorded and "
                                "transcribed for the minutes."), st["p"]))
    if c.get("opening"):
        out.append(Paragraph(_x(c["opening"]), st["p"]))
    if c.get("purpose") or c.get("objectives"):
        out.append(Paragraph("Purpose and Objectives", st["h2"]))
        if c.get("purpose"):
            out.append(Paragraph(_x(c["purpose"]), st["p"]))
        for o in c.get("objectives") or []:
            out.append(Paragraph("• " + _x(o), st["item"]))
    if c.get("previous"):
        out.append(Paragraph("Previous Minutes", st["h2"]))
        out.append(Paragraph(_x(c["previous"]), st["p"]))
    last_section = None
    for s in c.get("sections", []):
        if s["section"] != last_section:
            out.append(Paragraph(_x(s["section_title"]), st["h2"]))
            last_section = s["section"]
        out.append(Paragraph(_x(f"{s['no']} {s['title']}".strip()), st["h3"]))
        if s.get("text"):
            out.append(Paragraph(_x(s["text"]), st["p"]))
        if s.get("deferred"):
            out.append(Paragraph("Deferred to the next meeting.", st["p"]))
        for i in s.get("carried") or []:
            line = _item_line(i) + f" · {escape(i['status'])}"
            if i.get("progress"):
                line += f" · {_x(i['progress'])}"
            out.append(Paragraph(line, st["item"]))
        for i in s.get("items") or []:
            out.append(Paragraph(_item_line(i), st["item"]))
            if i.get("description"):
                out.append(Paragraph(_x(i["description"]), st["item"]))
    if c.get("resolutions"):
        out.append(Paragraph("Resolutions", st["h2"]))
        for r in c["resolutions"]:
            head = f"<b>{escape(r['number'] or r['kind'] + ' resolution')}</b>: {_x(r['title'])} · {escape(r['status'])}"
            out.append(Paragraph(head + (f" ({escape(r['votes'])})" if r["votes"] else ""), st["item"]))
            out.append(Paragraph(_x(r["wording"]), st["item"]))
    if c.get("written_resolutions"):
        out.append(Paragraph("Written Resolutions Passed Since Last Meeting", st["h2"]))
        for r in c["written_resolutions"]:
            out.append(Paragraph(f"<b>{escape(r['number'])}</b>: {_x(r['title'])}, signed {escape(r['signed'])}",
                                 st["item"]))
    if c.get("closed_since"):
        out.append(Paragraph("Closed Since Last Meeting", st["h2"]))
        for i in c["closed_since"]:
            out.append(Paragraph(_item_line(i) + f" · {escape(i['status'])}", st["item"]))
    out.append(Paragraph("Next Meeting", st["h2"]))
    out.append(Paragraph(_x(c.get("next") or "To be set"), st["p"]))
    if c.get("adjourned"):
        out.append(Paragraph(_x(f"The meeting was adjourned: {c['adjourned']}"), st["p"]))
    if c.get("closing"):
        out.append(Paragraph(_x(c["closing"]), st["p"]))
    if c.get("closed"):
        out.append(Paragraph(_x(f"The meeting closed at {c['closed']}."), st["p"]))
    out.append(Spacer(1, 14))
    if v.signed_at:
        out.append(Paragraph("Signed", st["h2"]))
        out.append(Paragraph(_x(f"{v.signed_by.name if v.signed_by else ''} (Chair), "
                                f"{_d(v.signed_at, 'j F Y')} at {_t(v.signed_at)}"), st["p"]))
        out.append(Paragraph(_x("Signed in the app" + (f" from {v.signed_ip}" if v.signed_ip else "")
                                + (f"; approved {_d(v.approved_at, 'j F Y')} {_t(v.approved_at)}"
                                   if v.approved_at else "") + "."), st["small"]))
    doc.build(out, onFirstPage=_footer(title), onLaterPages=_footer(title))
    return buf.getvalue()


def transcript_pdf(m):
    from reportlab.platypus import Paragraph, Spacer

    st = _styles()
    title = f"Transcript: {m.title}"
    buf = io.BytesIO()
    doc = _doc(buf, title)
    rows = transcribe.lines(m)
    out = [Paragraph(_x(title), st["title"]),
           Paragraph(_x(f"{m.node} · {m.meeting_type} · {_d(m.actual_start or m.start, 'l j F Y')}"), st["sub"]),
           Paragraph("Made automatically from the meeting's recording; names are matched to voices by the "
                     "secretary. Times are from the start of the meeting.", st["small"]), Spacer(1, 8)]
    for r in rows:
        out.append(Paragraph(f"<font color='#666'>{escape(r['at'])}</font>&nbsp;&nbsp;<b>{escape(r['name'])}:</b> "
                             f"{_x(r['text'])}", st["line"]))
    if not rows:
        out.append(Paragraph("No transcript.", st["p"]))
    doc.build(out, onFirstPage=_footer(title), onLaterPages=_footer(title))
    return buf.getvalue()
