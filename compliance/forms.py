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
                  "evidence_kind", "meeting_type", "description", "active"]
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
