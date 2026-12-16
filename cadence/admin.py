"""Setup (Django admin, system administrators): meeting data for support. Day-to-day work is on the app's screens."""
from django.contrib import admin

from core.admin_mixins import AccountAdminMixin

from .models import AgendaItem, Attendee, CalendarConnection, Item, Meeting, MeetingSeries, MeetingType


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
