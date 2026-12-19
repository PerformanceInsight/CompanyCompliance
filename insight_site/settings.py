"""Django settings for Compliance Insight (one platform, two modules: Cadence Insight for meetings and
Company Compliance Insight), built on the Safety Compliance Insight stack.

All machine-specific values come from environment variables (or a .env file
next to manage.py), so the same code runs on the MacBook and later on a server.

Multi-tenant: every subscribing organisation is an Account with its own
PostgreSQL schema (django-tenants). Shared apps live in the public schema;
account apps are created inside each account's schema. See CLAUDE.md.
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path) -> None:
    """Minimal .env loader: KEY=value lines, # comments, no quoting rules."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file(BASE_DIR / ".env")


def env(key, default=None):
    return os.environ.get(key, default)


def env_bool(key, default=False):
    return str(env(key, default)).lower() in {"1", "true", "yes", "on"}


SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-only-change-me")
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# --- Apps -------------------------------------------------------------------
# SHARED_APPS: tables in the public schema, seen by every account
#   (logins, the list of accounts and subscriptions, sessions).
# TENANT_APPS: tables created inside each account's own schema.
#   Nothing in an account schema can be read from another account.
SHARED_APPS = [
    "django_tenants",
    "accounts",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.admin",  # also in TENANT_APPS: each account keeps its own change history
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "axes",  # failed sign-ins and lockouts, kept with the logins in the shared schema
    "core",
]
TENANT_APPS = [
    "django.contrib.admin",
    "access",
    "org",       # shared core: organisation tree, companies, people, groups, settings, country packs, impact matrix
    "records",   # shared core: documents, notifications, audit history
    "cadence",   # Cadence Insight (meetings): phase 3
    "compliance",  # Company Compliance Insight: phase 5
]
INSTALLED_APPS = SHARED_APPS + [app for app in TENANT_APPS if app not in SHARED_APPS]

TENANT_MODEL = "accounts.Account"
TENANT_DOMAIN_MODEL = "accounts.Domain"
AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.AccountMiddleware",  # switches to the chosen account's schema
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.licence.LicenceMiddleware",  # links/checks the account's licence; shows licence limit messages
    "core.plan.ReadOnlyMiddleware",  # over the plan's limits: only view, export, remove or deactivate
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.CurrentUserMiddleware",
    "core.security.IdleSignOutMiddleware",  # sign out after SESSION_IDLE_MINUTES without a click
    "core.two_factor.TwoFactorRequiredMiddleware",  # must set up two-factor first when an account requires it
    "axes.middleware.AxesMiddleware",  # last: turns a locked-out sign-in into the sign-in page with a message
]

# Permissions come from the roles a user holds in the current account (access app),
# never from Django's global groups or user permissions.
# AxesStandaloneBackend comes first: it refuses sign-in for a login that is locked out (it grants nothing itself).
AUTHENTICATION_BACKENDS = ["axes.backends.AxesStandaloneBackend", "access.backends.AccountRoleBackend"]

ROOT_URLCONF = "insight_site.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],  # project overrides (admin look and headings)
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.app",
            ],
        },
    },
]

WSGI_APPLICATION = "insight_site.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django_tenants.postgresql_backend",
        "NAME": env("POSTGRES_DB", "company_insight"),
        "USER": env("POSTGRES_USER", os.environ.get("USER", "postgres")),
        "PASSWORD": env("POSTGRES_PASSWORD", ""),
        "HOST": env("POSTGRES_HOST", "localhost"),
        "PORT": env("POSTGRES_PORT", "5432"),
    }
}
DATABASE_ROUTERS = ["django_tenants.routers.TenantSyncRouter"]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-za"
LOCALE_PATHS = [BASE_DIR / "locale"]  # a few admin headings in Proper Case
TIME_ZONE = "Africa/Johannesburg"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Uploaded evidence: one folder per account (media/<schema>/...). Never served directly:
# files are only handed out by views that check the account and permissions.
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"
MULTITENANT_RELATIVE_MEDIA_ROOT = "%s"
STORAGES = {
    "default": {"BACKEND": "django_tenants.files.storage.TenantFileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "choose_account"
LOGOUT_REDIRECT_URL = "login"

# ---------------------------------------------------------------- security (see SECURITY in README)
# HTTPS: scripts/start.sh puts Caddy in front of the app when USE_HTTPS=1 (scripts/setup_https.sh). The app then
# only listens on this Mac (127.0.0.1); waitress trusts Caddy's X-Forwarded-Proto/-For, so Django sees https and
# the real computer's address.
USE_HTTPS = env_bool("USE_HTTPS", False)
if USE_HTTPS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    # Browsers remember to use https only; kept short so switching HTTPS off again is painless.
    SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "86400"))
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True

