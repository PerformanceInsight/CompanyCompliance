from datetime import datetime

from django import forms
from django.utils import timezone

from cadence.models import CalendarConnection, Item, Meeting, MeetingSeries, MeetingType
from org.forms import LevelChoice
from org.models import OrgNode, PeopleGroup, Person

SLOTS = [(30, "30 minutes"), (45, "45 minutes"), (60, "1 hour"), (90, "1½ hours"), (120, "2 hours"),
         (180, "3 hours"), (240, "4 hours")]


def people_qs():
    return Person.objects.filter(active=True)


class PersonChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        extra = obj.job_title or (obj.organisation if obj.kind == Person.EXTERNAL else "")
        return f"{obj.name} ({extra})" if extra else obj.name


class MeetingForm(forms.ModelForm):
    """Basics: type, level, title, purpose, when, where, roles, recording."""

    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    slot_minutes = forms.TypedChoiceField(label="Slot", choices=SLOTS, coerce=int, initial=60)
    recurrence = forms.ChoiceField(label="Repeats", choices=MeetingSeries.RECURRENCE, required=False,
                                   help_text="Used to suggest the next meeting's date in the room.")
    node = LevelChoice(label="Level", help_text="The company or business unit the meeting belongs to.")

    class Meta:
        model = Meeting
        fields = ["meeting_type", "node", "title", "purpose", "objectives", "venue", "location", "online_link",
                  "recording_on", "owner", "organiser", "chair", "secretary"]
        widgets = {"purpose": forms.Textarea(attrs={"rows": 2}), "objectives": forms.Textarea(attrs={"rows": 3})}
        field_classes = {"owner": PersonChoice, "organiser": PersonChoice, "chair": PersonChoice,
                         "secretary": PersonChoice}
        help_texts = {"location": "E.g. Boardroom, Centurion.",
                      "online_link": "Only for another online link; Teams and Zoho links come from the calendar "
                                     "once your company is connected (Admin › Integrations).",
                      "recording_on": "Switched off: no recording notice, no audio and no transcript."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["meeting_type"].queryset = MeetingType.objects.filter(active=True).select_related("company")
        self.fields["meeting_type"].label_from_instance = (
            lambda t: t.name if OrgNode.companies().count() < 2 else f"{t.name} ({t.company})")
        internal = people_qs().filter(kind=Person.USER)
        for name in ("owner", "organiser", "chair", "secretary"):
            self.fields[name].queryset = internal
        self.fields["chair"].required = True
        self.fields["organiser"].required = True
        self.fields["owner"].required = True
        if self.instance.pk:
            local = timezone.localtime(self.instance.start)
            self.initial.setdefault("date", local.date())
            self.initial.setdefault("time", local.time().replace(second=0, microsecond=0))
            self.initial.setdefault("slot_minutes", self.instance.slot_minutes)
            self.initial.setdefault("recurrence", self.instance.series.recurrence)
            self.fields["meeting_type"].disabled = True
            self.fields["node"].disabled = True
        if self.instance.pk and not self.instance.editable:
            for f in self.fields.values():
                f.disabled = True

    def clean(self):
        data = super().clean()
        if data.get("date") and data.get("time"):
            data["start"] = timezone.make_aware(datetime.combine(data["date"], data["time"]))
        t, node = data.get("meeting_type"), data.get("node")
        if t and node and node.company != t.company:
            self.add_error("node", f"The {t} type belongs to {t.company}; choose a level of that company.")
        if data.get("venue") == Meeting.OTHER_LINK and not data.get("online_link"):
            self.add_error("online_link", "Type the link people use to join.")
        return data


class AttendeeAddForm(forms.Form):
    person = PersonChoice(queryset=Person.objects.none(), required=False, empty_label="Add a person…")
    group = forms.ModelChoiceField(queryset=PeopleGroup.objects.none(), required=False, empty_label="Add a group…")
    key = forms.BooleanField(required=False, label="Key attendee")
    reason = forms.CharField(max_length=200, required=False, label="Why they are here")

    def __init__(self, *args, meeting=None, **kwargs):
        super().__init__(*args, **kwargs)
        taken = meeting.attendees.values_list("person_id", flat=True) if meeting else []
        self.fields["person"].queryset = people_qs().exclude(pk__in=taken)
        self.fields["group"].queryset = PeopleGroup.objects.select_related("node")

    def clean(self):
        data = super().clean()
        if not data.get("person") and not data.get("group"):
            raise forms.ValidationError("Choose a person or a group.")
        return data


class TablePointForm(forms.Form):
    WHAT = [("point", "Agenda point"), (Item.DECISION, "Proposed decision"), (Item.RISK, "Risk"),
            (Item.ISSUE, "Issue"), (Item.ACTION, "Action")]
    what = forms.ChoiceField(choices=WHAT, label="What are you tabling?")
    title = forms.CharField(max_length=250)
    details = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    agenda_item = forms.TypedChoiceField(label="Agenda point it is about", required=False, coerce=int,
                                         empty_value=None)
    minutes = forms.IntegerField(min_value=1, max_value=240, required=False,
                                 help_text="Agenda points: minutes needed.")

    def __init__(self, *args, agenda=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["agenda_item"].choices = [("", "–")] + [(it.pk, f"{it.no} {it.title}") for it in agenda]


class MeetingTypeForm(forms.ModelForm):
    fixed_points_text = forms.CharField(label="Fixed agenda points", required=False,
                                        widget=forms.Textarea(attrs={"rows": 3}),
                                        help_text="One per line; every new meeting of this type starts with them.")

    class Meta:
        model = MeetingType
        fields = ["name", "body", "active", "default_minutes", "default_group", "members_are_key", "purpose",
                  "objectives", "chair_approves_agenda", "record_default", "quorum_basis", "quorum_value",
                  "quorum_of", "inquorate_rule", "vote_basis", "ordinary_percent", "special_percent", "notify_over",
                  "review_days", "tabling_cutoff_hours", "previous_minutes_step", "next_meeting_step"]
        widgets = {"purpose": forms.Textarea(attrs={"rows": 2}), "objectives": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        company = company or self.instance.company
        self.fields["default_group"].queryset = PeopleGroup.objects.filter(
            node__in=company.subtree()) if company else PeopleGroup.objects.none()
        self.initial.setdefault("fixed_points_text", "\n".join(self.instance.fixed_points or []))

    def clean_fixed_points_text(self):
        return [x.strip()[:250] for x in self.cleaned_data["fixed_points_text"].splitlines() if x.strip()]

    def save(self, commit=True):
        self.instance.fixed_points = self.cleaned_data["fixed_points_text"]
        return super().save(commit)


class ItemUpdateForm(forms.Form):
    status = forms.ChoiceField()
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}),
                               label="Target or review date")
    responsible = PersonChoice(queryset=Person.objects.none(), required=False, label="Responsible person")
    progress = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False, label="Latest update")

    def __init__(self, *args, item=None, can_reassign=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = item.status_choices()
        self.initial.update({"status": item.status, "due_date": item.due_date, "responsible": item.responsible,
                             "progress": item.progress})
        self.fields["responsible"].queryset = people_qs()
        if not can_reassign:
            del self.fields["responsible"]


class ConnectionChoice(forms.Form):
    company = LevelChoice(queryset=OrgNode.companies())
    provider = forms.ChoiceField(choices=CalendarConnection.PROVIDERS)
