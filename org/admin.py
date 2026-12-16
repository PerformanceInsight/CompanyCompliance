"""Setup views of the shared core. Day-to-day work is on Admin (the app's own screens); Setup is for system
administrators and for looking things up."""
from django.contrib import admin

from core.admin_mixins import AccountAdminMixin
from .models import CompanyProfile, CountryPack, ImpactMatrix, OrgNode, PeopleGroup, Person, RoleAssignment, Setting


class ProfileInline(admin.StackedInline):
    model = CompanyProfile
    extra = 0
    can_delete = False


@admin.register(OrgNode)
class OrgNodeAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("name", "level", "parent", "active")
    list_filter = ("level", "active")
    search_fields = ("name",)
    inlines = [ProfileInline]

    def has_delete_permission(self, request, obj=None):
        return False  # levels are deactivated, never deleted: their history stays


@admin.register(CountryPack)
class CountryPackAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("name", "country", "version", "published")

    def has_change_permission(self, request, obj=None):
        return False  # packs come from the code (org/country_packs.py), versioned

    def has_add_permission(self, request, *args):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Setting)
class SettingAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("key", "node", "value", "updated_by", "updated")
    list_filter = ("key",)


@admin.register(ImpactMatrix)
class ImpactMatrixAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("node", "size", "version", "active", "created")
    readonly_fields = [f.name for f in ImpactMatrix._meta.fields]

    def has_add_permission(self, request, *args):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Person)
class PersonAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("__str__", "kind", "email", "home", "cadence_access", "compliance_access", "active")
    list_filter = ("kind", "active", "cadence_access", "compliance_access")
    search_fields = ("first_name", "last_name", "email")
    exclude = ("hourly_rate",)


@admin.register(PeopleGroup)
class PeopleGroupAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("name", "node")
    filter_horizontal = ("members",)


@admin.register(RoleAssignment)
class RoleAssignmentAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("person", "role", "node")
    list_filter = ("role",)
