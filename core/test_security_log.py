"""Forgot Password (emailed one-time link) and the security log."""
import re

from django.core import mail
from django.db import connection
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import schema_context, tenant_context

from access.models import UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import Account, AccountMembership, SecurityEvent, User
from accounts.testing import subscribe


class ForgotPasswordAndLogTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Log Account"

    def setUp(self):
        super().setUp()
        subscribe(self.tenant)
        from axes.models import AccessAttempt
        with schema_context("public"):
            AccessAttempt.objects.all().delete()
            SecurityEvent.objects.all().delete()
            self.pat = User.objects.create_user("pat", "pat@example.com", "Old-pass-1234", first_name="Pat")
            AccountMembership.objects.create(user=self.pat, account=self.tenant)
            self.boss = User.objects.create_user("boss", "boss@example.com", "Boss-pass-1234", is_staff=True)
            AccountMembership.objects.create(user=self.boss, account=self.tenant)
            self.outsider = User.objects.create_user("outsider", "out@example.com", "Out-pass-1234")
        with tenant_context(self.tenant):
            create_default_groups_and_roles()
            UserGroup.objects.get(name="Administrators").members.add(self.boss)
        connection.set_schema_to_public()

    def events(self, **kw):
        with schema_context("public"):
            return list(SecurityEvent.objects.filter(**kw).order_by("id").values_list("event", "username", "detail"))

    def sign_in(self, username, password):
        connection.set_schema_to_public()
        return self.client.post("/login/", {"username": username, "password": password})

    def test_forgot_password_link_sets_a_new_password_once(self):
        self.assertContains(self.client.get("/login/"), 'href="/forgot-password/"')
        r = self.client.post("/forgot-password/", {"email": "PAT@example.com"})
        self.assertRedirects(r, "/forgot-password/sent/", fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertIn('login "pat"', body)
        link = re.search(r"https?://[^/]+(/forgot-password/[^\s]+/)", body).group(1)
        page = self.client.get(link, follow=True)
        self.assertContains(page, 'name="new_password1"')
        r = self.client.post(page.redirect_chain[-1][0], {"new_password1": "Brand-new-pass-77",
                                                           "new_password2": "Brand-new-pass-77"})
        self.assertRedirects(r, "/forgot-password/done/", fetch_redirect_response=False)
        self.assertEqual(self.sign_in("pat", "Brand-new-pass-77").status_code, 302)
        self.assertContains(self.client.get(link, follow=True), "expired or has been used")   # works once
        log = self.events(username="pat")
        self.assertIn(("reset_requested", "pat", "Link emailed to PAT@example.com"), log)
        self.assertIn(("password_changed", "pat", "With the Forgot Password link"), log)

    def test_unknown_email_gets_the_same_page_and_no_email(self):
        r = self.client.post("/forgot-password/", {"email": "nobody@example.com"})
        self.assertRedirects(r, "/forgot-password/sent/", fetch_redirect_response=False)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(self.events(event="reset_requested")[0][2], "No active login with this email: nothing sent")

    def test_reset_lifts_a_lockout(self):
        for n in range(5):
            self.sign_in("pat", f"wrong-{n}")
        self.assertEqual(self.sign_in("pat", "Old-pass-1234").status_code, 429)
        self.client.post("/forgot-password/", {"email": "pat@example.com"})
        link = re.search(r"https?://[^/]+(/forgot-password/[^\s]+/)", mail.outbox[0].body).group(1)
        page = self.client.get(link, follow=True)
        self.client.post(page.redirect_chain[-1][0], {"new_password1": "Brand-new-pass-77",
                                                      "new_password2": "Brand-new-pass-77"})
        self.assertEqual(self.sign_in("pat", "Brand-new-pass-77").status_code, 302)
        kinds = [e for e, _, _ in self.events(username="pat")]
        self.assertEqual(kinds.count("sign_in_failed"), 4)       # the 5th wrong password is logged as the lockout
        locks = [d for e, _, d in self.events(username="pat") if e == "locked_out"]
        self.assertEqual(locks, ["5 wrong passwords: locked for 15 minutes", "Tried again while locked"])

    def test_sign_in_out_wrong_password_and_admin_change_are_logged(self):
        self.sign_in("pat", "nope")
        self.sign_in("ghost", "nope")
        self.sign_in("pat", "Old-pass-1234")
        self.client.post("/logout/")
        log = self.events()
        self.assertEqual([e for e, _, _ in log], ["sign_in_failed", "sign_in_failed", "signed_in", "signed_out"])
        self.assertEqual(log[1][2], "No login with this username")
        # a password set by someone else names them
        from core.middleware import set_current_user
        set_current_user(self.boss)
        try:
            with schema_context("public"):
                self.pat.set_password("Set-by-boss-123")
                self.pat.save()
        finally:
            set_current_user(None)
        with schema_context("public"):
            entry = SecurityEvent.objects.filter(event="password_changed").get()
        self.assertEqual((entry.user, entry.actor), (self.pat, self.boss))
        # saving without a new password writes nothing
        with schema_context("public"):
            self.pat.first_name = "Patricia"
            self.pat.save()
        self.assertEqual(len(self.events(event="password_changed")), 1)

    def test_account_administrator_sees_only_their_accounts_logins(self):
        self.sign_in("outsider", "wrong")
        self.sign_in("pat", "wrong")
        connection.set_schema_to_public()
        self.client.force_login(self.boss)
        self.client.post("/account/set/", {"schema": self.tenant.schema_name})
        page = self.client.get("/setup/accounts/securityevent/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, ">pat<")
        self.assertNotContains(page, "outsider")
        self.assertEqual(self.client.get("/setup/accounts/securityevent/1/delete/").status_code, 403)
        connection.set_schema_to_public()
        self.client.force_login(self.pat)       # no permission
        self.client.post("/account/set/", {"schema": self.tenant.schema_name})
        self.assertIn(self.client.get("/setup/accounts/securityevent/").status_code, (302, 403))
