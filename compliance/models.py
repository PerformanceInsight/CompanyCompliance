"""Company Compliance Insight's requirements (tables in each account's own schema). Rules in compliance/services.py.

- ComplianceType: user-defined categories per company (Legal, Financial, Tax, Governance, Health and Safety ...).
- Requirement: something a company or business unit must keep doing, with a responsible person, a frequency and
  the evidence that closes it. Custom, or started from the country pack's templates (compliance/pack.py).
- Period: one due occurrence of a requirement. A requirement has one open period; completing it (with evidence)
  opens the next one from the frequency. "Ongoing" requirements have no due date: they need current evidence.
- Evidence: what closed (or is filed in) a period: an uploaded document, signed minutes, a signed resolution or a
  written confirmation. Never deleted.
- AlertSent: one alert step of one period to one person, so an alert is never sent twice.
- Snapshot and Incident: the daily status per level (written by the daily job) and the periods a level was
  non-compliant; they feed days compliant and the incident log.
"""
from django.conf import settings
from django.db import models
from django.db.models.functions import Lower


class ComplianceType(models.Model):
    company = models.ForeignKey("org.OrgNode", on_delete=models.CASCADE, related_name="compliance_types",
                                limit_choices_to={"level": "company"})
    name = models.CharField(max_length=80)
    active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "compliance type"
        verbose_name_plural = "compliance types"
        ordering = [Lower("name")]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="one_compliance_type_name")]

    def __str__(self):
        return self.name


class Requirement(models.Model):
    ONCE, MONTHLY, TWO_MONTHLY, QUARTERLY, HALF_YEARLY, YEARLY, TWO_YEARLY, THREE_YEARLY, ONGOING = (
        "once", "monthly", "2_monthly", "quarterly", "half_yearly", "yearly", "2_yearly", "3_yearly", "ongoing")
    FREQUENCIES = [(ONCE, "Once"), (MONTHLY, "Monthly"), (TWO_MONTHLY, "Every 2 months"), (QUARTERLY, "Quarterly"),
                   (HALF_YEARLY, "Every 6 months"), (YEARLY, "Yearly"), (TWO_YEARLY, "Every 2 years"),
                   (THREE_YEARLY, "Every 3 years"), (ONGOING, "Ongoing (no due date)")]
    MONTHS = {MONTHLY: 1, TWO_MONTHLY: 2, QUARTERLY: 3, HALF_YEARLY: 6, YEARLY: 12, TWO_YEARLY: 24, THREE_YEARLY: 36}

    DOCUMENT, MINUTES, RESOLUTION, CONFIRMATION = "document", "minutes", "resolution", "confirmation"
    EVIDENCE = [(DOCUMENT, "Uploaded document"), (MINUTES, "Signed minutes of a meeting type"),
                (RESOLUTION, "Signed resolution"), (CONFIRMATION, "Written confirmation (no document)")]

    node = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="requirements",
                             verbose_name="level", help_text="The company or business unit it applies to.")
    compliance_type = models.ForeignKey(ComplianceType, on_delete=models.PROTECT, related_name="requirements")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, help_text="What has to be done, and the law or rule behind it.")
    template = models.CharField(max_length=60, blank=True, editable=False,
                                help_text="Country pack template it started from (empty = custom).")
    responsible = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="requirements",
                                    limit_choices_to={"kind": "user"}, verbose_name="responsible person")
    notify_group = models.ForeignKey("org.PeopleGroup", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="requirements", verbose_name="also alert",
                                     help_text="A group that gets the alerts too. The compliance group of the "
                                               "level always does.")
    frequency = models.CharField(max_length=12, choices=FREQUENCIES, default=YEARLY)
    evidence_kind = models.CharField("evidence that closes it", max_length=12, choices=EVIDENCE, default=DOCUMENT)
    meeting_type = models.ForeignKey("cadence.MeetingType", null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="requirements",
                                     help_text="For signed minutes: their meeting's type. Signed minutes of this "
                                               "type close the requirement by themselves.")
    active = models.BooleanField(default=True, help_text="Inactive requirements are kept with their history but "
                                                         "not counted or alerted.")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "requirement"
        verbose_name_plural = "requirements"
        ordering = [Lower("name")]

    def __str__(self):
        return self.name

    @property
    def company(self):
        return self.node.company

    @property
    def open_period(self):
        return self.periods.filter(completed_on__isnull=True).order_by("-id").first()

    @property
    def last_period(self):
        return self.periods.order_by("-id").first()


