"""The always-on worker (design: "a small always-on worker for transcription"): systemd service pi-company-worker on
Ubuntu, started by start.sh on a Mac. Every WORKER_SECONDS it goes through the active accounts: joins recordings
whose browser went away, sends saved recordings to the transcription service, collects finished transcripts and
deletes the copies there; agenda emails a restart dropped go out; attendees' calendar replies are read into their
response (every REPLIES_CHECK_SECONDS per meeting); written resolutions reach their deadline here too, and Zoho Sign requests are checked
(every SIGN_CHECK_SECONDS; the office server can't take Zoho's webhooks). `--once` does one pass (the daily jobs use it as a catch-up)."""
import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django_tenants.utils import tenant_context

from accounts.models import Account
from cadence import resolutions, services, transcribe, zoho_sign

log = logging.getLogger(__name__)


def one_pass(stdout=None):
    results = {}
    for account in Account.objects.exclude(schema_name="public").filter(status=Account.ACTIVE):
        try:
            with tenant_context(account):
                services.deliver_waiting(account)   # agenda emails a restart dropped
                services.sync_replies_due()         # Accept / Decline in Outlook or Zoho Calendar
                results[account.schema_name] = transcribe.run_once()
                zoho_sign.poll(account)        # signed or declined in Zoho Sign: before the deadline check
                resolutions.daily(account)     # written resolutions: reminders, lapse or issue at the deadline
        except Exception:   # one account's problem must not stop the others
            log.exception("Worker pass failed for %s", account.schema_name)
    return results


class Command(BaseCommand):
    help = "Transcribe meeting recordings in the background (runs until stopped; --once for one pass)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="One pass, then stop.")

    def handle(self, *args, once=False, **options):
        if once:
            for schema, result in one_pass().items():
                self.stdout.write(f"{schema}: {result}")
            return
        if not transcribe.configured():
            self.stdout.write("ASSEMBLYAI_API_KEY is not set: recordings are joined and kept, but not transcribed.")
        self.stdout.write(f"Worker running (every {settings.WORKER_SECONDS} s). Ctrl+C stops it.")
        while True:
            close_old_connections()
            try:
                one_pass()
            except Exception:
                log.exception("Worker pass failed")
            close_old_connections()
            time.sleep(settings.WORKER_SECONDS)
