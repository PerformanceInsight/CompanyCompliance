"""Share certificates (Companies Act 71 of 2008, s51), made from the securities register.

s51(1): a certificate states on its face the company's name, the holder's name, the number and class of shares (and
series, if any) and any restriction on transfer, and is signed by two persons the board authorised; s51(2): the
signatures may be autographic, mechanical or electronic.

- A holding (party + class) that current certificates don't fully cover is "to certify" (`outstanding`). Prepare
  Certificate picks two signatories from the directors register (directors or the company secretary on the day who
  have a login), and they sign in the app (name, time, IP). The second signature numbers it (per company, after
  the highest number used so far, paper ones included), and the PDF is made and stored against it.
- Shares leaving a holding (transfer or buy-back, `on_transaction`) cancel its certificates: the cancelled PDF is
  stored as the next version of the document; drafts are withdrawn. The holder's balance shows as to certify again,
  so a balance certificate is one more Prepare Certificate.
- Each certificate has a random verification code; its QR code opens the public check page
  (`/verify/<schema>/<code>/`), which shows only the company, number, holder, shares and whether it is still valid.
"""
import re
import secrets
from collections import defaultdict
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from compliance import registers
from compliance.models import DirectorEntry, ShareCertificate, ShareTransaction

FAR = date(9999, 12, 31)
LIVE = (ShareCertificate.DRAFT, ShareCertificate.ISSUED)
DEFAULT_RESTRICTION = ("The transfer of these shares is restricted as set out in the Memorandum of Incorporation of "
                       "the company.")
SIGNING_ROLES = (DirectorEntry.DIRECTOR, DirectorEntry.ALTERNATE, DirectorEntry.SECRETARY)


def new_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"            # no 0/O, 1/I: easy to read off paper
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(16))
        if not ShareCertificate.objects.filter(code=code).exists():
            return code


def verify_url(schema, code):
    return f"{settings.SITE_URL.rstrip('/')}/verify/{schema}/{code}/"


# ---------------------------------------------------------------- what needs a certificate

def covered(company):
    out = defaultdict(int)
    for c in ShareCertificate.objects.filter(company=company, status__in=LIVE):
        out[(c.holder_id, c.share_class_id)] += c.shares
    return out


def outstanding(company):
    """Holdings that current certificates (issued or waiting for signatures) don't fully cover, with the shares
    still to certify and the latest transaction into the holding."""
    from compliance.models import Party, ShareClass

    held = registers.holdings(company, FAR)
    cov = covered(company)
    parties = Party.objects.in_bulk({p for p, _ in held})
    classes = ShareClass.objects.in_bulk({c for _, c in held})
    rows = []
    for (p, c), n in held.items():
        if n > cov[(p, c)]:
            last = registers.effective(ShareTransaction.objects.filter(
                company=company, to_party_id=p, share_class_id=c)).order_by(
                "-date", "-id").first()
            rows.append({"holder": parties[p], "share_class": classes[c], "held": n, "covered": cov[(p, c)],
                         "shares": n - cov[(p, c)], "transaction": last, "paper": paper_numbers(company, p, c)})
    return sorted(rows, key=lambda r: (r["holder"].name.lower(), r["share_class"].name.lower()))


def paper_numbers(company, party_id, class_id):
    """Certificate numbers typed on the register for shares into this holding that this app did not issue: the old
    paper certificates a new certificate replaces."""
    ours = {f"{n:04d}" for n in ShareCertificate.objects.filter(company=company).exclude(number=None).values_list(
        "number", flat=True)}
    replaced = set()
    for text in ShareCertificate.objects.filter(company=company, holder_id=party_id, share_class_id=class_id).exclude(
            replaces_paper="").exclude(status=ShareCertificate.WITHDRAWN).values_list("replaces_paper", flat=True):
        replaced |= {x.strip() for x in text.split(",")}
    out = []
    for n in registers.effective(ShareTransaction.objects.filter(
            company=company, to_party_id=party_id, share_class_id=class_id)).exclude(certificate="").order_by(
            "date", "id").values_list("certificate", flat=True):
        if n not in ours and n not in replaced and n not in out:
            out.append(n)
    return out


def signatories(company, at=None):
    """[(person, capacity)] who may sign: directors, alternates and the company secretary on the register that day
    (not pending), with a login."""
    at = at or timezone.localdate()
    current, _ = registers.directors(company, at)
    out, seen = [], set()
    for e in current:
        person = e.party.person
        if e.role in SIGNING_ROLES and person and person.user_id and person.active and person.user.is_active \
                and person.pk not in seen:
            seen.add(person.pk)
            out.append((person, e.get_role_display()))
    return out


