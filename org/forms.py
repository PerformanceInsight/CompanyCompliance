from django import forms

from access.models import UserGroup
from core.widgets import ChipSelectMultiple
from org.models import CompanyProfile, OrgNode, PeopleGroup, Person, RoleAssignment


class LevelChoice(forms.ModelChoiceField):
    """A level of the tree, shown indented under its parent (tree order)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("queryset", OrgNode.objects.filter(active=True).order_by("path"))
        super().__init__(*args, **kwargs)

    def label_from_instance(self, obj):
        return "\u2003" * obj.depth + obj.name


class NodeForm(forms.ModelForm):
    class Meta:
        model = OrgNode
        fields = ["name", "active"]


class ProfileForm(forms.ModelForm):
    class Meta:
        model = CompanyProfile
        fields = ["registered_name", "registration_number", "country", "financial_year_end", "registered_office"]
        widgets = {"registered_office": forms.Textarea(attrs={"rows": 3})}


class AddLevelForm(forms.Form):
    name = forms.CharField(max_length=200)


class InviteForm(forms.Form):
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    job_title = forms.CharField(max_length=150, required=False)
    home = LevelChoice(label="Works at", required=False, empty_label="–")
    cadence_access = forms.BooleanField(required=False, initial=True)
    compliance_access = forms.BooleanField(required=False)
    groups = forms.ModelMultipleChoiceField(UserGroup.objects.none(), required=False, label="User groups",
                                            widget=ChipSelectMultiple(add_label="Add group…"),
                                            help_text="The user groups decide what this person may see and do.")

    def __init__(self, *args, modules=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["groups"].queryset = UserGroup.objects.all()
        for m in modules:
            self.fields[m.person_field].label = f"Uses {m.name}"


class PersonForm(forms.ModelForm):
    """A person's own details here. For a user whose login is also used elsewhere, name and email come from the
    login and are not changed here."""

    groups = forms.ModelMultipleChoiceField(UserGroup.objects.none(), required=False, label="User groups",
                                            widget=ChipSelectMultiple(add_label="Add group…"),
                                            help_text="The user groups decide what this person may see and do.")

    class Meta:
        model = Person
        fields = ["first_name", "last_name", "email", "job_title", "organisation", "home", "cadence_access",
                  "compliance_access", "hourly_rate", "active"]

    def __init__(self, *args, modules=(), show_rate=False, can_edit_login=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["home"] = LevelChoice(label="Works at", required=False, empty_label="–",
                                          initial=self.instance.home_id)
        person = self.instance
        if person.kind == Person.EXTERNAL:
            for name in ("cadence_access", "compliance_access", "groups", "hourly_rate"):
                self.fields.pop(name, None)
        else:
            self.fields.pop("organisation")
            self.fields["groups"].queryset = UserGroup.objects.all()
            if person.user_id:
                self.fields["groups"].initial = UserGroup.objects.filter(members=person.user)
            for m in modules:
                self.fields[m.person_field].label = f"Uses {m.name}"
            if not can_edit_login:
                for name in ("first_name", "last_name", "email"):
                    self.fields[name].disabled = True
                    self.fields[name].help_text = "From the login, which is also used elsewhere."
            self.fields["active"].label = "Has access to this account"
        if not show_rate:
            self.fields.pop("hourly_rate", None)


class ExternalForm(forms.ModelForm):
    home = LevelChoice(label="Works with", required=False, empty_label="–",
                       help_text="The company they work with, e.g. as its auditors.")

    class Meta:
        model = Person
        fields = ["first_name", "last_name", "email", "organisation", "job_title", "home"]


class GroupForm(forms.ModelForm):
    node = LevelChoice(label="Level")

    class Meta:
        model = PeopleGroup
        fields = ["name", "node", "description", "members"]
        widgets = {"members": ChipSelectMultiple(add_label="Add person…")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["members"].queryset = Person.objects.filter(active=True)
        self.fields["members"].required = False


class RoleForm(forms.ModelForm):
    node = LevelChoice(label="At")

    class Meta:
        model = RoleAssignment
        fields = ["role", "node"]
