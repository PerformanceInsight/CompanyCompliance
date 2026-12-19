"""Cadence Insight: meetings (tables in each account's own schema). Design: "Data model → Cadence Insight".

- MeetingType: the template and rules for a kind of meeting, per company, used at any level of that company.
- MeetingSeries: a run of meetings that follow on from each other (recurring or "next meeting"); open items carry
  over inside a series.
- Meeting: one sitting, with its roles (owner, organiser, chair, secretary), its rules snapshot (copied from the type
  when the agenda is first sent, so later changes to the type affect future meetings only) and the room's state.
- Attendee: invitation and attendance of one person.
- AgendaItem: the meeting's content in three sections (Agenda, General, Matters Arising), sub-items to two levels
  (1, 1.1, 1.1.1). AgendaVersion: what was sent (a frozen copy); a change after sending makes a new version.
- Topic: a subject that lives across a series; agenda items and items point to it, so history follows it.
- Item: one table for actions, risks, issues and decisions, with a home meeting; can be shared with other series.
- TabledPoint: an agenda point someone tabled before the meeting (items they table are Items, status tabled).
- CalendarConnection: a company's Microsoft 365 or Zoho account (encrypted refresh token), for invites and links.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone


class MeetingType(models.Model):
    BOARD, SHAREHOLDERS, OTHER = "board", "shareholders", "other"
    BODIES = [(BOARD, "Board of directors"), (SHAREHOLDERS, "Shareholders"), (OTHER, "Other (management, project...)")]
    COUNT, PERCENT = "count", "percent"
    QUORUM_BASIS = [(COUNT, "A number of people"), (PERCENT, "A percentage")]
    ALL, KEY = "all", "key"
    QUORUM_OF = [(KEY, "Key attendees"), (ALL, "All attendees")]
    ADJOURN, DISCUSSION = "adjourn", "discussion"
    INQUORATE = [(ADJOURN, "The meeting adjourns"), (DISCUSSION, "Discussion only, no decisions")]
    VOTING_RIGHTS, PER_PERSON = "voting_rights", "per_person"
    VOTE_BASIS = [(PER_PERSON, "One vote per person"), (VOTING_RIGHTS, "Voting rights (shares)")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.CASCADE, related_name="meeting_types",
                                limit_choices_to={"level": "company"})
    name = models.CharField(max_length=100)
    body = models.CharField(max_length=20, choices=BODIES, default=OTHER,
                            help_text="Board and shareholders meetings are statutory: their minutes are evidence.")
    active = models.BooleanField(default=True)
    # what a new meeting of this type starts with
    default_minutes = models.PositiveSmallIntegerField("slot (minutes)", default=60)
    default_group = models.ForeignKey("org.PeopleGroup", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="+", verbose_name="invite this group",
                                      help_text="Its members are invited to new meetings of this type.")
    members_are_key = models.BooleanField("group members are key attendees", default=True,
                                          help_text="Key attendees are the people who may take decisions.")
    purpose = models.TextField(blank=True, help_text="Default purpose for new meetings of this type.")
    objectives = models.TextField(blank=True, help_text="Default objectives, one per line.")
    fixed_points = models.JSONField("fixed agenda points", default=list, blank=True,
                                    help_text="Agenda points every meeting of this type starts with.")
    # meeting steps (recording notice, roll call and purpose are always there and must be completed in order)
    previous_minutes_step = models.BooleanField("previous minutes step", default=True,
                                                help_text="Note the previous meeting's minutes as a true record.")
    next_meeting_step = models.BooleanField("next meeting step", default=True,
                                            help_text="Set the next meeting before closing (optional in the room).")
    # rules
    chair_approves_agenda = models.BooleanField(
        "chair approves the agenda", default=False,
        help_text="Off: the organiser sends it straight away. Above the size limit approval is always needed.")
    record_default = models.BooleanField("record and transcribe by default", default=True,
                                         help_text="The organiser can switch it off for one meeting.")
    quorum_basis = models.CharField(max_length=10, choices=QUORUM_BASIS, default=PERCENT)
    quorum_value = models.PositiveSmallIntegerField(default=50, help_text="People, or percent (more than half = 51).")
    quorum_of = models.CharField(max_length=5, choices=QUORUM_OF, default=KEY)
    inquorate_rule = models.CharField("if quorum is not met", max_length=12, choices=INQUORATE, default=DISCUSSION)
    vote_basis = models.CharField("votes counted by", max_length=15, choices=VOTE_BASIS, default=PER_PERSON)
    ordinary_percent = models.PositiveSmallIntegerField("ordinary resolution: more than (%)", null=True, blank=True,
                                                        help_text="Empty = the company rule (country pack).")
    special_percent = models.PositiveSmallIntegerField("special resolution: at least (%)", null=True, blank=True,
                                                       help_text="Empty = the company rule (country pack).")
    notify_over = models.PositiveSmallIntegerField("flag meetings with more attendees than", default=10)
    review_days = models.PositiveSmallIntegerField("minutes review (days)", default=3)
    tabling_cutoff_hours = models.PositiveSmallIntegerField("tabling closes (hours before)", default=48)

    class Meta:
        verbose_name = "meeting type"
        verbose_name_plural = "meeting types"
        ordering = [Lower("name")]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="one_type_name_per_company")]

    def __str__(self):
        return self.name

    def clean(self):
        if self.quorum_basis == self.PERCENT and not 1 <= (self.quorum_value or 0) <= 100:
            raise ValidationError({"quorum_value": "A percentage from 1 to 100."})
        if self.quorum_basis == self.COUNT and not self.quorum_value:
            raise ValidationError({"quorum_value": "At least 1 person."})
        if self.body == self.SHAREHOLDERS and self.vote_basis != self.VOTING_RIGHTS:
            pass  # allowed (decided: a rule of the type), shareholders types only default to voting rights

    def snapshot(self):
        """The rules a meeting keeps (quorum and thresholds give minutes their legal standing)."""
        from org import rules

        ordinary = self.ordinary_percent or rules.value("ordinary_resolution_percent", self.company)
        special = self.special_percent or rules.value("special_resolution_percent", self.company)
        return {
            "type": self.name, "body": self.body, "quorum_basis": self.quorum_basis,
            "quorum_value": self.quorum_value, "quorum_of": self.quorum_of, "inquorate_rule": self.inquorate_rule,
            "vote_basis": self.vote_basis, "ordinary_percent": ordinary, "special_percent": special,
            "chair_approves_agenda": self.chair_approves_agenda, "previous_minutes_step": self.previous_minutes_step,
            "next_meeting_step": self.next_meeting_step, "review_days": self.review_days,
        }

    def quorum_text(self):
        who = "key attendees" if self.quorum_of == self.KEY else "attendees"
        if self.quorum_basis == self.COUNT:
            return f"{self.quorum_value} {who} present"
        return f"{self.quorum_value}% of {who} present"


class MeetingSeries(models.Model):
    NONE, WEEKLY, FORTNIGHTLY, MONTHLY, QUARTERLY, YEARLY = ("none", "weekly", "fortnightly", "monthly",
                                                             "quarterly", "yearly")
    RECURRENCE = [(NONE, "Does not repeat"), (WEEKLY, "Weekly"), (FORTNIGHTLY, "Every two weeks"),
                  (MONTHLY, "Monthly"), (QUARTERLY, "Quarterly"), (YEARLY, "Yearly")]

    meeting_type = models.ForeignKey(MeetingType, on_delete=models.PROTECT, related_name="series")
    node = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="meeting_series",
                             verbose_name="level")
    title = models.CharField(max_length=200)
    recurrence = models.CharField("repeats", max_length=12, choices=RECURRENCE, default=NONE)
    owner = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "meeting series"
        verbose_name_plural = "meeting series"
        ordering = [Lower("title")]

    def __str__(self):
        return self.title

    def next_start(self, after):
        """The next sitting after `after` by the recurrence (None when it doesn't repeat)."""
        from datetime import timedelta

        if self.recurrence == self.WEEKLY:
            return after + timedelta(days=7)
        if self.recurrence == self.FORTNIGHTLY:
            return after + timedelta(days=14)
        months = {self.MONTHLY: 1, self.QUARTERLY: 3, self.YEARLY: 12}.get(self.recurrence)
        if not months:
            return None
        month = after.month - 1 + months
        year, month = after.year + month // 12, month % 12 + 1
        import calendar

        day = min(after.day, calendar.monthrange(year, month)[1])
        return after.replace(year=year, month=month, day=day)


class Meeting(models.Model):
    DRAFT, AWAITING, SENT, ROOM_OPEN, IN_PROGRESS, ADJOURNED, CLOSED, CANCELLED = (
        "draft", "awaiting_approval", "sent", "room_open", "in_progress", "adjourned", "closed", "cancelled")
    STATUSES = [(DRAFT, "Draft"), (AWAITING, "Awaiting approval"), (SENT, "Agenda sent"), (ROOM_OPEN, "Room open"),
                (IN_PROGRESS, "In progress"), (ADJOURNED, "Adjourned"), (CLOSED, "Closed"),
                (CANCELLED, "Cancelled")]
    ROOM, TEAMS, ZOHO, HYBRID_TEAMS, HYBRID_ZOHO, OTHER_LINK = ("room", "teams", "zoho", "hybrid_teams",
                                                               "hybrid_zoho", "link")
    VENUES = [(ROOM, "In the room"), (TEAMS, "Microsoft Teams"), (ZOHO, "Zoho Meeting"),
              (HYBRID_TEAMS, "Hybrid (room + Teams)"), (HYBRID_ZOHO, "Hybrid (room + Zoho Meeting)"),
              (OTHER_LINK, "Other online link (typed in)")]
    ONLINE = {TEAMS, ZOHO, HYBRID_TEAMS, HYBRID_ZOHO, OTHER_LINK}
    PROVIDER_OF_VENUE = {TEAMS: "microsoft", HYBRID_TEAMS: "microsoft", ZOHO: "zoho", HYBRID_ZOHO: "zoho"}

    series = models.ForeignKey(MeetingSeries, on_delete=models.PROTECT, related_name="meetings")
    meeting_type = models.ForeignKey(MeetingType, on_delete=models.PROTECT, related_name="meetings",
                                     verbose_name="type")
    node = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="meetings", verbose_name="level")
    title = models.CharField(max_length=200)
    purpose = models.TextField(blank=True)
    objectives = models.TextField(blank=True, help_text="One per line.")
    start = models.DateTimeField()
    slot_minutes = models.PositiveSmallIntegerField("slot (minutes)", default=60)
    booked_minutes = models.PositiveSmallIntegerField(default=55, editable=False,
                                                      help_text="Slot less the company's gap between meetings.")
    venue = models.CharField(max_length=15, choices=VENUES, default=ROOM)
    location = models.CharField("room or place", max_length=200, blank=True)
    online_link = models.URLField("online meeting link", max_length=1000, blank=True)
    # Zoho Meeting's start link for the host (only the connected Zoho account can use it); Teams needs none
    online_host_link = models.URLField(max_length=1000, blank=True, editable=False)
    calendar_provider = models.CharField(max_length=12, blank=True, editable=False)
    calendar_event_id = models.CharField(max_length=500, blank=True, editable=False)
    calendar_error = models.CharField(max_length=500, blank=True, editable=False)
    ics_sequence = models.PositiveIntegerField(default=0, editable=False)
    replies_checked = models.DateTimeField(null=True, blank=True, editable=False,
                                           help_text="When the calendar's replies were last read.")
    status = models.CharField(max_length=20, choices=STATUSES, default=DRAFT)
    recording_on = models.BooleanField("record and transcribe", default=True)
    # roles
    owner = models.ForeignKey("org.Person", null=True, on_delete=models.SET_NULL, related_name="meetings_owned")
    organiser = models.ForeignKey("org.Person", null=True, on_delete=models.SET_NULL,
                                  related_name="meetings_organised")
    chair = models.ForeignKey("org.Person", null=True, on_delete=models.SET_NULL, related_name="meetings_chaired")
    secretary = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="meetings_minuted")
    # approval and sending
    rules = models.JSONField(default=dict, blank=True, editable=False, help_text="Copy of the type's rules.")
    chair_approved_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                                          related_name="+", editable=False)
    chair_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    size_approved_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name="+", editable=False)
    size_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    returned_note = models.TextField(blank=True, editable=False, help_text="Why the agenda was sent back.")
    agenda_changed = models.BooleanField(default=False, editable=False,
                                         help_text="The agenda changed since the last version was sent.")
    # the room
    room_opened = models.DateTimeField(null=True, blank=True, editable=False)
    actual_start = models.DateTimeField(null=True, blank=True, editable=False)
    actual_end = models.DateTimeField(null=True, blank=True, editable=False)
    notice_given = models.DateTimeField(null=True, blank=True, editable=False)
    roll_call_done = models.DateTimeField(null=True, blank=True, editable=False)
    purpose_confirmed = models.DateTimeField(null=True, blank=True, editable=False)
    previous_minutes_noted = models.DateTimeField(null=True, blank=True, editable=False)
    inquorate = models.BooleanField(default=False, editable=False)
    current = models.CharField(max_length=40, blank=True, editable=False, help_text="What the room shows now.")
    room_stamp = models.PositiveIntegerField(default=0, editable=False, help_text="Changes with every room change.")
    next_meeting = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                     editable=False)
    no_next_reason = models.CharField(max_length=200, blank=True, editable=False)
    adjourned_reason = models.CharField(max_length=300, blank=True, editable=False)
    cancelled_reason = models.CharField(max_length=300, blank=True, editable=False)
    # worked out at close
    man_minutes = models.PositiveIntegerField(null=True, blank=True, editable=False)
    cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name="+", editable=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "meeting"
        verbose_name_plural = "meetings"
        ordering = ["-start"]
        permissions = [("view_all_meetings", "Can see every meeting, also ones they are not invited to")]

    def __str__(self):
        return self.title

    # -- handy facts

    @property
    def end(self):
        from datetime import timedelta

        return self.start + timedelta(minutes=self.booked_minutes)

    @property
    def online(self):
        return self.venue in self.ONLINE

    @property
    def provider(self):
        return self.PROVIDER_OF_VENUE.get(self.venue, "")

    @property
    def host_start_url(self):
        """Start Zoho Meeting goes through Zoho sign-in first: a browser not signed in as the host would otherwise
        land on the guest join page (or hang). Zoho passes a signed-in host straight on to the start link."""
        import urllib.parse

        if not self.online_host_link:
            return ""
        host = urllib.parse.urlsplit(self.online_host_link).netloc          # meeting.zoho.eu
        domain = host.split(".", 1)[1] if host.startswith("meeting.") else "zoho.com"
        return (f"https://accounts.{domain}/signin?" +
                urllib.parse.urlencode({"servicename": "ZohoMeeting", "serviceurl": self.online_host_link}))

    @property
    def editable(self):
        """Set-up details and agenda can still change (before the room opens)."""
        return self.status in (self.DRAFT, self.AWAITING, self.SENT)

    @property
    def live(self):
        return self.status in (self.ROOM_OPEN, self.IN_PROGRESS)

    @property
    def finished(self):
        return self.status in (self.CLOSED, self.ADJOURNED, self.CANCELLED)

    def objective_list(self):
        return [x.strip(" -•\t") for x in self.objectives.splitlines() if x.strip(" -•\t")]

    def rule(self, key):
        if self.rules and key in self.rules:
            return self.rules[key]
        return self.meeting_type.snapshot()[key]

    def people_in_roles(self):
        return [p for p in (self.owner, self.organiser, self.chair, self.secretary) if p]

    def previous(self):
        return (Meeting.objects.filter(series=self.series, start__lt=self.start)
                .exclude(status=self.CANCELLED).exclude(pk=self.pk).order_by("-start").first())

    def bump(self):
        """Tell everyone watching the room that something changed."""
        Meeting.objects.filter(pk=self.pk).update(room_stamp=models.F("room_stamp") + 1)
        self.room_stamp += 1


