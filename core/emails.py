"""Branded HTML emails (with a plain-text copy for mail programs that show text only).

`send(subject, template, context, to, text=...)` renders `emails/<template>.html` (which extends
`emails/base.html`) and sends it with the app logo embedded (cid:logo), so it shows even though the app itself
is not reachable from the internet. Styles are inline and tables are used for layout: email programs (Outlook
especially) ignore most modern CSS."""
from email.mime.image import MIMEImage
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

LOGO = Path(settings.BASE_DIR) / "core" / "static" / "core" / "img" / "apple-touch-icon.png"

# the app's light colours (core/_css.html); emails keep to the light look in every mail program
COLOURS = {
    "header": "#14324a", "accent": "#1f5f8b", "ink": "#1b2430", "muted": "#5d6b7a", "line": "#dde3ea",
    "bg": "#f3f5f8", "card": "#ffffff",
    "expired": "#b42318", "expired_bg": "#fdecea", "soon": "#9a6700", "soon_bg": "#fff4d6",
    "good": "#1d7a46", "good_bg": "#e7f5ec",
}


def render(template, context):
    ctx = {"APP_NAME": settings.APP_NAME, "SUPPORT_EMAIL": settings.SUPPORT_EMAIL,
           "SITE_URL": settings.SITE_URL.rstrip("/"), "c": COLOURS, **context}
    return render_to_string(f"emails/{template}.html", ctx)


def message(subject, template, context, to, text, from_email=None, attachments=()):
    msg = EmailMultiAlternatives(subject, text, from_email or settings.DEFAULT_FROM_EMAIL, list(to))
    msg.attach_alternative(render(template, context), "text/html")
    msg.mixed_subtype = "related"   # the logo travels inside the email
    logo = MIMEImage(LOGO.read_bytes(), "png")
    logo.add_header("Content-ID", "<logo>")
    logo.add_header("Content-Disposition", "inline", filename="logo.png")
    msg.attach(logo)
    for name, content, mimetype in attachments:   # e.g. a calendar invite (.ics)
        msg.attach(name, content, mimetype)
    return msg


def send(subject, template, context, to, text, from_email=None, attachments=()):
    return message(subject, template, context, to, text, from_email, attachments).send()


def first_name_for(email):
    """The first name of the login with this email, for the greeting; "" if none or several differ."""
    from accounts.models import User

    names = {(u.first_name or "").strip() for u in User.objects.filter(email__iexact=email, is_active=True)}
    return names.pop() if len(names) == 1 else ""
