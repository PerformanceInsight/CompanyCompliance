from django.contrib import admin

from core.admin_mixins import AccountAdminMixin
from .models import AuditEvent, Document, Notification


class ReadOnly(AccountAdminMixin, admin.ModelAdmin):
    def has_add_permission(self, request, *args):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnly):
    list_display = ("at", "username", "action", "table", "object_repr")
    list_filter = ("action", "table")
    search_fields = ("object_repr", "username")
    date_hierarchy = "at"
    list_per_page = 100


@admin.register(Notification)
class NotificationAdmin(ReadOnly):
    list_display = ("created", "email", "kind", "subject", "status")
    list_filter = ("status", "kind")
    search_fields = ("email", "subject")


@admin.register(Document)
class DocumentAdmin(ReadOnly):
    list_display = ("title", "version", "current", "node", "uploaded_by", "uploaded")
    search_fields = ("title", "original_name")