class Attendee(models.Model):
    PENDING, ACCEPTED, TENTATIVE, DECLINED = "pending", "accepted", "tentative", "declined"
    RESPONSES = [(PENDING, "No response yet"), (ACCEPTED, "Accepted"), (TENTATIVE, "Tentative"),
                 (DECLINED, "Declined: apology")]
    PRESENT, LATE, ABSENT, APOLOGY = "present", "late", "absent", "apology"
    ATTENDANCE = [(PRESENT, "Present"), (LATE, "Late"), (ABSENT, "Absent"), (APOLOGY, "Apology")]

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="attendees")
    person = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="attendances")
    key = models.BooleanField("key attendee", default=False, help_text="May take decisions; counts for quorum.")
    reason = models.CharField("why they are here", max_length=200, blank=True)
    response = models.CharField(max_length=10, choices=RESPONSES, default=PENDING)
    response_note = models.CharField(max_length=300, blank=True)
    responded = models.DateTimeField(null=True, blank=True)
    # the reply last read from the organiser's calendar event (services.sync_replies); a new one there wins
    calendar_response = models.CharField(max_length=10, choices=RESPONSES, blank=True, editable=False)
    APP, CALENDAR = "app", "calendar"
    response_via = models.CharField(max_length=10, choices=[(APP, "In the app"), (CALENDAR, "In the calendar")],
                                    blank=True, editable=False)
    attendance = models.CharField(max_length=10, choices=ATTENDANCE, blank=True)
    minutes_late = models.PositiveSmallIntegerField(default=0)
    left_at = models.DateTimeField(null=True, blank=True, help_text="Left before the close.")
    rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, editable=False,
                               help_text="Cost per hour when the meeting closed (admins only).")
    attended_minutes = models.PositiveIntegerField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "attendee"
        verbose_name_plural = "attendees"
        ordering = ["-key", Lower("person__first_name"), Lower("person__last_name")]
        constraints = [models.UniqueConstraint(fields=["meeting", "person"], name="one_attendance_per_person")]

    def __str__(self):
        return f"{self.person} at {self.meeting}"

    @property
    def here(self):
        """Counts as in the room now (for quorum)."""
        return self.attendance in (self.PRESENT, self.LATE) and self.left_at is None

    @property
    def external(self):
        return self.person.kind == "external"


