"""Business rules of Company Compliance Insight: status and roll-up ("x of y"), evidence and Mark Complete with the
next due date, ongoing and once-off requirements, signed minutes closing a requirement, the alert schedule (steps,
recipients, never twice, after the due date), snapshots and incidents, the screens, the pack templates, permissions
and account separation."""
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django_tenants.utils import get_tenant_model, schema_context

from access.models import UserGroup
from cadence import minutes
from cadence.models import MinutesVersion
from cadence.tests import Base
from compliance import pack, services
from compliance.models import AlertSent, ComplianceType, Evidence, Incident, Period, Requirement, Snapshot
from org import rules
from org.models import OrgNode, PeopleGroup, RoleAssignment

TODAY = date(2027, 1, 10)


class ComplianceBase(Base):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        over = override_settings(MEDIA_ROOT=Path(self.tmp))
        over.enable()
        self.addCleanup(over.disable)
        super().setUp()
        for p in (self.me, self.thandi, self.sam):
            p.compliance_access = True
            p.save()
        self.legal = ComplianceType.objects.get(company=self.company, name="Legal")
        self.tax = ComplianceType.objects.get(company=self.company, name="Tax")

    def req(self, name="Annual Return (CIPC)", due=TODAY + timedelta(days=90), node=None, **kw):
        kw.setdefault("compliance_type", self.legal)
        kw.setdefault("responsible", self.thandi)
        kw.setdefault("frequency", Requirement.YEARLY)
        r = Requirement(node=node or self.company, name=name, **kw)
        return services.create(r, due, self.admin)

    def doc(self, req, name="cipc.pdf"):
        from records import documents

        return documents.store(SimpleUploadedFile(name, b"%PDF-1.4 test", content_type="application/pdf"),
                               title=name, node=req.node, attached_to=req)


class StatusTests(ComplianceBase):
    def test_new_company_gets_the_default_types(self):
        self.assertEqual(set(ComplianceType.objects.filter(company=self.company).values_list("name", flat=True)),
                         set(pack.DEFAULT_TYPES))

    def test_status_follows_the_due_date_and_the_first_alert(self):
        r = self.req(due=TODAY + timedelta(days=61))
        self.assertEqual(services.status(r, TODAY).status, services.COMPLIANT)
        self.assertEqual(services.status(r, TODAY + timedelta(days=1)).status, services.DUE_SOON)   # 60 days
        self.assertEqual(services.status(r, TODAY + timedelta(days=61)).status, services.DUE_SOON)  # due today
        late = services.status(r, TODAY + timedelta(days=64))
        self.assertEqual((late.status, late.overdue_days), (services.OVERDUE, 3))
        rules.set_value("alert_days_before", self.company, "14, 1")
        self.assertEqual(services.status(r, TODAY + timedelta(days=1)).status, services.COMPLIANT)

    def test_rollup_counts_the_level_and_everything_below(self):
        self.req("A", due=TODAY - timedelta(days=1))
        self.req("B")
        self.req("C", node=self.software)
        self.req("D", node=self.software, frequency=Requirement.ONGOING, due=None)   # no evidence yet
        company = services.rollup(self.company, TODAY)
        self.assertEqual((company["non_compliant"], company["total"]), (2, 4))
        bu = services.rollup(self.software, TODAY)
        self.assertEqual((bu["non_compliant"], bu["total"]), (1, 2))
        levels = {b["node"].name: (b["non_compliant"], b["total"])
                  for b in services.by_level(self.company, company["rows"])}
        self.assertEqual(levels, {"Simpology (Pty) Ltd": (1, 2), "Software": (1, 2)})
        Requirement.objects.filter(name="A").update(active=False)       # inactive ones don't count
        self.assertEqual(services.rollup(self.company, TODAY)["total"], 3)

    def test_checks_on_a_requirement(self):
        with self.assertRaises(ValidationError):
            self.req(due=None)                                           # needs a due date
        with self.assertRaises(ValidationError):
            self.req(responsible=self.auditor)                         # external party
        with self.assertRaises(ValidationError):
            self.req(evidence_kind=Requirement.MINUTES)                  # needs the meeting type
        other = ComplianceType.objects.create(company=OrgNode.objects.create(level=OrgNode.COMPANY, name="Other"),
                                              name="Legal")
        with self.assertRaises(ValidationError):
            self.req(compliance_type=other)


