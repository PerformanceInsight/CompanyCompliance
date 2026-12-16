"""Shared (public schema) tables: logins, accounts, subscriptions (one per module) and which users may enter which
account. The companies of an account are NOT here: they are nodes of the organisation tree in the account's own
schema (org app), like all other business data.

Everything else lives inside each account's own schema (see TENANT_APPS in settings).
"""
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django_tenants.models import DomainMixin, TenantMixin


def user_photo_storage():
    """Profile photos are kept outside the account folders, because one login can belong to several accounts.
    They are served only to signed-in users, by core.profile.photo."""
    from django.core.files.storage import FileSystemStorage

    return FileSystemStorage(location=settings.MEDIA_ROOT / "users", base_url=None)


def user_photo_upload_to(instance, filename):
    import uuid

    return f"photos/{instance.pk}-{uuid.uuid4().hex[:8]}.jpg"


class User(AbstractUser):
    """A login. One login can belong to several accounts (Account Membership).

    is_superuser = system administrator: may enter every account.
    is_staff     = may open the Admin (setup) screens; what they can change there
                   depends on their roles in the account they are working in.
    Django's global groups and user permissions are NOT used: roles are per account.
    """

    photo = models.ImageField(upload_to=user_photo_upload_to, storage=user_photo_storage, blank=True,
                              help_text="Shown in a circle next to the name in the menu.")
    two_factor_changed = models.DateTimeField(
        null=True, blank=True, editable=False,
        help_text="When two-factor sign-in was last set up, removed or reset: 'remember this computer' from before "
                  "then no longer counts.")

    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"

    @property
    def has_two_factor(self):
        """Has an authenticator app or at least one passkey."""
        return self.totp_devices.filter(confirmed=True).exists() or self.passkeys.exists()

    def two_factor_required(self):
        """Must this login use two-factor sign-in? When an account it belongs to requires it (or, with
        REQUIRE_2FA_FOR_SYSTEM_ADMINISTRATORS, for system administrators)."""
        if self.is_superuser and settings.REQUIRE_2FA_FOR_SYSTEM_ADMINISTRATORS:
            return True
        return Account.objects.filter(memberships__user=self, memberships__active=True,
                                      two_factor=Account.TWO_FACTOR_REQUIRED).exists()

    @property
    def display_name(self):
        return self.get_full_name() or self.username

    @property
    def photo_url(self):
        """Address of the photo; it changes with every new photo, so browsers never show an old one."""
        if not self.photo:
            return ""
        from django.urls import reverse

        return f"{reverse('user_photo', args=[self.pk])}?v={self.photo.name.rsplit('/', 1)[-1][:-4]}"

    @property
    def initials(self):
        """'JK' for Johann Kruger; the first letter of the username when no name is set."""
        parts = [p for p in (self.first_name, self.last_name) if p.strip()]
        return ("".join(p.strip()[0] for p in parts) or self.username[:1]).upper()

    def accounts(self):
        """Accounts this user may enter, by name."""
        if self.is_superuser:
            return Account.objects.filter(status=Account.ACTIVE).order_by("name")
        return Account.objects.filter(
            status=Account.ACTIVE, memberships__user=self, memberships__active=True
        ).order_by("name")


