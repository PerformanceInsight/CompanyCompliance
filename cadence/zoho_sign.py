"""Zoho Sign for minutes and resolutions (design: Integrations; spike: spikes/release1/zoho/spike_zoho.py, passed
2026-12-16). Release 1 = an ordinary electronic signature; "advanced" (TrustFactory, allowed_cloud_provider_ids [90])
only where the company's rule asks for it, and only signers registered with TrustFactory can use it.

- When: the company's rule `signature_minutes` / `signature_resolutions` is "electronic" or "advanced" and the company
  has connected Zoho Sign in Admin › Integrations. Signing in the app stays available alongside (rule "in_app", no
  connection, or the chair chooses it); one route at a time: while a request waits, the in-app sign is refused.
- One request = one document, one signer (`SignRequest`):
  * minutes: the approved minutes PDF plus a signature page, to the chair. Signed in Zoho = the minutes are signed
    (`minutes.sign_zoho`): Zoho's signed PDF becomes the minutes PDF, the completion certificate is kept.
  * resolution at a meeting: the passed resolution, to the chair; signed = `resolutions.sign_zoho` (register number
    and the app's PDF as usual, Zoho's signed copy and certificate kept with it).
  * written resolution: one request per signatory when it is circulated. Signing = agree, declining (with a reason)
    = disagree (`resolutions.sign_written`); signing in the app instead is still possible and cancels the request.
    Requests still open when the resolution is issued, lapses or is withdrawn are cancelled.
- The office server can't take Zoho's webhooks, so the worker polls open requests (`poll`, every
  SIGN_CHECK_SECONDS) and the pages have Check Now. Nothing is deleted: a declined, expired or cancelled request stays
  as the record and a new one can be sent.
- The signature page is drawn by the app, so the signature field's place is known: Zoho takes positions in PDF
  points from the page's top-left corner.
"""
import io
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from cadence import calendars
from cadence.calendars import CalendarError
from cadence.models import CalendarConnection, MinutesVersion, Resolution, ResolutionVote, SignRequest

log = logging.getLogger("core")

TIMEOUT = 60
TRUSTFACTORY = 90                       # Zoho Sign's cloud provider id for TrustFactory (SA advanced e-signature)
EXPIRY_DAYS = 14                        # minutes and meeting resolutions
PAGE_W, PAGE_H = 595.27, 841.89         # A4 in points, as the app's PDFs
BOX = {"x": 72, "top": 300, "w": 220, "h": 60}    # the signature field on the signature page (from the top-left)


# ---------------------------------------------------------------- connection

def connection(company):
    if company is None:
        return None
    return CalendarConnection.objects.filter(company=company, provider=CalendarConnection.ZOHO_SIGN).first()


def available(company):
    return connection(company) is not None and calendars.configured(CalendarConnection.ZOHO_SIGN)


def wanted(rule):
    """The company's signature rule asks for Zoho Sign (ordinary or advanced)."""
    return rule in ("electronic", "advanced")


def _host(conn):
    return calendars._zoho_host(conn.accounts_server or "https://accounts.zoho.com")


def _token(conn):
    t = calendars._http("POST", f"https://accounts.{_host(conn)}/oauth/v2/token", form={
        "client_id": settings.ZOHO_CLIENT_ID, "client_secret": settings.ZOHO_CLIENT_SECRET,
        "grant_type": "refresh_token", "refresh_token": calendars.decrypt(conn.token)})
    if "access_token" not in t:
        raise CalendarError(t.get("error") or "Zoho refused the stored sign-in. Connect Zoho Sign again.")
    return t["access_token"]


