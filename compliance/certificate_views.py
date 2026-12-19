"""Share certificates screens (compliance/certificates.py has the rules) and the public verification page.

Registers › Share Certificates lists what still needs a certificate and every certificate. Prepare needs
add_sharecertificate, Withdraw change_sharecertificate; only the two chosen signatories sign. The PDF of an issued
certificate is its stored Document (records download, with its hash check); a draft is shown as a SPECIMEN.
`/verify/<schema>/<code>/` needs no sign-in: it is what the QR code opens, and shows only what is on the certificate
plus whether it is still valid.
"""
import hashlib

from django import forms
from django.contrib import messages
from django.db import transaction
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django_tenants.utils import tenant_context

from compliance import certificate_pdf, certificates
from compliance.models import Party, ShareCertificate, ShareClass
from compliance.register_views import _company, _need, _no_company, _page
from compliance.views import module_view
from org.models import Person


def _person(user):
    return Person.objects.filter(user=user, active=True).first()


def _ip(request):
    return request.META.get("REMOTE_ADDR") or None


class PrepareForm(forms.Form):
    shares = forms.IntegerField(min_value=1)
    signatory_1 = forms.ModelChoiceField(queryset=Person.objects.none(), label="First signatory")
    signatory_2 = forms.ModelChoiceField(queryset=Person.objects.none(), label="Second signatory")
    replaces_paper = forms.CharField(label="Replaces paper certificates", required=False, max_length=200,
                                     help_text="Numbers of the old certificates for these shares, e.g. 3, 7. They "
                                               "are printed as cancelled on the new one.")
    resolution = forms.ModelChoiceField(queryset=None, required=False, label="Authorising resolution",
                                        help_text="Needed when the certificate replaces paper ones.")
    draft_resolution = forms.BooleanField(required=False, label="Draft the authorising resolution now",
                                          help_text="A written board resolution to replace the paper certificates. "
                                                    "The signatories sign once it is signed.")
    old_scan = forms.FileField(label="Scan of the old certificates", required=False,
                               help_text="Optional: kept with the new certificate.")
    restriction = forms.CharField(label="Restriction on transfer", required=False,
                                  widget=forms.Textarea(attrs={"rows": 3}),
                                  help_text="Printed on the certificate (Companies Act s51(1)(a)). A private "
                                            "company's MOI restricts transfers; leave empty if there is none.")

    def __init__(self, *args, people, company, **kwargs):
        super().__init__(*args, **kwargs)
        from compliance.forms import _resolutions

        self.fields["resolution"].queryset = _resolutions(company)
        qs = Person.objects.filter(pk__in=[p.pk for p, _ in people])
        self.fields["signatory_1"].queryset = qs
        self.fields["signatory_2"].queryset = qs
        caps = {p.pk: cap for p, cap in people}
        label = lambda p: f"{p.name} ({caps.get(p.pk, '')})"  # noqa: E731
        self.fields["signatory_1"].label_from_instance = label
        self.fields["signatory_2"].label_from_instance = label

    def clean(self):
        data = super().clean()
        if data.get("resolution") and data.get("draft_resolution"):
            self.add_error("draft_resolution", "A resolution is already chosen.")
        elif (data.get("replaces_paper") or "").strip() and not (data.get("resolution")
                                                                 or data.get("draft_resolution")):
            self.add_error("resolution", "Replacing paper certificates needs an authorising resolution: choose it or "
                                         "tick Draft the Authorising Resolution Now.")
        return data