def next_number(company):
    """After the highest number used: certificates here and numbers typed on the register (paper certificates)."""
    top = ShareCertificate.objects.filter(company=company).aggregate(n=Max("number"))["n"] or 0
    for text in ShareTransaction.objects.filter(company=company).exclude(certificate="").values_list(
            "certificate", flat=True):
        for digits in re.findall(r"\d+", text):
            if len(digits) <= 6:
                top = max(top, int(digits))
    return top + 1


# ---------------------------------------------------------------- prepare, sign, withdraw

@transaction.atomic
def prepare(company, *, holder, share_class, shares, signers, restriction="", user=None, account=None,
            replaces_paper="", resolution=None):
    """A draft certificate waiting for two signatures. `signers` = two Person objects from `signatories`. Replacing
    paper certificates needs a resolution authorising it; the signatories sign once it is signed."""
    allowed = dict((p.pk, cap) for p, cap in signatories(company))
    if len(signers) != 2 or signers[0].pk == signers[1].pk:
        raise ValidationError("Choose two different signatories.")
    for s in signers:
        if s.pk not in allowed:
            raise ValidationError(f"{s} is not a director or the company secretary with a login.")
    if share_class.company_id != company.pk:
        raise ValidationError("Choose a share class of this company.")
    if replaces_paper.strip() and resolution is None:
        raise ValidationError("Replacing paper certificates needs a resolution that authorises it.")
    if resolution is not None and (resolution.company_id != company.pk
                                   or resolution.status in ("withdrawn", "failed", "lapsed")):
        raise ValidationError("Choose a resolution of this company that is still open or signed.")
    row = next((r for r in outstanding(company) if r["holder"].pk == holder.pk
                and r["share_class"].pk == share_class.pk), None)
    if row is None:
        raise ValidationError(f"Every share {holder} holds in {share_class} already has a certificate.")
    if not shares or shares > row["shares"]:
        raise ValidationError(f"{holder} has {row['shares']} {share_class} without a certificate.")
    cert = ShareCertificate.objects.create(
        company=company, share_class=share_class, holder=holder, shares=shares, transaction=row["transaction"],
        restriction=restriction.strip(), replaces_paper=replaces_paper.strip()[:200], resolution=resolution,
        code=new_code(), created_by=user,
        signatory_1=signers[0], capacity_1=allowed[signers[0].pk],
        signatory_2=signers[1], capacity_2=allowed[signers[1].pk])
    if account is not None and not cert.waiting_for_resolution:
        transaction.on_commit(lambda: _in(account, ask_to_sign, cert, account))
    return cert


def _in(account, fn, *args):
    from django_tenants.utils import tenant_context

    with tenant_context(account):
        return fn(*args)


def ask_to_sign(cert, account, people=None):
    from records import notify

    for person, _, signed in cert.signatories():
        if signed or not person.email or (people is not None and person not in people):
            continue
        notify.send(account=account, email=person.email, person=person, kind="certificate_sign",
                    subject=f"Share certificate to sign: {cert.holder}, {cert.shares} {cert.share_class}",
                    heading="A share certificate is waiting for your signature",
                    greeting=f"Dear {person.first_name}",
                    paragraphs=[f"{cert.company} is issuing a share certificate to {cert.holder} for {cert.shares:,} "
                                f"{cert.share_class}. It needs two signatures; yours is one of them.",
                                "Open it to check the details and sign in the app."],
                    link=f"/compliance/registers/certificates/{cert.pk}/", button_text="Open Certificate")


def can_sign(cert, person):
    return cert.status == ShareCertificate.DRAFT and not cert.waiting_for_resolution and person is not None and any(
        p.pk == person.pk and not signed for p, _, signed in cert.signatories())


@transaction.atomic
def sign(cert, person, ip=None, user=None):
    cert = ShareCertificate.objects.select_for_update().get(pk=cert.pk)
    if cert.status != ShareCertificate.DRAFT:
        raise ValidationError("This certificate is not waiting for signatures.")
    if cert.waiting_for_resolution:
        raise ValidationError("The resolution authorising this certificate is not signed yet.")
    now = timezone.now()
    if cert.signatory_1_id == getattr(person, "pk", None) and not cert.signed_1:
        cert.signed_1, cert.ip_1 = now, ip
    elif cert.signatory_2_id == getattr(person, "pk", None) and not cert.signed_2:
        cert.signed_2, cert.ip_2 = now, ip
    else:
        raise ValidationError("Only the two chosen signatories sign, once each.")
    if person.pk not in {p.pk for p, _ in signatories(cert.company)}:
        raise ValidationError("You are no longer a director or the company secretary on the register.")
    cert.save(update_fields=["signed_1", "ip_1", "signed_2", "ip_2"])
    if cert.signed_1 and cert.signed_2:
        issue(cert, user)
    return cert