# Two-factor sign-in (authenticator app or passkey). Per account: Setup → Accounts → Two-factor sign-in.
REQUIRE_2FA_FOR_SYSTEM_ADMINISTRATORS = env_bool("REQUIRE_2FA_FOR_SYSTEM_ADMINISTRATORS", False)
TWO_FACTOR_REMEMBER_DAYS = int(env("TWO_FACTOR_REMEMBER_DAYS", "30"))   # "remember this computer"

# Forgot Password: the emailed link works once, for PASSWORD_RESET_HOURS.
PASSWORD_RESET_TIMEOUT = int(env("PASSWORD_RESET_HOURS", "2")) * 3600

# Sessions: signed out after SESSION_IDLE_MINUTES without activity, and at the latest SESSION_HOURS after signing in.
SESSION_IDLE_MINUTES = int(env("SESSION_IDLE_MINUTES", "60"))
SESSION_COOKIE_AGE = int(env("SESSION_HOURS", "12")) * 3600
SESSION_SAVE_EVERY_REQUEST = False

# Lockout (django-axes): LOCKOUT_ATTEMPTS wrong passwords for one login lock it for LOCKOUT_MINUTES.
# Counted per login, not per computer, so one person's typing errors never lock the whole office out.
AXES_FAILURE_LIMIT = int(env("LOCKOUT_ATTEMPTS", "5"))
LOCKOUT_MINUTES = int(env("LOCKOUT_MINUTES", "15"))
AXES_COOLOFF_TIME = timedelta(minutes=LOCKOUT_MINUTES)
AXES_LOCKOUT_PARAMETERS = ["username"]
# axes warns that counting per login alone lets one computer try many logins. On an office network a lock per
# computer would also lock everyone behind it out after one person's typing errors, so per login is the choice.
SILENCED_SYSTEM_CHECKS = ["axes.W006"]
AXES_RESET_ON_SUCCESS = True
AXES_USERNAME_FORM_FIELD = "username"
AXES_LOCKOUT_CALLABLE = "core.security.locked_out"
AXES_VERBOSE = False

# Pages may be shown in a frame by this same site only (admin pop-ups); other sites still cannot frame them.
X_FRAME_OPTIONS = "SAMEORIGIN"

# Name shown in the menu bar, browser tab, sign-in page and admin
APP_NAME = env("APP_NAME", "Compliance Insight")
# The two modules' names (the brand in the top bar follows the section you are in). Cadence Insight is the name
# "for now": Johann runs a trademark check before launch, so it is a setting, never hard-coded.
CADENCE_NAME = env("CADENCE_NAME", "Cadence Insight")
COMPLIANCE_NAME = env("COMPLIANCE_NAME", "Company Compliance Insight")
SUPPORT_EMAIL = env("SUPPORT_EMAIL", "support@performanceinsight.co.za")   # Help → Contact Us
# The support desk's public address (PI - Licensing Service, e.g. https://licensing.performanceinsight.co.za).
# Set: Help → Contact Support opens its request form with the app, account and Org ID filled in. Empty: email only.
SUPPORT_URL = env("SUPPORT_URL", "").strip().rstrip("/")
if SUPPORT_URL and not SUPPORT_URL.startswith(("http://", "https://")):
    SUPPORT_URL = ""  # a value without http:// or https:// would make a broken link: Contact Us (email) instead

# Expiry reminder emails. Without EMAIL_HOST they are printed in the Terminal instead of sent.
EMAIL_HOST = env("EMAIL_HOST", "")
EMAIL_PORT = int(env("EMAIL_PORT", "587"))
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
# Port 465 is encrypted from the start (SSL); 587 and 25 start plain and switch to encryption (TLS).
# Mixing them up makes both sides wait for each other, so port 465 always uses SSL.
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", EMAIL_PORT == 465)
EMAIL_USE_TLS = False if EMAIL_USE_SSL else env_bool("EMAIL_USE_TLS", True)
EMAIL_TIMEOUT = int(env("EMAIL_TIMEOUT", "30"))   # seconds: give up instead of waiting for ever
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "Compliance Insight <noreply@localhost>")
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if EMAIL_HOST
                 else "django.core.mail.backends.console.EmailBackend")
