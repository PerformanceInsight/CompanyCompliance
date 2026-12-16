"""Sign-in security: lockout page, idle / maximum session time (settings in safety_site/settings.py), and the
security log (accounts.SecurityEvent): sign-ins, wrong passwords, lockouts, sign-outs and password changes."""
import threading
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver
from django.shortcuts import redirect, render
from django.urls import reverse


def locked_out(request, credentials=None, *args, **kwargs):
    """django-axes calls this when a login is locked: show the sign-in page with the reason (HTTP 429)."""
    minutes = settings.LOCKOUT_MINUTES
    return render(request, "core/login.html", {
        "locked": True, "lockout_minutes": minutes, "lockout_attempts": settings.AXES_FAILURE_LIMIT,
        "next": request.POST.get("next", "") if request.method == "POST" else request.GET.get("next", ""),
    }, status=429)


# ---------------------------------------------------------------- security log

_state = threading.local()   # how the password is being changed in this request (e.g. Forgot Password link)


def password_change_reason(text):
    _state.reason = text


def record(event, request=None, user=None, username="", actor=None, detail=""):
    """Write one security log entry. Never lets a logging problem stop a sign-in."""
    from accounts.models import SecurityEvent

    try:
        meta = getattr(request, "META", {}) or {}
        SecurityEvent.objects.create(
            event=event, user=user, username=(username or getattr(user, "username", "") or "")[:150],
            actor=actor if actor is not None and actor != user else None,
            ip_address=meta.get("REMOTE_ADDR") or None, user_agent=(meta.get("HTTP_USER_AGENT") or "")[:200],
            detail=detail[:200])
    except Exception:  # noqa: BLE001 - the log must never break signing in
        import logging

        logging.getLogger(__name__).exception("Could not write the security log")


@receiver(user_logged_in)
def _remember_sign_in(sender, request, user, **kwargs):
    if request is not None and hasattr(request, "session"):
        now = int(time.time())
        request.session["signed_in_at"] = request.session["last_seen"] = now
    from accounts.models import SecurityEvent

    record(SecurityEvent.SIGNED_IN, request, user, detail=getattr(request, "_two_factor_method", ""))


@receiver(user_logged_out)
def _signed_out(sender, request, user, **kwargs):
    from accounts.models import SecurityEvent

    if user is not None:
        record(SecurityEvent.SIGNED_OUT, request, user, detail=getattr(request, "_sign_out_reason", ""))


@receiver(user_login_failed)
def _wrong_password(sender, credentials, request=None, **kwargs):
    from accounts.models import SecurityEvent, User

    if getattr(request, "_locked_out_logged", False):
        return   # the lockout itself is logged once, not every refused try after it
    username = (credentials or {}).get("username", "") or ""
    user = User.objects.filter(username__iexact=username).first() if username else None
    record(SecurityEvent.FAILED, request, user, username=username,
           detail="" if user else "No login with this username")


def _locked(sender, request=None, username=None, ip_address=None, **kwargs):
    from accounts.models import SecurityEvent, User

    if request is not None:
        request._locked_out_logged = True
    from datetime import timedelta

    from django.utils import timezone

    user = User.objects.filter(username__iexact=username or "").first()
    already = SecurityEvent.objects.filter(
        event=SecurityEvent.LOCKED, username__iexact=username or "",
        at__gte=timezone.now() - timedelta(minutes=settings.LOCKOUT_MINUTES)).exists()
    record(SecurityEvent.LOCKED, request, user, username=username or "",
           detail="Tried again while locked" if already else
           f"{settings.AXES_FAILURE_LIMIT} wrong passwords: locked for {settings.LOCKOUT_MINUTES} minutes")


def _password_saved(sender, instance, **kwargs):
    """A login's password changed: log it, with who did it (themself, an administrator, or the reset link)."""
    if not instance.pk:
        return
    old = sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first()
    if old is None or old == instance.password:
        return
    from accounts.models import SecurityEvent
    from core.middleware import get_current_user

    actor = get_current_user()
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None   # e.g. the Forgot Password link: nobody is signed in
    reason = getattr(_state, "reason", "")
    _state.reason = ""
    if not reason:
        reason = "By themself" if actor is None or actor == instance else f"By {actor.get_full_name() or actor}"
    instance._security_log = (SecurityEvent.PASSWORD_CHANGED, actor, reason)


def _password_logged(sender, instance, created, **kwargs):
    entry = getattr(instance, "_security_log", None)
    if entry:
        del instance._security_log
        record(entry[0], None, instance, actor=entry[1], detail=entry[2])


def connect():
    from axes.signals import user_locked_out
    from django.db.models.signals import post_save, pre_save

    from accounts.models import User

    user_locked_out.connect(_locked, dispatch_uid="security_log_locked")
    pre_save.connect(_password_saved, sender=User, dispatch_uid="security_log_password")
    post_save.connect(_password_logged, sender=User, dispatch_uid="security_log_password_saved")


class IdleSignOutMiddleware:
    """Sign out after SESSION_IDLE_MINUTES without a request, and SESSION_COOKIE_AGE after signing in at the latest.
    The time of the last request is saved at most once a minute, so it costs almost nothing."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            now = int(time.time())
            session = request.session
            last = session.get("last_seen", now)
            started = session.get("signed_in_at", now)
            idle = now - last > settings.SESSION_IDLE_MINUTES * 60
            too_long = now - started > settings.SESSION_COOKIE_AGE
            if idle or too_long:
                request._sign_out_reason = (f"No activity for {settings.SESSION_IDLE_MINUTES} minutes" if idle
                                            else f"{settings.SESSION_COOKIE_AGE // 3600} hours after signing in")
                logout(request)
                messages.info(request, f"You were signed out after {settings.SESSION_IDLE_MINUTES} minutes without "
                                       "activity. Please sign in again." if idle else
                                       "You were signed out because you signed in a long time ago. Please sign in "
                                       "again.")
                login = reverse("login")
                if request.method == "GET" and not request.path.startswith(login):
                    return redirect(f"{login}?next={request.get_full_path()}")
                return redirect(login)
            if now - last >= 60 or "signed_in_at" not in session:
                session["last_seen"] = now
                session.setdefault("signed_in_at", now)
        return self.get_response(request)