class EvidenceTests(ComplianceBase):
    def test_complete_needs_evidence_and_opens_the_next_period(self):
        r = self.req(due=date(2026, 12, 10))
        with self.assertRaises(ValidationError):
            services.complete(r, self.thandi)
        services.add_evidence(r, self.thandi, document=self.doc(r))
        nxt = services.complete(r, self.thandi, completed_on=date(2026, 12, 16))
        self.assertEqual(nxt.due_date, date(2027, 12, 10))               # from the old due date, no drift
        self.assertEqual(r.periods.count(), 2)
        self.assertEqual(services.status(r, date(2026, 12, 17)).status, services.COMPLIANT)
        # another next due date may be typed (a new certificate's expiry)
        services.add_evidence(r, self.thandi, note="", document=self.doc(r, "b.pdf"))
        nxt = services.complete(r, self.thandi, next_due=date(2028, 3, 1))
        self.assertEqual(nxt.due_date, date(2028, 3, 1))

    def test_month_ends_and_frequencies(self):
        r = self.req(frequency=Requirement.MONTHLY, due=date(2027, 1, 31))
        services.add_evidence(r, self.thandi, note="Filed on eFiling")
        self.assertEqual(services.complete(r, self.thandi, completed_on=date(2026, 12, 1)).due_date,
                         date(2027, 2, 28))

    def test_once_off_is_done_after_completion(self):
        r = self.req(frequency=Requirement.ONCE)
        services.add_evidence(r, self.thandi, note="Registered, reference 123")
        self.assertIsNone(services.complete(r, self.thandi))
        self.assertEqual(services.status(r, TODAY).status, services.DONE)
        with self.assertRaises(ValidationError):
            services.add_evidence(r, self.thandi, note="More")

    def test_ongoing_needs_current_evidence_and_never_completes(self):
        r = self.req(frequency=Requirement.ONGOING, due=None)
        self.assertEqual(services.status(r, TODAY).status, services.MISSING)
        services.add_evidence(r, self.thandi, document=self.doc(r))
        self.assertEqual(services.status(r, TODAY).status, services.COMPLIANT)
        with self.assertRaises(ValidationError):
            services.complete(r, self.thandi)

    def test_a_confirmation_needs_words_and_future_dates_are_refused(self):
        r = self.req()
        with self.assertRaises(ValidationError):
            services.add_evidence(r, self.thandi, note="  ")
        services.add_evidence(r, self.thandi, note="Done")
        with self.assertRaises(ValidationError):
            services.complete(r, self.thandi, completed_on=services.today() + timedelta(days=2))

    def test_signed_minutes_close_the_requirement_by_themselves(self):
        board = self.req("Board Meetings Held", evidence_kind=Requirement.MINUTES, meeting_type=self.board_type,
                         frequency=Requirement.QUARTERLY, due=date(2027, 3, 31))
        exco = self.req("EXCO Meetings", evidence_kind=Requirement.MINUTES, meeting_type=self.exco_type,
                        frequency=Requirement.QUARTERLY, due=date(2027, 3, 31))
        bu = self.req("BU Board", node=self.software, evidence_kind=Requirement.MINUTES,
                      meeting_type=self.board_type, due=date(2027, 3, 31))
        m = self.started(self.sent(mtype=self.board_type, title="Board – Q1"))
        from cadence import services as meetings

        meetings.confirm_purpose(m)
        meetings.close(m)
        v = minutes.current(m)
        MinutesVersion.objects.filter(pk=v.pk).update(status=MinutesVersion.APPROVED)
        v.refresh_from_db()
        minutes.sign(v, self.me, user=self.admin)
        self.assertEqual(board.periods.count(), 2)                        # closed, next one open
        self.assertEqual(board.open_period.due_date, date(2027, 6, 30))
        self.assertTrue(Evidence.objects.filter(period__requirement=board, minutes=v).exists())
        self.assertEqual(exco.periods.count(), 1)                         # another meeting type
        self.assertEqual(bu.periods.count(), 1)                           # a level below the meeting
        # the same meeting's minutes signed again (reopened) don't close the next period
        self.assertEqual(services.minutes_signed(v, self.me), [])


