"""Business rules of Cadence Insight's meetings: types and rules, set-up, agenda numbering and versions, approval
and sending, calendar invites, tabling, the room's gates, quorum, items and the close check, cost, carry-over to the
next meeting, who may see a meeting, and account separation."""
import json
import urllib.parse
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client
from django.utils import timezone
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import get_tenant_model, schema_context, tenant_context

from access.models import UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import AccountMembership, User
from cadence import calendars, services
from cadence.models import (AgendaItem, AgendaVersion, Attendee, CalendarConnection, Item, Meeting, MeetingType,
                            TabledPoint)
from org import rules
from org.models import OrgNode, PeopleGroup, Person, RoleAssignment
from org.services import create_child, create_company


def ics_of(email):
    return [a for a in email.attachments if isinstance(a, tuple) and a[0] == "invite.ics"]


class Base(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Simpology"

    def setUp(self):
        super().setUp()
        with schema_context("public"):
            self.admin = User.objects.create_user("johann", "johann@simpology.test", "Test-pass-123",
                                                  first_name="Johann", last_name="Kruger")
            self.user2 = User.objects.create_user("thandi", "thandi@simpology.test", "Test-pass-123",
                                                  first_name="Thandi", last_name="Mokoena")
            self.outsider_login = User.objects.create_user("sam", "sam@simpology.test", "Test-pass-123",
                                                           first_name="Sam", last_name="Staff")
            for u in (self.admin, self.user2, self.outsider_login):
                AccountMembership.objects.create(user=u, account=self.tenant)
        connection.set_tenant(self.tenant)
        create_default_groups_and_roles()
        UserGroup.objects.get(name="Administrators").members.add(self.admin)
        UserGroup.objects.get(name="Everyone").members.add(self.user2, self.outsider_login)
        self.company = create_company("Simpology (Pty) Ltd")
        self.software = create_child(self.company, OrgNode.BUSINESS_UNIT, "Software")
        self.me = Person.objects.create(user=self.admin, first_name="Johann", last_name="Kruger",
                                        email=self.admin.email, home=self.company, hourly_rate=Decimal("600"))
        self.thandi = Person.objects.create(user=self.user2, first_name="Thandi", last_name="Mokoena",
                                            email=self.user2.email, home=self.company, hourly_rate=Decimal("300"))
        self.sam = Person.objects.create(user=self.outsider_login, first_name="Sam", last_name="Staff",
                                         email=self.outsider_login.email, home=self.company)
        self.pieter = Person.objects.create(first_name="Pieter", last_name="van Wyk", email="pieter@simpology.test",
                                            home=self.company)
        self.auditor = Person.objects.create(kind=Person.EXTERNAL, first_name="Rachel", last_name="Botha",
                                             email="rachel@audit.test", organisation="Auditors")
        self.board = PeopleGroup.objects.get(node=self.company, name="Board")
        self.board.members.add(self.me, self.thandi, self.pieter)
        RoleAssignment.objects.create(person=self.me, node=self.company, role=RoleAssignment.COMPANY_ADMIN)
        self.board_type = MeetingType.objects.get(company=self.company, name="Board")
        self.exco_type = MeetingType.objects.get(company=self.company, name="EXCO")
        self.board_type.refresh_from_db()
        mail.outbox = []

    def web(self, user=None):
        connection.set_schema_to_public()
        c = Client()
        c.force_login(user or self.admin)
        c.post("/account/set/", {"schema": self.tenant.schema_name})
        return c

    def back(self):
        connection.set_tenant(self.tenant)

    def meeting(self, mtype=None, start=None, **kw):
        mtype = mtype or self.exco_type
        kw.setdefault("owner", self.me)
        kw.setdefault("organiser", self.me)
        kw.setdefault("chair", self.me)
        kw.setdefault("secretary", self.thandi)
        m = services.new_meeting(meeting_type=mtype, node=self.company, title=kw.pop("title", "EXCO – March 2027"),
                                 start=start or timezone.now() + timedelta(days=10), slot_minutes=60,
                                 user=self.admin, **kw)
        return m

    def sent(self, m=None, **kw):
        m = m or self.meeting(**kw)
        services.submit(m, self.admin, self.tenant)
        m.refresh_from_db()
        return m

    def started(self, m=None, everyone="present"):
        m = m or self.sent()
        services.open_room(m)
        services.start(m)
        if m.recording_on:
            services.give_notice(m)
        for a in m.attendees.all():
            services.set_attendance(m, a, everyone)
        services.roll_call_complete(m)
        m.refresh_from_db()
        return m


class TypeTests(Base):
    def test_new_company_gets_default_types(self):
        names = set(MeetingType.objects.filter(company=self.company).values_list("name", flat=True))
        self.assertEqual(names, {"Board", "Shareholders", "EXCO", "Management", "Project"})
        self.assertEqual(self.board_type.default_group, self.board)
        self.assertTrue(self.board_type.chair_approves_agenda)
        shareholders = MeetingType.objects.get(company=self.company, name="Shareholders")
        self.assertEqual(shareholders.vote_basis, MeetingType.VOTING_RIGHTS)

    def test_snapshot_takes_company_thresholds_unless_the_type_sets_its_own(self):
        rules.set_value("special_resolution_percent", self.company, "80")
        self.assertEqual(self.board_type.snapshot()["special_percent"], 80)
        self.board_type.special_percent = 90
        self.assertEqual(self.board_type.snapshot()["special_percent"], 90)
        self.assertEqual(self.board_type.snapshot()["ordinary_percent"], 50)  # SA country pack

    def test_a_sent_meeting_keeps_its_rules_when_the_type_changes(self):
        m = self.sent()
        self.exco_type.quorum_value = 99
        self.exco_type.save()
        m.refresh_from_db()
        self.assertEqual(m.rule("quorum_value"), 51)


class SetUpTests(Base):
    def test_new_meeting_has_fixed_points_group_and_role_holders(self):
        m = self.meeting(self.board_type)
        self.assertEqual([i.title for i in m.agenda_items.all()], ["Financial Report", "Compliance Update"])
        att = {a.person: a for a in m.attendees.all()}
        self.assertTrue(att[self.pieter].key)            # board member: key attendee
        self.assertEqual(att[self.thandi].reason, "Member of Board")
        self.assertEqual(m.booked_minutes, 55)            # 60-minute slot less the 5-minute gap
        self.assertTrue(m.recording_on)

    def test_gap_comes_from_the_company_rule(self):
        rules.set_value("meeting_setup_buffer_minutes", self.company, "10")
        self.assertEqual(services.booked_minutes(60, self.company), 50)

    def test_type_of_another_company_is_refused(self):
        other = create_company("Other Co")
        with self.assertRaises(ValidationError):
            services.new_meeting(meeting_type=MeetingType.objects.get(company=other, name="EXCO"),
                                 node=self.company, title="x", start=timezone.now() + timedelta(days=1),
                                 slot_minutes=60)

    def test_clash_with_shared_attendees(self):
        start = timezone.now() + timedelta(days=3)
        a = self.meeting(start=start)
        b = self.meeting(start=start + timedelta(minutes=30), title="Other")
        self.assertEqual(services.clashes(b)[0][0], a)
        c = self.meeting(start=start + timedelta(minutes=90), title="Back to back")  # the gap keeps them apart
        self.assertEqual(services.clashes(c), [])


class AgendaTests(Base):
    def test_numbering_and_levels(self):
        m = self.meeting(self.board_type)
        fixed = list(m.agenda_items.all())
        rows = [{"id": fixed[0].pk, "title": "Financial Report", "level": 1},
                {"title": "Management Accounts", "level": 2},
                {"title": "Debtors over 90 Days", "level": 3},
                {"title": "Too deep", "level": 3},
                {"title": "Skips a level", "level": 1},
                {"title": "Jumps", "level": 3},
                {"id": fixed[1].pk, "title": "Compliance Update", "level": 1}]
        services.save_agenda(m, rows, {})
        numbered = [(it.no, it.title) for it in services.tree(m, AgendaItem.AGENDA)]
        self.assertEqual(numbered, [("1", "Financial Report"), ("1.1", "Management Accounts"),
                                    ("1.1.1", "Debtors over 90 Days"), ("1.1.2", "Too deep"),
                                    ("2", "Skips a level"), ("2.1", "Jumps"), ("3", "Compliance Update")])

    def test_fixed_points_stay(self):
        m = self.meeting(self.board_type)
        with self.assertRaises(ValidationError):
            services.save_agenda(m, [{"title": "Only this", "level": 1}], {})

    def test_change_after_sending_needs_an_update_with_what_changed(self):
        m = self.sent()
        rows = [{"id": it.pk, "title": it.title, "level": 1} for it in services.tree(m, AgendaItem.AGENDA)]
        services.save_agenda(m, rows + [{"title": "Bank Facility Options", "level": 1}], {})
        m.refresh_from_db()
        self.assertTrue(m.agenda_changed)
        mail.outbox = []
        v = services.send(m, self.admin, self.tenant)
        self.assertEqual(v.number, 2)
        self.assertIn("Added to Agenda: 2 Bank Facility Options.", v.changes)
        self.assertIn("Agenda updated", mail.outbox[0].subject)
        self.assertEqual(AgendaVersion.objects.filter(meeting=m).count(), 2)


class SendingTests(Base):
    def test_finalise_without_approval_sends_version_one_with_calendar_invite(self):
        m = self.meeting()
        self.assertEqual(services.submit(m, self.admin, self.tenant), "sent")
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.SENT)
        self.assertEqual(m.rules["quorum_value"], 51)
        self.assertEqual(m.agenda_versions.get().number, 1)
        to = {e.to[0] for e in mail.outbox}
        self.assertEqual(to, {self.me.email, self.thandi.email})
        invite = mail.outbox[0]
        ics = ics_of(invite)[0]
        self.assertIn("METHOD:REQUEST", ics[1])
        self.assertIn(f"UID:meeting-{m.pk}-{self.tenant.schema_name}@", ics[1])
        self.assertIn("/respond/%3Fr%3Daccepted", invite.body)

    def test_finalise_answers_at_once_and_the_emails_go_out_after_commit(self):
        """Finalise and Send only saves; the calendar invite and the emails go out in a thread after the commit."""
        m = self.meeting()
        started = []
        with self.settings(DELIVER_IN_BACKGROUND=True), \
                mock.patch("cadence.services._start_thread", side_effect=lambda mid, acc: started.append(mid)), \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(services.submit(m, self.admin, self.tenant), "sent")
            self.assertEqual(mail.outbox, [])
        self.assertEqual(started, [m.pk])
        v = m.agenda_versions.get()
        self.assertEqual(v.delivery, AgendaVersion.PENDING)
        services.deliver(m.pk, self.tenant)          # what the thread does
        v.refresh_from_db()
        self.assertEqual(v.delivery, AgendaVersion.DONE)
        self.assertIsNotNone(v.delivered)
        self.assertEqual({e.to[0] for e in mail.outbox}, {self.me.email, self.thandi.email})
        services.deliver(m.pk, self.tenant)          # a second run sends nothing twice
        self.assertEqual(len(mail.outbox), 2)

    def test_delivery_waits_while_another_is_sending_and_the_worker_catches_up(self):
        m = self.meeting()
        with self.settings(DELIVER_IN_BACKGROUND=True), mock.patch("cadence.services._start_thread"):
            services.submit(m, self.admin, self.tenant)
        v = m.agenda_versions.get()
        v.delivery = AgendaVersion.SENDING
        v.delivery_started = timezone.now()
        v.save()
        v2 = AgendaVersion.objects.create(meeting=m, number=2, content=v.content, delivery=AgendaVersion.PENDING)
        services.deliver(m.pk, self.tenant)
        v2.refresh_from_db()
        self.assertEqual((v2.delivery, len(mail.outbox)), (AgendaVersion.PENDING, 0))
        # Worker: the stuck one fails after 15 minutes, the waiting one goes out once it is a minute old.
        AgendaVersion.objects.filter(pk=v.pk).update(delivery_started=timezone.now() - timedelta(minutes=16))
        AgendaVersion.objects.filter(pk=v2.pk).update(sent=timezone.now() - timedelta(minutes=2))
        services.deliver_waiting(self.tenant)
        v.refresh_from_db(), v2.refresh_from_db()
        self.assertEqual((v.delivery, v2.delivery), (AgendaVersion.FAILED, AgendaVersion.DONE))
        self.assertTrue(all(e.subject.startswith("Agenda updated") for e in mail.outbox))
        # Send Again puts the failed one back.
        services.send_again(m, self.tenant)
        v.refresh_from_db()
        self.assertEqual(v.delivery, AgendaVersion.DONE)

    def test_cancelled_before_it_went_out_sends_no_invitations(self):
        m = self.meeting()
        with self.settings(DELIVER_IN_BACKGROUND=True), mock.patch("cadence.services._start_thread"):
            services.submit(m, self.admin, self.tenant)
            services.cancel(m, self.admin, "Postponed", self.tenant)
        mail.outbox.clear()
        services.deliver(m.pk, self.tenant)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(m.agenda_versions.get().delivery, AgendaVersion.DONE)

    def test_meeting_page_shows_sending_and_busy_button(self):
        m = self.meeting()
        c = self.web()
        page = c.get(f"/meetings/{m.pk}/").content.decode()
        self.assertIn('data-busy="Sending…"', page)
        with self.settings(DELIVER_IN_BACKGROUND=True), mock.patch("cadence.services._start_thread"):
            c.post(f"/meetings/{m.pk}/finalise/")
        page = c.get(f"/meetings/{m.pk}/").content.decode()
        self.assertIn("Sending the invitations", page)
        self.assertEqual(c.get(f"/meetings/{m.pk}/send-state/").json(), {"busy": True})
        self.back()
        services.deliver(m.pk, self.tenant)
        self.assertEqual(c.get(f"/meetings/{m.pk}/send-state/").json(), {"busy": False})
        self.assertNotIn("Sending the invitations", c.get(f"/meetings/{m.pk}/").content.decode())

    def test_chair_approval(self):
        m = self.meeting(self.board_type, chair=self.thandi)
        self.assertEqual(services.submit(m, self.admin, self.tenant), "awaiting")
        self.assertEqual(mail.outbox[-1].to, [self.thandi.email])
        with self.assertRaises(ValidationError):
            services.approve(m, self.admin, self.tenant)     # Johann is not the chair
        services.send_back(m, self.user2, "Add the bank facility.", self.tenant)
        m.refresh_from_db()
        self.assertEqual((m.status, m.returned_note), (Meeting.DRAFT, "Add the bank facility."))
        services.submit(m, self.admin, self.tenant)
        self.assertEqual(services.approve(m, self.user2, self.tenant), "sent")
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.SENT)

    def test_chair_who_finalises_approves_at_once(self):
        m = self.meeting(self.board_type)  # Johann is the chair
        self.assertEqual(services.submit(m, self.admin, self.tenant), "sent")

    def test_large_meetings_need_a_managers_approval(self):
        rules.set_value("large_meeting_approval_over", self.company, "3")
        m = self.meeting()
        for p in (self.pieter, self.sam):
            Attendee.objects.create(meeting=m, person=p)
        self.assertEqual(services.submit(m, self.user2, self.tenant), "awaiting")
        with self.assertRaises(ValidationError):
            services.approve(m, self.user2, self.tenant)     # not a manager
        self.assertEqual(services.approve(m, self.admin, self.tenant), "sent")   # company admin

    def test_cannot_finalise_with_problems(self):
        m = self.meeting(start=timezone.now() - timedelta(hours=1))
        with self.assertRaises(ValidationError):
            services.submit(m, self.admin, self.tenant)

    def test_reschedule_sends_new_sequence_and_cancel_sends_cancel(self):
        m = self.sent()
        m.start += timedelta(days=1)
        services.reschedule_fields(m)
        m.save()
        mail.outbox = []
        services.details_changed(m, self.admin, self.tenant, moved=True)
        m.refresh_from_db()
        self.assertEqual(m.ics_sequence, 1)
        self.assertIn("SEQUENCE:1", ics_of(mail.outbox[0])[0][1])
        mail.outbox = []
        services.cancel(m, self.admin, "Chair is ill.", self.tenant)
        self.assertIn("METHOD:CANCEL", ics_of(mail.outbox[0])[0][1])


