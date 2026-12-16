"""Two-factor sign-in: an authenticator app (6-digit codes) and/or passkeys (Face ID, Touch ID, Windows Hello,
security keys), with one-time backup codes.

Sign-in: password first (SignIn); a login with two-factor then gets the code / passkey page (verify) before it is
really signed in. "Remember this computer" skips the second step on that browser for TWO_FACTOR_REMEMBER_DAYS.
Wrong codes count towards the same lockout as wrong passwords (django-axes). Everything is in the security log.
Per account it is Optional or Required (Account.two_factor); TwoFactorRequiredMiddleware sends people who must
use it but have not set it up to the setup page.
"""
import hashlib
import io
import json
import secrets
import time

import pyotp
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_login_failed
from django.core import signing
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import BackupCode, Passkey, SecurityEvent, TOTPDevice, User

from . import security

BACKEND = "access.backends.AccountRoleBackend"
PENDING = "two_factor_pending"         # session: password was right, second step still to do
PENDING_SECONDS = 5 * 60
SETUP_SECRET = "two_factor_setup_secret"
CHALLENGE = "two_factor_challenge"
NEW_CODES = "two_factor_new_codes"     # shown once after they are made
TRUST_COOKIE = "sct_trusted_{}"


# ---------------------------------------------------------------- codes

def _totp(secret):
    return pyotp.TOTP(secret)


def check_app_code(user, code):
    """A 6-digit code from the person's authenticator app; each code is accepted once (no replay)."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != 6:
        return False
    now = int(time.time()) // 30
    for device in user.totp_devices.filter(confirmed=True):
        totp = _totp(device.secret)
        for counter in (now - 1, now, now + 1):   # allow 30 seconds of clock difference either way
            if counter > device.last_counter and secrets.compare_digest(totp.at(counter * 30), code):
                device.last_counter, device.last_used = counter, timezone.now()
                device.save(update_fields=["last_counter", "last_used"])
                return True
    return False


def _hash(code):
    clean = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256(f"{settings.SECRET_KEY}:{clean}".encode()).hexdigest()


def make_backup_codes(user, count=10):
    """Replace a login's backup codes with new ones; returns them (they are only ever shown once)."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" +
             "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(count)]
    BackupCode.objects.filter(user=user).delete()
    BackupCode.objects.bulk_create(BackupCode(user=user, code_hash=_hash(c)) for c in codes)
    return codes


def use_backup_code(user, code):
    if not code or not code.strip():
        return False
    row = BackupCode.objects.filter(user=user, code_hash=_hash(code), used_at__isnull=True).first()
    if row is None:
        return False
    row.used_at = timezone.now()
    row.save(update_fields=["used_at"])
    return True


def _changed(user):
    user.two_factor_changed = timezone.now()
    user.save(update_fields=["two_factor_changed"])


def reset_two_factor(user, actor):
    """An administrator's reset (lost phone): remove the app, passkeys and backup codes."""
    TOTPDevice.objects.filter(user=user).delete()
    Passkey.objects.filter(user=user).delete()
    BackupCode.objects.filter(user=user).delete()
    _changed(user)
    security.record(SecurityEvent.TWO_FACTOR_RESET, None, user, actor=actor,
                    detail=f"By {actor.get_full_name() or actor}" if actor else "")


# ---------------------------------------------------------------- remember this computer

def _trust_value(user):
    stamp = int(user.two_factor_changed.timestamp()) if user.two_factor_changed else 0
    return f"{user.pk}:{stamp}"


def is_trusted(request, user):
    raw = request.COOKIES.get(TRUST_COOKIE.format(user.pk))
    if not raw:
        return False
    try:
        value = signing.loads(raw, salt="two-factor-trust", max_age=settings.TWO_FACTOR_REMEMBER_DAYS * 86400)
    except signing.BadSignature:
        return False
    return value == _trust_value(user)


def _trust(response, request, user):
    response.set_cookie(TRUST_COOKIE.format(user.pk), signing.dumps(_trust_value(user), salt="two-factor-trust"),
                        max_age=settings.TWO_FACTOR_REMEMBER_DAYS * 86400, httponly=True, samesite="Lax",
                        secure=request.is_secure())