class AlertTests(ComplianceBase):
    def setUp(self):
        super().setUp()
        self.secretariat = self.sam
        RoleAssignment.objects.create(person=self.sam, node=self.company, role=RoleAssignment.COMPLIANCE_GROUP)
        mail.outbox = []

    def test_steps(self):
        days = [60, 30, 14, 1]
        self.assertEqual(services.step_for(61, days, "daily"), None)
        self.assertEqual(services.step_for(60, days, "daily"), 60)
        self.assertEqual(services.step_for(20, days, "daily"), 30)
        self.assertEqual(services.step_for(0, days, "daily"), 1)
        self.assertEqual(services.step_for(-3, days, "daily"), -3)
        self.assertEqual(services.step_for(-3, days, "once"), -1)
        self.assertEqual(services.step_for(-3, days, "none"), None)

    def test_responsible_and_compliance_group_once_per_step(self):
        r = self.req(due=TODAY + timedelta(days=60))
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 2)
        self.assertEqual({e.to[0] for e in mail.outbox}, {self.thandi.email, self.sam.email})
        self.assertIn(f"/compliance/requirements/{r.pk}/", mail.outbox[0].body)        # deep link
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 0)                   # not twice
        self.assertEqual(services.send_alerts(self.tenant, TODAY + timedelta(days=5)), 0)   # still step 60
        self.assertEqual(services.send_alerts(self.tenant, TODAY + timedelta(days=30)), 2)  # step 30
        self.assertEqual(AlertSent.objects.filter(step=30).count(), 2)

    def test_daily_after_the_due_date_until_done(self):
        r = self.req(due=TODAY - timedelta(days=1))
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 2)
        self.assertIn("1 day overdue", mail.outbox[0].body)
        self.assertEqual(services.send_alerts(self.tenant, TODAY + timedelta(days=1)), 2)
        services.add_evidence(r, self.thandi, note="Filed")
        services.complete(r, self.thandi)
        mail.outbox = []
        self.assertEqual(services.send_alerts(self.tenant, TODAY + timedelta(days=2)), 0)

    def test_after_due_once_or_none(self):
        self.req(due=TODAY - timedelta(days=1))
        rules.set_value("alert_after_due", self.company, "once")
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 2)
        self.assertEqual(services.send_alerts(self.tenant, TODAY + timedelta(days=1)), 0)
        rules.set_value("alert_after_due", self.company, "none")
        self.req("Other", due=TODAY - timedelta(days=1))
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 0)

    def test_one_email_per_person_and_the_extra_group(self):
        group = PeopleGroup.objects.create(node=self.company, name="Company Secretariat")
        group.members.add(self.pieter)
        self.req("A", due=TODAY + timedelta(days=1), notify_group=group)
        self.req("B", due=TODAY - timedelta(days=2), node=self.software)
        services.send_alerts(self.tenant, TODAY)
        to = sorted(e.to[0] for e in mail.outbox)
        self.assertEqual(to, sorted([self.thandi.email, self.sam.email, self.pieter.email]))
        both = next(e for e in mail.outbox if e.to[0] == self.thandi.email)
        self.assertIn("2 requirements", both.subject)

    def test_inactive_requirements_get_no_alerts(self):
        r = self.req(due=TODAY)
        Requirement.objects.filter(pk=r.pk).update(active=False)
        self.assertEqual(services.send_alerts(self.tenant, TODAY), 0)