class Account(TenantMixin):
    """One subscribing organisation, with its own database schema."""

    ACTIVE, SUSPENDED = "active", "suspended"
    STATUS_CHOICES = [(ACTIVE, "Active"), (SUSPENDED, "Suspended")]

    TWO_FACTOR_OPTIONAL, TWO_FACTOR_REQUIRED = "optional", "required"
    TWO_FACTOR_CHOICES = [(TWO_FACTOR_OPTIONAL, "Optional: people may switch it on"),
                          (TWO_FACTOR_REQUIRED, "Required: everyone must set it up at their next sign-in")]

    name = models.CharField("organisation name", max_length=200, unique=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=ACTIVE)
    two_factor = models.CharField(
        "two-factor sign-in", max_length=10, choices=TWO_FACTOR_CHOICES, default=TWO_FACTOR_OPTIONAL,
        help_text="With an authenticator app or a passkey. A login in several accounts must use it if any of "
                  "them requires it.")
    # The organisation in PI - Licensing Service (the same Org ID in every PI app). Set when an Administrator links
    # it on the Subscription page, or from the first licence chosen; after that only a system administrator changes
    # it (Setup). Licences are then found by it, and another organisation's licence is refused.
    org_id = models.CharField("Org ID", max_length=20, blank=True,
                              help_text="The organisation in the licensing service, e.g. ORG-00001.")
    org_name = models.CharField("organisation in the licensing service", max_length=200, blank=True,
                                editable=False)
    created = models.DateTimeField(auto_now_add=True)

    auto_create_schema = True  # creating an account creates and fills its schema
    auto_drop_schema = False   # deleting the record never deletes data by itself

    class Meta:
        verbose_name = "account"
        verbose_name_plural = "accounts"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def allows(self, user):
        """May this user work in this account? It must be active (not suspended), and the user a member of it or
        a system administrator. The subscription never closes an account."""
        if not user.is_authenticated or self.status != self.ACTIVE:
            return False
        if user.is_superuser:
            return True
        return self.memberships.filter(user=user, active=True).exists() and not self.access_problems()

    # -- subscription

    def licensed_subscription(self, module):
        """The module's subscription that comes from a licence (core/licence.py), or None."""
        return self.subscriptions.filter(module=module).exclude(licence_id="").first()

    def current_subscription(self, module):
        """The module's subscription in force: the one from its licence, or None while it has none (then nothing is
        limited; core/licence.py gets the module's free licence as soon as an Administrator opens the account).
        Subscriptions only ever come from a licence; a lapse never locks anyone out, it only stops adding more."""
        return self.licensed_subscription(module)

    def user_count(self):
        """Users counted against the subscription's limit: active logins with access to this account.
        System administrators are not counted."""
        return self.memberships.filter(active=True, user__is_active=True, user__is_superuser=False).count()

    def access_problems(self, today=None):
        """Why users cannot open this account, as sentences; empty when they can. Only a suspended account is
        closed: the subscription (from the licence) never locks anyone out, it only limits adding more."""
        if self.status != self.ACTIVE:
            return ["The account is suspended."]
        return []


class Domain(DomainMixin):
    """Required by django-tenants. Not used for routing: the account is chosen after sign-in."""

    class Meta:
        verbose_name = "domain"
        verbose_name_plural = "domains"


class Subscription(models.Model):
    """What the account may use of one module (Cadence Insight or Company Compliance Insight), filled only from its
    licence of PI - Licensing Service (core/licence.py): the licence sets the plan, dates and limits, and the licence
    fields say which licence it is. Never entered or changed by hand (read-only in Setup); one per account and
    module."""

    MODULES = [("cadence", "Cadence Insight"), ("compliance", "Company Compliance Insight")]

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="subscriptions")
    module = models.CharField(max_length=20, choices=MODULES, editable=False)
    plan = models.CharField(max_length=100, editable=False)
    start_date = models.DateField(editable=False)
    end_date = models.DateField(null=True, blank=True, editable=False)
    user_limit = models.PositiveIntegerField(null=True, blank=True, editable=False, help_text="Empty = no limit.")

    # -- from a licence (empty for a subscription entered by hand)
    licence_id = models.CharField("licence", max_length=40, blank=True, editable=False)
    licence_email = models.EmailField("held under", blank=True, editable=False)
    licence_status = models.CharField("licence status", max_length=20, blank=True, editable=False)
    limits = models.JSONField(default=dict, blank=True, editable=False,
                              help_text="The licence's limits by name (null = no limit).")
    certificate = models.TextField(blank=True, editable=False)
    checked_at = models.DateTimeField(null=True, blank=True, editable=False)
    check_after = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=300, blank=True, editable=False)

    class Meta:
        verbose_name = "subscription"
        verbose_name_plural = "subscriptions"
        ordering = ["account__name", "module"]
        constraints = [models.UniqueConstraint(fields=["account", "module"], name="one_subscription_per_module")]

    def __str__(self):
        return f"{self.account}: {self.get_module_display()} {self.plan}"

    @property
    def from_licence(self):
        return bool(self.licence_id)

    def _claims(self):
        """The stored certificate's contents (checked when it was saved; read here for display only)."""
        import base64
        import json

        from pi_license.certificate import unwrap

        try:
            part = unwrap(self.certificate).split(".")[1]
            return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        except Exception:
            return {}

    @property
    def paid_until(self):
        """The day the licence's paid period ends (end_date adds the grace days)."""
        from datetime import datetime

        from django.utils import timezone as tz

        try:
            return tz.localtime(datetime.fromisoformat(self._claims()["exp"].replace("Z", "+00:00"))).date()
        except Exception:
            return self.end_date

    @property
    def features(self):
        """The plan's feature names (core/plan.py), or None for "everything": a paid certificate from before tiers
        had features."""
        claims = self._claims()
        found = claims.get("features")
        paid = (claims.get("subscription") or {}).get("provider", "free") != "free"
        if not found and paid:
            return None
        return set(found or [])

    @property
    def grace_days(self):
        """Days the licence keeps working after the paid period (set per app in the licensing service)."""
        return int(self._claims().get("grace_days") or 0)

    def limit(self, name):
        """A licence limit: a number, or None for no limit (also when the licence does not name it, e.g. a
        certificate from before that limit existed)."""
        if name == "users":
            return self.user_limit
        return self.limits.get(name)