class Topic(models.Model):
    """A subject that lives across the meetings of a series ("New project funding")."""

    series = models.ForeignKey(MeetingSeries, on_delete=models.CASCADE, related_name="topics")
    title = models.CharField(max_length=200)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "topic"
        verbose_name_plural = "topics"
        ordering = [Lower("title")]

    def __str__(self):
        return self.title


class AgendaItem(models.Model):
    AGENDA, GENERAL, MATTERS = "agenda", "general", "matters"
    SECTIONS = [(AGENDA, "Agenda"), (GENERAL, "General"), (MATTERS, "Matters Arising")]
    INFORMATION, DISCUSSION, DECISION, RESOLUTION = "information", "discussion", "decision", "resolution"
    KINDS = [(INFORMATION, "Information"), (DISCUSSION, "Discussion"), (DECISION, "Decision"),
             (RESOLUTION, "Resolution")]
    FIXED, ADDED, TABLED, RAISED, CARRIED = "fixed", "added", "tabled", "raised", "carried"
    SOURCES = [(FIXED, "Fixed point of the type"), (ADDED, "Added by the organiser"), (TABLED, "Tabled"),
               (RAISED, "Raised on the day"), (CARRIED, "Carried over")]
    MAX_DEPTH = 3  # 1, 1.1, 1.1.1

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="agenda_items")
    section = models.CharField(max_length=10, choices=SECTIONS, default=AGENDA)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="children")
    order = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=250)
    presenter = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    kind = models.CharField(max_length=12, choices=KINDS, default=DISCUSSION)
    source = models.CharField(max_length=10, choices=SOURCES, default=ADDED)
    topic = models.ForeignKey(Topic, null=True, blank=True, on_delete=models.SET_NULL, related_name="agenda_items")
    notes = models.TextField(blank=True, help_text="What was discussed (typed in the room).")
    done = models.BooleanField(default=False)
    deferred = models.BooleanField(default=False, help_text="Moved to the next meeting's agenda.")
    carried_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="carried_to")

    class Meta:
        verbose_name = "agenda item"
        verbose_name_plural = "agenda items"
        ordering = ["meeting", "section", "order", "id"]

    def __str__(self):
        return self.title

    @property
    def depth(self):
        d, p = 1, self.parent
        while p is not None:
            d, p = d + 1, p.parent
        return d