class DailyTests(ComplianceBase):
    def test_snapshots_and_incidents(self):
        r = self.req(due=TODAY)
        services.record_day(TODAY)
        self.assertEqual(Snapshot.objects.get(node=self.company, date=TODAY).non_compliant, 0)
        self.assertEqual(services.days_compliant(self.company, TODAY + timedelta(days=3)), 3)
        services.record_day(TODAY + timedelta(days=1))                   # overdue
        inc = Incident.objects.get(node=self.company)
        self.assertEqual((inc.start, inc.end, inc.most_items), (TODAY + timedelta(days=1), None, 1))
        self.assertEqual(list(inc.requirements.all()), [r])
        self.assertEqual(services.days_compliant(self.company, TODAY + timedelta(days=1)), 0)
        self.assertFalse(Incident.objects.filter(node=self.software).exists())     # not below it
        services.add_evidence(r, self.thandi, note="Filed")
        services.complete(r, self.thandi, completed_on=date(2026, 12, 1))
        services.record_day(TODAY + timedelta(days=4))
        inc.refresh_from_db()
        self.assertEqual(inc.end, TODAY + timedelta(days=4))
        self.assertEqual(inc.days(), 3)
        self.assertEqual(services.days_compliant(self.company, TODAY + timedelta(days=6)), 2)

    def test_daily_job_runs(self):
        from django.core.management import call_command

        self.req(due=services.today())
        connection.set_schema_to_public()
        call_command("daily_jobs", stdout=open("/dev/null", "w"))
        connection.set_tenant(self.tenant)
        self.assertTrue(Snapshot.objects.filter(node=self.company).exists())
        self.assertTrue(AlertSent.objects.exists())


class PackTests(ComplianceBase):
    def test_suggested_due_dates(self):
        t = {x.key: x for x in pack.templates("ZA")}
        d = date(2026, 12, 17)
        self.assertEqual(pack.suggest_due(t["za_emp201"], d), date(2027, 1, 7))
        self.assertEqual(pack.suggest_due(t["za_emp201"], date(2026, 12, 3)), date(2026, 12, 7))
        self.assertEqual(pack.suggest_due(t["za_emp501"], d), date(2027, 5, 31))
        self.assertEqual(pack.suggest_due(t["za_afs"], d, fye_month=2), date(2027, 8, 31))
        self.assertEqual(pack.suggest_due(t["za_afs"], d, fye_month=6), date(2026, 12, 31))
        self.assertEqual(pack.suggest_due(t["za_itr14"], d, fye_month=2), date(2027, 2, 28))
        self.assertEqual(pack.suggest_due(t["za_irp6"], d, fye_month=2), date(2027, 2, 28))
        self.assertEqual(pack.suggest_due(t["za_employment_equity"], d), date(2027, 1, 15))
        self.assertIsNone(pack.suggest_due(t["za_afs"], d))                 # no year end known
        self.assertIsNone(pack.suggest_due(t["za_bbbee"], d))
        self.assertEqual(len({x.key for x in pack.ZA}), len(pack.ZA))
        self.assertTrue(all(x.type_name in pack.DEFAULT_TYPES for x in pack.ZA))


