"""Permissions per account.

Django's ModelBackend reads global groups and user permissions. This backend replaces both
with the roles the user holds in the account currently in use (the schema the request runs in).
Outside an account (public schema) a normal user has no permissions; superusers always have all.
"""
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import Permission
from django.db import connection
from django.db.models import Q
from django_tenants.utils import get_public_schema_name


def _in_account():
    return connection.schema_name != get_public_schema_name()


class AccountRoleBackend(ModelBackend):
    def _get_user_permissions(self, user_obj):
        return Permission.objects.none()  # global user permissions are not used

    def _get_group_permissions(self, user_obj):
        if not _in_account():
            return Permission.objects.none()
        from access.models import Role

        roles = Role.objects.filter(Q(users=user_obj) | Q(groups__members=user_obj))
        return Permission.objects.filter(account_roles__in=roles)

    def _get_permissions(self, user_obj, obj, from_name):
        if not user_obj.is_active or user_obj.is_anonymous or obj is not None:
            return set()
        cache_name = f"_{from_name}_perm_cache_{connection.schema_name}"
        if not hasattr(user_obj, cache_name):
            if user_obj.is_superuser:
                perms = Permission.objects.all()
            else:
                perms = getattr(self, f"_get_{from_name}_permissions")(user_obj)
            perms = perms.values_list("content_type__app_label", "codename").order_by()
            setattr(user_obj, cache_name, {f"{ct}.{name}" for ct, name in perms})
        return getattr(user_obj, cache_name)

    def get_all_permissions(self, user_obj, obj=None):
        if not user_obj.is_active or user_obj.is_anonymous or obj is not None:
            return set()
        cache_name = f"_perm_cache_{connection.schema_name}"
        if not hasattr(user_obj, cache_name):
            setattr(user_obj, cache_name, {*self.get_user_permissions(user_obj), *self.get_group_permissions(user_obj)})
        return getattr(user_obj, cache_name)

    def with_perm(self, *args, **kwargs):
        raise NotImplementedError("Look up users through the account's groups and roles instead.")