class AgendaVersion(models.Model):
    """One sent agenda. The emails and the calendar invite go out after the page answers (services.deliver), so
    Finalise and Send doesn't keep the organiser waiting; `delivery` says how far that got."""

    PENDING, SENDING, DONE, FAILED = "pending", "sending", "done", "failed"
    DELIVERY = [(PENDING, "Waiting to go out"), (SENDING, "Going out"), (DONE, "Sent"), (FAILED, "Failed")]

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="agenda_versions")
    number = models.PositiveIntegerField()
    content = models.JSONField(default=dict, help_text="The agenda as sent: steps, numbered items, details.")
    changes = models.JSONField(default=list, blank=True, help_text="What changed since the version before.")
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    sent = models.DateTimeField(default=timezone.now)
    moved = models.BooleanField(default=False, help_text="The date, time or length changed with this version.")
    delivery = models.CharField(max_length=10, choices=DELIVERY, default=DONE)
    delivery_started = models.DateTimeField(null=True, blank=True)
    delivered = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "agenda version"
        verbose_name_plural = "agenda versions"
        ordering = ["meeting", "-number"]
        constraints = [models.UniqueConstraint(fields=["meeting", "number"], name="one_agenda_version_number")]

    def __str__(self):
        return f"Agenda of {self.meeting}, version {self.number}"