# ---------------------------------------------------------------- sign-in

class SignIn(auth_views.LoginView):
    """The sign-in page: a right password for a login with two-factor leads to the code page instead."""

    template_name = "core/login.html"

    def form_valid(self, form):
        user = form.get_user()
        if user.has_two_factor and not is_trusted(self.request, user):
            self.request.session[PENDING] = {"uid": user.pk, "at": int(time.time()),
                                             "next": self.get_success_url()}
            return redirect("two_factor_verify")
        if user.has_two_factor:
            self.request._two_factor_method = "This computer is remembered"
        return super().form_valid(form)


def _pending_user(request):
    data = request.session.get(PENDING)
    if not data or time.time() - data["at"] > PENDING_SECONDS:
        request.session.pop(PENDING, None)
        return None, None
    user = User.objects.filter(pk=data["uid"], is_active=True).first()
    return user, data


def _finish(request, user, data, method, remember=False):
    request.session.pop(PENDING, None)
    request._two_factor_method = method
    auth_login(request, user, backend=BACKEND)
    from axes.utils import reset

    reset(username=user.get_username())
    response = redirect(data.get("next") or settings.LOGIN_REDIRECT_URL)
    if remember:
        _trust(response, request, user)
    return response


def _locked(request, user):
    from axes.handlers.proxy import AxesProxyHandler

    return AxesProxyHandler.is_locked(request, credentials={"username": user.get_username()})


def verify(request):
    """Second step: a code from the authenticator app, a backup code, or a passkey."""
    user, data = _pending_user(request)
    if user is None:
        messages.info(request, "Please sign in again (the code page is only open for 5 minutes).")
        return redirect("login")
    if _locked(request, user):
        request.session.pop(PENDING, None)
        return security.locked_out(request)
    error = ""
    if request.method == "POST":
        code = request.POST.get("code", "")
        remember = bool(request.POST.get("remember"))
        if user.totp_devices.filter(confirmed=True).exists() and check_app_code(user, code):
            return _finish(request, user, data, "With the authenticator app", remember)
        if use_backup_code(user, code):
            left = user.backup_codes.filter(used_at__isnull=True).count()
            security.record(SecurityEvent.BACKUP_CODE_USED, request, user, detail=f"{left} left")
            if left <= 2:
                messages.warning(request, f"Only {left} backup code{'s' if left != 1 else ''} left: make new ones "
                                          "under My Profile → Two-Factor Sign-In.")
            return _finish(request, user, data, "With a backup code", remember)
        security.record(SecurityEvent.WRONG_CODE, request, user)
        # counts towards the same lockout as wrong passwords
        request._locked_out_logged = True   # the security log already has this try as a wrong code
        user_login_failed.send(sender=__name__, credentials={"username": user.get_username()}, request=request)
        if _locked(request, user):
            request.session.pop(PENDING, None)
            return security.locked_out(request)
        error = "That code is not right. Codes change every 30 seconds: use the one showing now."
    return render(request, "core/two_factor_verify.html", {
        "person": user, "error": error, "has_app": user.totp_devices.filter(confirmed=True).exists(),
        "has_passkey": user.passkeys.exists(), "remember_days": settings.TWO_FACTOR_REMEMBER_DAYS})


# ---------------------------------------------------------------- passkeys (WebAuthn)

def _rp(request):
    """(relying party id, origin): the address without the port, and with scheme and port."""
    host = request.get_host()
    return host.split(":")[0], f"{'https' if request.is_secure() else 'http'}://{host}"


def passkey_sign_in_options(request):
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

    user, _ = _pending_user(request)
    if user is None:
        return JsonResponse({"error": "Please sign in again."}, status=400)
    rp_id, _origin = _rp(request)
    options = generate_authentication_options(
        rp_id=rp_id, user_verification=UserVerificationRequirement.PREFERRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=bytes(p.credential_id))
                           for p in user.passkeys.filter(rp_id=rp_id)])
    request.session[CHALLENGE] = options.challenge.hex()
    return JsonResponse(json.loads(options_to_json(options)))


