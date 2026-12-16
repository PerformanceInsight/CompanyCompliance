"""Licences from PI - Licensing Service (SimpologyGroup/pi-licensing-service), one per module, kept in the account's
Subscription rows (one per module). Reused from Safety Compliance Insight; the only change is one licence per module.

- Each module (core/modules.py: Cadence Insight, Company Compliance Insight) is its own product in the licensing
  service, with its own app key. Every function here takes the module.
- The Subscription stays the record of what an account may use of a module. A licence fills it in: plan (the tier),
  dates and limits, with the licence fields saying which licence it is.
- One licence, one account: the service ties a licence to the first account that uses it and refuses it for any
  other; certificates of a tied licence name the account, and this app refuses one that names another account
  (or another installation).
- An account Administrator adds a licence on the Licence page (Admin > Licence): upload the certificate (.pilic),
  or look up the licences held under an email and pick one. An email can be guessed, so the service first emails a
  six-digit code to it (`send_code`, `check_code`); only with the right code are its licences listed and usable
  (for 24 hours). Linking an Org ID needs a confirmed email of that organisation. The Org ID is the account's, the
  same for both modules.
- The certificate's signature is checked with the `pi_license` package before anything is saved. The status is
  checked again with the service every few hours (`check_after`); a lapsed paid licence moves the module to its
  free tier. If the service cannot be reached, the last good licence stays in force.
- Limits per module: `companies` (active companies in the organisation tree) and `users` (active users with access
  to the module). Adding beyond a limit is refused (LicenceLimitReached), wherever it happens. Nothing is ever
  removed, and nobody is locked out, when a licence drops to a lower tier: over a limit the module is read-only.
- Subscriptions come only from a licence; Setup shows them read-only. A module without one falls back to its own
  free licence the first time an Administrator opens the account (`fall_back`); until then nothing is limited.
- With LICENSING_URL empty, licences are off and nothing is limited by them.
"""
from datetime import date, timedelta
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models.signals import pre_save
from django.shortcuts import redirect, render
from django.utils import timezone

from accounts.models import Account, Subscription
from core import modules
from core.views import account_required

MANAGE_PERM = "access.manage_account_users"
ONE = {"companies": "company", "users": "user"}
COUNTERS = {
    "companies": "companies",
    "users": "users",
}


class LicenceLimitReached(ValidationError):
    pass


class LicenceRefused(Exception):
    """A certificate or licence this account may not use; the message says why, in plain words."""


def enabled():
    """Licences are on when the service address and at least one module's app key are set."""
    return bool(settings.LICENSING_URL and any(m.api_key for m in modules.all_modules()))


def client(module):
    from pi_license import LicensingClient

    m = modules.get(module)
    return LicensingClient(settings.LICENSING_URL, m.api_key, m.product, timeout=settings.LICENSING_TIMEOUT)


def _verified(account, module, text):
    """Check a certificate's signature, product and dates, and that it is not another account's."""
    service = client(module)
    lic = service.verify(text)  # raises pi_license.LicenseError if not genuine
    if lic.belongs_elsewhere(account.schema_name, service.installation):
        raise LicenceRefused("This licence belongs to another account. Each licence is for one account: use "
                             "another licence, or ask Simpology to release this one.")
    if account.org_id and lic.org_id and lic.org_id != account.org_id:
        raise LicenceRefused(f"This licence belongs to another organisation ({lic.org_id}); this account is linked "
                             f"to {account.org_id}.")
    return lic


@transaction.atomic
def _save(account, module, data):
    """Check the certificate in a service answer and put the licence into the account's subscription for the
    module."""
    lic = _verified(account, module, data["certificate"])
    end = (lic.expires_at + timedelta(days=lic.grace_days)).date()
    limits = dict(lic.limits)
    values = {
        "plan": data.get("tier") or lic.plan,
        "start_date": min(lic.valid_from.date(), date.today()),
        "end_date": end,
        "user_limit": limits.get("users"),
        "licence_id": lic.lid,
        "licence_email": lic.email,
        "licence_status": data.get("status") or lic.subscription.get("status", ""),
        "limits": limits,
        "certificate": data["certificate"],
        "checked_at": timezone.now(),
        "check_after": lic.check_after,
        "last_error": "",
    }
    if lic.org_id and (not account.org_id or account.org_name != lic.org):
        # the first licence of an organisation links the account to it; the name follows the service
        account.org_id, account.org_name = account.org_id or lic.org_id, lic.org
        Account.objects.filter(pk=account.pk).update(org_id=account.org_id, org_name=account.org_name)
    sub = account.subscriptions.filter(module=module).first()
    if sub is None:
        return Subscription.objects.create(account=account, module=module, **values)
    Subscription.objects.filter(pk=sub.pk).update(**values)
    sub.refresh_from_db()
    return sub


