"""Compliance dashboard (phase 6): compliant runs, days non-compliant per month, incidents with their items and
the average days to get compliant again, checked by hand against made-up history."""
from datetime import date

from compliance import services
from compliance.models import Incident, Snapshot
from compliance.tests import ComplianceBase

DAY = date(2026, 12, 17)


class DashboardTests(ComplianceBase):
    def history(self):
        Snapshot.objects.create(node=self.company, date=date(2026, 1, 1), total=3, non_compliant=0)
        r1, r2 = self.req("Annual Return"), self.req("Tax Return", compliance_type=self.tax)
        a = Incident.objects.create(node=self.company, start=date(2026, 2, 19), end=date(2026, 3, 2), most_items=2)
        a.requirements.add(r1, r2)
        b = Incident.objects.create(node=self.company, start=date(2026, 7, 22), end=date(2026, 7, 29), most_items=1)
        b.requirements.add(r2)
        c = Incident.objects.create(node=self.company, start=date(2026, 12, 10), most_items=1)
        c.requirements.add(r1)
        return a, b, c

    def test_runs_months_and_incidents_match_a_hand_check(self):
        self.history()
        d = services.dashboard(self.company, date(2026, 1, 1), DAY)
        self.assertEqual([(r["start"], r["end"], r["days"]) for r in d["runs"]], [
            (date(2026, 1, 1), date(2026, 2, 19), 49),
            (date(2026, 3, 2), date(2026, 7, 22), 142),
            (date(2026, 7, 29), date(2026, 12, 10), 134)])
        self.assertEqual(d["longest"], 142)
        self.assertIsNone(d["current_run"])
        self.assertEqual(d["ongoing"].start, date(2026, 12, 10))
        days = {m["label"]: m["days"] for m in d["months"]}
        # Feb 19-28 = 10, Mar 1 = 1, Jul 22-28 = 7, Dec 10-16 = 7 (today not yet counted)
        self.assertEqual((days["Feb"], days["Mar"], days["Jul"], days["Dec"], days["Jan"]), (10, 1, 7, 7, 0))
        self.assertEqual(d["days_non_compliant"], 25)
        self.assertEqual(d["incident_count"], 3)
        self.assertEqual(d["avg_days_to_resolve"], 9.0)   # (11 + 7) / 2
        self.assertEqual(sorted(i.item_count for i in d["incidents"]), [1, 1, 2])

    def test_a_current_run_after_the_last_incident(self):
        a, b, c = self.history()
        c.end = date(2026, 12, 16)
        c.save()
        d = services.dashboard(self.company, date(2026, 1, 1), DAY)
        self.assertEqual(d["current_run"]["days"], 1)
        self.assertEqual(services.days_compliant(self.company, DAY), 1)

    def test_period_cuts_the_counts(self):
        self.history()
        d = services.dashboard(self.company, date(2026, 7, 1), DAY)
        self.assertEqual((d["incident_count"], d["days_non_compliant"], len(d["months"])), (2, 14, 6))

    def test_the_page_shows_the_dashboard(self):
        self.history()
        page = self.web().get("/compliance/?period=year").content.decode()
        for text in ("Compliant Runs", "Days Non-Compliant per Month", "No current run."):
            self.assertIn(text, page)
        page = self.web().get("/compliance/?tab=incidents").content.decode()
        self.assertIn("<th>Items</th>", page)