class Sequence(models.Model):
    """Running numbers (A-001, R-001 ...), one row per name, taken under a row lock."""

    name = models.CharField(max_length=30, unique=True)
    value = models.PositiveIntegerField(default=0)

    @classmethod
    @transaction.atomic
    def take(cls, name):
        row, _ = cls.objects.select_for_update().get_or_create(name=name)
        row.value += 1
        row.save(update_fields=["value"])
        return row.value


class Item(models.Model):
    ACTION, RISK, ISSUE, DECISION = "action", "risk", "issue", "decision"
    KINDS = [(ACTION, "Action"), (RISK, "Risk"), (ISSUE, "Issue"), (DECISION, "Decision")]
    PREFIX = {ACTION: "A", RISK: "R", ISSUE: "I", DECISION: "D"}
    TABLED, OPEN, IN_PROGRESS, DONE, CANT_DO, CLOSED, RECORDED, AWAITING_RESOLUTION, COMPLETED, DISMISSED = (
        "tabled", "open", "in_progress", "done", "cant_do", "closed", "recorded", "awaiting_resolution",
        "completed", "dismissed")
    STATUSES = [(TABLED, "Tabled, not yet rated"), (OPEN, "Open"), (IN_PROGRESS, "In progress"), (DONE, "Done"),
                (CANT_DO, "Can't do"), (CLOSED, "Closed"), (RECORDED, "Recorded"),
                (AWAITING_RESOLUTION, "Awaiting resolution"), (COMPLETED, "Completed"), (DISMISSED, "Dismissed")]
    STATUSES_BY_KIND = {
        ACTION: [OPEN, IN_PROGRESS, DONE, CANT_DO],
        RISK: [OPEN, IN_PROGRESS, CLOSED],
        ISSUE: [OPEN, IN_PROGRESS, CLOSED],
        DECISION: [RECORDED, AWAITING_RESOLUTION, COMPLETED],
    }
    FINISHED = {DONE, CANT_DO, CLOSED, COMPLETED, DISMISSED}

    kind = models.CharField(max_length=10, choices=KINDS)
    number = models.PositiveIntegerField(editable=False)
    home_meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="home_items")
    agenda_item = models.ForeignKey(AgendaItem, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="items", help_text="Where it was captured or tabled.")
    topics = models.ManyToManyField(Topic, blank=True, related_name="items")
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    responsible = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="items", verbose_name="responsible person")
    due_date = models.DateField(null=True, blank=True, help_text="Target date (actions) or review date (risks).")
    rating = models.JSONField(null=True, blank=True, help_text="Impact matrix rating snapshot.")
    status = models.CharField(max_length=20, choices=STATUSES, default=OPEN)
    requires_resolution = models.BooleanField(default=False)
    deferred = models.BooleanField(default=False, help_text="Left for the next meeting; not in the close check.")
    tabled_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    progress = models.TextField("latest update", blank=True)
    closed_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "item"
        verbose_name_plural = "items"
        ordering = ["kind", "number"]
        constraints = [models.UniqueConstraint(fields=["kind", "number"], name="one_number_per_item_kind")]

    def __str__(self):
        return f"{self.code}: {self.title}"

    @property
    def code(self):
        return f"{self.PREFIX[self.kind]}-{self.number:03d}"

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = Sequence.take(f"item-{self.kind}")
        super().save(*args, **kwargs)

    @property
    def is_open(self):
        return self.status not in self.FINISHED

    @property
    def needs_review(self):
        return self.status == self.TABLED

    def missing(self):
        """What still has to be filled in before the meeting may close (empty = complete). Deferred and dismissed
        items are left out; issues need no date; decisions need a rating."""
        if self.deferred or self.status == self.DISMISSED:
            return []
        if self.status == self.TABLED:
            return ["review by the meeting"]
        out = []
        if self.kind in (self.ACTION, self.RISK, self.ISSUE) and not self.responsible_id:
            out.append("responsible person")
        if self.kind == self.ACTION and not self.due_date:
            out.append("target date")
        if self.kind == self.RISK and not self.due_date:
            out.append("review date")
        if not self.rating:
            out.append("impact rating")
        return out

    def status_choices(self):
        return [(s, dict(self.STATUSES)[s]) for s in self.STATUSES_BY_KIND[self.kind]]


class ItemShare(models.Model):
    """An item shown in another series (higher, lower or peer), managed there too: one record."""

    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="shares")
    series = models.ForeignKey(MeetingSeries, on_delete=models.CASCADE, related_name="shared_items")
    shared_by = models.ForeignKey("org.Person", null=True, on_delete=models.SET_NULL, related_name="+")
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "shared item"
        verbose_name_plural = "shared items"
        constraints = [models.UniqueConstraint(fields=["item", "series"], name="share_item_once_per_series")]


