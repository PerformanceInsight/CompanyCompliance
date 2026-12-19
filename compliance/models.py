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

    DOCUMENT, MINUTES, RESOLUTION, CONFIRMATION, REPORT = (
        "document", "minutes", "resolution", "confirmation", "report")
    EVIDENCE = [(DOCUMENT, "Uploaded document"), (MINUTES, "Signed minutes of a meeting type"),
                (RESOLUTION, "Signed resolution"), (CONFIRMATION, "Written confirmation (no document)"),
                (REPORT, "Register report")]
    REPORTS = [("directors", "Directors register"), ("securities", "Securities register"),
               ("beneficial", "Beneficial ownership register"), ("mandates", "Mandates register")]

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
    report = models.CharField(max_length=20, choices=REPORTS, blank=True,
                              help_text="For a register report: which register. Made from the register on the "
                                        "requirement page.")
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


# ---------------------------------------------------------------- registers (design: Register and register entry,
# Party and ownership link). Every entry is dated (from / to), so each register and the organogram can be shown "as
# at" any day. Nothing is deleted: an entry ends (ceased, transferred) and the history stays. Rules in
# compliance/registers.py.

class Party(models.Model):
    """Someone who can hold shares, be a director or own another party: a natural person, a company (one of the
    account's own, linked by `company`, or an outside one), a trust or another entity."""

    NATURAL, COMPANY, TRUST, OTHER = "natural", "company", "trust", "other"
    KINDS = [(NATURAL, "Natural person"), (COMPANY, "Company"), (TRUST, "Trust"), (OTHER, "Other entity")]

    kind = models.CharField(max_length=10, choices=KINDS, default=NATURAL)
    name = models.CharField(max_length=200)
    id_number = models.CharField("ID, passport or registration number", max_length=60, blank=True)
    nationality = models.CharField("nationality or country", max_length=60, blank=True)
    address = models.TextField("residential or registered address", blank=True)
    email = models.EmailField(blank=True)
    person = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="parties",
                               help_text="If this party is one of the people in the app.")
    company = models.OneToOneField("org.OrgNode", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="party", limit_choices_to={"level": "company"},
                                   help_text="If this party is one of this account's companies: its shareholders "
                                             "then come from its securities register.")
    notes = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "party"
        verbose_name_plural = "parties"
        ordering = [Lower("name")]
        permissions = [("view_party_details", "Can see ID numbers and addresses of parties")]

    def __str__(self):
        return self.name

    @property
    def is_natural(self):
        return self.kind == self.NATURAL


class DirectorEntry(models.Model):
    DIRECTOR, ALTERNATE, PRESCRIBED, SECRETARY = "director", "alternate", "prescribed_officer", "secretary"
    ROLES = [(DIRECTOR, "Director"), (ALTERNATE, "Alternate director"), (PRESCRIBED, "Prescribed officer"),
             (SECRETARY, "Company secretary")]
    EXECUTIVE, NON_EXECUTIVE, INDEPENDENT = "executive", "non_executive", "independent"
    DESIGNATIONS = [(EXECUTIVE, "Executive"), (NON_EXECUTIVE, "Non-executive"),
                    (INDEPENDENT, "Independent non-executive")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="director_entries",
                                limit_choices_to={"level": "company"})
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="director_entries",
                              limit_choices_to={"kind": "natural"}, verbose_name="person")
    role = models.CharField(max_length=20, choices=ROLES, default=DIRECTOR)
    designation = models.CharField(max_length=20, choices=DESIGNATIONS, blank=True)
    appointed = models.DateField()
    ceased = models.DateField(null=True, blank=True, help_text="Resigned, removed or term ended.")
    ceased_reason = models.CharField(max_length=200, blank=True)
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="director_entries",
                                   help_text="The appointing resolution. Until it is signed the entry is pending.")
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "directors register entry"
        verbose_name_plural = "directors register"
        ordering = ["company", "-appointed", "-id"]

    def __str__(self):
        return f"{self.party} ({self.get_role_display()}, {self.company})"

    @property
    def pending(self):
        return self.resolution_id is not None and self.resolution.status != "signed"


class ShareClass(models.Model):
    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="share_classes",
                                limit_choices_to={"level": "company"})
    name = models.CharField(max_length=80, default="Ordinary shares")
    authorised = models.PositiveBigIntegerField(null=True, blank=True, help_text="As in the MOI. Empty = not limited.")
    par_value = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True,
                                    help_text="Empty = no par value.")
    voting = models.BooleanField(default=True, help_text="Counts for ownership percentages and beneficial "
                                                         "ownership.")

    class Meta:
        verbose_name = "share class"
        verbose_name_plural = "share classes"
        ordering = ["company", Lower("name")]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="one_share_class_name")]

    def __str__(self):
        return self.name


VOID_RESOLUTION = ("withdrawn", "failed", "lapsed")