class Period(models.Model):
    requirement = models.ForeignKey(Requirement, on_delete=models.CASCADE, related_name="periods")
    due_date = models.DateField(null=True, blank=True, help_text="Empty for ongoing requirements.")
    completed_on = models.DateField(null=True, blank=True)
    completed_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    note = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "requirement period"
        verbose_name_plural = "requirement periods"
        ordering = ["requirement", "-id"]
        constraints = [models.UniqueConstraint(fields=["requirement"], condition=models.Q(completed_on__isnull=True),
                                               name="one_open_period")]

    def __str__(self):
        due = f"due {self.due_date:%d %b %Y}" if self.due_date else "ongoing"
        return f"{self.requirement} ({due})"

    @property
    def is_open(self):
        return self.completed_on is None


class Evidence(models.Model):
    period = models.ForeignKey(Period, on_delete=models.PROTECT, related_name="evidence")
    kind = models.CharField(max_length=12, choices=Requirement.EVIDENCE)
    document = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+")
    minutes = models.ForeignKey("cadence.MinutesVersion", null=True, blank=True, on_delete=models.PROTECT,
                                related_name="compliance_evidence")
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="compliance_evidence")
    note = models.TextField(blank=True)
    added_by = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "evidence"
        verbose_name_plural = "evidence"
        ordering = ["-added", "-id"]

    def __str__(self):
        if self.document_id:
            return str(self.document)
        if self.minutes_id:
            return str(self.minutes)
        if self.resolution_id:
            return str(self.resolution)
        return (self.note[:60] or "Confirmation")


class AlertSent(models.Model):
    """`step` is days before the due date (60, 30 ...), or minus the days overdue (-1, -2 ...; -1 alone when the
    rule is "once")."""

    period = models.ForeignKey(Period, on_delete=models.CASCADE, related_name="alerts")
    step = models.IntegerField()
    person = models.ForeignKey("org.Person", on_delete=models.CASCADE, related_name="+")
    sent = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "alert sent"
        verbose_name_plural = "alerts sent"
        ordering = ["-sent", "-id"]
        constraints = [models.UniqueConstraint(fields=["period", "step", "person"], name="one_alert_per_step")]

    def __str__(self):
        return f"{self.period} step {self.step} to {self.person}"


class Snapshot(models.Model):
    node = models.ForeignKey("org.OrgNode", on_delete=models.CASCADE, related_name="compliance_snapshots")
    date = models.DateField()
    total = models.PositiveIntegerField(default=0)
    non_compliant = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "compliance snapshot"
        verbose_name_plural = "compliance snapshots"
        ordering = ["node", "-date"]
        constraints = [models.UniqueConstraint(fields=["node", "date"], name="one_snapshot_per_day")]

    def __str__(self):
        return f"{self.node} {self.date}: {self.non_compliant} of {self.total} non-compliant"


class Incident(models.Model):
    """A level (with everything below it) was non-compliant from `start` until `end` (empty = still is)."""

    node = models.ForeignKey("org.OrgNode", on_delete=models.CASCADE, related_name="compliance_incidents")
    start = models.DateField()
    end = models.DateField(null=True, blank=True)
    most_items = models.PositiveIntegerField(default=0, help_text="Most requirements non-compliant at once.")
    requirements = models.ManyToManyField(Requirement, blank=True, related_name="incidents")

    class Meta:
        verbose_name = "non-compliance incident"
        verbose_name_plural = "non-compliance incidents"
        ordering = ["-start", "-id"]

    def __str__(self):
        return f"{self.node} non-compliant from {self.start}"

    def days(self, today=None):
        from django.utils import timezone

        return max(((self.end or today or timezone.localdate()) - self.start).days, 1)
