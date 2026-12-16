"""Top up the default groups and roles in every account (or one) after new screens are added.

  .venv/bin/python manage.py refresh_default_roles [--schema simpology]
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import tenant_context

from access.setup import create_default_groups_and_roles
from accounts.models import Account


class Command(BaseCommand):
    help = "Add missing default groups, roles and permissions in each account. Removes nothing."

    def add_arguments(self, parser):
        parser.add_argument("--schema", help="Only this account")

    def handle(self, *args, **opts):
        accounts = Account.objects.all()
        if opts["schema"]:
            accounts = accounts.filter(schema_name=opts["schema"])
        for account in accounts:
            with tenant_context(account):
                create_default_groups_and_roles()
            self.stdout.write(f"Updated {account}")