@require_POST
def passkey_sign_in(request):
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes

    user, data = _pending_user(request)
    challenge = request.session.pop(CHALLENGE, None)
    if user is None or not challenge:
        return JsonResponse({"error": "Please sign in again."}, status=400)
    try:
        body = json.loads(request.body)
        credential = body["credential"]
        passkey = user.passkeys.get(credential_id=base64url_to_bytes(credential["rawId"]))
        rp_id, origin = _rp(request)
        result = verify_authentication_response(
            credential=credential, expected_challenge=bytes.fromhex(challenge), expected_rp_id=rp_id,
            expected_origin=origin, credential_public_key=bytes(passkey.public_key),
            credential_current_sign_count=passkey.sign_count)
    except Exception:  # noqa: BLE001 - any problem with the passkey is a refused sign-in
        security.record(SecurityEvent.WRONG_CODE, request, user, detail="Passkey not accepted")
        return JsonResponse({"error": "The passkey was not accepted. Try again or use a code."}, status=400)
    passkey.sign_count, passkey.last_used = result.new_sign_count, timezone.now()
    passkey.save(update_fields=["sign_count", "last_used"])
    response = _finish(request, user, data, f"With passkey '{passkey.name}'", bool(body.get("remember")))
    return _json_with_cookies(response)


def _json_with_cookies(redirect_response):
    out = JsonResponse({"next": redirect_response.url})
    for morsel in redirect_response.cookies.values():
        out.cookies[morsel.key] = morsel
    return out


# ---------------------------------------------------------------- My Profile → Two-Factor Sign-In

class PasswordConfirmForm(forms.Form):
    password = forms.CharField(label="Your password", widget=forms.PasswordInput,
                               help_text="To make sure it is you.")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_password(self):
        if not self.user.check_password(self.cleaned_data["password"]):
            raise forms.ValidationError("That is not your password.")
        return self.cleaned_data["password"]


@login_required
def manage(request):
    user = request.user
    return render(request, "core/two_factor.html", {
        "app": user.totp_devices.filter(confirmed=True).first(), "passkeys": user.passkeys.all(),
        "codes_left": user.backup_codes.filter(used_at__isnull=True).count(),
        "required": user.two_factor_required(), "new_codes": request.session.pop(NEW_CODES, None),
        "remember_days": settings.TWO_FACTOR_REMEMBER_DAYS, "secure": request.is_secure(),
        "localhost": _rp(request)[0] in ("localhost", "127.0.0.1"),
    })


def _qr_svg(uri):
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


def _first_method_added(request, user, what):
    """After a method is added: log it, and when it is the first one, make backup codes to show once."""
    _changed(user)
    security.record(SecurityEvent.TWO_FACTOR_ON, request, user, detail=what)
    if not user.backup_codes.filter(used_at__isnull=True).exists():
        request.session[NEW_CODES] = make_backup_codes(user)


