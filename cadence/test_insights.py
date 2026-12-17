"""Dashboards (phase 6): meeting metrics (held, people, man-hours, cost for rate viewers only, days open, overdue,
per month, per type, levers), attendance and punctuality, the Home manager view, which meetings count (visible to
the user, level and below), and account separation."""
from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.utils import timezone
from django_tenants.utils import get_tenant_model, schema_context, tenant_context

from cadence import insights, services
from cadence.models import Attendee, Item, Meeting
from cadence.tests import Base
from org.models import OrgNode, RoleAssignment
from org.services import create_child


class InsightBase(Base):
    def held(self, days_ago=1, man_minutes=60, cost="0", actual=60, status=Meeting.CLOSED, node=None, mtype=None,
             attendance=None, title="Board"):
        """A meeting as the room leaves it at the close (figures set directly, so the hand check is simple)."""
        m = self.meeting(mtype or self.board_type, title=title)
        start = timezone.now() - timedelta(days=days_ago)
        Meeting.objects.filter(pk=m.pk).update(
            status=status, actual_start=start, actual_end=start + timedelta(minutes=actual), start=start,
            man_minutes=man_minutes if status == Meeting.CLOSED else None,
            cost=Decimal(cost) if status == Meeting.CLOSED else None, roll_call_done=start,
            node=node or self.company)
        for a in m.attendees.all():
            a.attendance, a.minutes_late = (attendance or {}).get(a.person_id, (Attendee.PRESENT, 0))
            a.save()
        m.refresh_from_db()
        return m


class MeetingMetricsTests(InsightBase):
    def test_figures_match_a_hand_check(self):
        day = timezone.localdate()
        self.held(days_ago=1, man_minutes=120, cost="1000", actual=70)
        self.held(days_ago=2, man_minutes=60, cost="500", actual=70)
        self.held(days_ago=3, status=Meeting.ADJOURNED)
        self.held(days_ago=250, man_minutes=240, cost="3000")          # the 6 months before
        cancelled = self.meeting()
        Meeting.objects.filter(pk=cancelled.pk).update(status=Meeting.CANCELLED)
        d = insights.overview(self.admin, self.company, None, "6", day=day, rates=True)
        self.assertEqual((d["held"], d["adjourned"]), (2, 1))
        self.assertEqual(d["man_hours"], 3.0)
        self.assertEqual(d["cost"], Decimal("1500"))
        self.assertEqual(d["cost_change"], "50% lower than the period before")
        self.assertEqual(d["man_hours_change"], "25% lower than the period before")
        self.assertEqual(d["people"], 3)   # Johann, Thandi and Pieter are on the Board
        row = d["by_type"][0]
        self.assertEqual((row["type"], row["meetings"], row["overrun"], row["cost_per_meeting"]),
                         (self.board_type, 2, 10, Decimal("750")))
        self.assertIn("Board runs over by 10 minutes on average", [x["title"] for x in d["levers"]])
        self.assertEqual(sum(m["meetings"] for m in d["months"]), 2)
        self.assertEqual(len(d["months"]), 6)

    def test_cost_only_for_rate_viewers(self):
        self.held(cost="900")
        d = insights.overview(self.user2, self.company, None, "6", rates=False)
        self.assertIsNone(d["cost"])
        self.assertIsNone(d["by_type"][0]["cost_per_meeting"])
        page = self.web(self.user2).get("/meetings/insights/").content.decode()
        self.assertFalse("Meeting Cost" in page)
        self.assertIn("Meeting Man-Hours per Month", page)
        page = self.web().get("/meetings/insights/").content.decode()
        self.assertIn("Meeting Cost per Month", page)
        self.assertIn("R 900", page)

    def test_days_open_and_overdue(self):
        m = self.held()
        done = Item.objects.create(kind=Item.ACTION, home_meeting=m, title="Send the pack", responsible=self.me)
        Item.objects.filter(pk=done.pk).update(created=timezone.now() - timedelta(days=10), status=Item.DONE,
                                               closed_at=timezone.now())
        Item.objects.create(kind=Item.ACTION, home_meeting=m, title="Late one", responsible=self.thandi,
                            due_date=timezone.localdate() - timedelta(days=2))
        Item.objects.create(kind=Item.DECISION, home_meeting=m, title="Not counted", status=Item.RECORDED)
        d = insights.overview(self.admin, self.company, None, "6")
        self.assertEqual((d["days_open"], d["closed_items"], d["open_items"], d["overdue"]), (10.0, 1, 1, 1))

    def test_only_meetings_the_user_may_see_at_the_level_and_below(self):
        sales = create_child(self.company, OrgNode.BUSINESS_UNIT, "Sales")
        self.held(node=self.software)
        self.held(node=self.company)
        self.assertEqual(insights.overview(self.admin, self.company)["held"], 2)
        self.assertEqual(insights.overview(self.admin, self.software)["held"], 1)
        self.assertEqual(insights.overview(self.admin, sales)["held"], 0)
        self.assertEqual(insights.overview(self.outsider_login, self.company)["held"], 0)   # Sam is in none

    def test_type_filter_and_rarely_needed_attendees(self):
        for i in range(3):
            self.held(days_ago=i + 1)
        Attendee.objects.filter(person=self.pieter).update(key=False)   # key attendees are needed for quorum
        d = insights.overview(self.admin, self.company, self.exco_type)
        self.assertEqual(d["held"], 0)
        d = insights.overview(self.admin, self.company, self.board_type)
        rare = [x for x in d["levers"] if "rarely needed" in x["title"]]
        # Pieter was in all three, not a key attendee, without a role or an item
        self.assertTrue(rare and "Pieter van Wyk" in rare[0]["text"])

    def test_closing_through_the_room_feeds_the_figures(self):
        m = self.started(self.sent(start=timezone.now() + timedelta(minutes=1)))
        services.confirm_purpose(m)
        Meeting.objects.filter(pk=m.pk).update(actual_start=timezone.now() - timedelta(minutes=30))
        m.refresh_from_db()
        services.close(m)
        m.refresh_from_db()
        d = insights.overview(self.admin, self.company, rates=True)
        self.assertEqual(d["held"], 1)
        self.assertEqual(d["man_hours"], round(m.man_minutes / 60, 1))
        self.assertEqual(d["cost"], m.cost)

    def test_accounts_stay_separate(self):
        self.held()
        with schema_context("public"):
            other = get_tenant_model()(schema_name="ins_sep", name="Separate")
            other.save()
        with tenant_context(other):
            self.assertEqual(insights.overview(self.admin, None)["held"], 0)
        connection.set_schema_to_public()
        with connection.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS ins_sep CASCADE")
        with schema_context("public"):
            other.delete()
        connection.set_tenant(self.tenant)