def _activate(account, module, lid, certificate=""):
    """Tie a licence to this account at the service (refused there if another account has it, or without proof) and
    use it."""
    from pi_license import ServiceError

    try:
        data = client(module).activate(lid, account.schema_name, org_id=account.org_id,
                                       certificate=certificate)["license"]
    except ServiceError as exc:
        raise LicenceRefused(exc.message) from exc
    return _save(account, module, data)


def module_of_certificate(text):
    """Which module a certificate is for: the one whose product it verifies as. LicenseError if none."""
    from pi_license import LicenseError

    error = None
    for m in modules.all_modules():
        if not m.api_key:
            continue
        try:
            client(m.key).verify(text)
            return m.key
        except LicenseError as exc:
            error = exc
    raise error or LicenceRefused("Licences are switched off.")


def upload(account, text):
    """Use an uploaded certificate: find its module, check it here, then tie it to this account at the service."""
    module = module_of_certificate(text)
    lic = _verified(account, module, text)
    return _activate(account, module, lic.lid, certificate=text)  # the certificate is the proof


def choose(account, module, lid):
    """Use one of the licences found for an email."""
    return _activate(account, module, lid)


def _any_client():
    """Organisation calls (link, codes) are the same for every product: use the first module with an app key."""
    for m in modules.all_modules():
        if m.api_key:
            return client(m.key)
    raise LicenceRefused("Licences are switched off.")


def link(account, org_id):
    """Link the account to its organisation in the licensing service (once; a system administrator can change it in
    Setup). Refused for an Org ID the service doesn't know, or until the email of someone in it is confirmed."""
    from pi_license import ServiceError

    if account.org_id:
        raise LicenceRefused(f"This account is already linked to {account.org_id}. Ask Simpology to change it.")
    try:
        org = _any_client().link_org(org_id, account.schema_name)
    except ServiceError as exc:
        raise LicenceRefused(exc.message) from exc
    account.org_id, account.org_name = org["org_id"], org["name"]
    Account.objects.filter(pk=account.pk).update(org_id=account.org_id, org_name=account.org_name)
    return org


def _rows(rows):
    from datetime import datetime

    for row in rows:
        row["period_end"] = datetime.fromisoformat(row["period_end"].replace("Z", "+00:00"))
        row["in_use_here"] = row["account"] == "this"
        row["elsewhere"] = row["account"] == "other"
    return rows


def downgrade_notes(row, used, current):
    """Why choosing this licence would leave the account read-only or without features it has now."""
    from core import plan

    if current is not None and row.get("lid") == current.licence_id:
        return []
    notes = []
    limits = row.get("limits") or {}
    for key, name in COUNTERS.items():
        cap = limits.get(key)
        if cap is not None and used.get(key, 0) > cap:
            notes.append(f"You have {used[key]} {name}; it allows {cap}, so this module would be read-only "
                         "until you are within it.")
    have = current.features if current is not None else set()
    module = row.get("module")
    if have is not None and row.get("features") is not None:
        lost = [plan.label(f) for f in plan.features_of(module) if f in have and f not in set(row["features"])]
        if lost:
            notes.append("Not included: " + ", ".join(lost) + ".")
    return notes


class CodeNeeded(Exception):
    """The email (or, for the organisation's list, an email of the organisation) must be confirmed with a code."""


def _proved(call):
    from pi_license import ServiceError

    try:
        return call()
    except ServiceError as exc:
        if exc.code in ("not_proven", "org_not_linked"):
            raise CodeNeeded(exc.message) from exc
        raise LicenceRefused(exc.message) from exc