class ShareTransaction(models.Model):
    """One line of the securities register: an issue (to), a transfer (from → to) or a buy-back or cancellation
    (from). Holdings on any day are the sum of the transactions up to that day."""

    ISSUE, TRANSFER, CANCEL = "issue", "transfer", "cancel"
    KINDS = [(ISSUE, "Issue (allotment)"), (TRANSFER, "Transfer"), (CANCEL, "Buy-back or cancellation")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="share_transactions",
                                limit_choices_to={"level": "company"})
    share_class = models.ForeignKey(ShareClass, on_delete=models.PROTECT, related_name="transactions")
    kind = models.CharField(max_length=10, choices=KINDS, default=ISSUE)
    date = models.DateField()
    from_party = models.ForeignKey(Party, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                   verbose_name="from")
    to_party = models.ForeignKey(Party, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                 verbose_name="to")
    shares = models.PositiveBigIntegerField()
    consideration = models.DecimalField("consideration (R)", max_digits=16, decimal_places=2, null=True, blank=True)
    certificate = models.CharField("certificate number", max_length=40, blank=True)
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="share_transactions",
                                   help_text="The approving resolution. Until it is signed the entry is pending.")
    prior_record = models.BooleanField("from earlier records", default=False,
                                       help_text="Entered from the company's records before this app: no resolution "
                                                 "needed here.")
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "share transaction"
        verbose_name_plural = "securities register"
        ordering = ["company", "date", "id"]

    def __str__(self):
        return f"{self.get_kind_display()} of {self.shares} {self.share_class} on {self.date}"

    @property
    def pending(self):
        """Waiting for its resolution to be signed: not on the register yet."""
        return self.resolution_id is not None and self.resolution.status != "signed"

    @property
    def void(self):
        """Its resolution failed, lapsed or was withdrawn: never takes effect."""
        return self.resolution_id is not None and self.resolution.status in VOID_RESOLUTION


class OwnershipLink(models.Model):
    """Who owns or benefits from a party that is NOT one of the account's companies (a trust's beneficiaries, an
    outside company's shareholders), with the percentage. Account companies get theirs from the securities
    register."""

    owner = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="owns")
    owned = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="owned_by")
    percent = models.DecimalField(max_digits=7, decimal_places=4)
    basis = models.CharField(max_length=100, blank=True, help_text="E.g. Shareholder, Beneficiary, Member.")
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "ownership link"
        verbose_name_plural = "ownership links"
        ordering = ["owned", "-percent"]

    def __str__(self):
        return f"{self.owner} holds {self.percent}% of {self.owned}"


# ---------------------------------------------------------------- mandates

class Mandate(models.Model):
    """An authority the company gave: a bank mandate (who may sign or pay on an account), a delegation of authority,
    a power of attorney. Dated like the other registers; with an unsigned resolution it is pending."""

    BANK, AUTHORITY, ATTORNEY, OTHER = "bank", "authority", "attorney", "other"
    KINDS = [(BANK, "Bank mandate"), (AUTHORITY, "Delegation of authority"), (ATTORNEY, "Power of attorney"),
             (OTHER, "Other mandate")]
    ANY_ONE, ANY_TWO, ALL, GROUPS = "any_one", "any_two", "all", "groups"
    RULES = [(ANY_ONE, "Any one holder alone"), (ANY_TWO, "Any two holders together"),
             (ALL, "All holders together"), (GROUPS, "As described (signing groups)")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="mandates",
                                limit_choices_to={"level": "company"})
    kind = models.CharField(max_length=10, choices=KINDS, default=BANK)
    name = models.CharField(max_length=200, help_text="For example: FNB business cheque account, or Payments "
                                                      "up to R 100 000.")
    institution = models.CharField("bank or institution", max_length=120, blank=True)
    reference = models.CharField("account or reference number", max_length=60, blank=True,
                                 help_text="Shown only to people who may see party details.")
    scope = models.TextField("what it covers", blank=True, help_text="Payments, signing contracts, opening "
                                                                      "accounts ...")
    limit = models.DecimalField("limit (R)", max_digits=14, decimal_places=2, null=True, blank=True,
                                help_text="Empty = no limit.")
    rule = models.CharField("who must sign", max_length=10, choices=RULES, default=ANY_TWO)
    rule_note = models.CharField("signing rule details", max_length=300, blank=True,
                                 help_text="For signing groups: for example, one of group A with one of group B.")
    granted = models.DateField("in force from")
    revoked = models.DateField("ended on", null=True, blank=True)
    ended_reason = models.CharField(max_length=200, blank=True)
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="mandates",
                                   help_text="The resolution that gave it. Until it is signed the mandate is pending.")
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "mandate"
        verbose_name_plural = "mandates register"
        ordering = ["company", "kind", "name"]

    def __str__(self):
        return f"{self.name} ({self.company})"

    @property
    def pending(self):
        return self.resolution_id is not None and self.resolution.status != "signed"


