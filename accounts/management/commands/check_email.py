"""Test the email settings step by step and send a test email:  manage.py check_email you@example.com
Add --samples to also receive a sample of each designed email (invitation, password reset).

Prints the settings (never the password) and where it fails: the server name, the connection, the encryption,
the sign-in, or the sender address, with what to change in .env."""
import smtplib
import socket
import ssl

from django.conf import settings
from django.core.mail import EmailMessage
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Test the email settings step by step and send a test email to the address given."

    def add_arguments(self, parser):
        parser.add_argument("to", help="Address to send the test email to (your own).")
        parser.add_argument("--samples", action="store_true",
                            help="Also send a sample of each designed email (invitation, password reset).")

    def ok(self, text):
        self.stdout.write(self.style.SUCCESS("  OK   ") + text)

    def fail(self, text, fix):
        self.stdout.write(self.style.ERROR("  FAIL ") + text)
        self.stdout.write("       What to do: " + fix)

    def handle(self, to, samples=False, **opts):
        s = settings
        mode = "SSL" if s.EMAIL_USE_SSL else ("STARTTLS" if s.EMAIL_USE_TLS else "none")
        self.stdout.write("Email settings (from .env):")
        self.stdout.write(f"  EMAIL_HOST={s.EMAIL_HOST or '(empty)'}  EMAIL_PORT={s.EMAIL_PORT}  encryption={mode}")
        self.stdout.write(f"  EMAIL_HOST_USER={s.EMAIL_HOST_USER or '(empty)'}  "
                          f"password={'set' if s.EMAIL_HOST_PASSWORD else '(empty)'}  timeout={s.EMAIL_TIMEOUT}s")
        self.stdout.write(f"  DEFAULT_FROM_EMAIL={s.DEFAULT_FROM_EMAIL}")
        if not s.EMAIL_HOST:
            return self.fail("EMAIL_HOST is empty, so emails are only printed in the app's Terminal window.",
                             "set EMAIL_HOST (and the other EMAIL_ lines) in .env, then restart the app.")
        self.stdout.write("Checking:")
        try:
            address = socket.gethostbyname(s.EMAIL_HOST)
            self.ok(f"server name {s.EMAIL_HOST} found ({address})")
        except OSError:
            return self.fail(f"the server name {s.EMAIL_HOST} does not exist (or there is no internet).",
                             "check EMAIL_HOST: your mail provider's 'outgoing (SMTP) server'.")
        context = ssl.create_default_context()
        try:
            if s.EMAIL_USE_SSL:
                conn = smtplib.SMTP_SSL(s.EMAIL_HOST, s.EMAIL_PORT, timeout=s.EMAIL_TIMEOUT, context=context)
            else:
                conn = smtplib.SMTP(s.EMAIL_HOST, s.EMAIL_PORT, timeout=s.EMAIL_TIMEOUT)
            conn.ehlo()
            self.ok(f"connected on port {s.EMAIL_PORT}")
        except (socket.timeout, TimeoutError):
            return self.fail(f"no answer on port {s.EMAIL_PORT} within {s.EMAIL_TIMEOUT} seconds.",
                             "check EMAIL_PORT (465 with SSL, or 587 with EMAIL_USE_TLS=1); a firewall or the "
                             "internet provider may block it.")
        except ssl.SSLCertVerificationError as e:
            return self.fail(f"the server's certificate is not valid for {s.EMAIL_HOST} ({e.verify_message}).",
                             "use the server name exactly as your mail provider gives it (the one on its certificate).")
        except ssl.SSLError as e:
            return self.fail(f"encryption failed ({e.reason or e}).",
                             "port 465 needs EMAIL_USE_SSL=1; port 587 needs EMAIL_USE_TLS=1 and EMAIL_USE_SSL=0.")
        except OSError as e:
            return self.fail(f"could not connect on port {s.EMAIL_PORT} ({e}).",
                             "check EMAIL_HOST and EMAIL_PORT with your mail provider.")
        try:
            if s.EMAIL_USE_TLS and not s.EMAIL_USE_SSL:
                conn.starttls(context=context)
                conn.ehlo()
                self.ok("encryption (STARTTLS) switched on")
            elif s.EMAIL_USE_SSL:
                self.ok("encrypted (SSL)")
            if s.EMAIL_HOST_USER:
                conn.login(s.EMAIL_HOST_USER, s.EMAIL_HOST_PASSWORD)
                self.ok(f"signed in as {s.EMAIL_HOST_USER}")
            conn.quit()
        except smtplib.SMTPAuthenticationError as e:
            return self.fail(f"the mail server refused the user name or password ({e.smtp_code}).",
                             "check EMAIL_HOST_USER (usually the full address) and EMAIL_HOST_PASSWORD. Some "
                             "providers (Microsoft 365, Gmail) need an 'app password' or SMTP sign-in switched on.")
        except (smtplib.SMTPException, ssl.SSLError, OSError) as e:
            return self.fail(f"the server stopped the conversation ({e}).",
                             "check the encryption setting for this port with your mail provider.")
        try:
            EmailMessage(f"{s.APP_NAME}: test email",
                         f"This is a test email from {s.APP_NAME}. If you can read it, email works.",
                         s.DEFAULT_FROM_EMAIL, [to]).send()
            self.ok(f"test email handed to the mail server for {to}")
            if samples:
                from core import emails
                from core.email_samples import samples as sample_list

                for subject, template, context, text in sample_list():
                    emails.send(subject, template, context, [to], text=text)
                    self.ok(f"sample sent: {subject}")
            self.stdout.write("Done. If it does not arrive within a few minutes, look in junk mail. If it is not "
                              "there either, the server took it but did not deliver it: ask the mail provider "
                              "(often the From address must be the same mailbox as EMAIL_HOST_USER).")
        except smtplib.SMTPSenderRefused as e:
            self.fail(f"the server does not let this login send as {s.DEFAULT_FROM_EMAIL} ({e.smtp_code}).",
                      "make DEFAULT_FROM_EMAIL the same mailbox as EMAIL_HOST_USER (the name in front may stay).")
        except smtplib.SMTPRecipientsRefused:
            self.fail(f"the server refused the address {to}.", "check the address.")
        except Exception as e:  # noqa: BLE001
            self.fail(f"sending failed ({type(e).__name__}: {e}).", "send this message to support.")
