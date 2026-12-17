"""Sample emails with made-up demo data, to see the look in a real mail program:
manage.py check_email you@example.com --samples"""
from django.conf import settings


def samples():
    """[(subject, template, context, text)] for each kind of email the app sends."""
    site = settings.SITE_URL.rstrip("/")
    invitation = {
        "heading": "You Are Invited", "preheader": "Choose your password", "greeting": "Hi Alex,",
        "paragraphs": [f"Demo Admin invited you to Demo in {settings.APP_NAME}.",
                       f"Click the button to choose your password. The link works once, for {settings.INVITE_DAYS} "
                       "days. Your sign-in name is alex@example.com."],
        "button_url": f"{site}/invite/sample/", "button_text": "Choose a Password", "account": "Demo",
    }
    reset = {
        "heading": "Set a New Password", "preheader": "Your link to set a new password", "greeting": "Hi Alex,",
        "username": "alex", "hours": settings.PASSWORD_RESET_TIMEOUT // 3600,
        "button_url": f"{site}/forgot-password/sample/", "button_text": "Set a New Password",
    }
    return [
        (f"{settings.APP_NAME}: You Are Invited (sample)", "notification", invitation,
         "Sample invitation. Your mail program shows the plain-text copy; the designed one needs HTML."),
        (f"{settings.APP_NAME}: Set a New Password (sample)", "password_reset", reset,
         "Sample password reset email. The link in it does not work."),
    ]
