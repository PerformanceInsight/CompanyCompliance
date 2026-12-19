"""Setup (Django admin, system administrators): compliance data for support. Day-to-day work is on the app's
screens. Evidence and alerts are read-only here: they are history."""
from django.contrib import admin

from core.admin_mixins import AccountAdminMixin

from .models import (AlertSent, ComplianceType, DirectorEntry, Evidence, Incident, Mandate, MandateHolder, OwnershipLink,
                     Pack, Party, Period, Requirement, ShareCertificate, ShareClass, ShareTransaction, Snapshot)


@admin.register(ComplianceType)
class ComplianceTypeAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "company", "active"]
    list_filter = ["company", "active"]


class PeriodInline(admin.TabularInline):
    model = Period
    extra = 0
    fields = ["due_date", "completed_on", "completed_by", "note"]
    readonly_fields = ["completed_on", "completed_by"]


@admin.register(Requirement)
class RequirementAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "node", "compliance_type", "responsible", "frequency", "evidence_kind", "active"]
    list_filter = ["compliance_type", "frequency", "evidence_kind", "active"]
    search_fields = ["name"]
    inlines = [PeriodInline]

    def has_delete_permission(self, request, obj=None):
        return False   # kept with their history: make one inactive instead


class ReadOnly(AccountAdminMixin, admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Evidence)
class EvidenceAdmin(ReadOnly):
    list_display = ["__str__", "period", "kind", "added_by", "added"]


@admin.register(AlertSent)
class AlertSentAdmin(ReadOnly):
    list_display = ["period", "step", "person", "sent"]


@admin.register(Incident)
class IncidentAdmin(ReadOnly):
    list_display = ["node", "start", "end", "most_items"]


@admin.register(Snapshot)
class SnapshotAdmin(ReadOnly):
    list_display = ["node", "date", "total", "non_compliant"]
    list_filter = ["node"]


@admin.register(Party)
class PartyAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "kind", "company", "person"]
    list_filter = ["kind"]
    search_fields = ["name"]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DirectorEntry)
class DirectorEntryAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["party", "company", "role", "appointed", "ceased"]
    list_filter = ["company", "role"]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ShareClass)
class ShareClassAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "company", "authorised", "voting"]


@admin.register(ShareTransaction)
class ShareTransactionAdmin(ReadOnly):
    list_display = ["date", "company", "kind", "share_class", "from_party", "to_party", "shares"]
    list_filter = ["company", "kind"]


@admin.register(OwnershipLink)
class OwnershipLinkAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["owner", "owned", "percent", "valid_from", "valid_to"]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Pack)
class PackAdmin(ReadOnly):
    list_display = ["title", "company", "kind", "as_at", "created"]


class MandateHolderInline(admin.TabularInline):
    model = MandateHolder
    extra = 0
    fields = ["party", "group", "capacity", "added", "removed", "resolution"]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Mandate)
class MandateAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ["name", "company", "kind", "granted", "revoked"]
    list_filter = ["company", "kind"]
    inlines = [MandateHolderInline]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ShareCertificate)
class ShareCertificateAdmin(ReadOnly):
    list_display = ["number", "company", "holder", "share_class", "shares", "status", "issued_on", "cancelled_on"]
    list_filter = ["status"]
