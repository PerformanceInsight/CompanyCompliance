from django import forms

from compliance.models import ComplianceType, Requirement
from org.models import OrgNode, PeopleGroup, Person

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class RequirementForm(forms.ModelForm):
    """New and Edit Requirement, within one company (the level chosen in the top bar)."""

    due_date = forms.DateField(label="Next due or expiry date", required=False, widget=DATE,
                               help_text="When it must next be done, or when the current one expires. Not needed "
                                         "for ongoing requirements.")

    class Meta:
        model = Requirement
        fields = ["name", "compliance_type", "node", "responsible", "notify_group", "frequency", "due_date",
                  "evidence_kind", "meeting_type", "report", "description", "active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        from cadence.models import MeetingType

        self.company = company
        nodes = OrgNode.objects.filter(path__startswith=company.path, active=True)
        self.fields["node"].queryset = nodes
        self.fields["node"].label_from_instance = lambda n: n.name if n.pk == company.pk else f"› {n.name}"
        self.fields["node"].empty_label = None
        types = ComplianceType.objects.filter(company=company)
        if not self.instance.pk:
            types = types.filter(active=True)
        self.fields["compliance_type"].queryset = types
        self.fields["responsible"].queryset = Person.objects.filter(kind=Person.USER, active=True)
        self.fields["responsible"].help_text = "Gets the alerts and adds the evidence."
        self.fields["notify_group"].queryset = PeopleGroup.objects.filter(node_id__in=[n.pk for n in nodes])
        self.fields["meeting_type"].queryset = MeetingType.objects.filter(company=company, active=True)
        if not self.instance.pk:
            del self.fields["active"]
        else:
            period = self.instance.open_period
            if period is not None:
                self.fields["due_date"].initial = period.due_date
            else:
                del self.fields["due_date"]


class EvidenceUploadForm(forms.Form):
    file = forms.FileField()
    title = forms.CharField(max_length=200, required=False, help_text="Empty = the file name.")


class CompleteForm(forms.Form):
    completed_on = forms.DateField(label="Done on", widget=DATE)
    next_due = forms.DateField(label="Next due date", required=False, widget=DATE,
                               help_text="Worked out from the frequency; change it if the new one is different "
                                         "(e.g. a new certificate's expiry date).")
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class TypeForm(forms.ModelForm):
    class Meta:
        model = ComplianceType
        fields = ["name", "active"]


# ---------------------------------------------------------------- registers and packs

from compliance.models import (DirectorEntry, Mandate, MandateHolder, OwnershipLink, Pack, Party,  # noqa: E402
                               ShareClass, ShareTransaction)


class PartyForm(forms.ModelForm):
    class Meta:
        model = Party
        fields = ["kind", "name", "id_number", "nationality", "address", "email", "person", "notes"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2}), "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, can_see_details=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = Person.objects.filter(active=True)
        if not can_see_details:
            for name in ("id_number", "address"):
                del self.fields[name]


def _resolutions(company):
    from cadence.models import Resolution

    return Resolution.objects.filter(company=company).exclude(status__in=["withdrawn", "failed", "lapsed"])


class DirectorForm(forms.ModelForm):
    class Meta:
        model = DirectorEntry
        fields = ["party", "role", "designation", "appointed", "ceased", "ceased_reason", "resolution", "notes"]
        widgets = {"appointed": DATE, "ceased": DATE, "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(kind=Party.NATURAL)
        self.fields["resolution"].queryset = _resolutions(company)
        self.fields["resolution"].help_text = "Optional. Until it is signed the entry shows as pending."


class ShareClassForm(forms.ModelForm):
    class Meta:
        model = ShareClass
        fields = ["name", "authorised", "par_value", "voting"]


class TransactionForm(forms.ModelForm):
    draft_resolution = forms.BooleanField(
        label="Draft the approving resolution now", required=False,
        help_text="Makes a written board resolution with this entry's details for you to circulate. The entry stays "
                  "pending until it is signed.")

    class Meta:
        model = ShareTransaction
        fields = ["kind", "date", "share_class", "from_party", "to_party", "shares", "consideration", "certificate",
                  "resolution", "draft_resolution", "prior_record", "note"]
        widgets = {"date": DATE}

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["share_class"].queryset = ShareClass.objects.filter(company=company)
        self.fields["share_class"].empty_label = None
        parties = Party.objects.exclude(company=company)
        self.fields["from_party"].queryset = parties
        self.fields["to_party"].queryset = parties
        self.fields["resolution"].queryset = _resolutions(company)
        self.fields["resolution"].label = "Approving resolution"
        self.fields["certificate"].label = "Paper certificate number"
        self.fields["certificate"].help_text = "Only for certificates issued outside this app."

    def clean(self):
        data = super().clean()
        if data.get("resolution") and data.get("draft_resolution"):
            self.add_error("draft_resolution", "A resolution is already chosen.")
        elif not (data.get("resolution") or data.get("draft_resolution") or data.get("prior_record")):
            raise forms.ValidationError("Every issue and transfer needs an approving resolution: choose it, tick "
                                        "Draft the Approving Resolution Now, or tick From Earlier Records.")
        return data


class LinkForm(forms.ModelForm):
    class Meta:
        model = OwnershipLink
        fields = ["owned", "owner", "percent", "basis", "valid_from", "valid_to"]
        widgets = {"valid_from": DATE, "valid_to": DATE}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owned"].queryset = Party.objects.filter(company__isnull=True).exclude(kind=Party.NATURAL)
        self.fields["owned"].label = "Owned party (trust or outside company)"
        self.fields["owner"].label = "Owner or beneficiary"
        self.fields["percent"].label = "Percentage"


class PackForm(forms.Form):
    kind = forms.ChoiceField(choices=Pack.KINDS, widget=forms.RadioSelect)
    title = forms.CharField(max_length=200)
    as_at = forms.DateField(label="As at", widget=DATE)
    period_from = forms.DateField(label="Minutes and resolutions from", widget=DATE)
    sections = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple)
    separate = forms.BooleanField(label="Separate PDFs in a zip file (instead of one combined PDF)", required=False)

    def __init__(self, *args, **kwargs):
        from compliance.packs import SECTIONS

        super().__init__(*args, **kwargs)
        self.fields["sections"].choices = [(k, t) for k, t, _ in SECTIONS]


class MandateForm(forms.ModelForm):
    class Meta:
        model = Mandate
        fields = ["kind", "name", "institution", "reference", "scope", "limit", "rule", "rule_note", "granted",
                  "resolution", "notes"]
        widgets = {"granted": DATE, "scope": forms.Textarea(attrs={"rows": 2}),
                   "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company, can_see_details=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["resolution"].queryset = _resolutions(company)
        self.fields["resolution"].help_text = "Optional. Until it is signed the mandate shows as pending."
        if not can_see_details:
            del self.fields["reference"]


class HolderForm(forms.ModelForm):
    class Meta:
        model = MandateHolder
        fields = ["party", "group", "capacity", "added", "removed", "resolution", "notes"]
        widgets = {"added": DATE, "removed": DATE}

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(kind=Party.NATURAL)
        self.fields["resolution"].queryset = _resolutions(company)