class FakeGraph:
    """Records calls to Microsoft Graph and answers like it."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, *, data=None, form=None, headers=None):
        self.calls.append((method, url, data))
        if "oauth2" in url:
            return {"access_token": "at", "refresh_token": "rt2"}
        if method == "POST" and url.endswith("/me/events"):
            return {"id": "EV1", "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/x"}}
        return {}


class CalendarTests(Base):
    def setUp(self):
        super().setUp()
        self.settings_patch = self.settings(MICROSOFT_CLIENT_ID="cid", MICROSOFT_CLIENT_SECRET="secret")
        self.settings_patch.enable()
        CalendarConnection.objects.create(company=self.company, provider="microsoft", account_email="sec@x.test",
                                          token=calendars.encrypt("rt1"))

    def tearDown(self):
        self.settings_patch.disable()
        super().tearDown()

    def test_teams_meeting_gets_its_link_and_no_ics(self):
        fake = FakeGraph()
        with mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.TEAMS)
        self.assertEqual(m.calendar_event_id, "EV1")
        self.assertTrue(m.online_link.startswith("https://teams.microsoft.com/"))
        body = next(d for meth, url, d in fake.calls if meth == "POST" and url.endswith("/me/events"))
        self.assertTrue(body["isOnlineMeeting"])
        self.assertEqual(body["onlineMeetingProvider"], "teamsForBusiness")
        self.assertFalse([a for e in mail.outbox for a in ics_of(e)])
        conn = CalendarConnection.objects.get()
        self.assertEqual(calendars.decrypt(conn.token), "rt2")   # Microsoft's new refresh token kept

    def test_moving_never_rewrites_the_body(self):
        fake = FakeGraph()
        with mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.TEAMS)
            m.start += timedelta(hours=1)
            m.save()
            services.details_changed(m, self.admin, self.tenant, moved=True)
        patch = next(d for meth, url, d in fake.calls if meth == "PATCH")
        self.assertNotIn("body", patch)
        self.assertIn("start", patch)

    def test_a_calendar_failure_never_stops_the_meeting(self):
        def broken(*a, **k):
            raise calendars.CalendarError("Could not reach graph.microsoft.com")
        with mock.patch.object(calendars, "_http", broken):
            m = self.sent(venue=Meeting.TEAMS)
        self.assertEqual(m.status, Meeting.SENT)
        self.assertIn("Could not reach", m.calendar_error)
        self.assertTrue([a for e in mail.outbox for a in ics_of(e)])

    def test_zoho_meeting_gets_the_attendee_join_link_and_keeps_it_when_moved(self):
        CalendarConnection.objects.create(company=self.company, provider="zoho", account_email="sec@x.test",
                                          token=calendars.encrypt("zrt"), accounts_server="https://accounts.zoho.eu")
        calls = []
        event = {"uid": "U1", "etag": 7, "conference": "zmeeting", "description": "Agenda in the app",
                 "conference_data": {"meetingdata": {"meeting_id": "1074329242", "status": "needsAction",
                                     "meeting_link": "https://meeting.zoho.eu/meeting/meeting-start?key=1074329242",
                                     "join_url": "https://meet.zoho.eu/kq3x-abc-def"}}}

        def fake(method, url, *, data=None, form=None, headers=None):
            calls.append((method, url))
            if "oauth" in url:
                return {"access_token": "at"}
            if url.endswith("/calendars"):
                return {"calendars": [{"uid": "CAL", "isdefault": True}]}
            return {"events": [event]}

        with self.settings(ZOHO_CLIENT_ID="z", ZOHO_CLIENT_SECRET="s"), mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.ZOHO)
            self.assertEqual(m.online_link, "https://meet.zoho.eu/kq3x-abc-def")
            self.assertEqual(m.online_host_link, "https://meeting.zoho.eu/meeting/meeting-start?key=1074329242")
            self.assertEqual(m.calendar_event_id, "CAL/U1")
            m.start += timedelta(hours=1)
            m.save()
            services.details_changed(m, self.admin, self.tenant, moved=True)
        put = next(url for meth, url in calls if meth == "PUT")
        sent = json.loads(urllib.parse.unquote(put.split("eventdata=")[1]))
        self.assertEqual(sent["conference"], "zmeeting")        # a PUT without it would drop the Zoho Meeting
        self.assertEqual(sent["description"], "Agenda in the app")
        self.assertEqual(sent["etag"], "7")
        self.assertTrue(put.startswith("https://calendar.zoho.eu/"))

    def test_zoho_join_link_from_the_meeting_when_the_event_lacks_it(self):
        CalendarConnection.objects.create(company=self.company, provider="zoho", token=calendars.encrypt("zrt"),
                                          accounts_server="https://accounts.zoho.com")
        start = "https://meeting.zoho.com/meeting/meeting-start?key=1074329242"

        def fake(method, url, *, data=None, form=None, headers=None):
            if "oauth" in url:
                return {"access_token": "at"}
            if url.endswith("/calendars"):
                return {"calendars": [{"uid": "CAL"}]}
            if url.endswith("/user.json"):
                return {"userDetails": {"zsoid": 555, "primaryEmail": "sec@x.test"}}
            if url == "https://meeting.zoho.com/api/v2/555/sessions/1074329242.json":
                return {"session": {"joinLink": "https://meet.zoho.com/lgwa-bbv-brf", "startLink": start}}
            return {"events": [{"uid": "U1", "etag": 1, "conference_data": {"meetingdata": {
                "meeting_id": "1074329242", "meeting_link": start}}}]}

        with self.settings(ZOHO_CLIENT_ID="z", ZOHO_CLIENT_SECRET="s"), mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.HYBRID_ZOHO, location="Board room")
        self.assertEqual(m.online_link, "https://meet.zoho.com/lgwa-bbv-brf")
        self.assertEqual(m.online_host_link, start)
        # a short link anywhere in the event is used as is
        self.assertEqual(calendars.Zoho.links({"x": [{"y": "Join: https://meet.zoho.eu/abcd-efg-hij now"}]})[0],
                         "https://meet.zoho.eu/abcd-efg-hij")

    def test_teams_replies_count_as_responses_and_the_latest_answer_wins(self):
        fake = FakeGraph()
        with mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.TEAMS)
        Attendee.objects.get_or_create(meeting=m, person=self.pieter)
        board = {a.person.email: a for a in m.attendees.select_related("person")}
        self.assertIn(self.thandi.email, board)
        # Pieter answered in the app this morning; Thandi accepts in Outlook, Pieter declines there later
        services.respond(board[self.pieter.email], Attendee.ACCEPTED)
        later = (timezone.now() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.0000000")
        answers = {"attendees": [
            {"emailAddress": {"address": "Thandi@Simpology.test"},
             "status": {"response": "accepted", "time": "0001-01-01T00:00:00Z"}},
            {"emailAddress": {"address": self.pieter.email}, "status": {"response": "declined", "time": later}},
            {"emailAddress": {"address": self.me.email}, "status": {"response": "organizer"}},
            {"emailAddress": {"address": "nobody@x.test"}, "status": {"response": "accepted"}}]}

        def graph(method, url, **kw):
            if "oauth2" in url:
                return {"access_token": "at"}
            self.assertEqual(method, "GET")
            self.assertIn("/me/events/EV1?$select=attendees", url)
            return answers
        with mock.patch.object(calendars, "_http", graph):
            self.assertEqual(services.sync_replies_due(), 2)
            self.assertEqual(services.sync_replies_due(), 0)          # checked a moment ago: not again yet
            thandi = m.attendees.get(person=self.thandi)
            self.assertEqual((thandi.response, thandi.response_via), (Attendee.ACCEPTED, Attendee.CALENDAR))
            self.assertEqual(m.attendees.get(person=self.pieter).response, Attendee.DECLINED)
            self.assertEqual(m.attendees.get(person=self.me).response, Attendee.PENDING)   # organiser row skipped
            # Thandi then sends an apology in the app: the unchanged calendar answer doesn't undo it
            services.respond(thandi, Attendee.DECLINED, "Away")
            self.assertEqual(services.sync_replies_due(force=True), 0)
            thandi.refresh_from_db()
            self.assertEqual((thandi.response, thandi.response_via), (Attendee.DECLINED, Attendee.APP))
            # ...until she changes it in the calendar
            answers["attendees"][0]["status"] = {"response": "tentativelyAccepted",
                                                 "time": later}
            self.assertEqual(services.sync_replies_due(force=True), 1)
            self.assertEqual(m.attendees.get(person=self.thandi).response, Attendee.TENTATIVE)
            page = self.web().get(f"/meetings/{m.pk}/?tab=people").content.decode()
            self.assertIn("by calendar", page)
            self.assertIn("Check Calendar Replies", page)

    def test_an_older_calendar_reply_does_not_override_a_newer_app_answer(self):
        with mock.patch.object(calendars, "_http", FakeGraph()):
            m = self.sent(venue=Meeting.TEAMS)
        a = m.attendees.get(person=self.thandi)
        services.respond(a, Attendee.DECLINED)
        earlier = (timezone.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        answer = {"attendees": [{"emailAddress": {"address": self.thandi.email},
                                 "status": {"response": "accepted", "time": earlier}}]}
        with mock.patch.object(calendars, "_http", lambda meth, url, **kw: {"access_token": "at"} if "oauth2" in url
                               else answer):
            self.assertEqual(services.sync_replies(m), 0)
        a.refresh_from_db()
        self.assertEqual((a.response, a.calendar_response), (Attendee.DECLINED, Attendee.ACCEPTED))

    def test_zoho_replies_count_and_a_calendar_failure_is_only_logged(self):
        CalendarConnection.objects.create(company=self.company, provider="zoho", token=calendars.encrypt("zrt"),
                                          accounts_server="https://accounts.zoho.eu")
        event = {"uid": "U1", "etag": 1, "organizer": self.me.email, "attendees": [
            {"email": self.me.email, "status": "ACCEPTED"},
            {"email": self.thandi.email, "status": "DECLINED"},
            {"email": self.pieter.email, "status": "NEEDS-ACTION"}]}
        broken = {"on": False}

        def fake(method, url, *, data=None, form=None, headers=None):
            if broken["on"]:
                raise calendars.CalendarError("Could not reach calendar.zoho.eu")
            if "oauth" in url:
                return {"access_token": "at"}
            if url.endswith("/calendars"):
                return {"calendars": [{"uid": "CAL", "isdefault": True}]}
            return {"events": [event]}

        with self.settings(ZOHO_CLIENT_ID="z", ZOHO_CLIENT_SECRET="s"), mock.patch.object(calendars, "_http", fake):
            m = self.sent(venue=Meeting.ZOHO)
            Attendee.objects.get_or_create(meeting=m, person=self.pieter)
            self.assertEqual(services.sync_replies(m), 1)
            self.assertEqual(m.attendees.get(person=self.thandi).response, Attendee.DECLINED)
            self.assertEqual(m.attendees.get(person=self.me).response, Attendee.PENDING)   # the organiser
            self.assertEqual(m.attendees.get(person=self.pieter).calendar_response, Attendee.PENDING)
            broken["on"] = True
            self.assertEqual(services.sync_replies(m), 0)
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.SENT)
        self.assertIsNotNone(m.replies_checked)

    def test_no_replies_are_read_without_an_event_or_after_the_meeting(self):
        with mock.patch.object(calendars, "_http", FakeGraph()):
            m = self.sent(venue=Meeting.TEAMS)
        Meeting.objects.filter(pk=m.pk).update(status=Meeting.CLOSED)

        def never(*a, **k):
            raise calendars.CalendarError("no call expected")
        with mock.patch.object(calendars, "_http", never):
            no_event = self.sent()                       # the invite failed: an .ics went out, no event
            self.assertEqual(no_event.calendar_event_id, "")
        with mock.patch.object(calendars, "_http", mock.Mock(side_effect=AssertionError("no call expected"))):
            self.assertEqual(services.sync_replies_due(force=True), 0)
            self.assertEqual(services.sync_replies(no_event), 0)

    def test_start_zoho_meeting_goes_through_sign_in_and_short_links_are_found(self):
        m = Meeting(online_host_link="https://meeting.zoho.eu/meeting/meeting-start?key=1032560176")
        self.assertEqual(m.host_start_url, "https://accounts.zoho.eu/signin?servicename=ZohoMeeting&serviceurl="
                         "https%3A%2F%2Fmeeting.zoho.eu%2Fmeeting%2Fmeeting-start%3Fkey%3D1032560176")
        self.assertEqual(Meeting().host_start_url, "")
        found = calendars.Zoho.links({"a": "https://meeting.zoho.com/meeting/meeting-start?key=1",
                                      "b": "Join https://meeting.zoho.com/fbpg-wej-yka"})[0]
        self.assertEqual(found, "https://meeting.zoho.com/fbpg-wej-yka")

    def test_one_start_button_opens_the_call_for_whoever_runs_the_meeting(self):
        m = self.sent(venue=Meeting.TEAMS)      # FakeGraph not needed: a failed invite still sends the meeting
        Meeting.objects.filter(pk=m.pk).update(
            venue=Meeting.ZOHO, online_link="https://meet.zoho.com/lgwa-bbv-brf",
            online_host_link="https://meeting.zoho.com/meeting/meeting-start?key=1032560176")
        c = self.web()
        page = c.get(f"/meetings/{m.pk}/").content.decode()
        self.assertNotIn("Join Zoho Meeting", page)            # the runner goes through the room
        self.assertNotIn("Start Zoho Meeting", page)
        self.back()
        services.open_room(Meeting.objects.get(pk=m.pk))
        room = c.get(f"/meetings/{m.pk}/room/?in=1").content.decode()
        self.assertEqual(room.count('<button class="btn lg">Meeting Starts Now</button>'), 1)
        self.assertNotIn("Launch the Call", room)
        self.assertIn("accounts.zoho.com/signin", room)       # Meeting Starts Now opens the call as host
        self.assertIn("window.open(", room)

    def test_zoho_host_comes_from_the_sign_in_server(self):
        self.assertEqual(calendars._zoho_host("https://accounts.zoho.eu"), "zoho.eu")
        with self.assertRaises(calendars.CalendarError):
            calendars._zoho_host("https://evil.example.com")


class TablingTests(Base):
    def test_tabled_point_accepted_onto_the_agenda(self):
        m = self.sent()
        point = services.table_point(m, self.thandi, "Fleet replacement plan", minutes=10)
        services.decide_point(point, TabledPoint.ACCEPTED)
        m.refresh_from_db()
        self.assertTrue(m.agenda_changed)
        self.assertEqual(point.agenda_item.source, AgendaItem.TABLED)
        with self.assertRaises(ValidationError):
            services.decide_point(services.table_point(m, self.thandi, "x"), TabledPoint.DECLINED)  # needs reason

    def test_tabling_closes_before_the_meeting(self):
        m = self.sent(start=timezone.now() + timedelta(hours=10))
        with self.assertRaises(ValidationError):
            services.table_point(m, self.thandi, "Too late")

    def test_tabled_risk_must_be_reviewed_before_close(self):
        m = self.sent()
        risk = services.table_item(m, self.thandi, Item.RISK, "Bank may ask for suretyships")
        m = self.started(m)
        services.confirm_purpose(m)
        self.assertEqual(services.close_problems(m)[0][1], ["review by the meeting"])
        services.save_item(m, item=risk, title=risk.title, responsible=self.pieter,
                           due_date=timezone.localdate() + timedelta(days=30), probability=3, impact=4)
        risk.refresh_from_db()
        self.assertEqual(risk.status, Item.OPEN)
        self.assertEqual(risk.rating["score"], 12)
        self.assertEqual(services.close_problems(m), [])


class RoomTests(Base):
    def test_gates_in_order(self):
        m = self.sent()
        services.open_room(m)
        services.start(m)
        first = m.agenda_items.first()
        self.assertFalse(services.unlocked(m, f"item:{first.pk}"))
        self.assertTrue(services.unlocked(m, "notice"))
        self.assertFalse(services.unlocked(m, "roll"))
        services.give_notice(m)
        with self.assertRaises(ValidationError):
            services.roll_call_complete(m)               # nobody has a status yet
        for a in m.attendees.all():
            services.set_attendance(m, a, Attendee.PRESENT)
        services.roll_call_complete(m)
        self.assertFalse(services.unlocked(m, f"item:{first.pk}"))
        services.confirm_purpose(m)
        self.assertTrue(services.unlocked(m, f"item:{first.pk}"))

    def test_no_notice_step_without_recording(self):
        m = self.sent(recording_on=False)
        self.assertEqual(services.opening_steps(m), ["roll", "purpose"])

    def test_apologies_from_declined_invitations(self):
        m = self.sent()
        services.respond(m.attendees.get(person=self.thandi), Attendee.DECLINED, "Overseas")
        services.open_room(m)
        services.start(m)
        self.assertEqual(m.attendees.get(person=self.thandi).attendance, Attendee.APOLOGY)

    def test_quorum_rules(self):
        m = self.sent(self.meeting(self.board_type))         # 3 of the key attendees present needed
        m = self.started(m, everyone=Attendee.ABSENT)
        q = services.quorum(m)
        self.assertEqual((q["present"], q["of"], q["need"], q["ok"]), (0, 3, 3, False))
        self.assertTrue(m.inquorate)
        with self.assertRaises(ValidationError):
            services.confirm_purpose(m)                       # Board adjourns when not quorate
        for p in (self.me, self.thandi, self.pieter):
            services.arrived(m, m.attendees.get(person=p))
        m.refresh_from_db()
        self.assertFalse(m.inquorate)
        services.confirm_purpose(m)

    def test_discussion_only_blocks_decisions(self):
        m = self.sent()
        for p in (self.pieter, self.sam):
            Attendee.objects.create(meeting=m, person=p, key=True)
        m.attendees.update(key=True)
        m = self.started(m, everyone=Attendee.ABSENT)
        services.set_attendance(m, m.attendees.get(person=self.me), Attendee.PRESENT)
        m.refresh_from_db()
        self.assertTrue(m.inquorate)
        services.confirm_purpose(m)                           # EXCO: discussion only
        with self.assertRaises(ValidationError):
            services.save_item(m, kind=Item.DECISION, title="Buy", probability=1, impact=1)
        services.save_item(m, kind=Item.ISSUE, title="Printer broken", responsible=self.me, probability=1,
                           impact=1)

    def test_late_is_in_steps_of_five_minutes(self):
        m = self.started()
        a = m.attendees.first()
        with self.assertRaises(ValidationError):
            services.set_attendance(m, a, Attendee.LATE, 7)
        services.set_attendance(m, a, Attendee.LATE, 10)
        a.refresh_from_db()
        self.assertEqual(a.minutes_late, 10)
        Meeting.objects.filter(pk=m.pk).update(actual_start=timezone.now() - timedelta(minutes=12))
        m.refresh_from_db()
        b = m.attendees.exclude(pk=a.pk).first()
        services.set_attendance(m, b, Attendee.ABSENT)
        services.arrived(m, b)
        b.refresh_from_db()
        self.assertEqual((b.attendance, b.minutes_late), (Attendee.LATE, 15))

    def test_close_check_and_cost_from_actual_time(self):
        m = self.started()
        services.confirm_purpose(m)
        point = m.agenda_items.first()
        action = services.save_item(m, kind=Item.ACTION, agenda_item=point, title="Get three quotes",
                                    user=self.admin, request_account=self.tenant)
        self.assertEqual(services.close_problems(m)[0][1], ["responsible person", "target date", "impact rating"])
        with self.assertRaises(ValidationError):
            services.close(m)
        services.defer_item(m, action)                        # deferred items are left out
        self.assertEqual(services.close_problems(m), [])
        services.defer_item(m, action, False)
        mail.outbox = []
        services.save_item(m, item=action, title=action.title, responsible=self.thandi,
                           due_date=timezone.localdate() + timedelta(days=14), probability=2, impact=3,
                           request_account=self.tenant)
        self.assertEqual(mail.outbox[0].to, [self.thandi.email])   # owner told at once
        self.assertIn(action.code, mail.outbox[0].subject)
        start = timezone.now() - timedelta(minutes=60)
        Meeting.objects.filter(pk=m.pk).update(actual_start=start)
        m.attendees.filter(person=self.thandi).update(attendance=Attendee.LATE, minutes_late=30)
        m.refresh_from_db()
        services.close(m)
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.CLOSED)
        self.assertEqual(m.man_minutes, 60 + 30)
        self.assertEqual(m.cost, Decimal("750.00"))           # 1 h x R600 + 0.5 h x R300

    def test_left_early_counts_until_they_left(self):
        m = self.started()
        services.confirm_purpose(m)
        Meeting.objects.filter(pk=m.pk).update(actual_start=timezone.now() - timedelta(minutes=40))
        m.refresh_from_db()
        a = m.attendees.get(person=self.thandi)
        services.left(m, a)
        a.left_at = timezone.now() - timedelta(minutes=20)
        a.save()
        services.close(m)
        a.refresh_from_db()
        self.assertEqual(a.attended_minutes, 20)


class CarryOverTests(Base):
    def run_first(self):
        m = self.started()
        services.confirm_purpose(m)
        point = m.agenda_items.first()
        self.open_action = services.save_item(
            m, kind=Item.ACTION, agenda_item=point, title="Renew the lease", responsible=self.me,
            due_date=timezone.localdate() + timedelta(days=60), probability=2, impact=2)
        self.done_action = services.save_item(
            m, kind=Item.ACTION, agenda_item=point, title="File annual return", responsible=self.thandi,
            due_date=timezone.localdate() + timedelta(days=5), probability=1, impact=2)
        general = services.raise_general(m, "Year-end function")
        services.defer_point(m, general)
        nxt = services.schedule_next(m, m.start + timedelta(days=30), self.admin, self.tenant)
        services.close(m)
        return m, nxt

    def test_next_meeting_copies_people_and_carries_open_items(self):
        m, nxt = self.run_first()
        self.assertEqual(nxt.series, m.series)
        self.assertEqual(set(nxt.attendees.values_list("person", flat=True)),
                         set(m.attendees.values_list("person", flat=True)))
        services.update_item(self.done_action, self.thandi, status=Item.DONE)
        nxt.start = timezone.now() + timedelta(days=30)
        nxt.save()
        services.submit(nxt, self.admin, self.tenant)
        matters = services.tree(nxt, AgendaItem.MATTERS)
        self.assertEqual([it.title for it in matters], ["Performance Against Plan"])
        carried = list(services.open_carried_items(nxt))
        self.assertEqual(carried, [self.open_action])
        self.assertEqual(services.carried_for(matters[0], carried), [self.open_action])
        self.assertEqual(list(services.closed_since(nxt)), [self.done_action])
        self.assertIn("Year-end function", [it.title for it in nxt.agenda_items.filter(section="agenda")])

    def test_next_meeting_title_follows_the_month(self):
        m = self.meeting(title="Board Meeting – December 2026")
        self.assertEqual(services.next_title(m, m.start.replace(year=2027, month=3)), "Board Meeting – March 2027")


class AccessTests(Base):
    def test_only_invited_people_and_managers_see_a_meeting(self):
        m = self.meeting()
        c = self.web(self.outsider_login)
        self.assertEqual(c.get(f"/meetings/{m.pk}/").status_code, 403)
        self.assertNotContains(c.get("/meetings/"), m.title)
        self.back()
        RoleAssignment.objects.create(person=self.sam, node=self.company, role=RoleAssignment.MANAGER)
        c = self.web(self.outsider_login)
        self.assertEqual(c.get(f"/meetings/{m.pk}/").status_code, 200)
        # seeing is not running
        self.assertEqual(c.post(f"/meetings/{m.pk}/finalise/").status_code, 403)

    def test_meeting_users_cannot_change_meeting_types(self):
        c = self.web(self.user2)
        self.assertEqual(c.get("/admin/meeting-types/").status_code, 200)
        self.assertEqual(c.post(f"/admin/meeting-types/{self.board_type.pk}/", {"name": "X"}).status_code, 403)
        self.assertEqual(c.get("/admin/integrations/").status_code, 403)

    def test_accounts_stay_separate(self):
        m = self.meeting()
        with schema_context("public"):
            other = get_tenant_model()(schema_name="cad_sep", name="Separate")
            other.save()
        with tenant_context(other):
            self.assertFalse(Meeting.objects.filter(title=m.title).exists())
            self.assertFalse(MeetingType.objects.exists())
        connection.set_schema_to_public()
        with connection.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS cad_sep CASCADE")
        with schema_context("public"):
            other.delete()


class ScreenTests(Base):
    def test_full_flow_through_the_screens(self):
        c = self.web()
        self.assertEqual(c.get("/meetings/new/").status_code, 200)
        start = timezone.localtime() + timedelta(days=5)
        r = c.post("/meetings/new/", {
            "meeting_type": self.exco_type.pk, "node": self.company.pk, "title": "EXCO – Test",
            "purpose": "Run the business.", "objectives": "One\nTwo", "date": start.date().isoformat(),
            "time": "09:00", "slot_minutes": 60, "recurrence": "monthly", "venue": "room", "location": "Boardroom",
            "recording_on": "on", "owner": self.me.pk, "organiser": self.me.pk, "chair": self.me.pk,
            "secretary": self.thandi.pk})
        self.assertEqual(r.status_code, 302, r.content[:3000])
        self.back()
        m = Meeting.objects.get(title="EXCO – Test")
        fixed = m.agenda_items.get()
        c = self.web()
        for tab in ("agenda", "people", "tabled", "register", "versions"):
            self.assertEqual(c.get(f"/meetings/{m.pk}/?tab={tab}").status_code, 200, tab)
        rows = [{"id": fixed.pk, "title": fixed.title, "level": 1, "presenter": self.thandi.pk, "minutes": 10,
                 "kind": "information"}, {"title": "Strategy 2027", "level": 1, "minutes": 20},
                {"title": "Funding", "level": 2, "minutes": 10, "kind": "decision"}]
        c.post(f"/meetings/{m.pk}/agenda/", {"rows": json.dumps(rows)})
        c.post(f"/meetings/{m.pk}/attendees/add/", {"person": self.pieter.pk, "reason": "Finance"})
        r = c.post(f"/meetings/{m.pk}/finalise/")
        self.back()
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.SENT)
        self.assertEqual(m.agenda_items.filter(section="agenda").count(), 3)
        c = self.web(self.user2)
        self.assertEqual(c.get(f"/meetings/{m.pk}/respond/?r=accepted").status_code, 200)
        c.post(f"/meetings/{m.pk}/respond/", {"response": "accepted"})
        c = self.web()
        self.assertEqual(c.get("/meetings/?view=cal").status_code, 200)
        self.assertEqual(c.get("/meetings/").status_code, 200)
        self.assertEqual(c.get(f"/meetings/{m.pk}/versions/1/").status_code, 200)
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/").status_code, 200)
        act = f"/meetings/{m.pk}/room/act/"
        c.post(act, {"act": "open"})
        c.post(act, {"act": "start"})
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/").status_code, 200)
        c.post(act, {"act": "notice"})
        self.back()
        atts = list(m.attendees.all())
        c = self.web()
        for a in atts:
            c.post(act, {"act": "roll", "attendee": a.pk, "status": "present"})
        c.post(act, {"act": "roll", "attendee": atts[0].pk, "status": "late", "late": "10"})
        c.post(act, {"act": "roll_done"})
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/?at=purpose").status_code, 200)
        c.post(act, {"act": "purpose"})
        self.back()
        point = services.tree(m, AgendaItem.AGENDA)[1]
        c = self.web()
        key = f"item:{point.pk}"
        r = c.post(act, {"act": "notes", "item": point.pk, "notes": "Discussed."}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.json()["ok"], True)
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/?at={key}&capture=action").status_code, 200)
        c.post(act, {"act": "item", "kind": "action", "agenda_item": point.pk, "title": "Draft the strategy",
                     "responsible": self.thandi.pk, "due_date": (start.date() + timedelta(days=20)).isoformat(),
                     "probability": "2", "impact": "3", "at": key})
        c.post(act, {"act": "general", "title": "Year-end function"})
        for k in ("next", "close", key):
            self.assertEqual(c.get(f"/meetings/{m.pk}/room/?at={k}").status_code, 200, k)
        self.assertEqual(c.get(f"/meetings/{m.pk}/room/state/").json()["status"], "in_progress")
        c.post(act, {"act": "no_next", "reason": "no follow-up needed"})
        c.post(act, {"act": "close"})
        self.back()
        m.refresh_from_db()
        self.assertEqual(m.status, Meeting.CLOSED)
        item = Item.objects.get(title="Draft the strategy")
        self.assertEqual(item.rating["score"], 6)
        c = self.web()
        self.assertContains(c.get(f"/meetings/{m.pk}/room/"), "Meeting Closed")
        self.assertContains(c.get("/meetings/items/?show=all"), "Draft the strategy")
        self.assertEqual(c.get(f"/meetings/items/{item.pk}/").status_code, 200)
        c = self.web(self.user2)
        r = c.post(f"/meetings/items/{item.pk}/", {"status": "done", "progress": "Sent to the board."})
        self.assertEqual(r.status_code, 302)
        self.back()
        item.refresh_from_db()
        self.assertEqual(item.status, Item.DONE)
        self.assertIsNotNone(item.closed_at)

    def test_admin_screens(self):
        c = self.web()
        self.assertContains(c.get("/admin/meeting-types/"), "Board")
        self.assertEqual(c.get(f"/admin/meeting-types/{self.board_type.pk}/").status_code, 200)
        self.assertEqual(c.get("/admin/meeting-types/add/").status_code, 200)
        self.assertContains(c.get("/admin/integrations/"), "Microsoft 365")
        r = c.post("/admin/meeting-types/add/", {
            "name": "Steering", "body": "other", "active": "on", "default_minutes": 60, "quorum_basis": "count",
            "quorum_value": 2, "quorum_of": "all", "inquorate_rule": "discussion", "vote_basis": "per_person",
            "notify_over": 10, "review_days": 3, "tabling_cutoff_hours": 24, "fixed_points_text": "Progress\nRisks",
            "record_default": "on"})
        self.assertEqual(r.status_code, 302)
        self.back()
        self.assertEqual(MeetingType.objects.get(name="Steering").fixed_points, ["Progress", "Risks"])

    def test_home_shows_what_waits_on_me(self):
        m = self.meeting(self.board_type, chair=self.thandi)
        services.submit(m, self.admin, self.tenant)
        c = self.web(self.user2)
        self.assertContains(c.get("/"), "Approve the agenda")
