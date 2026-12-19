"""Email notifications with deep links (design: every invitation and notification links to the exact item).

`deep_link(account, path)` is an absolute address that opens `path` in that account after sign-in (core.views.go:
it switches to the account only when the person may enter it, otherwise it says "no access"). `send(...)` emails one
person and records it as a Notification with its status. Emails use the designed HTML of core/emails.py.
"""
from urllib.parse import quote

from django.conf import settings
from django.db import connection
from django.utils import timezone

from core import emails


def deep_link(account, path):
    return f"{settings.SITE_URL.rstrip('/')}/go/{account.schema_name}/?to={quote(path, safe='/')}"


def send(*, account, email, kind, subject, heading, paragraphs, link="", button_text="Open", person=None,
         greeting="", preheader="", button_url=None,
         attachments=(), extra_links=()):
    """Email one person and record it. `link` is a path inside the account (deep-linked), or `button_url` an address
    of its own (e.g. an invitation link). Returns the Notification (status sent or failed; an email that fails is
    recorded, never raised, so one bad address doesn't stop the rest). `attachments`: (name, content, mimetype),
    e.g. a calendar invite; `extra_links`: (text, path) pairs shown under the button (deep-linked)."""
    from records.models import Notification

    url = button_url or (deep_link(account, link) if link else "")
    note = Notification.objects.create(person=person, email=email, kind=kind, subject=subject[:250], link=link)
    links = [(t, deep_link(account, p)) for t, p in extra_links]
    context = {"links": links, "heading": heading, "preheader": preheader or heading, "greeting": greeting,
               "paragraphs": paragraphs, "button_url": url, "button_text": button_text,
               "account": account.name if account else ""}
    text = "\n\n".join([greeting, *paragraphs, f"{button_text}: {url}" if url else "",
                         *[f"{t}: {u}" for t, u in links]]).strip()
    try:
        emails.send(subject, "notification", context, [email], text, attachments=attachments)
        if not_set_up():  # printed in the log only: never record it as sent
            note.status, note.error = Notification.FAILED, NOT_SET_UP
        else:
            note.status, note.sent = Notification.SENT, timezone.now()
    except Exception as exc:  # recorded; the caller decides whether to tell anyone
        note.status, note.error = Notification.FAILED, str(exc)[:300]
    note.save(update_fields=["status", "sent", "error"])
    return note


NOT_SET_UP = "Not sent: email is not set up (EMAIL_HOST is empty in .env), so it was only printed in the log."


def not_set_up():
    """True when emails are only printed (console backend: EMAIL_HOST empty), not sent."""
    return settings.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend"


def current_schema():
    return getattr(connection, "schema_name", "public")
