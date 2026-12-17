"""The shared core both modules stand on (tables in each account's own schema).

- OrgNode: one table for every level of the organisation tree, of any depth. Release 1 uses companies and business
  units; operational units and deeper levels are added later as new LEVELS (no table change). `path` holds the ids
  from the top ("/3/17/"), so "this level and everything below it" is one `path__startswith` lookup.
- CompanyProfile: what only a company has (registration number, financial year end, country pack ...).
- CountryPack: defaults for one country, versioned (South Africa first: org/country_packs.py).
- Setting: a rule set at a company or business unit; looked up from the lowest level upward (org/rules.py).
- ImpactMatrix: the probability x impact grid (5 x 5 by default, up to 6 x 6) of a company, or a business unit's
  override. Never edited in place: a change is a new version, so ratings taken earlier keep their meaning.
- Person: everyone the app knows, internal users (linked to a login) and external parties (view and attend only).
- PeopleGroup: named sets of people such as the Board or EXCO, at a level of the tree.
- RoleAssignment: what a person is at a level (company admin, manager, compliance group), for that level and below.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Lower


class OrgNode(models.Model):
    COMPANY, BUSINESS_UNIT = "company", "business_unit"
    LEVELS = [(COMPANY, "Company"), (BUSINESS_UNIT, "Business unit")]
    # Which level may sit under which (None = the top). Operational units and deeper levels are added here later.
    CHILD_LEVELS = {None: [COMPANY], COMPANY: [BUSINESS_UNIT], BUSINESS_UNIT: []}

    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    level = models.CharField(max_length=30, choices=LEVELS)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True, help_text="Inactive levels are kept with their history but hidden "
                                                         "and not counted against the licence.")
    path = models.CharField(max_length=500, editable=False, db_index=True, default="")
    depth = models.PositiveSmallIntegerField(editable=False, default=0)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "organisation level"
        verbose_name_plural = "organisation levels"
        ordering = [Lower("name")]

    def __str__(self):
        return self.name

    def clean(self):
        parent_level = self.parent.level if self.parent_id else None
        if self.level not in self.CHILD_LEVELS.get(parent_level, []):
            allowed = ", ".join(dict(self.LEVELS)[x].lower() for x in self.CHILD_LEVELS.get(parent_level, []))
            where = f"under {self.parent}" if self.parent_id else "at the top"
            raise ValidationError({"level": f"Only {allowed or 'nothing'} can sit {where}."})
        if self.pk and self.parent_id and self.parent.path.startswith(self.path):
            raise ValidationError({"parent": "A level can't sit under itself or one of its own levels."})
        siblings = OrgNode.objects.filter(parent=self.parent, name__iexact=self.name.strip()).exclude(pk=self.pk)
        if siblings.exists():
            raise ValidationError({"name": "There is already one with this name here."})

    def _own_path(self):
        return f"{self.parent.path if self.parent_id else '/'}{self.pk}/"

    @transaction.atomic
    def save(self, *args, **kwargs):
        self.name = self.name.strip()
        if self.pk is None:  # the path holds its own id, so it is known only once it is saved
            super().save(*args, **kwargs)
            self.path, self.depth = self._own_path(), self._own_path().count("/") - 2
            super().save(update_fields=["path", "depth"])
            return
        old = OrgNode.objects.filter(pk=self.pk).values_list("path", flat=True).first() or ""
        self.path = self._own_path()
        self.depth = self.path.count("/") - 2
        super().save(*args, **kwargs)
        if old and old != self.path:  # moved: the levels below it move with it
            for node in OrgNode.objects.filter(path__startswith=old).exclude(pk=self.pk).order_by("depth"):
                parent_path = OrgNode.objects.filter(pk=node.parent_id).values_list("path", flat=True).get()
                path = f"{parent_path}{node.pk}/"
                OrgNode.objects.filter(pk=node.pk).update(path=path, depth=path.count("/") - 2)

    # -- the tree

    def subtree(self, include_self=True):
        qs = OrgNode.objects.filter(path__startswith=self.path)
        return qs if include_self else qs.exclude(pk=self.pk)

    def ancestor_ids(self, include_self=True):
        ids = [int(x) for x in self.path.strip("/").split("/") if x]
        return ids if include_self else ids[:-1]

    def chain(self):
        """This level and the ones above it, lowest first (the order settings are looked up in)."""
        by_id = OrgNode.objects.in_bulk(self.ancestor_ids())
        return [by_id[i] for i in reversed(self.ancestor_ids()) if i in by_id]

    @property
    def company(self):
        """The company this level belongs to (itself for a company)."""
        for node in self.chain():
            if node.level == self.COMPANY:
                return node
        return None

    @property
    def child_levels(self):
        return [(code, label) for code, label in self.LEVELS if code in self.CHILD_LEVELS.get(self.level, [])]

    @classmethod
    def companies(cls):
        return cls.objects.filter(level=cls.COMPANY, active=True)

    @classmethod
    def tree(cls, include_inactive=False):
        """Every level in tree order (parents before children, siblings by name), each with `.indent`."""
        qs = cls.objects.all() if include_inactive else cls.objects.filter(active=True)
        nodes = list(qs)
        kids = {}
        for n in nodes:
            kids.setdefault(n.parent_id, []).append(n)
        out = []

        def walk(parent_id, indent):
            for n in sorted(kids.get(parent_id, []), key=lambda x: x.name.lower()):
                n.indent = indent
                out.append(n)
                walk(n.pk, indent + 1)

        roots = {n.parent_id for n in nodes} - {n.pk for n in nodes}
        for root in sorted(roots, key=lambda x: (x is not None, x or 0)):
            walk(root, 0)
        return out


class CountryPack(models.Model):
    """Defaults for one country (thresholds, alert days, signature levels, later requirement templates and filing
    packs). Versioned: a new version is a new row, so companies keep the version they use until moved on."""

    country = models.CharField(max_length=2, help_text="ISO code, e.g. ZA.")
    name = models.CharField(max_length=100)
    version = models.PositiveIntegerField(default=1)
    defaults = models.JSONField(default=dict, blank=True)
    published = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = "country pack"
        verbose_name_plural = "country packs"
        ordering = ["country", "-version"]
        constraints = [models.UniqueConstraint(fields=["country", "version"], name="one_pack_version")]

    def __str__(self):
        return f"{self.name} (version {self.version})"

    @classmethod
    def latest(cls, country):
        return cls.objects.filter(country=country).order_by("-version").first()


class CompanyProfile(models.Model):
    """What only a company has."""

    MONTHS = [(i, m) for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July",
                                            "August", "September", "October", "November", "December"], start=1)]
    COUNTRIES = [("ZA", "South Africa")]

    node = models.OneToOneField(OrgNode, on_delete=models.CASCADE, related_name="profile",
                                limit_choices_to={"level": OrgNode.COMPANY})
    registered_name = models.CharField(max_length=200, blank=True,
                                       help_text="As registered, e.g. Simpology (Pty) Ltd. Empty = the name above.")
    registration_number = models.CharField(max_length=50, blank=True, help_text="E.g. 2015/123456/07.")
    country = models.CharField(max_length=2, choices=COUNTRIES, default="ZA")
    country_pack = models.ForeignKey(CountryPack, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="companies",
                                     help_text="Defaults for thresholds, alerts and signatures. Empty = the latest "
                                               "pack of the company's country.")
    financial_year_end = models.PositiveSmallIntegerField(choices=MONTHS, null=True, blank=True,
                                                          help_text="Month the financial year ends.")
    registered_office = models.TextField(blank=True)

    class Meta:
        verbose_name = "company profile"
        verbose_name_plural = "company profiles"

    def __str__(self):
        return f"Profile of {self.node}"

    def pack(self):
        return self.country_pack or CountryPack.latest(self.country)

    @property
    def complete(self):
        return bool(self.registration_number and self.financial_year_end and self.registered_office)


class Setting(models.Model):
    """One rule set at a company or business unit. Business units only store what they override."""

    node = models.ForeignKey(OrgNode, on_delete=models.CASCADE, related_name="settings")
    key = models.CharField(max_length=60)
    value = models.JSONField()
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "setting"
        verbose_name_plural = "settings"
        ordering = ["node__path", "key"]
        constraints = [models.UniqueConstraint(fields=["node", "key"], name="one_value_per_level")]

    def __str__(self):
        return f"{self.key} at {self.node}"


class ImpactMatrix(models.Model):
    """The probability x impact grid. `cells` maps "p,i" (1-based, probability then impact) to a band index;
    `bands` lists the bands from lowest to highest ({"name", "tone"}; tone is one of low, med, high, ext).
    Business units use their company's matrix unless they have their own (an override)."""

    TONES = [("low", "Low"), ("med", "Medium"), ("high", "High"), ("ext", "Extreme")]

    node = models.ForeignKey(OrgNode, on_delete=models.CASCADE, related_name="matrices")
    version = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)
    size = models.PositiveSmallIntegerField(default=5)
    probability_labels = models.JSONField(default=list)
    impact_labels = models.JSONField(default=list)
    bands = models.JSONField(default=list)
    cells = models.JSONField(default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "impact matrix"
        verbose_name_plural = "impact matrices"
        ordering = ["node__path", "-version"]

    def __str__(self):
        return f"{self.size} × {self.size} matrix of {self.node} (version {self.version})"

    def band_of(self, p, i):
        return self.bands[self.cells[f"{p},{i}"]]

    def grid(self):
        """Rows from the highest probability down: [(label, [(impact, score, band), ...]), ...]."""
        rows = []
        for p in range(self.size, 0, -1):
            rows.append((self.probability_labels[p - 1],
                         [(i, p * i, self.band_of(p, i)) for i in range(1, self.size + 1)]))
        return rows

    def rate(self, p, i):
        """A rating snapshot to store with a risk or decision: later changes to the matrix never rewrite it."""
        band = self.band_of(p, i)
        return {"probability": p, "impact": i, "probability_label": self.probability_labels[p - 1],
                "impact_label": self.impact_labels[i - 1], "score": p * i, "band": band["name"],
                "tone": band["tone"], "matrix": self.pk, "version": self.version}

    @classmethod
    def for_node(cls, node):
        """The matrix that applies at a level: its own, else the nearest one above it."""
        for n in node.chain():
            found = cls.objects.filter(node=n, active=True).first()
            if found:
                return found
        return None


class Person(models.Model):
    """Everyone the app knows. Users sign in (linked login, counted against each module's licence they have access
    to); external parties never sign in here: they see only what is shared with them, and can't hold a role or sign.
    """

    USER, EXTERNAL = "user", "external"
    KINDS = [(USER, "User"), (EXTERNAL, "External party")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="people")
    kind = models.CharField(max_length=10, choices=KINDS, default=USER)
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    job_title = models.CharField(max_length=150, blank=True, help_text="E.g. Director, Company Secretary.")
    organisation = models.CharField(max_length=200, blank=True,
                                    help_text="For external parties: the firm they are with, e.g. the auditors.")
    home = models.ForeignKey(OrgNode, null=True, blank=True, on_delete=models.SET_NULL, related_name="people",
                             verbose_name="works at", help_text="The company or business unit this person is in.")
    active = models.BooleanField(default=True)
    cadence_access = models.BooleanField(default=True)
    compliance_access = models.BooleanField(default=False)
    hourly_rate = models.DecimalField("cost per hour", max_digits=10, decimal_places=2, null=True, blank=True,
                                      help_text="For meeting cost. Only company admins see it.")
    invited = models.DateTimeField(null=True, blank=True, editable=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "person"
        verbose_name_plural = "people"
        ordering = [Lower("first_name"), Lower("last_name")]
        permissions = [("view_rates", "Can see people's cost per hour (meeting cost)")]
        constraints = [models.UniqueConstraint(fields=["user"], condition=models.Q(user__isnull=False),
                                               name="one_person_per_login")]

    def __str__(self):
        return self.name

    @property
    def name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def initials(self):
        return "".join(p[0] for p in (self.first_name, self.last_name) if p).upper()

    def clean(self):
        if self.kind == self.EXTERNAL:
            if self.user_id:
                raise ValidationError("An external party has no login.")
            if self.role_assignments.exists() if self.pk else False:
                raise ValidationError("An external party can't hold a role.")

    def counts_as_user(self):
        return (self.kind == self.USER and self.active and self.user_id is not None
                and self.user.is_active and not self.user.is_superuser)

    @classmethod
    def counted_users(cls):
        """Users counted against the licences: active people with an active login (system administrators aside)."""
        return cls.objects.filter(kind=cls.USER, active=True, user__isnull=False, user__is_active=True,
                                  user__is_superuser=False)

    @classmethod
    def for_user(cls, user):
        return cls.objects.filter(user=user).first() if user and user.is_authenticated else None

    def has_role(self, role, node):
        """Holds `role` at this level or one above it (a role covers its level and everything below)."""
        return self.role_assignments.filter(role=role, node_id__in=node.ancestor_ids()).exists()

    def nodes_with_role(self, role):
        """Every level this person's `role` covers."""
        q = models.Q(pk__in=[])
        for a in self.role_assignments.filter(role=role).select_related("node"):
            q |= models.Q(path__startswith=a.node.path)
        return OrgNode.objects.filter(q)


class PeopleGroup(models.Model):
    """A named set of people, such as the Board or EXCO, kept at a level of the tree."""

    node = models.ForeignKey(OrgNode, on_delete=models.CASCADE, related_name="people_groups",
                             verbose_name="level")
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, blank=True)
    members = models.ManyToManyField(Person, blank=True, related_name="people_groups")

    class Meta:
        verbose_name = "group"
        verbose_name_plural = "groups"
        ordering = [Lower("name")]
        constraints = [models.UniqueConstraint(fields=["node", "name"], name="one_group_name_per_level")]

    def __str__(self):
        return f"{self.name} ({self.node})"


class RoleAssignment(models.Model):
    """What a person is at a level, for that level and everything below it. What they may do on screens comes from
    their User Groups and Roles (access app); this says where (manager view, alerts, approvals)."""

    COMPANY_ADMIN, MANAGER, COMPLIANCE_GROUP = "company_admin", "manager", "compliance_group"
    ROLES = [(COMPANY_ADMIN, "Company admin"), (MANAGER, "Manager"), (COMPLIANCE_GROUP, "Compliance group")]

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="role_assignments")
    node = models.ForeignKey(OrgNode, on_delete=models.CASCADE, related_name="role_assignments",
                             verbose_name="level")
    role = models.CharField(max_length=30, choices=ROLES)

    class Meta:
        verbose_name = "role at a level"
        verbose_name_plural = "roles at levels"
        ordering = ["node__path", "role"]
        constraints = [models.UniqueConstraint(fields=["person", "node", "role"], name="one_role_per_level")]

    def __str__(self):
        return f"{self.person}: {self.get_role_display()} at {self.node}"

    def clean(self):
        if self.person_id and self.person.kind == Person.EXTERNAL:
            raise ValidationError("An external party can't hold a role.")