@module_view
def certificate_list(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    certs = ShareCertificate.objects.filter(company=company).select_related(
        "holder", "share_class", "signatory_1", "signatory_2")
    return _page(request, "compliance/reg_certificates.html", "certificates", company,
                 outstanding=certificates.outstanding(company), certificates=certs,
                 signers=certificates.signatories(company))


@module_view
def certificate_new(request):
    _need(request, "compliance.add_sharecertificate")
    company = _company(request)
    if company is None:
        return _no_company(request)
    holder = get_object_or_404(Party, pk=request.GET.get("holder") or 0)
    share_class = get_object_or_404(ShareClass, pk=request.GET.get("class") or 0, company=company)
    row = next((r for r in certificates.outstanding(company)
                if r["holder"].pk == holder.pk and r["share_class"].pk == share_class.pk), None)
    if row is None:
        messages.info(request, f"Every share {holder} holds in {share_class} already has a certificate.")
        return redirect("compliance:certificates")
    people = certificates.signatories(company)
    defaults = certificates.default_signers(company) or [p for p, _ in people[:2]]
    last = ShareCertificate.objects.filter(company=company).order_by("-id").first()
    initial = {"shares": row["shares"], "replaces_paper": ", ".join(row["paper"]), "restriction": last.restriction if last else certificates.DEFAULT_RESTRICTION}
    if len(defaults) == 2:
        initial.update(signatory_1=defaults[0], signatory_2=defaults[1])
    form = PrepareForm(request.POST or None, request.FILES or None, people=people, company=company,
                       initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            with transaction.atomic():
                res = d.get("resolution")
                if d.get("draft_resolution"):
                    from cadence import resolutions

                    if not resolutions.can_create(request.user, company):
                        raise ValidationError("You may not start resolutions here.")
                    res = certificates.draft_replacement_resolution(company, holder, share_class, d["shares"],
                                                                    d["replaces_paper"], _person(request.user))
                cert = certificates.prepare(company, holder=holder, share_class=share_class, shares=d["shares"],
                                            signers=[d["signatory_1"], d["signatory_2"]],
                                            restriction=d["restriction"], user=request.user, account=request.account,
                                            replaces_paper=d["replaces_paper"], resolution=res)
                if d.get("old_scan"):
                    from records import documents

                    documents.store(d["old_scan"], title=f"Old certificate {d['replaces_paper'] or ''} (scan): "
                                                         f"{holder}", user=request.user, node=company, attached_to=cert,
                                    section="old certificate")
            if cert.waiting_for_resolution:
                messages.success(request, f"Prepared. The signatories are asked to sign once resolution "
                                          f"\u201c{cert.resolution.title}\u201d is signed.")
            else:
                messages.success(request, "Prepared. The two signatories have been asked to sign it.")
            return redirect("compliance:certificate", cert.pk)
        except ValidationError as exc:
            form.add_error(None, exc.messages)
    return _page(request, "compliance/reg_certificate_new.html", "certificates", company, form=form, row=row,
                 people=people)


@module_view
def certificate(request, pk):
    cert = get_object_or_404(ShareCertificate.objects.select_related(
        "company", "holder", "share_class", "signatory_1", "signatory_2", "document", "transaction",
        "cancelled_by"), pk=pk)
    person = _person(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "sign":
                if not certificates.can_sign(cert, person):
                    raise PermissionDenied
                cert = certificates.sign(cert, person, ip=_ip(request), user=request.user)
                messages.success(request, f"Signed. Certificate {cert.label} is issued." if cert.number
                                 else "Signed. It now waits for the other signatory.")
            elif action == "withdraw":
                _need(request, "compliance.change_sharecertificate")
                certificates.withdraw(cert, request.POST.get("reason", ""), request.user)
                messages.success(request, "Withdrawn.")
            elif action == "remind":
                _need(request, "compliance.add_sharecertificate")
                certificates.ask_to_sign(cert, request.account)
                messages.success(request, "Reminder sent to whoever has not signed yet.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("compliance:certificate", cert.pk)
    from records import documents

    return _page(request, "compliance/reg_certificate.html", "certificates", cert.company, cert=cert,
                 old_scans=documents.for_record(cert).filter(section="old certificate"),
                 can_sign=certificates.can_sign(cert, person),
                 verify=certificates.verify_url(request.account.schema_name, cert.code))


@module_view
def certificate_specimen(request, pk):
    """A draft (or withdrawn) certificate as it will look, stamped SPECIMEN. Issued ones are the stored PDF."""
    cert = get_object_or_404(ShareCertificate, pk=pk)
    if cert.document_id:
        return redirect(f"/documents/{cert.document_id}/?inline=1")
    resp = HttpResponse(certificate_pdf.render(cert), content_type="application/pdf")
    resp["Content-Disposition"] = 'inline; filename="share-certificate-specimen.pdf"'
    return resp


@module_view
def certificate_check(request):
    """Check a certificate someone shows you: by its verification code, or the PDF itself (byte for byte)."""
    result = None
    if request.method == "POST":
        upload = request.FILES.get("file")
        if upload:
            digest = hashlib.sha256()
            for chunk in upload.chunks():
                digest.update(chunk)
            cert, latest = certificates.matching_pdf(digest.hexdigest())
            result = {"cert": cert, "by": "file", "latest": latest}
        else:
            result = {"cert": certificates.find(request.POST.get("code")), "by": "code", "latest": True}
    return _page(request, "compliance/reg_certificate_check.html", "certificates", _company(request),
                 result=result)


def verify(request, schema, code):
    """Public: what the QR code on a certificate opens. Only the certificate's own face and whether it is valid."""
    from accounts.models import Account

    account = Account.objects.filter(schema_name=schema).first()
    if account is None or schema == "public":
        raise Http404
    with tenant_context(account):
        cert = certificates.find(code)
        ctx = {"cert": cert, "code": code, "today": timezone.localdate()}
        if cert is not None:
            profile = getattr(cert.company, "profile", None)
            ctx.update(company_name=profile.registered_name if profile and profile.registered_name
                       else cert.company.name, reg_no=profile.registration_number if profile else "",
                       holder=cert.holder.name, share_class=str(cert.share_class))
        resp = render(request, "compliance/certificate_verify.html", ctx, status=200 if cert else 404)
    resp["X-Robots-Tag"] = "noindex"
    return resp
