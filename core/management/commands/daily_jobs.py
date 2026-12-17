"""Daily jobs (systemd timer pi-company-daily at 07:00, launchd on a Mac).

Phase 2 has no alerts yet: it refreshes each account's licences, so a lapsed licence moves to the free tier
even when nobody signs in. Compliance alerts, overdue actions and recording clean-up join here in later phases."""
from django.core.management.base import BaseCommand

from accounts.models import Account
from core import licence
from core import modules


class Command(BaseCommand):
    help = "Run the daily jobs for every account (licence check now; alerts and clean-up in later phases)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would run, change nothing.")

    def handle(self, *args, dry_run=False, **options):
        accounts = Account.objects.exclude(schema_name="public").filter(status=Account.ACTIVE)
        for account in accounts:
            if dry_run:
                self.stdout.write(f"{account.name}: would check licences")
                continue
            for module in modules.all_modules():
                if module.api_key:
                    licence.refresh(account, module.key, force=True)
            self.stdout.write(f"{account.name}: licences checked")
        self.stdout.write(self.style.SUCCESS(f"Daily jobs done for {accounts.count()} account(s)."))
