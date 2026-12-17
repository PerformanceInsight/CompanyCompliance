"""Create an account with its own schema, its first company (organisation tree), default groups and roles,
and optionally give existing users access (they become people of the account, with both modules).

  .venv/bin/python manage.py create_account "Simpology" --schema simpology \
      --company "Simpology Solutions (Pty) Ltd" --member johann --admin johann
"""
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django_tenants.utils import tenant_context

from access.setup import add_to_group, create_default_groups_and_roles
from accounts.models import Account, AccountMembership, User


class Command(BaseCommand):
    help = "Create an account (own database schema), its first company, default groups and roles."

    def add_arguments(self, parser):
        parser.add_argument("name", help="Organisation name, e.g. Simpology")
        parser.add_argument("--schema", help="Schema name: lower case letters, digits and _ (default: from the name)")
        parser.add_argument("--company", help="First company in the account (default: the organisation name)")
        parser.add_argument("--member", action="append", default=[], help="Username that may enter the account")
        parser.add_argument("--admin", action="append", default=[],
                            help="Username to put in the account's Administrators group (also made a member)")

    def handle(self, *args, **opts):
        name = opts["name"].strip()
        schema = opts["schema"] or re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_")
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,62}", schema) or schema == "public":
            raise CommandError(f"'{schema}' is not a usable schema name. Use --schema, e.g. --schema simpology")
        if Account.objects.filter(schema_name=schema).exists() or Account.objects.filter(name=name).exists():
            raise CommandError(f"An account called '{name}' or with schema '{schema}' already exists.")

        usernames = list(dict.fromkeys(opts["member"] + opts["admin"]))
        users = {u.username: u for u in User.objects.filter(username__in=usernames)}
        missing = [u for u in usernames if u not in users]
        if missing:
            raise CommandError(f"No such user(s): {', '.join(missing)}. Create them first (createsuperuser or Admin).")

        self.stdout.write(f"Creating account '{name}' with schema '{schema}' (this sets up its tables)...")
        account = Account(name=name, schema_name=schema)
        account.save()  # creates the schema and runs the account migrations

        with transaction.atomic():
            # Its subscriptions come from its licences (each module's free tier until an Administrator adds one).
            for username in usernames:
                AccountMembership.objects.get_or_create(user=users[username], account=account)

        with tenant_context(account):
            from org.models import Person, RoleAssignment
            from org.services import create_company

            create_default_groups_and_roles()
            company = create_company(opts["company"] or name)
            for username in usernames:
                u = users[username]
                person, _ = Person.objects.get_or_create(user=u, defaults={
                    "first_name": u.first_name or u.username, "last_name": u.last_name, "email": u.email,
                    "home": company, "cadence_access": True, "compliance_access": True})
                add_to_group(u, "Everyone")
                if username in opts["admin"]:
                    RoleAssignment.objects.get_or_create(person=person, node=company,
                                                         role=RoleAssignment.COMPANY_ADMIN)
            for username in opts["admin"]:
                add_to_group(users[username], "Administrators")
        for username in opts["admin"]:
            if not users[username].is_staff:  # Administrators use the setup screens
                users[username].is_staff = True
                users[username].save(update_fields=["is_staff"])

        self.stdout.write(self.style.SUCCESS(f"Account '{name}' is ready."))