class TabledPoint(models.Model):
    """An agenda point tabled before the meeting; the organiser accepts it onto the agenda, moves it to the next
    meeting or declines it (with a reason)."""

    TABLED, ACCEPTED, MOVED, DECLINED = "tabled", "accepted", "moved", "declined"
    STATUSES = [(TABLED, "Tabled"), (ACCEPTED, "Accepted"), (MOVED, "Moved to the next meeting"),
                (DECLINED, "Declined")]

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="tabled_points")
    proposer = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    title = models.CharField(max_length=250)
    details = models.TextField(blank=True)
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=TABLED)
    reason = models.CharField(max_length=300, blank=True)
    agenda_item = models.ForeignKey(AgendaItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "tabled agenda point"
        verbose_name_plural = "tabled agenda points"
        ordering = ["created"]

    def __str__(self):
        return self.title


class CalendarConnection(models.Model):
    """A company's own Microsoft 365 or Zoho account: invites go out from its calendar with the online meeting
    link; Zoho Sign (its own connection, so a company on Microsoft can still sign with Zoho) sends minutes and
    resolutions for signature (cadence/zoho_sign.py). Only the refresh token is kept, encrypted
    (cadence/calendars.py); never a password."""

    MICROSOFT, ZOHO, ZOHO_SIGN = "microsoft", "zoho", "zoho_sign"
    PROVIDERS = [(MICROSOFT, "Microsoft 365"), (ZOHO, "Zoho"), (ZOHO_SIGN, "Zoho Sign")]
    CALENDARS = [(MICROSOFT, "Microsoft 365"), (ZOHO, "Zoho")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.CASCADE, related_name="calendar_connections",
                                limit_choices_to={"level": "company"})
    provider = models.CharField(max_length=10, choices=PROVIDERS)
    account_email = models.CharField(max_length=254, blank=True, help_text="The calendar invites are sent from.")
    token = models.TextField(editable=False, help_text="Encrypted refresh token.")
    accounts_server = models.CharField(max_length=200, blank=True, help_text="Zoho: the data centre's sign-in host.")
    api_domain = models.CharField(max_length=200, blank=True)
    tenant = models.CharField(max_length=100, blank=True, help_text="Microsoft: the tenant id.")
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    connected = models.DateTimeField(auto_now_add=True)
    last_error = models.CharField(max_length=500, blank=True)

    class Meta:
        verbose_name = "calendar connection"
        verbose_name_plural = "calendar connections"
        constraints = [models.UniqueConstraint(fields=["company", "provider"], name="one_connection_per_provider")]

    def __str__(self):
        return f"{self.get_provider_display()} for {self.company}"


class Recording(models.Model):
    """One stretch of a meeting's audio, recorded in the secretary's browser (cadence/recording.py). Stopping and
    starting again makes a new part. The browser uploads numbered 5-second chunks; finishing joins them into one
    file under media/<schema>/recordings/. Each part is transcribed on its own (cadence/transcribe.py) and the
    meeting's transcript puts the parts together. The audio is deleted after the company's retention period; the
    transcript stays."""

    RECORDING, SAVED, DELETED = "recording", "saved", "deleted"
    STATUSES = [(RECORDING, "Recording"), (SAVED, "Saved"), (DELETED, "Deleted (retention period over)")]
    # transcription
    T_NONE, T_QUEUED, T_SENT, T_DONE, T_FAILED = "", "queued", "sent", "done", "failed"
    T_STATUSES = [(T_NONE, "Not yet"), (T_QUEUED, "Waiting to be sent"), (T_SENT, "Being transcribed"),
                  (T_DONE, "Transcribed"), (T_FAILED, "Failed")]

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="recordings")
    part = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=STATUSES, default=RECORDING)
    mime = models.CharField(max_length=80, blank=True)
    started = models.DateTimeField(default=timezone.now)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    last_chunk_at = models.DateTimeField(null=True, blank=True)
    chunks = models.PositiveIntegerField(default=0)
    last_seq = models.IntegerField(default=-1, help_text="The browser's last chunk number (from Stop).")
    missing = models.JSONField(default=list, blank=True, help_text="Chunk numbers that never arrived.")
    file = models.CharField(max_length=300, blank=True, help_text="Under MEDIA_ROOT.")
    bytes = models.PositiveBigIntegerField(default=0)
    seconds = models.PositiveIntegerField(null=True, blank=True)
    saved = models.DateTimeField(null=True, blank=True)
    keep_until = models.DateField(null=True, blank=True)
    deleted = models.DateTimeField(null=True, blank=True)
    t_status = models.CharField("transcription", max_length=10, choices=T_STATUSES, default=T_NONE, blank=True)
    t_id = models.CharField("transcription job", max_length=100, blank=True)
    t_error = models.CharField(max_length=500, blank=True)
    t_attempts = models.PositiveSmallIntegerField(default=0)
    t_sent = models.DateTimeField(null=True, blank=True)
    t_done = models.DateTimeField(null=True, blank=True)
    t_deleted_at_provider = models.DateTimeField(null=True, blank=True,
                                                 help_text="When the copy at the transcription service was deleted.")
    utterances = models.JSONField(default=list, blank=True,
                                  help_text="[{speaker, start, end, text}], times in milliseconds from the part's start.")
    language = models.CharField(max_length=20, blank=True)
    speakers = models.JSONField(default=dict, blank=True, help_text="Speaker label → name, set by the secretary.")

    class Meta:
        verbose_name = "recording"
        verbose_name_plural = "recordings"
        ordering = ["meeting", "part"]
        constraints = [models.UniqueConstraint(fields=["meeting", "part"], name="one_recording_part_number")]

    def __str__(self):
        return f"Recording of {self.meeting}, part {self.part}"

    @property
    def live(self):
        """Chunks arrived in the last 30 seconds."""
        return (self.status == self.RECORDING and self.last_chunk_at is not None
                and (timezone.now() - self.last_chunk_at).total_seconds() < 30)

    def speaker_name(self, label):
        return self.speakers.get(label) or f"Speaker {label}"