@login_required
def app_setup(request):
    """Scan the QR code with the authenticator app, then type the code it shows to confirm."""
    user = request.user
    if user.totp_devices.filter(confirmed=True).exists():
        return redirect("two_factor")
    secret = request.session.get(SETUP_SECRET) or pyotp.random_base32()
    request.session[SETUP_SECRET] = secret
    error = ""
    if request.method == "POST":
        code = "".join(ch for ch in request.POST.get("code", "") if ch.isdigit())
        if _totp(secret).verify(code, valid_window=1):
            TOTPDevice.objects.filter(user=user).delete()
            TOTPDevice.objects.create(user=user, secret=secret, confirmed=True,
                                      last_counter=int(time.time()) // 30)
            request.session.pop(SETUP_SECRET, None)
            _first_method_added(request, user, "Authenticator app")
            messages.success(request, "Two-factor sign-in with your authenticator app is on.")
            return redirect("two_factor")
        error = "That code is not right. Type the 6 digits the app shows for this login now."
    uri = _totp(secret).provisioning_uri(name=user.email or user.username, issuer_name=settings.APP_NAME)
    return render(request, "core/two_factor_app.html", {
        "qr": _qr_svg(uri), "secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "error": error})


@login_required
def app_remove(request):
    return _confirm_and_do(request, "Remove the Authenticator App", "two_factor_app_remove", _remove_app)


def _remove_app(request, user):
    TOTPDevice.objects.filter(user=user).delete()
    _changed(user)
    security.record(SecurityEvent.TWO_FACTOR_OFF, request, user, detail="Authenticator app removed")
    messages.success(request, "The authenticator app is removed.")


@login_required
def new_codes(request):
    return _confirm_and_do(request, "Make New Backup Codes", "two_factor_codes", _make_codes)


def _make_codes(request, user):
    request.session[NEW_CODES] = make_backup_codes(user)
    messages.success(request, "New backup codes made: the old ones no longer work.")


def _confirm_and_do(request, title, url_name, action, *args):
    """Ask for the password, then do it. Removing the last method is refused while an account requires it."""
    user = request.user
    form = PasswordConfirmForm(request.POST or None, user=user)
    if request.method == "POST" and form.is_valid():
        action(request, user, *args)
        if user.two_factor_required() and not user.has_two_factor:
            messages.warning(request, "Two-factor sign-in is required for you: set up a new method now.")
        return redirect("two_factor")
    return render(request, "core/two_factor_confirm.html", {"form": form, "title": title})


@login_required
def passkey_remove(request, pk):
    passkey = get_object_or_404(Passkey, pk=pk, user=request.user)

    def remove(req, user):
        name = passkey.name
        passkey.delete()
        _changed(user)
        security.record(SecurityEvent.TWO_FACTOR_OFF, req, user, detail=f"Passkey '{name}' removed")
        messages.success(req, f"Passkey '{name}' removed.")
    return _confirm_and_do(request, f"Remove Passkey '{passkey.name}'", "two_factor_passkey_remove", remove)


@login_required
def passkey_add_options(request):
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                          ResidentKeyRequirement, UserVerificationRequirement)

    user = request.user
    rp_id, _origin = _rp(request)
    options = generate_registration_options(
        rp_id=rp_id, rp_name=settings.APP_NAME, user_id=f"sct-{user.pk}".encode(),
        user_name=user.email or user.username, user_display_name=user.get_full_name() or user.username,
        exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(p.credential_id)) for p in user.passkeys.all()],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.PREFERRED))
    request.session[CHALLENGE] = options.challenge.hex()
    return JsonResponse(json.loads(options_to_json(options)))


@login_required
@require_POST
def passkey_add(request):
    from webauthn import verify_registration_response

    challenge = request.session.pop(CHALLENGE, None)
    if not challenge:
        return HttpResponseBadRequest("Start again.")
    try:
        body = json.loads(request.body)
        rp_id, origin = _rp(request)
        result = verify_registration_response(credential=body["credential"], expected_challenge=bytes.fromhex(challenge),
                                              expected_rp_id=rp_id, expected_origin=origin)
    except Exception:  # noqa: BLE001
        return JsonResponse({"error": "The passkey could not be added. Please try again."}, status=400)
    name = (body.get("name") or "").strip()[:80] or "Passkey"
    transports = body["credential"].get("response", {}).get("transports") or []
    Passkey.objects.create(user=request.user, name=name, credential_id=result.credential_id,
                           public_key=result.credential_public_key, sign_count=result.sign_count,
                           transports=",".join(transports)[:100], rp_id=rp_id)
    _first_method_added(request, request.user, f"Passkey '{name}'")
    messages.success(request, f"Passkey '{name}' added: you can now sign in with it.")
    return JsonResponse({"next": reverse("two_factor")})


# ---------------------------------------------------------------- required: set it up before anything else

class TwoFactorRequiredMiddleware:
    """A login that must use two-factor sign-in but has not set it up can only open the setup pages."""

    ALLOWED = ("/profile/two-factor/", "/logout/", "/static/", "/help/", "/guide/", "/profile/photo/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (user is not None and user.is_authenticated and not request.path.startswith(self.ALLOWED)
                and not user.has_two_factor and user.two_factor_required()):
            messages.warning(request, "Two-factor sign-in is required for your login: set it up to continue.")
            return redirect("two_factor")
        return self.get_response(request)