class ScreenTests(ComplianceBase):
    def test_compliance_page_new_requirement_evidence_and_complete(self):
        c = self.web()
        page = c.get("/compliance/")
        self.assertContains(page, "No Requirements Yet")
        page = c.get("/compliance/requirements/new/?template=za_board_meetings")
        self.assertContains(page, "Board Meetings Held")
        res = c.post("/compliance/requirements/new/", {
            "name": "B-BBEE Certificate", "compliance_type": self.legal.pk, "node": self.company.pk,
            "responsible": self.thandi.pk, "frequency": "yearly", "due_date": "2027-01-08",
            "evidence_kind": "document", "description": "", "template": "za_bbbee"})
        self.back()
        r = Requirement.objects.get(name="B-BBEE Certificate")
        self.assertRedirects(res, f"/compliance/requirements/{r.pk}/", fetch_redirect_response=False)
        self.assertEqual(r.template, "za_bbbee")
        self.assertEqual(r.open_period.due_date, date(2027, 1, 8))
        page = c.get("/compliance/")
        self.assertContains(page, "B-BBEE Certificate")
        c.post(f"/compliance/requirements/{r.pk}/", {"action": "upload", "title": "Certificate 2027",
                                                    "file": SimpleUploadedFile("bee.pdf", b"%PDF-1.4 x")})
        self.back()
        self.assertEqual(Evidence.objects.filter(period__requirement=r).count(), 1)
        c.post(f"/compliance/requirements/{r.pk}/", {"action": "complete", "completed_on": "2026-12-17",
                                                    "next_due": "2028-01-08", "note": ""})
        self.back()
        self.assertEqual(r.open_period.due_date, date(2028, 1, 8))
        page = c.get(f"/compliance/requirements/{r.pk}/")
        self.assertContains(page, "Certificate 2027")
        self.assertContains(page, "8 January 2028")
        self.assertEqual(c.get("/compliance/?tab=incidents").status_code, 200)
        self.assertEqual(c.get("/compliance/?show=attention&type=Legal").status_code, 200)
        self.assertEqual(c.get(f"/compliance/requirements/{r.pk}/edit/").status_code, 200)
        page = c.get("/")
        self.assertContains(page, "1 of 1 compliant")

    def test_edit_moves_the_due_date_and_ongoing_drops_it(self):
        r = self.req()
        c = self.web()
        data = {"name": r.name, "compliance_type": self.legal.pk, "node": self.company.pk,
                "responsible": self.thandi.pk, "frequency": "yearly", "due_date": "2027-05-01",
                "evidence_kind": "document", "description": "", "active": "on"}
        c.post(f"/compliance/requirements/{r.pk}/edit/", data)
        self.back()
        self.assertEqual(r.open_period.due_date, date(2027, 5, 1))
        c.post(f"/compliance/requirements/{r.pk}/edit/", {**data, "frequency": "ongoing", "due_date": ""})
        self.back()
        self.assertIsNone(r.open_period.due_date)

    def test_admin_compliance_page(self):
        c = self.web()
        page = c.get("/admin/compliance/")
        self.assertContains(page, "South Africa Pack")
        self.assertContains(page, "Annual Return (CIPC)")
        c.post("/admin/compliance/", {"new-name": "Environmental"})
        self.back()
        self.assertTrue(ComplianceType.objects.filter(company=self.company, name="Environmental").exists())

    def test_who_may_do_what(self):
        r = self.req(responsible=self.thandi)
        self.pieter.compliance_access = True
        self.pieter.save()
        # without module access: no entry
        self.sam.compliance_access = False
        self.sam.save()
        c = self.web(self.outsider_login)
        self.assertEqual(c.get("/compliance/").status_code, 403)
        # a Read Only user sees but can't add evidence or requirements
        self.back()
        self.sam.compliance_access = True
        self.sam.save()
        UserGroup.objects.get(name="Everyone").members.remove(self.outsider_login)
        UserGroup.objects.get(name="Read Only").members.add(self.outsider_login)
        c = self.web(self.outsider_login)
        self.assertEqual(c.get(f"/compliance/requirements/{r.pk}/").status_code, 200)
        self.assertEqual(c.post(f"/compliance/requirements/{r.pk}/", {"action": "confirm", "note": "x"}).status_code,
                         403)
        self.assertEqual(c.get("/compliance/requirements/new/").status_code, 403)
        # the responsible person may, even without the permission
        self.back()
        UserGroup.objects.get(name="Everyone").members.remove(self.user2)
        UserGroup.objects.get(name="Read Only").members.add(self.user2)
        c = self.web(self.user2)
        c.post(f"/compliance/requirements/{r.pk}/", {"action": "confirm", "note": "Filed on eFiling"})
        self.back()
        self.assertTrue(Evidence.objects.filter(period__requirement=r).exists())

    def test_accounts_stay_separate(self):
        self.req()
        with schema_context("public"):
            other = get_tenant_model()(schema_name="comp_other", name="Other")
            other.save()
        try:
            connection.set_tenant(other)
            self.assertFalse(Requirement.objects.exists())
            self.assertFalse(Period.objects.exists())
        finally:
            connection.set_tenant(self.tenant)
            with schema_context("public"):
                other.delete(force_drop=True)
