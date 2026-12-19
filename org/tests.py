"""Business rules of the shared core: the organisation tree, rules with inheritance, the impact matrix, people and
roles at levels, invitations, deep links, documents and the audit history."""
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import get_tenant_model, schema_context

from access.models import UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import AccountMembership, User
from org import invite, matrix, rules
from org.models import CompanyProfile, CountryPack, ImpactMatrix, OrgNode, PeopleGroup, Person, RoleAssignment
from org.services import create_child, create_company
from records import documents
from records.models import AuditEvent, Document, Notification


class Base(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Simpology"

    def setUp(self):
        super().setUp()
        with schema_context("public"):
            self.admin = User.objects.create_user("johann", "johann@simpology.test", "Test-pass-123",
                                                  first_name="Johann", last_name="K")
            AccountMembership.objects.create(user=self.admin, account=self.tenant)
        connection.set_tenant(self.tenant)
        create_default_groups_and_roles()
        UserGroup.objects.get(name="Administrators").members.add(self.admin)
        self.company = create_company("Simpology (Pty) Ltd")
        self.consulting = create_child(self.company, OrgNode.BUSINESS_UNIT, "Consulting")
        self.software = create_child(self.company, OrgNode.BUSINESS_UNIT, "Software")
        self.me = Person.objects.create(user=self.admin, first_name="Johann", last_name="K",
                                        email=self.admin.email, home=self.company, compliance_access=True)

    def web(self, user=None):
        connection.set_schema_to_public()
        c = Client()
        c.force_login(user or self.admin)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        return c

    def back(self):
        connection.set_tenant(self.tenant)


class TreeTests(Base):
    def test_paths_and_lookups(self):
        self.assertEqual(self.company.path, f"/{self.company.pk}/")
        self.assertEqual(self.consulting.path, f"/{self.company.pk}/{self.consulting.pk}/")
        self.assertEqual(self.consulting.depth, 1)
        self.assertEqual(set(self.company.subtree()), {self.company, self.consulting, self.software})
        self.assertEqual(self.consulting.chain(), [self.consulting, self.company])
        self.assertEqual(self.consulting.company, self.company)
        self.assertEqual([n.name for n in OrgNode.tree()], ["Simpology (Pty) Ltd", "Consulting", "Software"])

    def test_levels_sit_only_where_allowed(self):
        with self.assertRaises(ValidationError):
            create_child(self.consulting, OrgNode.BUSINESS_UNIT, "Too Deep")      # no levels below a BU yet
        with self.assertRaises(ValidationError):
            OrgNode(level=OrgNode.BUSINESS_UNIT, name="Loose").full_clean()       # a BU needs a company
        with self.assertRaises(ValidationError):
            create_child(self.company, OrgNode.BUSINESS_UNIT, "consulting")       # same name under one parent

    def test_moving_a_level_moves_what_is_below_it(self):
        other = create_company("Other Co")
        self.consulting.parent = other
        self.consulting.save()
        self.consulting.refresh_from_db()
        self.assertTrue(self.consulting.path.startswith(other.path))
        self.assertNotIn(self.consulting, self.company.subtree())

    def test_new_company_gets_profile_matrix_and_board(self):
        profile = CompanyProfile.objects.get(node=self.company)
        self.assertEqual(profile.country, "ZA")
        self.assertEqual(profile.pack(), CountryPack.latest("ZA"))
        m = ImpactMatrix.for_node(self.company)
        self.assertEqual((m.size, m.version), (5, 1))
        self.assertTrue(PeopleGroup.objects.filter(node=self.company, name="Board").exists())


class RuleTests(Base):
    def test_lookup_runs_from_the_lowest_level_up(self):
        value, source = rules.resolve("alert_days_before", self.consulting)
        self.assertEqual(value, [60, 30, 14, 1])
        self.assertEqual(source, CountryPack.latest("ZA"))                 # from the South Africa pack
        self.assertEqual(rules.value("meeting_setup_buffer_minutes", self.consulting), 5)   # the rule's default
        rules.set_value("alert_days_before", self.company, "30, 7", self.admin)
        self.assertEqual(rules.resolve("alert_days_before", self.software), ([30, 7], self.company))
        rules.set_value("alert_days_before", self.software, "90,60,30", self.admin)
        self.assertEqual(rules.value("alert_days_before", self.software), [90, 60, 30])
        self.assertEqual(rules.value("alert_days_before", self.consulting), [30, 7])    # sibling unaffected
        rules.clear("alert_days_before", self.software)
        self.assertEqual(rules.value("alert_days_before", self.software), [30, 7])

    def test_values_are_checked(self):
        with self.assertRaises(ValueError):
            rules.set_value("recording_retention_months", self.company, "24")    # up to 18
        with self.assertRaises(ValueError):
            rules.set_value("recording_retention_months", self.consulting, "12")  # per company only
        self.assertEqual(rules.set_value("recording_retention_months", self.company, "18"), 18)

    def test_rules_page_saves_and_clears(self):
        c = self.web()
        c.post("/level/", {"node": self.consulting.pk})
        page = c.get("/admin/rules/")
        self.assertContains(page, "South Africa (version 1)")
        c.post("/admin/rules/", {"key": "meeting_setup_buffer_minutes", "value": "10"})
        self.back()
        self.assertEqual(rules.value("meeting_setup_buffer_minutes", self.consulting), 10)
        self.assertEqual(rules.value("meeting_setup_buffer_minutes", self.company), 5)
        connection.set_schema_to_public()
        c.post("/admin/rules/", {"key": "meeting_setup_buffer_minutes", "clear": "1"})
        self.back()
        self.assertEqual(rules.value("meeting_setup_buffer_minutes", self.consulting), 5)


class MatrixTests(Base):
    def test_a_change_is_a_new_version_and_old_ratings_keep_their_meaning(self):
        first = ImpactMatrix.for_node(self.company)
        rating = first.rate(4, 5)
        self.assertEqual((rating["score"], rating["band"]), (20, "Extreme"))
        cells = dict(first.cells, **{"4,5": 1})
        second = matrix.save_version(self.company, 5, first.probability_labels, first.impact_labels, cells)
        self.assertEqual(second.version, 2)
        self.assertEqual(ImpactMatrix.for_node(self.consulting), second)
        self.assertEqual(second.rate(4, 5)["band"], "Medium")
        first.refresh_from_db()
        self.assertFalse(first.active)
        self.assertEqual(first.rate(4, 5)["band"], "Extreme")     # the snapshot's matrix still says Extreme

    def test_business_unit_override_and_back(self):
        six = matrix.save_version(self.software, 6, matrix.PROBABILITY, matrix.IMPACT, matrix.default_cells(6))
        self.assertEqual(ImpactMatrix.for_node(self.software), six)
        self.assertEqual(ImpactMatrix.for_node(self.consulting).node, self.company)
        matrix.remove_override(self.software)
        self.assertEqual(ImpactMatrix.for_node(self.software).node, self.company)

    def test_matrix_page_saves_a_new_size(self):
        c = self.web()
        page = c.get("/admin/impact-matrix/?size=4")
        self.assertContains(page, "4 × 4")
        data = {"size": "4", **{f"p{i}": f"P{i}" for i in range(1, 5)}, **{f"i{i}": f"I{i}" for i in range(1, 5)}}
        data.update({f"c{p}_{i}": "0" for p in range(1, 5) for i in range(1, 5)})
        c.post("/admin/impact-matrix/", data)
        self.back()
        m = ImpactMatrix.for_node(self.company)
        self.assertEqual((m.size, m.version, m.probability_labels[0]), (4, 2, "P1"))


class PeopleTests(Base):
    def test_roles_cover_their_level_and_below(self):
        RoleAssignment.objects.create(person=self.me, node=self.company, role=RoleAssignment.MANAGER)
        self.assertTrue(self.me.has_role(RoleAssignment.MANAGER, self.consulting))
        self.assertFalse(self.me.has_role(RoleAssignment.COMPANY_ADMIN, self.consulting))
        self.assertEqual(set(self.me.nodes_with_role(RoleAssignment.MANAGER)),
                         {self.company, self.consulting, self.software})

    def test_external_parties_cannot_hold_a_role(self):
        auditor = Person.objects.create(kind=Person.EXTERNAL, first_name="Rachel", organisation="Auditors")
        with self.assertRaises(ValidationError):
            RoleAssignment(person=auditor, node=self.company, role=RoleAssignment.MANAGER).full_clean()

    def test_invite_a_new_user_end_to_end(self):
        everyone = UserGroup.objects.get(name="Everyone")
        c = self.web()
        page = c.post("/admin/people/invite/", {
            "email": "thandi@simpology.test", "first_name": "Thandi", "last_name": "M", "home": self.consulting.pk,
            "cadence_access": "on", "groups": [everyone.pk]}, follow=True)
        self.assertContains(page, "We emailed a link to choose a password")
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        link = body[body.index("/invite/"):].split()[0]
        with schema_context("public"):
            user = User.objects.get(username="thandi@simpology.test")
            self.assertFalse(user.has_usable_password())
            self.assertTrue(AccountMembership.objects.filter(user=user, account=self.tenant, active=True).exists())
        self.back()
        person = Person.objects.get(user=user)
        self.assertEqual((person.home, person.cadence_access, person.compliance_access), (self.consulting, True, False))
        self.assertTrue(everyone.members.filter(pk=user.pk).exists())
        self.assertEqual(Notification.objects.get(person=person).status, Notification.SENT)
        # the link sets a password once
        connection.set_schema_to_public()
        anon = Client()
        self.assertContains(anon.get(link), "Choose a Password")
        r = anon.post(link, {"new_password1": "Long-enough-99", "new_password2": "Long-enough-99"})
        self.assertRedirects(r, "/login/", fetch_redirect_response=False)
        self.assertEqual(anon.get(link).status_code, 400)                      # used
        with schema_context("public"):
            self.assertTrue(User.objects.get(pk=user.pk).check_password("Long-enough-99"))

    def test_inviting_an_existing_login_keeps_it(self):
        with schema_context("public"):
            other = get_tenant_model()(schema_name="other_acct", name="Other")
            other.save()
            pieter = User.objects.create_user("pieter", "pieter@x.test", "Test-pass-123", first_name="Pieter")
            AccountMembership.objects.create(user=pieter, account=other)
        self.back()
        person, created = invite.invite(self.tenant, self.admin, email="PIETER@x.test", first_name="P")
        self.assertFalse(created)
        self.assertEqual(person.user, pieter)
        self.assertEqual(person.first_name, "Pieter")              # from the login
        self.assertIn("now have access", mail.outbox[0].subject)
        self.assertIn(f"/go/{self.tenant.schema_name}/", mail.outbox[0].body)   # deep link into this account
        with schema_context("public"):
            self.assertTrue(User.objects.get(pk=pieter.pk).check_password("Test-pass-123"))
        connection.set_schema_to_public()
        with connection.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS other_acct CASCADE")
        with schema_context("public"):
            other.delete()

    def test_old_invitation_links_stop_working(self):
        person, _ = invite.invite(self.tenant, self.admin, email="old@x.test", first_name="Old")
        token = invite.token_for(person.user)
        with self.settings(INVITE_DAYS=0):
            import time
            time.sleep(1)
            self.assertIsNone(invite.user_for(token))
        self.assertEqual(invite.user_for(token), person.user)
        self.assertIsNone(invite.user_for(token + "x"))

    def test_taking_access_away_ends_the_membership(self):
        person, _ = invite.invite(self.tenant, self.admin, email="leaver@x.test", first_name="Lee")
        c = self.web()
        c.post(f"/admin/people/{person.pk}/", {"first_name": "Lee", "email": "leaver@x.test", "cadence_access": "on"})
        with schema_context("public"):
            self.assertFalse(AccountMembership.objects.get(user=person.user, account=self.tenant).active)
        self.back()
        self.assertFalse(Person.objects.get(pk=person.pk).active)

    def test_cost_rates_only_for_those_allowed(self):
        Person.objects.filter(pk=self.me.pk).update(hourly_rate=1500)
        page = self.web().get("/admin/people/")
        self.assertContains(page, "R 1500")
        with schema_context("public"):
            clerk = User.objects.create_user("clerk", "c@x.test", "Test-pass-123")
            AccountMembership.objects.create(user=clerk, account=self.tenant)
        self.back()
        from access.models import Role
        role = Role.objects.create(name="People Only")
        from django.contrib.auth.models import Permission
        role.permissions.add(Permission.objects.get(codename="manage_account_users"))
        role.users.add(clerk)
        page = self.web(clerk).get("/admin/people/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "R 1500")
        self.assertNotContains(page, "Cost Per Hour")


class LinkAndRecordTests(Base):
    def test_deep_links_open_the_item_in_its_account_only_for_members(self):
        c = self.web()
        r = c.get(f"/go/{self.tenant.schema_name}/", {"to": "/admin/people/"})
        self.assertRedirects(r, "/admin/people/", fetch_redirect_response=False)
        self.assertEqual(c.get(f"/go/{self.tenant.schema_name}/", {"to": "//evil.test/"}).url, "/")
        with schema_context("public"):
            stranger = User.objects.create_user("stranger", "s@x.test", "Test-pass-123")
        connection.set_schema_to_public()
        s = Client()
        s.force_login(stranger)
        r = s.get(f"/go/{self.tenant.schema_name}/", {"to": "/admin/people/"})
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "No Access", status_code=403)
        anon = Client()
        r = anon.get(f"/go/{self.tenant.schema_name}/", {"to": "/admin/people/"})
        self.assertTrue(r.url.startswith("/login/?next="))

    def test_an_email_only_printed_is_not_recorded_as_sent(self):
        import contextlib
        import io

        from django.test import override_settings
        from records import notify

        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"):
            with contextlib.redirect_stdout(io.StringIO()):   # the console backend prints the email
                note = notify.send(account=self.tenant, email="a@simpology.test", kind="test", subject="Hi",
                                       heading="Hi", paragraphs=["Test"])
        self.assertEqual(note.status, Notification.FAILED)
        self.assertIn("EMAIL_HOST", note.error)
        note = notify.send(account=self.tenant, email="a@simpology.test", kind="test", subject="Hi",
                           heading="Hi", paragraphs=["Test"])
        self.assertEqual(note.status, Notification.SENT)

    def test_documents_are_hashed_versioned_and_checked(self):
        doc = documents.store(SimpleUploadedFile("moi.pdf", b"%PDF-1 original"), title="MOI", user=self.admin,
                              node=self.company)
        self.assertEqual(len(doc.sha256), 64)
        self.assertTrue(doc.intact())
        v2 = documents.store(SimpleUploadedFile("moi2.pdf", b"%PDF-1 amended"), title="MOI", replaces=doc)
        doc.refresh_from_db()
        self.assertEqual((v2.version, v2.replaces, doc.current), (2, doc, False))
        with self.assertRaises(ValueError):
            documents.store(SimpleUploadedFile("x.pdf", b"x"), title="MOI", replaces=doc)   # not the latest
        c = self.web()
        r = c.get(f"/documents/{v2.pk}/")
        self.assertEqual(b"".join(r.streaming_content), b"%PDF-1 amended")
        # a file changed after it was stored is not handed out
        self.back()
        with open(v2.file.path, "wb") as fh:
            fh.write(b"tampered")
        connection.set_schema_to_public()
        r = c.get(f"/documents/{v2.pk}/")
        self.assertEqual(r.status_code, 302)

    def test_documents_need_the_permission(self):
        doc = documents.store(SimpleUploadedFile("a.pdf", b"a"), title="A", node=self.company)
        with schema_context("public"):
            nobody = User.objects.create_user("nobody", "n@x.test", "Test-pass-123")
            AccountMembership.objects.create(user=nobody, account=self.tenant)
        self.assertEqual(self.web(nobody).get(f"/documents/{doc.pk}/").status_code, 403)

    def test_audit_history_records_before_and_after_and_is_append_only(self):
        c = self.web()
        c.post(f"/admin/organisation/{self.consulting.pk}/", {"n-name": "Consulting Services", "n-active": "on"})
        self.back()
        event = AuditEvent.objects.filter(action="changed", object_id=str(self.consulting.pk)).latest("at")
        self.assertEqual(event.username, "johann")
        self.assertIn({"field": "Name", "before": "Consulting", "after": "Consulting Services"}, event.changes)
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()

    def test_cost_rates_are_not_written_to_the_history(self):
        self.me.hourly_rate = 900
        self.me.save()
        event = AuditEvent.objects.filter(table="Person", action="changed").latest("at")
        self.assertEqual(event.changes, [{"field": "Cost Per Hour", "before": "(hidden)", "after": "(hidden)"}])


class ScreenTests(Base):
    def test_admin_screens_open_for_an_administrator(self):
        c = self.web()
        for url in ["/", "/admin/", "/admin/organisation/", f"/admin/organisation/{self.company.pk}/",
                    "/admin/people/", "/admin/people/invite/", "/admin/people/external/", f"/admin/people/{self.me.pk}/",
                    "/admin/groups/add/", "/admin/impact-matrix/", "/admin/rules/", "/admin/security/",
                    "/admin/licence/", "/meetings/", "/compliance/", "/profile/"]:
            self.assertEqual(c.get(url).status_code, 200, url)

    def test_admin_is_closed_to_users_without_permissions(self):
        with schema_context("public"):
            user = User.objects.create_user("plain", "p@x.test", "Test-pass-123")
            AccountMembership.objects.create(user=user, account=self.tenant)
        self.back()
        Person.objects.create(user=user, first_name="Plain", cadence_access=True)
        UserGroup.objects.get(name="Everyone").members.add(user)
        c = self.web(user)
        for url in ["/admin/people/", "/admin/licence/", "/admin/security/"]:
            self.assertEqual(c.get(url).status_code, 403, url)
        page = c.get("/")
        self.assertContains(page, "Meetings")
        self.assertNotContains(page, 'href="/compliance/"')     # no access to the compliance module
        self.assertEqual(c.get("/compliance/").status_code, 403)
        self.assertEqual(c.get("/meetings/").status_code, 200)

    def test_brand_follows_the_section(self):
        c = self.web()
        self.assertContains(c.get("/meetings/"), '<span class="bt">Cadence Insight</span>', html=True)
        self.assertContains(c.get("/compliance/"), '<span class="bt">Company Compliance Insight</span>', html=True)
        self.assertContains(c.get("/admin/"), '<span class="bt">Compliance Insight</span>', html=True)

    def test_setup_checklist_ticks_itself(self):
        page = self.web().get("/admin/")
        self.assertContains(page, "Companies")
        self.back()
        CompanyProfile.objects.filter(node=self.company).update(
            registration_number="2015/1/07", financial_year_end=2, registered_office="Pretoria")
        board = PeopleGroup.objects.get(name="Board")
        board.members.add(self.me)
        from org.views import checklist
        steps = {s["title"]: s["done"] for s in checklist(self.tenant)}
        self.assertTrue(steps["Companies"])
        self.assertTrue(steps["Groups"])
        self.assertFalse(steps["People"])          # only the administrator so far

    def test_level_switcher_remembers_the_choice(self):
        c = self.web()
        c.post("/level/", {"node": self.software.pk, "next": "/admin/rules/"})
        self.assertContains(c.get("/admin/rules/"), "Rules for Software")

    def test_create_account_command(self):
        from django.core.management import call_command
        with schema_context("public"):
            User.objects.create_user("anita", "anita@x.test", "Test-pass-123", first_name="Anita")
        connection.set_schema_to_public()
        call_command("create_account", "Second Account", "--schema", "second_acct", "--admin", "anita",
                     "--company", "Second (Pty) Ltd")
        from django_tenants.utils import tenant_context
        with schema_context("public"):
            acct = get_tenant_model().objects.get(schema_name="second_acct")
        with tenant_context(acct):
            self.assertEqual(OrgNode.companies().get().name, "Second (Pty) Ltd")
            person = Person.objects.get(user__username="anita")
            self.assertTrue(person.has_role(RoleAssignment.COMPANY_ADMIN, OrgNode.companies().get()))
        # the test database (with this schema) is dropped at the end of the run

    def test_accounts_stay_separate(self):
        Document.objects.create(title="Only here", sha256="0" * 64)
        with schema_context("public"):
            other = get_tenant_model()(schema_name="sep_acct", name="Separate")
            other.save()
        from django_tenants.utils import tenant_context
        with tenant_context(other):
            self.assertFalse(OrgNode.objects.exists())
            self.assertFalse(Document.objects.filter(title="Only here").exists())
        connection.set_schema_to_public()
        with connection.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS sep_acct CASCADE")
        with schema_context("public"):
            other.delete()