class AccountMembership(models.Model):
    """Which accounts a login may enter. Roles inside the account are set in that account (access app)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="memberships")
    active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "account membership"
        verbose_name_plural = "account memberships"
        ordering = ["account__name", "user__username"]
        constraints = [models.UniqueConstraint(fields=["user", "account"], name="unique_membership")]

    def __str__(self):
        return f"{self.user} in {self.account}"


class SecurityEvent(models.Model):
    """Security log: sign-ins, failed sign-ins, lockouts, sign-outs and password changes of logins.
    Logins are shared, so the log is too; an account administrator sees the events of their account's logins
    (Setup → Security Log), a system administrator all of them. Written by core/security.py, never edited."""

    SIGNED_IN, SIGNED_OUT, FAILED, LOCKED = "signed_in", "signed_out", "sign_in_failed", "locked_out"
    PASSWORD_CHANGED, RESET_REQUESTED = "password_changed", "reset_requested"
    TWO_FACTOR_ON, TWO_FACTOR_OFF, TWO_FACTOR_RESET = "2fa_added", "2fa_removed", "2fa_reset"
    WRONG_CODE, BACKUP_CODE_USED = "wrong_code", "backup_code_used"
    EVENTS = [
        (SIGNED_IN, "Signed in"), (SIGNED_OUT, "Signed out"), (FAILED, "Wrong password"),
        (LOCKED, "Locked out"), (PASSWORD_CHANGED, "Password changed"),
        (RESET_REQUESTED, "Password reset asked for"),
        (TWO_FACTOR_ON, "Two-factor added"), (TWO_FACTOR_OFF, "Two-factor removed"),
        (TWO_FACTOR_RESET, "Two-factor reset"), (WRONG_CODE, "Wrong code"), (BACKUP_CODE_USED, "Backup code used"),
    ]

    at = models.DateTimeField("when", auto_now_add=True, db_index=True)
    event = models.CharField(max_length=20, choices=EVENTS, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="security_events")
    username = models.CharField(max_length=150, blank=True, help_text="As typed or as it was at the time.")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+", help_text="Who did it, when not the person themself.")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=200, blank=True)
    detail = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "security log entry"
        verbose_name_plural = "security log"
        ordering = ["-at", "-id"]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.username} {self.get_event_display()}"


class TOTPDevice(models.Model):
    """An authenticator app (Microsoft / Google Authenticator ...) on someone's phone: 6-digit codes every 30 s."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="totp_devices")
    secret = models.CharField(max_length=64)          # base32, shown once as a QR code
    confirmed = models.BooleanField(default=False)    # becomes True when the first code is typed correctly
    last_counter = models.BigIntegerField(default=0)  # a code is accepted once only
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "authenticator app"


class BackupCode(models.Model):
    """One-time codes for when the phone is not at hand. Only a hash is kept."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="backup_codes")
    code_hash = models.CharField(max_length=64)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "backup code"


class Passkey(models.Model):
    """A passkey (Face ID, Touch ID, Windows Hello, a security key): WebAuthn credential of a login."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="passkeys")
    name = models.CharField(max_length=80, help_text="E.g. 'MacBook' or 'iPhone', to tell them apart.")
    credential_id = models.BinaryField(unique=True)
    public_key = models.BinaryField()
    sign_count = models.BigIntegerField(default=0)
    transports = models.CharField(max_length=100, blank=True)
    rp_id = models.CharField(max_length=253, help_text="The address it was made for.")
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "passkey"
        ordering = ["created"]

    def __str__(self):
        return self.name
