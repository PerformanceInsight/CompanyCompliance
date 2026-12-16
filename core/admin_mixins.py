"""Admin helpers for tables that live inside an account's schema."""


class AccountAdminMixin:
    """Hide an account table's admin when no account is chosen (its table only exists in account schemas)."""

    def _in_account(self, request):
        return getattr(request, "account", None) is not None

    def has_module_permission(self, request):
        return self._in_account(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._in_account(request) and super().has_view_permission(request, obj)

    def has_add_permission(self, request, *args):
        return self._in_account(request) and super().has_add_permission(request, *args)

    def has_change_permission(self, request, obj=None):
        return self._in_account(request) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._in_account(request) and super().has_delete_permission(request, obj)
