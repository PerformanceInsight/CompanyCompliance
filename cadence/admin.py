"""Setup (Django admin, system administrators): meeting data for support. Day-to-day work is on the app's screens."""
from django.contrib import admin

from core.admin_mixins import AccountAdminMixin

from .models import (AgendaItem, Attendee, CalendarConnection, Item, Meeting, MeetingSeries, MeetingType, MinutesVersion,
                     Recording, Resolution, ResolutionVote, SignRequest)


@admin.register(MeetingType)
class MeetingTypeAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "company", "body", "chair_approves_agenda", "record_default", "active"]
    list_filter = ["company", "body", "active"]


@admin.register(MeetingSeries)
class MeetingSeriesAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["title", "meeting_type", "node", "recurrence"]


class AttendeeInline(admin.TabularInline):
    model = Attendee
    extra = 0
    fields = ["person", "key", "reason", "response", "attendance", "minutes_late"]


@admin.register(Meeting)
class MeetingAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["title", "start", "meeting_type", "node", "status"]
    list_filter = ["status", "meeting_type"]
    search_fields = ["title"]
    inlines = [AttendeeInline]


@admin.register(AgendaItem)
class AgendaItemAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["title", "meeting", "section", "order", "source"]
    list_filter = ["section", "source"]


@admin.register(Item)
class ItemAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["code", "title", "kind", "status", "responsible", "due_date", "home_meeting"]
    list_filter = ["kind", "status"]
    search_fields = ["title"]


@admin.register(CalendarConnection)
class CalendarConnectionAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["company", "provider", "account_email", "connected"]
    exclude = ["token"]


@admin.register(SignRequest)
class SignRequestAdmin(AccountAdminMixin, admin.ModelAdmin):
    """For support: Zoho Sign requests and where they stand. Never deleted."""
    list_display = ["kind", "signer_name", "status", "zoho_status", "sent_at", "finished_at", "applied"]
    list_filter = ["kind", "status"]
    readonly_fields = [f.name for f in SignRequest._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Recording)
class RecordingAdmin(AccountAdminMixin, admin.ModelAdmin):
    """For support: what was recorded and where transcription stands. Audio is handed out on the Transcript page."""
    list_display = ["meeting", "part", "status", "seconds", "t_status", "keep_until"]
    list_filter = ["status", "t_status"]
    readonly_fields = [f.name for f in Recording._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MinutesVersion)
class MinutesVersionAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["meeting", "number", "status", "signed_at", "sent_out"]
    list_filter = ["status"]
    readonly_fields = [f.name for f in MinutesVersion._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ResolutionVoteInline(admin.TabularInline):
    model = ResolutionVote
    extra = 0
    can_delete = False
    readonly_fields = [f.name for f in ResolutionVote._meta.fields]


@admin.register(Resolution)
class ResolutionAdmin(AccountAdminMixin, admin.ModelAdmin):
    """Read-only: resolutions change only through their screens (votes, signatures, register numbers)."""
    list_display = ["number", "title", "company", "kind", "route", "status", "signed_at"]
    list_filter = ["status", "route", "kind"]
    readonly_fields = [f.name for f in Resolution._meta.fields]
    inlines = [ResolutionVoteInline]

    def has_delete_permission(self, request, obj=None):
        return False