def issue(cert, user=None):
    """Both signed: check the holding still needs it, number it, make and store the PDF."""
    from records import documents
    from compliance import certificate_pdf

    company = cert.company
    ShareCertificate.objects.select_for_update().filter(company=company).exists()   # one numbering at a time
    held = registers.holdings(company, FAR).get((cert.holder_id, cert.share_class_id), 0)
    others = sum(ShareCertificate.objects.filter(company=company, holder=cert.holder, share_class=cert.share_class,
                                                 status=ShareCertificate.ISSUED).values_list("shares", flat=True))
    if others + cert.shares > held:
        raise ValidationError(f"{cert.holder} no longer holds these shares without a certificate. Withdraw it.")
    cert.number = next_number(company)
    cert.issued_on = timezone.localdate()
    cert.status = ShareCertificate.ISSUED
    cert.save(update_fields=["number", "issued_on", "status"])
    pdf = certificate_pdf.render(cert)
    upload = ContentFile(pdf, name=f"Share certificate {cert.number:04d} - {cert.holder}.pdf".replace("/", "-"))
    upload.content_type = "application/pdf"
    cert.document = documents.store(upload, title=f"Share certificate No. {cert.number:04d}: {cert.holder}",
                                    user=user, node=company, attached_to=cert, section="share certificate")
    cert.save(update_fields=["document"])
    if cert.transaction_id and not cert.transaction.certificate:
        # the register's own certificate column (typed numbers for paper certificates)
        ShareTransaction.objects.filter(pk=cert.transaction_id).update(certificate=f"{cert.number:04d}")
    return cert


@transaction.atomic
def withdraw(cert, reason="", user=None):
    if cert.status != ShareCertificate.DRAFT:
        raise ValidationError("Only a certificate still waiting for signatures can be withdrawn.")
    cert.status, cert.cancelled_reason = ShareCertificate.WITHDRAWN, (reason.strip() or "Withdrawn")[:300]
    cert.cancelled_on = timezone.localdate()
    cert.save(update_fields=["status", "cancelled_reason", "cancelled_on"])
    return cert


# ---------------------------------------------------------------- cancelling

def cancel(cert, day, reason, by=None, user=None):
    """Cancel an issued certificate: the PDF stamped CANCELLED becomes the next version of its document."""
    from records import documents
    from compliance import certificate_pdf

    cert.status, cert.cancelled_on, cert.cancelled_reason, cert.cancelled_by = (
        ShareCertificate.CANCELLED, day, reason[:300], by)
    cert.save(update_fields=["status", "cancelled_on", "cancelled_reason", "cancelled_by"])
    if cert.document_id:
        upload = ContentFile(certificate_pdf.render(cert),
                             name=f"Share certificate {cert.number:04d} - CANCELLED.pdf")
        upload.content_type = "application/pdf"
        cert.document = documents.store(upload, title=cert.document.title, user=user, replaces=cert.document)
        cert.save(update_fields=["document"])
    return cert


@transaction.atomic
def on_transaction(t, user=None):
    """A new line on the register. Shares that left a holding (transfer or buy-back) cancel its certificates (drafts
    are withdrawn). Then new certificates are prepared, waiting for signatures, for the buyer or new holder and for
    the seller's balance, signed by the same two people as the company's latest certificate (if they still may
    sign); otherwise the holdings wait under To Certify. A pending entry (resolution not signed yet) does nothing
    until its resolution is signed (`resolution_signed`). Returns the certificates cancelled."""
    out = []
    if t.pending or t.void:
        return out
    if t.from_party_id:
        what = "Transferred" if t.kind == ShareTransaction.TRANSFER else "Bought back or cancelled"
        for cert in ShareCertificate.objects.select_for_update().filter(
                company=t.company, holder_id=t.from_party_id, share_class=t.share_class, status__in=LIVE):
            if cert.status == ShareCertificate.DRAFT:
                withdraw(cert, f"{what} on {t.date:%-d %b %Y} before it was signed", user)
                continue
            reason = f"{what}: {t.shares:,} {t.share_class} on {t.date:%-d %b %Y}"
            if t.to_party_id:
                reason += f" to {t.to_party}"
            out.append(cancel(cert, t.date, reason, by=t, user=user))
    _prepare_follow_ons(t, user)
    return out