def send_code(account, user, email):
    """The service emails a six-digit code to `email`, naming this account and who asked. The proof is per account,
    so one confirmed email works for both modules."""
    who = (user.get_full_name() or user.username).strip()
    if user.email:
        who = f"{who} ({user.email})"
    return _proved(lambda: _any_client().send_code(email, account.schema_name, account_name=account.name,
                                                   requested_by=who))


def check_code(account, email, code):
    """Right code: this account may list and use the email's licences for a while."""
    return _proved(lambda: _any_client().check_code(email, account.schema_name, code))


def _per_module(call):
    """Rows from every module with an app key, each marked with its module."""
    rows = []
    for m in modules.all_modules():
        if not m.api_key:
            continue
        for row in _rows(_proved(lambda: call(client(m.key)))):
            row["module"], row["module_name"] = m.key, m.name
            rows.append(row)
    return rows


def find_for_org(account):
    """The licences of the account's organisation (both modules), for an administrator to pick from."""
    return _per_module(lambda c: c.licenses_for_org(account.org_id, account.schema_name))


def find(account, email):
    """The licences held under an email (both modules), for an administrator to pick from. Those of another
    organisation than the account's are marked: they can't be used here. CodeNeeded until the email is confirmed
    with a code."""
    rows = _per_module(lambda c: c.licenses_for_email(email, account.schema_name))
    for row in rows:
        row["other_org"] = bool(account.org_id and row.get("org_id") and row["org_id"] != account.org_id)
    return rows


def fall_back(account, user, module):
    """A module without a licence gets its own free licence (tied to the account, never a paid one), named after
    the Administrator who opens it. Tried at most every 10 minutes while the service cannot be reached."""
    from django.core.cache import cache

    email = getattr(user, "email", "")
    if not email or not user.has_perm(MANAGE_PERM) or not modules.get(module).api_key:
        return None
    key = f"licence-fallback-{account.schema_name}-{module}"
    if cache.get(key):
        return None
    try:
        return _save(account, module,
                     client(module).free_licence(email, account.schema_name, org_id=account.org_id)["license"])
    except Exception:
        import logging

        logging.getLogger(__name__).warning("No free licence for %s (%s)", account.schema_name, module, exc_info=True)
        cache.set(key, True, 600)
        return None


def refresh(account, module, force=False):
    """Ask the service about the module's licence again when the check is due. A lapsed licence comes back as the
    licence now in use (the free tier at least). Failures keep the last good licence."""
    sub = account.licensed_subscription(module)
    if sub is None or not enabled():
        return sub
    if not force and sub.check_after and sub.check_after > timezone.now():
        return sub
    try:
        answer = client(module).status(sub.licence_id)
        return _save(account, module, answer["current"])
    except Exception as exc:  # network down, service error, bad answer: keep what we have
        Subscription.objects.filter(pk=sub.pk).update(last_error=str(exc)[:300], checked_at=timezone.now())
        sub.refresh_from_db()
        return sub


# -- counting and limits

def usage(account=None, module=None):
    """What counts against a module's licence, counted in the account's own schema. Companies are shared by both
    modules; users count per module (people with access to it)."""
    from django_tenants.utils import tenant_context

    from org.models import OrgNode, Person

    account = account or current_account()

    def count():
        users = Person.counted_users()
        if module:
            users = users.filter(**{modules.get(module).person_field: True})
        return {"companies": OrgNode.objects.filter(level=OrgNode.COMPANY, active=True).count(),
                "users": users.count()}

    if account is None or getattr(connection, "schema_name", "") == account.schema_name:
        return count()
    with tenant_context(account):
        return count()


def current_account():
    """The account whose schema is in use (also inside schema_context, e.g. commands)."""
    schema = getattr(connection, "schema_name", "public")
    if schema == "public":
        return None
    return Account.objects.filter(schema_name=schema).first()


def check_room(counter, module=None, account=None, adding=1):
    """Refuse adding `adding` more of `counter` when a module's licence does not allow it. Without a module (e.g. a
    company, which both modules count) every licensed module is checked."""
    account = account or current_account()
    if not enabled() or account is None or counter not in COUNTERS:
        return
    for m in ([modules.get(module)] if module else modules.all_modules()):
        sub = account.licensed_subscription(m.key)
        if sub is None:
            continue
        cap = sub.limit(counter)
        if cap is None:
            continue
        used = usage(account, m.key)[counter]
        if used + adding > cap:
            raise LicenceLimitReached(
                f"Your {m.name} licence ({sub.plan}) allows {cap} {ONE[counter] if cap == 1 else COUNTERS[counter]}; "
                f"you have {used}. "
                f"An administrator can add a bigger licence on the Licence page.")