# Address people use to open the app, for links in emails
SITE_URL = env("SITE_URL", "http://localhost:8003")
# Calendar invites with Teams or Zoho Meeting links (cadence/calendars.py): Performance Insight's own app
# registrations; each company connects its own Microsoft 365 or Zoho account in Admin › Integrations. The redirect
# address to register with Microsoft and Zoho is SITE_URL + /integrations/microsoft/callback (or /zoho/callback).
MICROSOFT_CLIENT_ID = env("MICROSOFT_CLIENT_ID", "")
MICROSOFT_CLIENT_SECRET = env("MICROSOFT_CLIENT_SECRET", "")
ZOHO_CLIENT_ID = env("ZOHO_CLIENT_ID", "")
ZOHO_CLIENT_SECRET = env("ZOHO_CLIENT_SECRET", "")
# Transcripts (cadence/transcribe.py): Performance Insight's AssemblyAI key (paid plan; in its Data Controls set the
# 1-hour TTL and training opt-out). EU endpoint; audio is deleted there as soon as the transcript is saved here.
# Empty key = recordings are kept and wait for transcription. TRANSCRIPT_LANGUAGE e.g. "en" (empty = detect);
# ASSEMBLYAI_SPEECH_MODELS e.g. "assemblyai-stt-3-7,universal-2" (empty = the AssemblyAI account's default).
ASSEMBLYAI_API_KEY = env("ASSEMBLYAI_API_KEY", "")
ASSEMBLYAI_BASE_URL = env("ASSEMBLYAI_BASE_URL", "https://api.eu.assemblyai.com")
ASSEMBLYAI_SPEECH_MODELS = [x.strip() for x in env("ASSEMBLYAI_SPEECH_MODELS", "").split(",") if x.strip()]
TRANSCRIPT_LANGUAGE = env("TRANSCRIPT_LANGUAGE", "").strip()
WORKER_SECONDS = int(env("WORKER_SECONDS", "20"))   # how often the worker looks for recordings to transcribe
SIGN_CHECK_SECONDS = int(env("SIGN_CHECK_SECONDS", "300"))   # how often the worker asks Zoho Sign about a waiting request
REPLIES_CHECK_SECONDS = int(env("REPLIES_CHECK_SECONDS", "300"))   # how often the worker reads a meeting's calendar replies
# Agenda emails and calendar invites go out in a thread after Finalise and Send answers (the worker catches up
# anything a restart dropped). Tests send straight away.
DELIVER_IN_BACKGROUND = env_bool("DELIVER_IN_BACKGROUND", True) and sys.argv[1:2] != ["test"]
# Invitations to new users: the emailed link to set a password works once, for INVITE_DAYS.
INVITE_DAYS = int(env("INVITE_DAYS", "7"))



# Errors are written to the Terminal window and to logs/insight.log (kept to 5 files of 2 MB).
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
        "file": {"class": "logging.handlers.RotatingFileHandler", "filename": str(LOG_DIR / "insight.log"),
                 "maxBytes": 2_000_000, "backupCount": 5, "formatter": "plain", "encoding": "utf-8"},
    },
    "loggers": {
        "django.request": {"handlers": ["console", "file"], "level": "ERROR", "propagate": False},
        "core": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
        "records": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
    },
}

# Licences (PI - Licensing Service, core/licence.py). Empty LICENSING_URL switches licence limits off.
LICENSING_URL = env("LICENSING_URL", "")
# One licence per module, each its own product in the licensing service with its own app key (app keys are limited
# to their product). core/modules.py lists the modules.
LICENSING_MODULES = {
    "cadence": {"product": env("LICENSING_CADENCE_PRODUCT", "pi-cadence"),
                "api_key": env("LICENSING_CADENCE_API_KEY", "")},
    "compliance": {"product": env("LICENSING_COMPLIANCE_PRODUCT", "pi-company-compliance"),
                   "api_key": env("LICENSING_COMPLIANCE_API_KEY", "")},
}
LICENSING_TIMEOUT = float(env("LICENSING_TIMEOUT", "5"))
