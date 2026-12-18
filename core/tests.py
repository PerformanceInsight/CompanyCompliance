"""Tests for the foundations: proper case, account separation, per-account roles.

Run:  .venv/bin/python manage.py test
"""
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client, SimpleTestCase
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import get_tenant_model, schema_context, tenant_context

from access.models import Role, UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import AccountMembership, User
from accounts.testing import subscribe
from core.middleware import ACCOUNT_SESSION_KEY
from core.templatetags.pi_text import proper_case



def sign_in(client, username, password):
    """Sign in through the sign-in page, as a person does (the lockout check needs the request)."""
    from django.db import connection

    connection.set_schema_to_public()
    r = client.post("/login/", {"username": username, "password": password})
    return r.status_code == 302

class ProperCaseTests(SimpleTestCase):
    def test_rules(self):
        self.assertEqual(proper_case("select user to change"), "Select User to Change")
        self.assertEqual(proper_case("upcoming expiries report"), "Upcoming Expiries Report")
        self.assertEqual(proper_case("the body of evidence"), "The Body of Evidence")
        self.assertEqual(proper_case("MHSA reg 2.6.1 appointments"), "MHSA Reg 2.6.1 Appointments")
        self.assertEqual(proper_case("B-BBEE certificate"), "B-BBEE Certificate")
        self.assertEqual(proper_case("sasol index FY26"), "Sasol Index FY26")
        self.assertEqual(proper_case("work-at-heights training"), "Work-At-Heights Training")
        self.assertEqual(proper_case("change history: medical on client x form"),
                         "Change History: medical on client x form")
        self.assertEqual(proper_case(""), "")


