"""Licences per module (Cadence Insight, Company Compliance Insight) from PI - Licensing Service: free fallback,
find by email with a code, upload, limits on companies and users, read-only per module (core/licence.py,
core/plan.py). Reuses SCI's approach: the service is replaced by a fake that signs real certificates with a test
key, so the signature checks are real.
"""
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test import Client as HttpClient, override_settings
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import schema_context
from pi_license import ServiceError, build_payload, keys, sign, verify, wrap

from access.models import UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import Account, AccountMembership, Subscription, User
from core import licence
from org.models import OrgNode, Person
from org.services import create_company

KEY = keys.generate()
INSTALLATION = "inst1"
PRODUCTS = {"cadence": "pi-cadence", "compliance": "pi-company-compliance"}
TIERS = {  # plan: (name, limits), as agreed by Johann on 16 Dec 2026 (None = unlimited)
    "cadence-t1": ("Free", {"companies": 1, "users": 5}),
    "cadence-t2": ("Starter", {"companies": 2, "users": 25}),
    "cadence-t3": ("Professional", {"companies": 4, "users": 100}),
    "cadence-t4": ("Enterprise", {"companies": 10, "users": None}),
    "compliance-t1": ("Free", {"companies": 1, "users": 2}),
    "compliance-t2": ("Starter", {"companies": 2, "users": 5}),
    "compliance-t3": ("Professional", {"companies": 4, "users": 10}),
    "compliance-t4": ("Enterprise", {"companies": 10, "users": None}),
}
MODULE_SETTINGS = {"cadence": {"product": "pi-cadence", "api_key": "pil_cad"},
                   "compliance": {"product": "pi-company-compliance", "api_key": "pil_cci"}}


def module_of(plan):
    return plan.split("-")[0]


def certificate(email, plan, lid=None, account=""):
    now = datetime.now(timezone.utc)
    payload = build_payload(lid=lid or f"lic_{plan}", customer_id="cus_1", email=email, org="Acme",
                            org_id="ORG-00001", product=PRODUCTS[module_of(plan)], plan=plan,
                            limits=TIERS[plan][1], features=[], valid_from=now - timedelta(days=1),
                            expires_at=now + timedelta(days=365),
                            subscription={"status": "active", "provider": "free" if plan.endswith("-t1") else "manual"},
                            account=account, installation=INSTALLATION if account else "")
    return wrap(sign(payload, KEY, "k1"))


class FakeService:
    """`held`: licence id -> (email, plan); `bound`: licence id -> account (first one wins)."""

    def __init__(self):
        self.held = {"lic_cad": ("boss@acme.co", "cadence-t2"), "lic_cci": ("boss@acme.co", "compliance-t2")}
        self.bound, self.moved, self.proven, self.codes = {}, {}, set(), {}
        self.down = False

    def answer(self, lid):
        email, plan = self.held[lid]
        return {"tier": TIERS[plan][0], "status": "active", "plan": plan, "lid": lid,
                "certificate": certificate(email, plan, lid=lid, account=self.bound.get(lid, ""))}

    def client(self, module):
        service, product = self, PRODUCTS[module]

        class FakeClient:
            installation = INSTALLATION

            def verify(self, text):
                return verify(text, {"k1": KEY.public_key()}, product=product)

            def send_code(self, email, account_ref, account_name="", requested_by=""):
                service.codes[(account_ref, email)] = "123456"
                return {"sent": True, "minutes": 15}

            def check_code(self, email, account_ref, code):
                if service.codes.get((account_ref, email)) != code:
                    raise ServiceError(400, "bad_code", "That code is not right.")
                service.proven.add((account_ref, email))
                return {"confirmed": True}

            def licenses_for_email(self, email, account_ref):
                if (account_ref, email) not in service.proven:
                    raise ServiceError(403, "not_proven", "Confirm this email first.")
                rows = []
                for lid, (held_by, plan) in sorted(service.held.items()):
                    if held_by == email and module_of(plan) == module:
                        bound = service.bound.get(lid)
                        rows.append({"lid": lid, "plan": plan, "tier": TIERS[plan][0], "status": "active",
                                     "status_label": "Active", "limits": TIERS[plan][1], "features": [],
                                     "period_end": "2027-11-27T00:00:00+00:00", "email": held_by,
                                     "org_id": "ORG-00001", "org": "Acme",
                                     "account": "" if not bound else ("this" if bound == account_ref else "other")})
                return rows

            def licenses_for_org(self, org_id, account_ref):
                return []

            def activate(self, lid, account_ref, org_id="", certificate=""):
                if not certificate and (account_ref, service.held[lid][0]) not in service.proven:
                    raise ServiceError(403, "not_proven", "Confirm the email first.")
                if module_of(service.held[lid][1]) != module:
                    raise ServiceError(404, "not_found", "No such licence for this app.")
                if service.bound.setdefault(lid, account_ref) != account_ref:
                    raise ServiceError(409, "in_use", "This licence is already used by another account.")
                return {"license": service.answer(lid)}

            def free_licence(self, email, account_ref, org_id=""):
                if service.down:
                    raise OSError("connection refused")
                lid = f"lic_free_{module}"
                service.held.setdefault(lid, (email, f"{module}-t1"))
                service.bound.setdefault(lid, account_ref)
                return {"license": service.answer(lid)}

            def status(self, lid):
                if service.down:
                    raise OSError("connection refused")
                now = service.moved.get(lid, lid)
                service.bound.setdefault(now, service.bound.get(lid, ""))
                return {"license": service.answer(lid), "current": service.answer(now)}

        return FakeClient()


class ModuleLicenceTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Licence Account"

    def setUp(self):
        cache.clear()
        super().setUp()
        on = override_settings(LICENSING_URL="http://licensing.test", LICENSING_MODULES=MODULE_SETTINGS)
        on.enable()
        self.addCleanup(on.disable)
        self.service = FakeService()
        patcher = mock.patch.object(licence, "client", self.service.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        with schema_context("public"):
            self.boss = User.objects.create_user("boss", "boss@acme.co", "Test-pass-123", first_name="Boss")
            AccountMembership.objects.create(user=self.boss, account=self.tenant)
        connection.set_tenant(self.tenant)
        create_default_groups_and_roles()
        UserGroup.objects.get(name="Administrators").members.add(self.boss)
        self.company = create_company("Acme (Pty) Ltd")
        Person.objects.create(user=self.boss, first_name="Boss", email="boss@acme.co", home=self.company,
                              cadence_access=True, compliance_access=True)
        connection.set_schema_to_public()

    def web(self):
        connection.set_schema_to_public()
        c = HttpClient()
        c.force_login(self.boss)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        return c

    def subs(self):
        with schema_context("public"):
            return {s.module: s for s in Subscription.objects.filter(account=self.tenant)}

    def add_user(self, name, cadence=True, compliance=False):
        with schema_context("public"):
            u = User.objects.create_user(name, f"{name}@acme.co", "Test-pass-123")
            AccountMembership.objects.create(user=u, account=self.tenant)
        connection.set_tenant(self.tenant)
        try:
            return Person.objects.create(user=u, first_name=name, cadence_access=cadence,
                                         compliance_access=compliance)
        finally:
            connection.set_schema_to_public()

    def confirm(self, c, email="boss@acme.co"):
        c.post("/admin/licence/", {"send_code": "1", "c-email": email})
        c.post("/admin/licence/", {"check_code": "1", "c-email": email, "c-code": "123456"})

    # -- free fallback, choosing and uploading

    def test_each_module_falls_back_to_its_free_licence(self):
        page = self.web().get("/admin/licence/")
        subs = self.subs()
        self.assertEqual(set(subs), {"cadence", "compliance"})
        self.assertEqual(subs["cadence"].licence_id, "lic_free_cadence")
        self.assertEqual(subs["compliance"].limits, {"companies": 1, "users": 2})
        self.assertContains(page, "Cadence Insight: Free")
        self.assertContains(page, "Company Compliance Insight: Free")

    def test_find_by_email_lists_both_modules_and_uses_one(self):
        c = self.web()
        page = c.get("/admin/licence/", {"f-email": "boss@acme.co"})
        self.assertContains(page, "Send Code")          # the email must be confirmed first
        self.confirm(c)
        page = c.get("/admin/licence/", {"f-email": "boss@acme.co"})
        self.assertContains(page, "lic_cad")
        self.assertContains(page, "lic_cci")
        page = c.post("/admin/licence/", {"use": "lic_cci", "module": "compliance"}, follow=True)
        self.assertContains(page, "is now this account&#x27;s Company Compliance Insight licence")
        subs = self.subs()
        self.assertEqual(subs["compliance"].licence_id, "lic_cci")
        self.assertEqual(subs["compliance"].plan, "Starter")
        self.assertEqual(subs["cadence"].licence_id, "lic_free_cadence")   # the other module is untouched

    def test_uploaded_certificate_goes_to_its_own_module(self):
        text = certificate("boss@acme.co", "cadence-t2", lid="lic_cad")
        page = self.web().post("/admin/licence/", {"upload": "1", "u-text": text}, follow=True)
        self.assertContains(page, "Cadence Insight licence")
        self.assertEqual(self.subs()["cadence"].licence_id, "lic_cad")

    def test_a_licence_of_another_account_is_refused(self):
        self.service.bound["lic_cad"] = "someone_else"
        c = self.web()
        self.confirm(c)
        page = c.post("/admin/licence/", {"use": "lic_cad", "module": "cadence"}, follow=True)
        self.assertContains(page, "already used by another account")
        self.assertNotEqual(self.subs()["cadence"].licence_id, "lic_cad")

    # -- limits

    def test_companies_count_against_every_module(self):
        c = self.web()
        c.get("/")   # free licences: one company each
        page = c.post("/admin/organisation/add-company/", {"name": "Second Co"}, follow=True)
        self.assertContains(page, "allows 1 company")
        connection.set_tenant(self.tenant)
        self.assertEqual(OrgNode.companies().count(), 1)
        connection.set_schema_to_public()
        # a bigger licence for one module isn't enough: the other still allows one
        self.confirm(c)
        c.post("/admin/licence/", {"use": "lic_cci", "module": "compliance"})
        page = c.post("/admin/organisation/add-company/", {"name": "Second Co"}, follow=True)
        self.assertContains(page, "Cadence Insight licence (Free) allows 1 company")
        c.post("/admin/licence/", {"use": "lic_cad", "module": "cadence"})
        page = c.post("/admin/organisation/add-company/", {"name": "Second Co"}, follow=True)
        self.assertContains(page, "Added Second Co")

    def test_users_count_per_module(self):
        self.web().get("/")       # free: cadence 5 users, compliance 2
        self.add_user("ann", compliance=True)            # boss + ann use compliance: 2 of 2
        from core.licence import LicenceLimitReached
        with self.assertRaises(LicenceLimitReached):
            self.add_user("cat", compliance=True)
        self.add_user("dan", compliance=False)
        self.add_user("dee", compliance=False)
        self.add_user("dot", compliance=False)           # cadence only: 5 of 5 cadence users
        with self.assertRaises(LicenceLimitReached):
            self.add_user("eve", compliance=False)

    def test_enterprise_has_no_user_limit(self):
        self.web().get("/")
        self.service.held["lic_ent"] = ("boss@acme.co", "compliance-t4")
        c = self.web()
        self.confirm(c)
        c.post("/admin/licence/", {"use": "lic_ent", "module": "compliance"})
        self.assertEqual(self.subs()["compliance"].limits, {"companies": 10, "users": None})
        for name in ["ann", "bob", "cat", "dan"]:   # past the free tier's 2 users
            self.add_user(name, cadence=False, compliance=True)
        self.assertEqual(licence.usage(self.tenant, "compliance")["users"], 5)

    def test_inactive_people_and_external_parties_do_not_count(self):
        self.web().get("/")
        connection.set_tenant(self.tenant)
        Person.objects.create(kind=Person.EXTERNAL, first_name="Auditor")
        self.assertEqual(licence.usage(self.tenant, "compliance")["users"], 1)
        connection.set_schema_to_public()

    # -- read-only per module, never locked out

    def test_over_a_limit_only_that_module_is_read_only(self):
        c = self.web()
        self.confirm(c)
        c.post("/admin/licence/", {"use": "lic_cci", "module": "compliance"})
        c.post("/admin/licence/", {"use": "lic_cad", "module": "cadence"})
        c.post("/admin/organisation/add-company/", {"name": "Second Co"})
        # the compliance licence lapses to its free tier (1 company): compliance is read-only, cadence isn't
        self.service.moved["lic_cci"] = "lic_free_compliance"
        self.service.held["lic_free_compliance"] = ("boss@acme.co", "compliance-t1")
        with schema_context("public"):
            Subscription.objects.update(check_after=datetime.now(timezone.utc) - timedelta(minutes=1))
        page = c.get("/compliance/")
        self.assertEqual(page.status_code, 200)                 # still open to view
        self.assertContains(page, "Company Compliance Insight is read-only")
        r = c.post("/compliance/")
        self.assertEqual(r.status_code, 302)                     # but nothing can be changed there
        self.assertEqual(c.post("/meetings/").status_code, 200)  # Cadence Insight carries on
        self.assertEqual(c.get("/admin/organisation/").status_code, 200)   # Admin stays open to fix it

    def test_a_failed_check_keeps_the_last_good_licence(self):
        c = self.web()
        c.get("/")
        self.service.down = True
        with schema_context("public"):
            Subscription.objects.update(check_after=datetime.now(timezone.utc) - timedelta(minutes=1))
        c.get("/")
        subs = self.subs()
        self.assertEqual(subs["cadence"].licence_id, "lic_free_cadence")
        self.assertIn("connection refused", subs["cadence"].last_error)

    def test_daily_jobs_move_a_lapsed_licence_to_the_free_tier(self):
        from io import StringIO
        from django.core.management import call_command
        self.web().get("/")
        self.service.held["lic_free2"] = ("boss@acme.co", "cadence-t1")
        self.service.moved["lic_free_cadence"] = "lic_free2"   # the service says another licence is now in use
        call_command("daily_jobs", stdout=StringIO())
        self.assertEqual(self.subs()["cadence"].licence_id, "lic_free2")

    @override_settings(LICENSING_URL="")
    def test_licences_off_limit_nothing(self):
        c = self.web()
        c.post("/admin/organisation/add-company/", {"name": "Second Co"})
        c.post("/admin/organisation/add-company/", {"name": "Third Co"})
        connection.set_tenant(self.tenant)
        self.assertEqual(OrgNode.companies().count(), 3)
        connection.set_schema_to_public()
        self.assertEqual(self.subs(), {})

    def test_only_administrators_open_the_licence_page(self):
        with schema_context("public"):
            clerk = User.objects.create_user("clerk", "clerk@acme.co", "Test-pass-123")
            AccountMembership.objects.create(user=clerk, account=self.tenant)
        connection.set_schema_to_public()
        c = HttpClient()
        c.force_login(clerk)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        self.assertEqual(c.get("/admin/licence/").status_code, 403)
        self.assertRedirects(self.web().get("/subscription/"), "/admin/licence/", fetch_redirect_response=False)

    def test_setup_shows_subscriptions_read_only(self):
        self.web().get("/")
        with schema_context("public"):
            sysadmin = User.objects.create_superuser("sys", "s@x.co", "Test-pass-123")
        c = HttpClient()
        c.force_login(sysadmin)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        page = c.get(f"/setup/accounts/account/{self.tenant.pk}/change/")
        self.assertContains(page, "lic_free_compliance")
        self.assertNotContains(page, 'name="subscriptions-0-plan"')
        with schema_context("public"):
            self.assertEqual(Account.objects.get(pk=self.tenant.pk).subscriptions.count(), 2)