def _http(method, url, token, *, form=None, files=None, raw=False):
    """Plain HTTP with multipart for the upload (standard library, as the spike)."""
    hdr = {"Authorization": f"Zoho-oauthtoken {token}"}
    data = None
    if files is not None:
        b = uuid.uuid4().hex
        parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in (form or {}).items()]
        for k, (name, content, ctype) in files.items():
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                         f'Content-Type: {ctype}\r\n\r\n'.encode() + content + b"\r\n")
        data = b"".join(parts) + f"--{b}--\r\n".encode()
        hdr["Content-Type"] = f"multipart/form-data; boundary={b}"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdr["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method=method, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
            return body if raw else (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")[:400]
        raise CalendarError(f"Zoho Sign answered {e.code}: {text}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise CalendarError(f"Could not reach Zoho Sign: {e}") from None


class Client:
    def __init__(self, conn):
        if conn is None or not calendars.configured(CalendarConnection.ZOHO_SIGN):
            raise CalendarError("Zoho Sign isn't connected for this company (Admin › Integrations).")
        self.conn = conn
        self.base = f"https://sign.{_host(conn)}/api/v1"
        self._tok = None

    def call(self, method, path, **kw):
        if self._tok is None:
            self._tok = _token(self.conn)
        return _http(method, self.base + path, self._tok, **kw)

    def send(self, *, name, pdf, filename, signer_name, signer_email, page_no, advanced, days, note=""):
        """Upload the PDF as a draft request, place the signature field on the signature page, submit. Returns the
        request id."""
        action = {"recipient_name": signer_name, "recipient_email": signer_email, "action_type": "SIGN",
                  "signing_order": 0, "verify_recipient": False}
        if advanced:
            action["allowed_cloud_provider_ids"] = [TRUSTFACTORY]
        data = {"requests": {"request_name": name[:250], "expiration_days": max(1, min(int(days), 90)),
                             "is_sequential": True, "email_reminders": True, "reminder_period": 2,
                             "notes": note[:500], "actions": [action]}}
        r = self.call("POST", "/requests", form={"data": json.dumps(data)},
                      files={"file": (filename, pdf, "application/pdf")}).get("requests") or {}
        try:
            rid, aid = r["request_id"], r["actions"][0]["action_id"]
            did = r["document_ids"][0]["document_id"]
        except (KeyError, IndexError, TypeError):
            raise CalendarError("Zoho Sign didn't accept the document.") from None
        action.update({"action_id": aid, "fields": [{
            "document_id": did, "field_name": "Signature", "field_label": "Signature",
            "field_type_name": "Signature", "page_no": page_no, "x_coord": str(BOX["x"]),
            "y_coord": str(BOX["top"]), "abs_width": str(BOX["w"]), "abs_height": str(BOX["h"]),
            "is_mandatory": True}]})
        self.call("POST", f"/requests/{rid}/submit", form={"data": json.dumps({"requests": {"actions": [action]}})})
        return str(rid)

    def details(self, rid):
        return self.call("GET", f"/requests/{rid}").get("requests") or {}

    def signed_pdf(self, rid):
        return self.call("GET", f"/requests/{rid}/pdf", raw=True)

    def certificate(self, rid):
        return self.call("GET", f"/requests/{rid}/completioncertificate", raw=True)

    def recall(self, rid):
        return self.call("POST", f"/requests/{rid}/recall")


# ---------------------------------------------------------------- the PDF with its signature page

def signature_page(title, lines, signer, role):
    """One A4 page: what is being signed, the signer, and a box where Zoho Sign puts the signature field."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = PAGE_H - 72
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, "Signature")
    c.setFont("Helvetica", 10)
    y -= 24
    c.drawString(72, y, title[:95])
    for line in lines:
        y -= 16
        c.drawString(72, y, line[:100])
    top = PAGE_H - BOX["top"]
    c.setStrokeGray(0.6)
    c.rect(BOX["x"], top - BOX["h"], BOX["w"], BOX["h"])
    c.setFont("Helvetica", 10)
    c.drawString(BOX["x"], top - BOX["h"] - 16, f"{signer} ({role})")
    c.setFont("Helvetica", 8)
    c.setFillGray(0.4)
    c.drawString(BOX["x"], top - BOX["h"] - 30, "Signed electronically through Zoho Sign; the date and time are on "
                                                  "the completion certificate.")
    c.showPage()
    c.save()
    return buf.getvalue()


def with_signature_page(pdf, page):
    """The document followed by the signature page; returns (bytes, 0-based index of the signature page)."""
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    for src in (pdf, page):
        for p in PdfReader(io.BytesIO(src)).pages:
            w.add_page(p)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue(), len(w.pages) - 1


def _store(data, name, title, node, attached_to, section, user=None):
    from records import documents

    upload = ContentFile(data, name=name.replace("/", "-")[:200])
    upload.content_type = "application/pdf"
    return documents.store(upload, title=title, user=user, node=node, attached_to=attached_to, section=section)


def _send(*, kind, company, signer, role, title, pdf, lines, filename, attached_to, node, user, advanced, days,
          note, **links):
    if not signer.email:
        raise ValidationError(f"{signer} has no email address, so Zoho Sign can't reach them.")
    full, page_no = with_signature_page(pdf, signature_page(title, lines, signer.name, role))
    client = Client(connection(company))
    try:
        rid = client.send(name=title, pdf=full, filename=filename, signer_name=signer.name,
                          signer_email=signer.email, page_no=page_no, advanced=advanced, days=days, note=note)
    except CalendarError as exc:
        raise ValidationError(f"Zoho Sign: {exc}") from None
    doc = _store(full, filename, f"Sent to Zoho Sign: {title} ({signer.name})", node, attached_to, "signing", user)
    return SignRequest.objects.create(kind=kind, company=company, signer=signer, signer_name=signer.name,
                                      signer_email=signer.email, advanced=advanced, request_id=rid, sent_by=user,
                                      sent_pdf=doc, **links)


def open_requests(obj):
    return obj.sign_requests.filter(status__in=SignRequest.OPEN)


# ---------------------------------------------------------------- minutes

def send_minutes(v, user=None):
    from cadence import minutes

    m = v.meeting
    if v.status != MinutesVersion.APPROVED:
        raise ValidationError("Approved minutes are sent for signature.")
    if m.chair is None:
        raise ValidationError("The meeting has no chair to sign.")
    if open_requests(v).exists():
        raise ValidationError("A Zoho Sign request is already waiting for the chair.")
    rule = minutes.signature_rule(m)
    company = m.node.company
    title = f"Minutes: {m.title} (version {v.number})"
    when = timezone.localtime(m.actual_start or m.start)
    return _send(kind=SignRequest.MINUTES, company=company, signer=m.chair, role="Chair", title=title,
                 pdf=minutes.minutes_pdf(v), filename=f"Minutes - {m.title} - v{v.number} - for signature.pdf",
                 lines=[f"{company.name} · {m.meeting_type} · {when:%d %B %Y}",
                        "Signed by the chair as a true record of the meeting."],
                 attached_to=v, node=m.node, user=user, advanced=rule == "advanced", days=EXPIRY_DAYS,
                 note="Please sign the approved minutes.", minutes=v)


# ---------------------------------------------------------------- resolutions

def send_resolution(res, user=None):
    """A resolution passed at a meeting, to the chair of that meeting."""
    from cadence import resolutions

    if res.route != Resolution.MEETING or res.status != Resolution.PASSED:
        raise ValidationError("Only a passed resolution is sent for signature.")
    chair = res.meeting.chair if res.meeting_id else None
    if chair is None:
        raise ValidationError("The meeting has no chair to sign.")
    if open_requests(res).exists():
        raise ValidationError("A Zoho Sign request is already waiting for the chair.")
    title = f"Resolution: {res.title}"
    return _send(kind=SignRequest.RESOLUTION, company=res.company, signer=chair, role="Chair", title=title,
                 pdf=resolutions.resolution_pdf(res), filename=f"Resolution - {res.title} - for signature.pdf",
                 lines=[f"{res.company.name} · {res.get_kind_display()} resolution passed at {res.meeting.title}",
                        "Signed by the chair of the meeting. The register number is given once it is signed."],
                 attached_to=res, node=res.company, user=user,
                 advanced=resolutions.signature_rule(res) == "advanced", days=EXPIRY_DAYS,
                 note="Please sign the resolution passed at the meeting.", resolution=res)


def send_written(res, user=None):
    """A circulated written resolution: one request per signatory still to sign. Returns (sent, problems); a
    signatory Zoho can't reach still signs in the app (the app's email went to everyone)."""
    from cadence import resolutions

    if res.route != Resolution.WRITTEN or res.status not in (Resolution.CIRCULATING, Resolution.PASSED):
        raise ValidationError("Only a circulating written resolution is sent for signature.")
    days = math.ceil((res.deadline - timezone.now()).total_seconds() / 86400) if res.deadline else EXPIRY_DAYS
    pdf = resolutions.resolution_pdf(res)
    advanced = resolutions.signature_rule(res) == "advanced"
    sent, problems = [], []
    asked = set(res.sign_requests.filter(circulation=res.circulation, status__in=SignRequest.OPEN)
                .values_list("signer_id", flat=True))
    for vote in resolutions.current_votes(res):
        if vote.vote or vote.person_id in asked:
            continue
        try:
            sent.append(_send(
                kind=SignRequest.WRITTEN_VOTE, company=res.company, signer=vote.person, role="Signatory",
                title=f"Written resolution: {res.title}", pdf=pdf,
                filename=f"Written resolution - {res.title} - {vote.person.name}.pdf",
                lines=["Signing means I agree with the resolution above.",
                       "To disagree, decline in Zoho Sign and give the reason.",
                       f"Sign by {timezone.localtime(res.deadline):%d %B %Y %H:%M}." if res.deadline else ""],
                attached_to=res, node=res.company, user=user, advanced=advanced, days=days,
                note="Please read the resolution: sign to agree, or decline to disagree.",
                resolution=res, vote=vote, circulation=res.circulation))
        except ValidationError as exc:
            problems.append(f"{vote.person}: {' '.join(exc.messages)}")
    return sent, problems


# ---------------------------------------------------------------- cancel, check and apply

def cancel(req, reason="", user=None):
    """Recall the request at Zoho (best effort: a request already finished there is checked instead)."""
    if not req.open:
        return req
    try:
        Client(connection(req.company)).recall(req.request_id)
    except CalendarError as exc:
        req.error = str(exc)[:500]
    req.status, req.finished_at = SignRequest.RECALLED, timezone.now()
    req.reason = (reason or "Cancelled.")[:500]
    req.save(update_fields=["status", "finished_at", "reason", "error"])
    return req


def cancel_written(res, reason, vote=None):
    qs = res.sign_requests.filter(kind=SignRequest.WRITTEN_VOTE, status__in=SignRequest.OPEN)
    if vote is not None:
        qs = qs.filter(vote=vote)
    for req in qs:
        cancel(req, reason)


_STATUS = {"completed": SignRequest.COMPLETED, "declined": SignRequest.DECLINED, "expired": SignRequest.EXPIRED,
           "recalled": SignRequest.RECALLED, "deleted": SignRequest.RECALLED}


def _when(value):
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _decline_reason(info):
    for a in info.get("actions") or []:
        for key in ("decline_reason", "declined_reason", "reason"):
            if a.get(key):
                return str(a[key])
    return str(info.get("decline_reason") or info.get("declined_reason") or "")


def check(req, account=None):
    """Ask Zoho how the request stands and act on a finished one. Returns the request."""
    if not req.open:
        return req
    client = Client(connection(req.company))
    info = client.details(req.request_id)
    zstatus = str(info.get("request_status") or "")
    req.zoho_status, req.checked_at, req.error = zstatus[:30], timezone.now(), ""
    new = _STATUS.get(zstatus.lower())
    if new is None:
        req.save(update_fields=["zoho_status", "checked_at", "error"])
        return req
    with transaction.atomic():
        req = SignRequest.objects.select_for_update().get(pk=req.pk)
        if not req.open:
            return req
        req.zoho_status, req.checked_at, req.error = zstatus[:30], timezone.now(), ""
        req.status, req.finished_at = new, timezone.now()
        if new == SignRequest.COMPLETED:
            action = (info.get("actions") or [{}])[0]
            req.signed_at = (_when(action.get("action_time")) or _when(info.get("action_time"))
                             or _when(info.get("sign_submitted_time")) or timezone.now())
            target = req.minutes or req.resolution
            node = req.minutes.meeting.node if req.minutes_id else req.company
            base = req.sent_pdf.original_name.replace(" - for signature", "").removesuffix(".pdf") \
                if req.sent_pdf_id else f"Zoho Sign {req.request_id}"
            req.signed_pdf = _store(client.signed_pdf(req.request_id), f"{base} - signed.pdf",
                                    f"Signed through Zoho Sign: {req.signer_name}",
                                    node, target, "minutes" if req.minutes_id else "signing")
            req.certificate = _store(client.certificate(req.request_id), f"{base} - completion certificate.pdf",
                                     f"Zoho Sign completion certificate: {req.signer_name}", node, target, "signing")
        elif new == SignRequest.DECLINED:
            req.reason = _decline_reason(info)[:500]
        req.save()
        _apply(req, account)
    return req


def _apply(req, account=None):
    """Use a finished request's result where it still fits; otherwise it stays as a record only."""
    from cadence import minutes, resolutions

    if req.kind == SignRequest.MINUTES and req.status == SignRequest.COMPLETED:
        if req.minutes.status == MinutesVersion.APPROVED:
            minutes.sign_zoho(req.minutes, req)
            req.applied = True
    elif req.kind == SignRequest.RESOLUTION and req.status == SignRequest.COMPLETED:
        if req.resolution.status == Resolution.PASSED:
            resolutions.sign_zoho(req.resolution, req)
            req.applied = True
    elif req.kind == SignRequest.WRITTEN_VOTE and req.status in (SignRequest.COMPLETED, SignRequest.DECLINED):
        res, vote = req.resolution, req.vote
        if vote is not None and not vote.vote and res.open_for_signing and vote.circulation == res.circulation:
            choice = ResolutionVote.FOR if req.status == SignRequest.COMPLETED else ResolutionVote.AGAINST
            resolutions.sign_written(res, req.signer, choice, None, account, via_zoho=True)
            req.applied = True
    if req.applied:
        req.save(update_fields=["applied"])


def poll(account=None, force=False):
    """Check the open requests (the worker every WORKER_SECONDS, at most every SIGN_CHECK_SECONDS per request)."""
    done = {"checked": 0, "finished": 0, "errors": 0}
    if not calendars.configured(CalendarConnection.ZOHO_SIGN):
        return done
    due = timezone.now() - timezone.timedelta(seconds=settings.SIGN_CHECK_SECONDS)
    qs = SignRequest.objects.filter(status__in=SignRequest.OPEN).select_related("minutes", "resolution", "vote")
    if not force:
        qs = qs.filter(checked_at__isnull=True) | qs.filter(checked_at__lte=due)
    for req in qs:
        try:
            req = check(req, account)
            done["checked"] += 1
            done["finished"] += 0 if req.open else 1
        except (CalendarError, ValidationError) as exc:
            msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            SignRequest.objects.filter(pk=req.pk).update(error=msg[:500], checked_at=timezone.now())
            done["errors"] += 1
    return done
