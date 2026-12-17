"""Forgot Password: a sign-in page link that emails a one-time link to set a new password.

Django's own reset views, with this app's pages and email, plus: the request is written to the security log,
the new password is logged as set "with the Forgot Password link", and a lockout on that login is lifted.
"""
from django.conf import settings
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import PasswordResetForm
from django.template import loader
from django.urls import reverse_lazy

from . import security


class ResetForm(PasswordResetForm):
    """Sends the reset link as a branded HTML email (core/emails.py) with the plain text as before."""

    def send_mail(self, subject_template_name, email_template_name, context, from_email, to_email,
                  html_email_template_name=None):
        from django.urls import reverse

        from . import emails

        subject = "".join(loader.render_to_string(subject_template_name, context).splitlines())
        text = loader.render_to_string(email_template_name, context)
        user = context["user"]
        url = (f"{context['protocol']}://{context['domain']}"
               + reverse("password_reset_confirm", kwargs={"uidb64": context["uid"], "token": context["token"]}))
        emails.send(subject, "password_reset", {
            "heading": "Set a New Password", "preheader": "Your link to set a new password",
            "greeting": f"Hi {user.first_name}," if user.first_name else "Hello,",
            "username": user.get_username(), "hours": context["hours"],
            "button_url": url, "button_text": "Set a New Password",
        }, [to_email], text=text, from_email=from_email)


class ForgotPassword(auth_views.PasswordResetView):
    form_class = ResetForm
    template_name = "core/password_reset_form.html"
    email_template_name = "core/password_reset_email.txt"
    subject_template_name = "core/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")

    def get_extra_email_context(self):
        return {"APP_NAME": settings.APP_NAME, "hours": settings.PASSWORD_RESET_TIMEOUT // 3600,
                "SUPPORT_EMAIL": settings.SUPPORT_EMAIL}

    extra_email_context = property(get_extra_email_context)

    def form_valid(self, form):
        from accounts.models import SecurityEvent

        email = form.cleaned_data["email"]
        users = list(form.get_users(email))
        if users:
            for user in users:
                security.record(SecurityEvent.RESET_REQUESTED, self.request, user, detail=f"Link emailed to {email}")
        else:   # the page says the same either way, so nobody can find out which addresses have a login
            security.record(SecurityEvent.RESET_REQUESTED, self.request, None, username=email[:150],
                            detail="No active login with this email: nothing sent")
        return super().form_valid(form)


class ForgotPasswordSent(auth_views.PasswordResetDoneView):
    template_name = "core/password_reset_done.html"


class SetNewPassword(auth_views.PasswordResetConfirmView):
    template_name = "core/password_reset_confirm.html"
    success_url = reverse_lazy("password_reset_complete")

    def form_valid(self, form):
        security.password_change_reason("With the Forgot Password link")
        response = super().form_valid(form)
        from axes.utils import reset

        reset(username=form.user.get_username())   # a locked login can sign in with its new password
        return response


class NewPasswordSet(auth_views.PasswordResetCompleteView):
    template_name = "core/password_reset_complete.html"
