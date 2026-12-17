"""Every configurable rule ("setting"), with its own default, and how a level finds its value.

Lookup, lowest level first: the level's own Setting, then each level above it (business unit, company), then the
company's country pack, then the rule's own default. So a business unit only stores what it overrides.
New rules are added here (and, where a country has its own default, in org/country_packs.py).
"""
from dataclasses import dataclass, field

SYSTEM, PACK, LEVEL = "system", "pack", "level"


@dataclass(frozen=True)
class Rule:
    label: str
    default: object
    kind: str = "int"              # int, bool, choice, int_list
    help: str = ""
    group: str = "General"
    choices: tuple = ()
    minimum: int | None = None
    maximum: int | None = None
    module: str = ""               # "" = shared; cadence or compliance: shown with that module
    company_only: bool = False     # may not be overridden by a business unit
    extra: dict = field(default_factory=dict)

    def clean(self, raw):
        """The value from a form field (text), checked; ValueError with a plain message if it isn't right."""
        if self.kind == "bool":
            return str(raw).lower() in {"1", "true", "on", "yes"}
        if self.kind == "choice":
            if raw not in dict(self.choices):
                raise ValueError("Choose one of the options.")
            return raw
        if self.kind == "int_list":
            try:
                values = sorted({int(x) for x in str(raw).replace(";", ",").split(",") if x.strip()}, reverse=True)
            except ValueError:
                raise ValueError("Type whole numbers separated by commas, e.g. 60, 30, 14, 1.") from None
            if not values or any(v < 0 for v in values):
                raise ValueError("Type at least one number of days, 0 or more.")
            return values
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError("Type a whole number.") from None
        if self.minimum is not None and value < self.minimum:
            raise ValueError(f"The smallest allowed is {self.minimum}.")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"The largest allowed is {self.maximum}.")
        return value

    def show(self, value):
        if self.kind == "bool":
            return "Yes" if value else "No"
        if self.kind == "choice":
            return dict(self.choices).get(value, value)
        if self.kind == "int_list":
            return ", ".join(str(v) for v in value)
        return str(value)


RULES = {
    "alert_days_before": Rule(
        "Alert days before a due date", [60, 30, 14, 1], "int_list", group="Alerts",
        help="Reminders go to the responsible person and the compliance group this many days before."),
    "alert_after_due": Rule(
        "Alerts after the due date", "daily", "choice", group="Alerts",
        choices=(("daily", "Daily until done"), ("once", "Once"), ("none", "None"))),
    "beneficial_ownership_percent": Rule(
        "Beneficial owners: at least (%)", 5, minimum=1, maximum=100, group="Compliance", module="compliance",
        company_only=True,
        help="Natural persons with this much effective ownership or more are on the beneficial ownership register."),
    "ordinary_resolution_percent": Rule(
        "Ordinary resolution: more than (%)", 50, minimum=1, maximum=99, group="Resolutions", company_only=True,
        help="Default for new meeting types; each type can set its own."),
    "special_resolution_percent": Rule(
        "Special resolution: at least (%)", 75, minimum=1, maximum=100, group="Resolutions", company_only=True,
        help="Default for new meeting types; each type can set its own."),
    "meeting_setup_buffer_minutes": Rule(
        "Gap between meetings (minutes)", 5, minimum=0, maximum=30, group="Meetings", module="cadence",
        help="No back-to-back meetings: a 1-hour slot books 55 minutes with a 5-minute gap."),
    "large_meeting_approval_over": Rule(
        "Meetings with more attendees than this need approval", 15, minimum=2, maximum=500, group="Meetings",
        module="cadence"),
    "recording_retention_months": Rule(
        "Keep recordings for (months)", 12, minimum=1, maximum=18, group="Meetings", module="cadence",
        company_only=True, help="Recordings are deleted after this; transcripts stay with the minutes."),
    "minutes_comments_visible_to_all": Rule(
        "Reviewers see each other's comments on draft minutes", False, "bool", group="Meetings", module="cadence",
        help="No: only the secretary sees review comments."),
    "signature_minutes": Rule(
        "Signature on minutes", "electronic", "choice", group="Signatures", company_only=True,
        choices=(("in_app", "Sign in the app"), ("electronic", "Electronic signature (Zoho Sign)"),
                 ("advanced", "Advanced electronic signature (TrustFactory)"))),
    "signature_resolutions": Rule(
        "Signature on resolutions", "electronic", "choice", group="Signatures", company_only=True,
        choices=(("in_app", "Sign in the app"), ("electronic", "Electronic signature (Zoho Sign)"),
                 ("advanced", "Advanced electronic signature (TrustFactory)"))),
}


def resolve(key, node):
    """(value, where it comes from) for a rule at a level. `where` is the level that set it, the country pack, or
    "Default"."""
    from org.models import Setting

    rule = RULES[key]
    chain = node.chain() if node is not None else []
    found = {s.node_id: s for s in Setting.objects.filter(key=key, node__in=chain)}
    for n in chain:
        if n.pk in found:
            return found[n.pk].value, n
    company = next((n for n in chain if n.level == "company"), None)
    profile = getattr(company, "profile", None) if company else None
    pack = profile.pack() if profile else None
    if pack and key in pack.defaults:
        return pack.defaults[key], pack
    return rule.default, None


def value(key, node):
    return resolve(key, node)[0]


def set_value(key, node, raw, user=None):
    """Save a level's own value (checked). Returns the value saved."""
    from org.models import Setting

    rule = RULES[key]
    if rule.company_only and node.level != "company":
        raise ValueError("This rule is set per company.")
    clean = rule.clean(raw)
    Setting.objects.update_or_create(node=node, key=key, defaults={"value": clean, "updated_by": user})
    return clean


def clear(key, node):
    """Back to the value from above (the level above, the country pack or the default)."""
    from org.models import Setting

    Setting.objects.filter(node=node, key=key).delete()