class MinutesVersion(models.Model):
    """The minutes of a meeting (design: Minutes approval and versioning). Draft (secretary) → In review (attendees
    and chair comment until the deadline; the secretary accepts or rejects each comment) → Approved (chair; text
    locked) → Signed (chair; PDF stored) → sent out with the transcript. Reopen on a signed version starts the next
    version as a draft copy; the old one is Superseded. Old versions are read-only and never deleted."""

    DRAFT, REVIEW, APPROVED, SIGNED, SUPERSEDED = "draft", "review", "approved", "signed", "superseded"
    STATUSES = [(DRAFT, "Draft"), (REVIEW, "In review"), (APPROVED, "Approved"), (SIGNED, "Signed"),
                (SUPERSEDED, "Superseded")]

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="minutes_versions")
    number = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=12, choices=STATUSES, default=DRAFT)
    content = models.JSONField(default=dict, blank=True, help_text="The minutes: facts from the meeting and text.")
    review_sent = models.DateTimeField(null=True, blank=True)
    review_deadline = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    signed_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_ip = models.GenericIPAddressField(null=True, blank=True)
    sign_method = models.CharField(max_length=20, blank=True, help_text="in_app, zoho_sign or zoho_sign_advanced.")
    pdf = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    sent_out = models.DateTimeField(null=True, blank=True)
    sent_out_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    sent_to = models.JSONField(default=list, blank=True, help_text="Emails the signed minutes went to.")
    reopened_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopen_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "minutes version"
        verbose_name_plural = "minutes versions"
        ordering = ["meeting", "-number"]
        constraints = [models.UniqueConstraint(fields=["meeting", "number"], name="one_minutes_version_number")]

    def __str__(self):
        return f"Minutes of {self.meeting}, version {self.number}"

    @property
    def editable(self):
        return self.status == self.DRAFT

    @property
    def review_open(self):
        return self.status == self.REVIEW and (self.review_deadline is None or timezone.now() <= self.review_deadline)


class MinutesComment(models.Model):
    """A reviewer's comment on draft minutes, on one section or on the whole. Only the secretary (and whoever runs
    the meeting) sees them, unless the company rule minutes_comments_visible_to_all is on."""

    OPEN, ACCEPTED, REJECTED = "open", "accepted", "rejected"
    STATUSES = [(OPEN, "Open"), (ACCEPTED, "Accepted"), (REJECTED, "Rejected")]

    version = models.ForeignKey(MinutesVersion, on_delete=models.CASCADE, related_name="comments")
    person = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    section = models.CharField(max_length=40, blank=True, help_text="A section key, empty = the whole minutes.")
    section_title = models.CharField(max_length=260, blank=True)
    text = models.TextField()
    suggestion = models.TextField(blank=True, help_text="Proposed new wording for the section; applied on accept.")
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN)
    answer = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    done_at = models.DateTimeField(null=True, blank=True, help_text="When the accepted change was made.")
    old_text = models.TextField(blank=True)
    new_text = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    @property
    def to_do(self):
        """Accepted, but the change isn't in the minutes yet."""
        return self.status == self.ACCEPTED and self.done_at is None

    class Meta:
        verbose_name = "minutes comment"
        verbose_name_plural = "minutes comments"
        ordering = ["created"]

    def __str__(self):
        return f"Comment by {self.person} on {self.version}"


class Resolution(models.Model):
    """A board or shareholders resolution (design: Resolutions, including written ones).

    At a meeting: Draft (from a decision marked "requires a resolution") → voted in the room (for, against, abstain
    per voter) → Passed or Failed → Signed by the chair (PDF, register number; the decision completes).
    Written (round robin): Draft → Circulating to the signatories until the deadline; each agrees or disagrees and
    signs in the app → Passed once the threshold is reached (more signatures may still come) → Signed when issued
    (PDF, register number), or Lapsed at the deadline. A lapsed one can be circulated again (same record).
    Thresholds come from the meeting type (its company rule / country pack) and are kept on the resolution."""

    ORDINARY, SPECIAL = "ordinary", "special"
    KINDS = [(ORDINARY, "Ordinary"), (SPECIAL, "Special")]
    MEETING, WRITTEN = "meeting", "written"
    ROUTES = [(MEETING, "At a meeting"), (WRITTEN, "Written (round robin)")]
    DRAFT, CIRCULATING, PASSED, FAILED, LAPSED, SIGNED, WITHDRAWN = (
        "draft", "circulating", "passed", "failed", "lapsed", "signed", "withdrawn")
    STATUSES = [(DRAFT, "Draft"), (CIRCULATING, "Circulating"), (PASSED, "Passed"), (FAILED, "Failed"),
                (LAPSED, "Lapsed"), (SIGNED, "Signed"), (WITHDRAWN, "Withdrawn")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="resolutions",
                                limit_choices_to={"level": "company"})
    meeting_type = models.ForeignKey(MeetingType, on_delete=models.PROTECT, related_name="resolutions",
                                     help_text="Gives the body and the thresholds.")
    kind = models.CharField(max_length=10, choices=KINDS, default=ORDINARY)
    route = models.CharField(max_length=10, choices=ROUTES, default=MEETING)
    title = models.CharField(max_length=300)
    wording = models.TextField(help_text="RESOLVED THAT ...")
    wording_versions = models.JSONField(default=list, blank=True, help_text="Earlier wordings: text, when, who.")
    status = models.CharField(max_length=12, choices=STATUSES, default=DRAFT)
    number = models.CharField(max_length=20, blank=True, help_text="Register number, given when signed.")
    rules = models.JSONField(default=dict, blank=True, help_text="Body, vote basis and threshold used.")
    meeting = models.ForeignKey(Meeting, null=True, blank=True, on_delete=models.PROTECT, related_name="resolutions")
    decision = models.ForeignKey(Item, null=True, blank=True, on_delete=models.SET_NULL, related_name="resolutions",
                                 limit_choices_to={"kind": "decision"})
    circulation = models.PositiveSmallIntegerField(default=0, help_text="Written: how many times circulated.")
    circulated_at = models.DateTimeField(null=True, blank=True)
    deadline = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True, help_text="Votes for, against, abstain, base, needed.")
    passed_at = models.DateTimeField(null=True, blank=True)
    signed_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_ip = models.GenericIPAddressField(null=True, blank=True)
    sign_method = models.CharField(max_length=20, blank=True, help_text="in_app, zoho_sign or zoho_sign_advanced.")
    pdf = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    noted_in = models.ForeignKey(Meeting, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                 help_text="Written: the meeting whose minutes noted it.")
    created_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "resolution"
        verbose_name_plural = "resolutions"
        ordering = ["-created"]

    def __str__(self):
        return f"{self.number or 'Draft resolution'}: {self.title}"

    @property
    def body(self):
        return self.rules.get("body") or self.meeting_type.body

    @property
    def threshold(self):
        return self.rules.get("percent")

    @property
    def open_for_signing(self):
        return (self.route == self.WRITTEN and self.status in (self.CIRCULATING, self.PASSED)
                and (self.deadline is None or timezone.now() <= self.deadline))