class AccountSeparationTests(TenantTestCase):
    """self.tenant is account A (created by TenantTestCase); account B is created here."""

    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Account A"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with schema_context("public"):
            cls.account_b = get_tenant_model()(schema_name="account_b", name="Account B")
            cls.account_b.save()
        subscribe(cls.account_b)

    @classmethod
    def tearDownClass(cls):
        connection.set_schema_to_public()
        with connection.cursor() as c:
            c.execute("DROP SCHEMA IF EXISTS account_b CASCADE")
        cls.account_b.delete()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        subscribe(self.tenant)
        with schema_context("public"):
            self.alice = User.objects.create_user("alice", password="Test-pass-123", is_staff=True)
            self.bob = User.objects.create_user("bob", password="Test-pass-123")
            AccountMembership.objects.create(user=self.alice, account=self.tenant)
            AccountMembership.objects.create(user=self.alice, account=self.account_b)
            AccountMembership.objects.create(user=self.bob, account=self.account_b)
        for account in (self.tenant, self.account_b):
            with tenant_context(account):
                create_default_groups_and_roles()
        with tenant_context(self.tenant):
            UserGroup.objects.get(name="Administrators").members.add(self.alice)

    def _fresh(self, user):
        return User.objects.get(pk=user.pk)  # permission caches live on the object

    def test_deleting_a_login_used_in_two_accounts(self):
        """Setup > Logins > Delete: the login's groups, roles and records in every account are released first."""
        from accounts.admin import UserAdmin
        from django.contrib import admin as dj_admin
        from records.models import AuditEvent as AuditLog
        with schema_context("public"):
            dora = User.objects.create_user("dora", password="Test-pass-123")
        for account in (self.tenant, self.account_b):
            with tenant_context(account):
                create_default_groups_and_roles()
                UserGroup.objects.first().members.add(dora)
                Role.objects.first().users.add(dora)
                AuditLog.objects.create(user=dora, action="added", table="test", object_id="1", object_repr="x")
                from org.models import Person
                Person.objects.create(user=dora, first_name="Dora")
        dora_id = dora.pk
        connection.set_tenant(self.tenant)          # Setup runs inside the account being worked in
        UserAdmin(User, dj_admin.site).delete_model(None, dora)
        connection.set_schema_to_public()
        self.assertFalse(User.objects.filter(pk=dora_id).exists())
        with tenant_context(self.account_b):
            self.assertFalse(UserGroup.objects.filter(members__pk=dora_id).exists())
            self.assertFalse(AuditLog.objects.filter(user_id=dora_id).exists())
            self.assertTrue(AuditLog.objects.filter(object_repr="x", user=None).exists())   # history is kept
            from org.models import Person
            self.assertTrue(Person.objects.filter(first_name="Dora", user=None).exists())   # the person stays

    def test_log_filters_only_list_this_accounts_people(self):
        """Logins are shared: the Change Log's 'by user' filter must not list people from other accounts."""
        from records.models import AuditEvent as AuditLog
        with schema_context("public"):
            outsider = User.objects.create_user("outsider", first_name="Olive", last_name="Outsider")
        with tenant_context(self.account_b):
            AuditLog.objects.create(user=outsider, action="added", table="test", object_id="1", object_repr="x")
        with tenant_context(self.tenant):
            AuditLog.objects.create(user=self.alice, action="added", table="test", object_id="1", object_repr="y")
        connection.set_schema_to_public()
        c = Client()
        sign_in(c, "alice", "Test-pass-123")
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        r = c.get("/setup/records/auditevent/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "y")
        self.assertNotContains(r, "Olive")
        self.assertNotContains(r, ">outsider<")

    def test_roles_only_count_in_their_own_account(self):
        with tenant_context(self.tenant):
            self.assertTrue(self._fresh(self.alice).has_perm("access.change_role"))
            self.assertTrue(self._fresh(self.alice).has_perm("org.change_orgnode"))
        with tenant_context(self.account_b):
            self.assertFalse(self._fresh(self.alice).has_perm("access.change_role"))
            self.assertEqual(Role.objects.filter(users=self.alice).count(), 0)
        with schema_context("public"):
            self.assertFalse(self._fresh(self.alice).has_perm("access.change_role"))

    def test_groups_are_separate_per_account(self):
        with tenant_context(self.tenant):
            UserGroup.objects.create(name="Only In A")
        with tenant_context(self.account_b):
            self.assertFalse(UserGroup.objects.filter(name="Only In A").exists())

    def test_only_administrators_see_cost_rates(self):
        with tenant_context(self.tenant):
            perm = Permission.objects.get(codename="view_rates")
            self.assertTrue(Role.objects.get(name="Administrator").permissions.filter(pk=perm.pk).exists())
            for name in ("Meeting User", "Compliance User", "Read Only"):
                self.assertFalse(Role.objects.get(name=name).permissions.filter(pk=perm.pk).exists(), name)

    def test_sign_in_with_one_account_goes_straight_in(self):
        connection.set_schema_to_public()
        c = Client()
        self.assertTrue(sign_in(c, "bob", "Test-pass-123"))
        r = c.get("/account/")
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        r = c.get("/")
        self.assertContains(r, "Account B")
        # the account is labelled as such; one account: no Switch link
        self.assertContains(r, '<span class="cap">Account</span>Account B', html=False)
        self.assertNotContains(r, 'class="acct-sw')

    def test_cannot_enter_an_account_without_membership(self):
        connection.set_schema_to_public()
        c = Client()
        sign_in(c, "bob", "Test-pass-123")
        r = c.post("/account/set/", {"schema": self.tenant.schema_name})
        self.assertRedirects(r, "/account/", fetch_redirect_response=False)
        # A forged session value is ignored too
        session = c.session
        session[ACCOUNT_SESSION_KEY] = self.tenant.schema_name
        session.save()
        r = c.get("/")
        self.assertRedirects(r, "/account/", fetch_redirect_response=False)

    def test_user_with_two_accounts_chooses(self):
        connection.set_schema_to_public()
        c = Client()
        sign_in(c, "alice", "Test-pass-123")
        r = c.get("/account/")
        self.assertContains(r, "Choose Account")
        self.assertContains(r, "Account A")
        self.assertContains(r, "Account B")
        r = c.post("/account/set/", {"schema": "account_b"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        # the account worked in is labelled "Account" in the menu bar, with a Switch link next to it
        r = c.get("/")
        self.assertContains(r, '<span class="cap">Account</span>Account B', html=False)
        self.assertContains(r, '<a class="acct-sw hide-m" href="/account/" title="Switch to another account">Switch</a>',
                            html=True)

    def test_setup_screens_follow_account_roles(self):
        connection.set_schema_to_public()
        c = Client()
        sign_in(c, "alice", "Test-pass-123")
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        r = c.get("/setup/")
        self.assertContains(r, "User Groups")  # Administrator in A
        c.post("/account/set/", {"schema": "account_b"})
        r = c.get("/setup/")
        self.assertNotContains(r, "User Groups")  # no roles in B

    def test_setup_can_change_another_account(self):
        """A system administrator working in account A changes account B in Setup → Accounts (was a server error)."""
        with schema_context("public"):
            admin_user = User.objects.create_superuser("sysadmin", "s@example.com", "Test-pass-123")
        connection.set_schema_to_public()
        c = self.client_class()
        c.force_login(admin_user)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        inline = {"subscriptions-TOTAL_FORMS": "0", "subscriptions-INITIAL_FORMS": "0"}
        r = c.post(f"/setup/accounts/account/{self.account_b.pk}/change/",
                   {"name": "Account B Renamed", "status": "active", "two_factor": "optional", "_save": "Save", **inline})
        self.assertEqual(r.status_code, 302)
        with schema_context("public"):
            self.assertEqual(get_tenant_model().objects.get(pk=self.account_b.pk).name, "Account B Renamed")
            get_tenant_model().objects.filter(pk=self.account_b.pk).update(name="Account B")
