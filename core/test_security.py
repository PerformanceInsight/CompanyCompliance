"""Sign-in security: lockout after wrong passwords, idle and maximum session time, lockout lists for sysadmins only."""
import time

from django.db import connection
from django.test import override_settings
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import schema_context

from accounts.models import AccountMembership, User
from accounts.testing import subscribe


@override_settings(SESSION_IDLE_MINUTES=60, SESSION_COOKIE_AGE=12 * 3600)
class SecurityTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Security Account"

    def setUp(self):
        super().setUp()
        subscribe(self.tenant)
        from axes.models import AccessAttempt
        with schema_context("public"):
            AccessAttempt.objects.all().delete()
            self.pat = User.objects.create_user("pat", "pat@example.com", "Right-pass-123")
            AccountMembership.objects.create(user=self.pat, account=self.tenant)
            self.sysadmin = User.objects.create_superuser("root", "r@example.com", "Root-pass-123")
            self.staff = User.objects.create_user("staffer", "s@example.com", "Staff-pass-123", is_staff=True)
            AccountMembership.objects.create(user=self.staff, account=self.tenant)
        connection.set_schema_to_public()

    def post_login(self, password, username="pat"):
        connection.set_schema_to_public()
        return self.client.post("/login/", {"username": username, "password": password})

    def test_locked_after_wrong_passwords_even_with_the_right_one(self):
        self.assertContains(self.post_login("wrong-1"), "Username or password is wrong")
        self.assertContains(self.post_login("wrong-2"), "After 5 wrong tries in a row")
        for n in (3, 4):
            self.post_login(f"wrong-{n}")
        r = self.post_login("wrong-5")
        self.assertEqual(r.status_code, 429)
        self.assertContains(r, "this login is locked for", status_code=429)
        self.assertContains(r, "15 minutes", status_code=429)
        self.assertEqual(self.post_login("Right-pass-123").status_code, 429)     # still locked
        # another login is not affected (counted per login, not per computer)
        with schema_context("public"):
            other = User.objects.create_user("other", "x@example.com", "Other-pass-123")
            AccountMembership.objects.create(user=other, account=self.tenant)
        self.assertEqual(self.post_login("Other-pass-123", "other").status_code, 302)

    def test_right_password_clears_the_count(self):
        for n in range(4):
            self.post_login(f"wrong-{n}")
        self.assertEqual(self.post_login("Right-pass-123").status_code, 302)
        self.client.logout()
        for n in range(4):
            self.post_login(f"again-{n}")
        self.assertEqual(self.post_login("Right-pass-123").status_code, 302)       # count started again

    def test_idle_sign_out(self):
        self.assertEqual(self.post_login("Right-pass-123").status_code, 302)
        self.client.get("/account/")                                             # one account: goes straight in
        self.assertEqual(self.client.get("/").status_code, 200)
        session = self.client.session
        session["last_seen"] = int(time.time()) - 61 * 60
        session.save()
        r = self.client.get("/resources/")
        self.assertRedirects(r, "/login/?next=/resources/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/login/"), "signed out after 60 minutes without activity")
        self.assertEqual(self.client.get("/").status_code, 302)                    # really signed out

    def test_maximum_session_time(self):
        self.post_login("Right-pass-123")
        session = self.client.session
        session["signed_in_at"] = int(time.time()) - 13 * 3600
        session.save()
        self.client.get("/")
        self.assertContains(self.client.get("/login/"), "signed in a long time ago")

    def test_lockout_lists_only_for_system_administrators(self):
        self.post_login("wrong-1")
        connection.set_schema_to_public()
        self.client.force_login(self.staff)
        self.client.post("/account/set/", {"schema": self.tenant.schema_name})
        self.assertEqual(self.client.get("/setup/axes/accessattempt/").status_code, 403)
        self.client.force_login(self.sysadmin)
        self.client.post("/account/set/", {"schema": self.tenant.schema_name})
        page = self.client.get("/setup/axes/accessattempt/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "pat")