def default_signers(company):
    """The two people who signed the company's latest certificate, if both may still sign."""
    last = ShareCertificate.objects.filter(company=company).exclude(status=ShareCertificate.WITHDRAWN).order_by(
        "-created", "-id").first()
    if last is None:
        return None
    allowed = {p.pk for p, _ in signatories(company)}
    if last.signatory_1_id in allowed and last.signatory_2_id in allowed:
        return [last.signatory_1, last.signatory_2]
    return None


def _prepare_follow_ons(t, user=None):
    signers = default_signers(t.company)
    if signers is None:
        return
    account = getattr(connection, "tenant", None)
    account = account if getattr(account, "schema_name", "public") != "public" else None
    parties = [p for p in (t.to_party_id if not t.certificate else None, t.from_party_id) if p]
    last = ShareCertificate.objects.filter(company=t.company).exclude(restriction="").order_by("-id").first()
    for row in outstanding(t.company):
        if row["holder"].pk in parties and row["share_class"].pk == t.share_class_id:
            prepare(t.company, holder=row["holder"], share_class=row["share_class"], shares=row["shares"],
                    signers=signers, restriction=last.restriction if last else DEFAULT_RESTRICTION, user=user,
                    account=account)


def resolution_signed(res, user=None):
    """The resolution approving share entries was signed: they take effect now, so certificates follow. Certificates
    waiting for it (replacing paper ones) go to their signatories."""
    account = getattr(connection, "tenant", None)
    if getattr(account, "schema_name", "public") != "public":
        for cert in res.share_certificates.filter(status=ShareCertificate.DRAFT):
            transaction.on_commit(lambda cert=cert: _in(account, ask_to_sign, cert, account))
    for t in res.share_transactions.select_related("company", "share_class", "from_party", "to_party").order_by(
            "date", "id"):
        on_transaction(t, user)


def connect():
    """Called from ComplianceConfig.ready: every new line on the securities register (see on_transaction)."""
    from django.db.models.signals import post_save

    from core.middleware import get_current_user

    def handler(sender, instance, created, raw=False, **kwargs):
        if created and not raw:
            on_transaction(instance, get_current_user())

    post_save.connect(handler, sender=ShareTransaction, dispatch_uid="certificates_on_transaction", weak=False)

    from django.db.models.signals import pre_save

    from cadence.models import Resolution

    def before(sender, instance, raw=False, **kwargs):
        instance._was_status = (Resolution.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
                                if instance.pk and not raw else None)

    def after(sender, instance, created, raw=False, **kwargs):
        if not raw and instance.status == Resolution.SIGNED and getattr(instance, "_was_status", None) \
                != Resolution.SIGNED and (instance.share_transactions.exists()
                                          or instance.share_certificates.exists()):
            resolution_signed(instance, get_current_user())

    pre_save.connect(before, sender=Resolution, dispatch_uid="certificates_resolution_before", weak=False)
    post_save.connect(after, sender=Resolution, dispatch_uid="certificates_resolution_signed", weak=False)


def draft_replacement_resolution(company, holder, share_class, shares, paper, person=None):
    """A written board resolution authorising new certificates in place of old paper ones."""
    from cadence import resolutions
    from cadence.models import MeetingType

    board = MeetingType.objects.filter(company=company, body=MeetingType.BOARD).order_by("id").first()
    if board is None:
        raise ValidationError("This company has no board meeting type for the resolution (Admin › Meeting Types).")
    title = f"Replacement of share certificate No. {paper} of {holder}"
    wording = (f"RESOLVED THAT share certificate No. {paper} issued to {holder} for {shares:,} {share_class} be "
               f"cancelled and replaced by a new share certificate for the same shares, signed by two directors or "
               f"a director and the company secretary, and that the securities register record the replacement.")
    return resolutions.new(company=company, meeting_type=board, kind="ordinary", title=title, wording=wording,
                           person=person)


def find(code):
    code = re.sub(r"[^A-Z0-9]", "", (code or "").upper())
    return ShareCertificate.objects.filter(code=code).select_related(
        "company", "holder", "share_class").first() if code else None


def matching_pdf(sha256):
    """The certificate whose stored PDF (any version) has this hash, and whether it is the latest version."""
    from records.models import Document
    from django.contrib.contenttypes.models import ContentType

    doc = Document.objects.filter(sha256=sha256, attached_type=ContentType.objects.get_for_model(ShareCertificate)
                                  ).first()
    if doc is None:
        return None, False
    cert = ShareCertificate.objects.filter(pk=doc.attached_id).first()
    return cert, bool(cert and doc.current)

