"""Daily jobs (systemd timer pi-company-daily at 07:00, launchd on a Mac).

Per account: refresh the licences (a lapsed licence moves to the free tier even when nobody signs in), delete
meeting recordings whose retention period is over (the transcript stays with the minutes), and a catch-up pass of
the transcription worker, and written resolutions (reminders, lapse or issue at the deadline; the worker
also does this every few minutes), and compliance: the day's status per level (snapshots, incidents) and the
alerts (60, 30, 14 and 1 day before, then daily after the due date; paused while the module is read-only)."""
from django.core.management.base import BaseCommand
from django_tenants.utils import tenant_context

from accounts.models import Account
from core import licence
from core import modules
from cadence import recording, resolutions, transcribe, zoho_sign
from cadence import services as cadence_services
from compliance import services as compliance


class Command(BaseCommand):
    help = "Run the daily jobs for every account (licences, recording clean-up, transcription catch-up)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would run, change nothing.")

    def handle(self, *args, dry_run=False, **options):
        accounts = Account.objects.exclude(schema_name="public").filter(status=Account.ACTIVE)
        for account in accounts:
            if dry_run:
                self.stdout.write(f"{account.name}: would check licences and delete expired recordings")
                continue
            for module in modules.all_modules():
                if module.api_key:
                    licence.refresh(account, module.key, force=True)
            with tenant_context(account):
                cadence_services.deliver_waiting(account)
                cadence_services.sync_replies_due(force=True)
                deleted = recording.delete_expired()
                transcribe.run_once()
                zoho_sign.poll(account, force=True)
                resolutions.daily(account)
                alerts = compliance.daily(account)
            self.stdout.write(f"{account.name}: licences checked, {deleted} expired recording(s) deleted, "
                              f"{alerts} compliance alert email(s)")
        self.stdout.write(self.style.SUCCESS(f"Daily jobs done for {accounts.count()} account(s)."))