def _company_guard(sender, instance, raw=False, **kwargs):
    """A new or reactivated company counts against every module's licence."""
    if raw or instance.level != sender.COMPANY or not instance.active:
        return
    if instance.pk and sender.objects.filter(pk=instance.pk, active=True, level=sender.COMPANY).exists():
        return
    check_room("companies")


def _person_guard(sender, instance, raw=False, **kwargs):
    """A user who becomes active, or gains access to a module, counts against that module's licence."""
    if raw or not instance.counts_as_user():
        return
    before = sender.objects.filter(pk=instance.pk).first() if instance.pk else None
    for m in modules.all_modules():
        now_on = getattr(instance, m.person_field)
        was_on = before is not None and before.counts_as_user() and getattr(before, m.person_field)
        if now_on and not was_on:
            check_room("users", m.key)


def connect():
    from org.models import OrgNode, Person

    pre_save.connect(_company_guard, sender=OrgNode, dispatch_uid="licence-OrgNode")
    pre_save.connect(_person_guard, sender=Person, dispatch_uid="licence-Person")


# -- middleware

class LicenceMiddleware:
    """After AccountMiddleware and MessageMiddleware: checks the account's licence again when due, and turns
    LicenceLimitReached into a message on the page it came from."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        account = getattr(request, "account", None)
        if account is not None and enabled():
            for m in modules.all_modules():
                if not m.api_key:
                    continue
                if account.licensed_subscription(m.key) is None:
                    fall_back(account, request.user, m.key)
                else:
                    refresh(account, m.key)
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, LicenceLimitReached):
            messages.error(request, " ".join(exception.messages))
            return redirect(request.META.get("HTTP_REFERER") or "/")
        return None


# -- Subscription page

class FindForm(forms.Form):
    email = forms.EmailField(label="Email the licences are held under")


class CodeForm(forms.Form):
    email = forms.EmailField(widget=forms.HiddenInput)
    code = forms.CharField(label="Code from the email", max_length=12, widget=forms.TextInput(
        attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "placeholder": "123456", "size": 8}))


class LinkForm(forms.Form):
    org_id = forms.CharField(label="Org ID", max_length=20, widget=forms.TextInput(attrs={"placeholder": "ORG-00001"}))


class UploadForm(forms.Form):
    file = forms.FileField(label="Certificate file (.pilic)", required=False)
    text = forms.CharField(label="Or paste the certificate", widget=forms.Textarea(attrs={"rows": 4}), required=False)

    def clean(self):
        data = super().clean()
        if data.get("file"):
            data["certificate"] = data["file"].read(20000).decode("utf-8", "replace")
        elif data.get("text"):
            data["certificate"] = data["text"]
        else:
            raise ValidationError("Choose the certificate file or paste it.")
        return data


def module_rows(account):
    """Per module: its subscription and what counts against it (in use against allowed)."""
    out = []
    for m in modules.all_modules():
        sub = account.current_subscription(m.key)
        used = usage(account, m.key)
        rows = []
        for key, label in COUNTERS.items():
            limit = sub.limit(key) if sub else None
            rows.append({"name": label.capitalize(), "used": used[key], "limit": limit,
                         "over": limit is not None and used[key] > limit})
        out.append({"module": m, "sub": sub, "rows": rows, "used": used,
                    "configured": bool(m.api_key)})
    return out


@account_required
def subscription_page(request):
    """Admin > Licence: SCI's Subscription page, with one licence per module. Each module's licence and what counts
    against it; then the organisation, Find Licences by Email (both modules) and Upload a Certificate."""
    if not request.user.has_perm(MANAGE_PERM):
        raise PermissionDenied
    from pi_license import LicenseError

    account = request.account
    find_form = FindForm(prefix="f", initial={"email": request.user.email})
    upload_form = UploadForm(prefix="u")
    link_form = LinkForm(prefix="o")
    found = org_found = code_email = None
    org_code_needed = False
    code_form = None
    sent_key = f"licence_code_{account.pk}"
    names = {m.key: m.name for m in modules.all_modules()}
    if enabled() and (request.method == "POST" or "f-email" in request.GET):
        try:
            if request.method == "POST" and ("send_code" in request.POST or "check_code" in request.POST):
                form = CodeForm(request.POST, prefix="c")
                email = request.POST.get("c-email", "").strip().lower()
                if "send_code" in request.POST and FindForm({"f-email": email}, prefix="f").is_valid():
                    data = send_code(account, request.user, email)
                    request.session[sent_key] = email
                    messages.success(request, f"We emailed a 6-digit code to {email}. It works for "
                                              f"{data.get('minutes', 15)} minutes.")
                elif "check_code" in request.POST and form.is_valid():
                    try:
                        check_code(account, email, form.cleaned_data["code"])
                        request.session.pop(sent_key, None)
                        messages.success(request, f"{email} is confirmed.")
                    except (CodeNeeded, LicenceRefused) as exc:
                        messages.error(request, str(exc))
                return redirect(f"{request.path}?{urlencode({'f-email': email})}")
            if request.method == "POST" and "link" in request.POST:
                link_form = LinkForm(request.POST, prefix="o")
                if link_form.is_valid():
                    org = link(account, link_form.cleaned_data["org_id"])
                    messages.success(request, f"This account is now linked to {org['org_id']} {org['name']}.")
                    return redirect("subscription")
            if request.method == "POST" and "check" in request.POST:
                failed = []
                for m in modules.all_modules():
                    sub = refresh(account, m.key, force=True) if m.api_key else None
                    if sub and sub.last_error:
                        failed.append(f"{m.name} ({sub.last_error})")
                if failed:
                    messages.error(request, "The licence could not be checked: " + "; ".join(failed) + ". The "
                                            "licence stays in force; please try again later.")
                else:
                    messages.success(request, "Licences checked.")
                return redirect("subscription")
            if request.method == "POST" and "use" in request.POST:
                module = request.POST.get("module", "")
                if module not in names:
                    raise LicenceRefused("Choose a licence from the list.")
                sub = choose(account, module, request.POST["use"])
                messages.success(request, f"Licence {sub.licence_id} ({sub.plan}) is now this account's "
                                          f"{names[module]} licence.")
                return redirect("subscription")
            if request.method == "POST" and "upload" in request.POST:
                upload_form = UploadForm(request.POST, request.FILES, prefix="u")
                if upload_form.is_valid():
                    sub = upload(account, upload_form.cleaned_data["certificate"])
                    messages.success(request, f"Certificate accepted: {sub.plan} is now this account's "
                                              f"{names[sub.module]} licence.")
                    return redirect("subscription")
            if "f-email" in request.GET:
                find_form = FindForm(request.GET, prefix="f")
                if find_form.is_valid():
                    try:
                        found = find(account, find_form.cleaned_data["email"])
                    except CodeNeeded:
                        code_email = find_form.cleaned_data["email"].strip().lower()
                        code_form = CodeForm(prefix="c", initial={"email": code_email})
        except (LicenseError, LicenceRefused, CodeNeeded) as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, f"The licensing service could not be reached ({exc}). Please try again later.")
    if enabled() and account.org_id:
        try:
            org_found = find_for_org(account)
        except CodeNeeded:
            org_code_needed = True
        except Exception as exc:
            messages.error(request, f"The organisation's licences could not be fetched ({exc}).")
    cards = module_rows(account)
    by_module = {c["module"].key: c for c in cards}
    for row in (found or []) + (org_found or []):
        card = by_module[row["module"]]
        row["warnings"] = downgrade_notes(row, card["used"], card["sub"])
        row["current_lid"] = card["sub"].licence_id if card["sub"] else ""
    return render(request, "core/subscription.html", {
        "cards": cards, "enabled": enabled(), "found": found, "org_found": org_found,
        "find_form": find_form, "upload_form": upload_form, "link_form": link_form, "account": account,
        "code_email": code_email, "code_form": code_form, "code_sent": code_email and request.session.get(sent_key) ==
        code_email, "org_code_needed": org_code_needed,
        "problems": account.access_problems(), "admin_section": "licence",
    })