class AttendanceTests(InsightBase):
    def test_roll_call_figures(self):
        self.held(days_ago=1, attendance={self.pieter.pk: (Attendee.LATE, 10)})
        self.held(days_ago=2, attendance={self.pieter.pk: (Attendee.LATE, 20)})
        self.held(days_ago=3, attendance={self.pieter.pk: (Attendee.ABSENT, 0), self.thandi.pk: (Attendee.APOLOGY, 0)})
        d = insights.attendance(self.admin, self.company)
        rows = {r["person"]: r for r in d["rows"]}
        p = rows[self.pieter]
        self.assertEqual((p["invited"], p["present"], p["late"], p["avg_late"], p["absent"], p["flag"]),
                         (3, 2, 2, 15, 1, True))
        self.assertEqual(rows[self.thandi]["apology"], 1)
        self.assertEqual(d["rows"][0]["person"], self.pieter)   # most often late or absent first

    def test_managers_only(self):
        self.held()
        self.assertEqual(self.web().get("/meetings/insights/attendance/").status_code, 200)
        self.assertEqual(self.web(self.user2).get("/meetings/insights/attendance/").status_code, 403)
        self.back()
        RoleAssignment.objects.create(person=self.thandi, node=self.software, role=RoleAssignment.MANAGER)
        self.assertEqual(self.web(self.user2).get("/meetings/insights/attendance/").status_code, 200)


class ManagerViewTests(InsightBase):
    def test_company_admin_sees_level_and_below_with_filters(self):
        m = self.held(node=self.software)
        late = Item.objects.create(kind=Item.ACTION, home_meeting=m, title="Overdue action", responsible=self.thandi,
                                   due_date=timezone.localdate() - timedelta(days=3))
        Item.objects.create(kind=Item.RISK, home_meeting=m, title="Big risk", responsible=self.pieter,
                            rating={"band": "Extreme", "tone": "ext", "score": 20})
        Item.objects.create(kind=Item.RISK, home_meeting=m, title="Small risk", responsible=self.pieter,
                            rating={"band": "Low", "tone": "low", "score": 2})
        page = self.web().get("/").content.decode()
        self.assertIn("Manager View: Simpology (Pty) Ltd and Below", page)
        self.assertIn("Overdue action", page)          # default filter: overdue
        self.assertFalse("Big risk" in page)
        page = self.web().get("/?m_show=high").content.decode()
        self.assertIn("Big risk", page)
        self.assertFalse("Small risk" in page)
        page = self.web().get(f"/?m_show=open&m_person={self.thandi.pk}").content.decode()
        self.assertIn(late.title, page)
        self.assertFalse("Big risk" in page)
        self.assertIn("1 extreme", page)

    def test_not_for_people_without_a_manager_role(self):
        self.held()
        self.assertFalse("Manager View" in self.web(self.user2).get("/").content.decode())

    def test_a_manager_of_a_business_unit_sees_only_it(self):
        RoleAssignment.objects.create(person=self.thandi, node=self.software, role=RoleAssignment.MANAGER)
        Item.objects.create(kind=Item.ACTION, home_meeting=self.held(node=self.company), title="Company action",
                            due_date=timezone.localdate() - timedelta(days=1))
        Item.objects.create(kind=Item.ACTION, home_meeting=self.held(node=self.software), title="Software action",
                            due_date=timezone.localdate() - timedelta(days=1))
        page = self.web(self.user2).get("/").content.decode()
        self.assertIn("Manager View: Software", page)
        self.assertIn("Software action", page)
        self.assertFalse("Company action" in page)