class MandateHolder(models.Model):
    """A person who may act under a mandate, from one day to another. A holder added by a resolution is pending
    until it is signed."""

    mandate = models.ForeignKey(Mandate, on_delete=models.PROTECT, related_name="holders")
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="mandates_held",
                              limit_choices_to={"kind": "natural"}, verbose_name="person")
    group = models.CharField("signing group", max_length=20, blank=True, help_text="For example A or B.")
    capacity = models.CharField(max_length=100, blank=True, help_text="Director, financial manager ...")
    added = models.DateField("from")
    removed = models.DateField("until", null=True, blank=True)
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="mandate_holders",
                                   help_text="Optional. Until it is signed the holder is pending.")
    notes = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "mandate holder"
        verbose_name_plural = "mandate holders"
        ordering = ["mandate", "group", "-added", "-id"]

    def __str__(self):
        return f"{self.party} on {self.mandate.name}"

    @property
    def pending(self):
        return self.resolution_id is not None and self.resolution.status != "signed"


# ---------------------------------------------------------------- packs

class Pack(models.Model):
    """A generated compliance pack (one combined PDF) or filing pack (separate PDFs in a zip). Kept with its
    choices so it can be made again later ("Run Again")."""

    COMPLIANCE, FILING = "compliance", "filing"
    KINDS = [(COMPLIANCE, "Compliance pack"), (FILING, "Filing pack")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="packs",
                                limit_choices_to={"level": "company"})
    kind = models.CharField(max_length=12, choices=KINDS, default=COMPLIANCE)
    title = models.CharField(max_length=200)
    as_at = models.DateField()
    period_from = models.DateField(help_text="Minutes and resolutions signed from this date.")
    sections = models.JSONField(default=list)
    separate = models.BooleanField(default=False, help_text="Separate PDFs in a zip file instead of one PDF.")
    document = models.ForeignKey("records.Document", on_delete=models.PROTECT, related_name="+")
    notes = models.JSONField(default=list, blank=True, help_text="What was left out, and why.")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "pack"
        verbose_name_plural = "packs"
        ordering = ["-created", "-id"]

    def __str__(self):
        return self.title


class ShareCertificate(models.Model):
    """A share certificate (Companies Act s51) for shares on the securities register: prepared for a holding that no
    current certificate covers, signed in the app by two people the board authorised (directors or the company
    secretary), then numbered and stored as a PDF. A transfer or buy-back out of the holding cancels it (the
    cancelled PDF is a new version of the document). Nothing is deleted."""

    DRAFT, ISSUED, CANCELLED, WITHDRAWN = "draft", "issued", "cancelled", "withdrawn"
    STATUSES = [(DRAFT, "Waiting for signatures"), (ISSUED, "Issued"), (CANCELLED, "Cancelled"),
                (WITHDRAWN, "Withdrawn")]

    company = models.ForeignKey("org.OrgNode", on_delete=models.PROTECT, related_name="share_certificates",
                                limit_choices_to={"level": "company"})
    number = models.PositiveIntegerField(null=True, blank=True, editable=False,
                                         help_text="Given when the second signatory signs.")
    share_class = models.ForeignKey(ShareClass, on_delete=models.PROTECT, related_name="certificates")
    holder = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="share_certificates")
    shares = models.PositiveBigIntegerField()
    transaction = models.ForeignKey(ShareTransaction, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="certificates", help_text="The issue or transfer it is for.")
    restriction = models.TextField("restriction on transfer", blank=True)
    replaces_paper = models.CharField("replaces paper certificates", max_length=200, blank=True,
                                      help_text="Numbers of the old paper certificates this one replaces (cancelled).")
    resolution = models.ForeignKey("cadence.Resolution", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="share_certificates",
                                   help_text="Authorises replacing the paper certificates. Signing waits for it.")
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    issued_on = models.DateField(null=True, blank=True)
    code = models.CharField("verification code", max_length=24, unique=True, editable=False)
    signatory_1 = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    capacity_1 = models.CharField(max_length=60)
    signed_1 = models.DateTimeField(null=True, blank=True)
    ip_1 = models.GenericIPAddressField(null=True, blank=True)
    signatory_2 = models.ForeignKey("org.Person", on_delete=models.PROTECT, related_name="+")
    capacity_2 = models.CharField(max_length=60)
    signed_2 = models.DateTimeField(null=True, blank=True)
    ip_2 = models.GenericIPAddressField(null=True, blank=True)
    document = models.ForeignKey("records.Document", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+", help_text="The certificate PDF (its latest version).")
    cancelled_on = models.DateField(null=True, blank=True)
    cancelled_reason = models.CharField(max_length=300, blank=True)
    cancelled_by = models.ForeignKey(ShareTransaction, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="cancelled_certificates")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "share certificate"
        verbose_name_plural = "share certificates"
        ordering = ["company", "-number", "-id"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="one_certificate_number")]

    def __str__(self):
        return f"Share certificate {self.label}"

    @property
    def label(self):
        return f"No. {self.number:04d}" if self.number else "(not numbered yet)"

    @property
    def code_display(self):
        return "-".join(self.code[i:i + 4] for i in range(0, len(self.code), 4))

    @property
    def waiting_for_resolution(self):
        return self.resolution_id is not None and self.resolution.status != "signed"

    def signatories(self):
        return [(self.signatory_1, self.capacity_1, self.signed_1), (self.signatory_2, self.capacity_2, self.signed_2)]