class ResolutionVote(models.Model):
    """One voter's vote at a meeting, or one signatory's agree / disagree with their in-app signature (written)."""

    FOR, AGAINST, ABSTAIN, WAITING = "for", "against", "abstain", ""
    VOTES = [(WAITING, "Not yet"), (FOR, "For"), (AGAINST, "Against"), (ABSTAIN, "Abstain")]

    resolution = models.ForeignKey(Resolution, on_delete=models.CASCADE, related_name="votes")
    person = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    circulation = models.PositiveSmallIntegerField(default=0)
    weight = models.DecimalField("votes", max_digits=14, decimal_places=2, default=1,
                                 help_text="1 per person, or the person's voting rights (shares).")
    vote = models.CharField(max_length=10, choices=VOTES, blank=True, default=WAITING)
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_ip = models.GenericIPAddressField(null=True, blank=True)
    recorded_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "resolution vote"
        verbose_name_plural = "resolution votes"
        ordering = ["resolution", Lower("person__first_name"), Lower("person__last_name")]
        constraints = [models.UniqueConstraint(fields=["resolution", "circulation", "person"],
                                               name="one_vote_per_person_per_circulation")]

    def __str__(self):
        return f"{self.person} on {self.resolution}"


class SignRequest(models.Model):
    """One document sent to one signer through the company's Zoho Sign (cadence/zoho_sign.py): the chair for signed
    minutes or a resolution passed at a meeting, or one signatory of a written resolution (signing = agree, declining
    = disagree). Polled by the worker (the office server can't take webhooks). Never deleted: a declined, expired or
    cancelled request stays as the record and a new one can be sent."""

    MINUTES, RESOLUTION, WRITTEN_VOTE = "minutes", "resolution", "written_vote"
    KINDS = [(MINUTES, "Minutes"), (RESOLUTION, "Resolution"), (WRITTEN_VOTE, "Written resolution signatory")]
    SENT, COMPLETED, DECLINED, EXPIRED, RECALLED = "sent", "completed", "declined", "expired", "recalled"
    STATUSES = [(SENT, "Waiting for signature"), (COMPLETED, "Signed"), (DECLINED, "Declined"),
                (EXPIRED, "Expired"), (RECALLED, "Cancelled")]
    OPEN = [SENT]

    kind = models.CharField(max_length=15, choices=KINDS)
    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="+")
    minutes = models.ForeignKey(MinutesVersion, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="sign_requests")
    resolution = models.ForeignKey(Resolution, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="sign_requests")
    vote = models.ForeignKey(ResolutionVote, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    circulation = models.PositiveSmallIntegerField(default=0)
    signer = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    signer_name = models.CharField(max_length=200)
    signer_email = models.CharField(max_length=254)
    advanced = models.BooleanField(default=False, help_text="Advanced electronic signature (TrustFactory) only.")
    request_id = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=SENT)
    zoho_status = models.CharField(max_length=30, blank=True)
    reason = models.CharField(max_length=500, blank=True, help_text="Decline reason or why it was cancelled.")
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="+")
    sent_at = models.DateTimeField(default=timezone.now)
    checked_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True, help_text="Last problem reaching Zoho Sign.")
    applied = models.BooleanField(default=False, help_text="Its result was used (signed the minutes or resolution, "
                                                           "or gave the signatory's agree / disagree).")
    sent_pdf = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+")
    signed_pdf = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    certificate = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")

    class Meta:
        verbose_name = "signature request"
        verbose_name_plural = "signature requests"
        ordering = ["-sent_at"]

    def __str__(self):
        return f"Zoho Sign request to {self.signer_name} ({self.get_status_display()})"

    @property
    def open(self):
        return self.status in self.OPEN
