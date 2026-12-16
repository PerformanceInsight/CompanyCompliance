from django.contrib import admin
from django.contrib.auth.models import Permission

from accounts.models import User
from core.admin_mixins import AccountAdminMixin
from .models import Role, UserGroup
from .setup import ACCOUNT_APPS


def _account_users(request):
    """Only people who may enter this account can be put in its groups and roles."""
    return User.objects.filter(memberships__account=request.account, memberships__active=True).order_by(
        "first_name", "last_name", "username"
    )


@admin.register(Role)
class RoleAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("name", "description")
    search_fields = ("name",)
    filter_horizontal = ("permissions", "users")

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "permissions":
            kwargs["queryset"] = Permission.objects.filter(content_type__app_label__in=ACCOUNT_APPS).select_related(
                "content_type"
            )
        elif db_field.name == "users":
            kwargs["queryset"] = _account_users(request)
        field = super().formfield_for_manytomany(db_field, request, **kwargs)
        if db_field.name == "permissions":
            # "Can view restricted personal data" reads better than "Users, Groups and Roles | role | Can view ...":
            # the permission's own name already says what it is about.
            field.label_from_instance = lambda p: p.name
        return field


@admin.register(UserGroup)
class UserGroupAdmin(AccountAdminMixin, admin.ModelAdmin):
    list_display = ("name", "description", "role_list", "member_count")
    search_fields = ("name",)
    filter_horizontal = ("members", "roles")

    @admin.display(description="Roles")
    def role_list(self, obj):
        return ", ".join(r.name for r in obj.roles.all())

    @admin.display(description="Members")
    def member_count(self, obj):
        return obj.members.count()

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "members":
            kwargs["queryset"] = _account_users(request)
        return super().formfield_for_manytomany(db_field, request, **kwargs)
