from django.conf import settings


def app(request):
    from core import modules

    user = getattr(request, "user", None)
    can_switch = False
    signed_in = user is not None and user.is_authenticated
    if signed_in:
        can_switch = user.is_superuser or user.memberships.filter(active=True).count() > 1
    account = getattr(request, "account", None)
    module = modules.of_request(request) if account else None
    user_modules = modules.for_user(request) if account and signed_in else []
    return {
        "APP_NAME": settings.APP_NAME,
        "SUPPORT_EMAIL": settings.SUPPORT_EMAIL,
        "LOCKOUT_ATTEMPTS": settings.AXES_FAILURE_LIMIT,
        "account": account,
        "can_switch_account": can_switch,
        "read_only": _read_only(request, module),
        "section_module": module,                       # the module this page belongs to, or None (shared core)
        "user_modules": {m.key: m for m in user_modules},  # modules this user may use here
        "CADENCE_NAME": settings.CADENCE_NAME,
        "COMPLIANCE_NAME": settings.COMPLIANCE_NAME,
        "current_node": getattr(request, "org_node", None),
        "level_tree": _level_tree(account) if account and signed_in else [],
    }


def _level_tree(account):
    from org.models import OrgNode

    return OrgNode.tree()


def _read_only(request, module):
    """Why the module of this page is read-only (over its plan's limits), or "" when it isn't. On the shared core
    screens: every module that is read-only."""
    account = getattr(request, "account", None)
    if account is None or not getattr(getattr(request, "user", None), "is_authenticated", False):
        return ""
    from core.plan import over_limits, read_only_notes, read_only_text

    if module is not None:
        over = over_limits(account, module.key)
        return read_only_text(module.key, over) if over else ""
    return " ".join(read_only_notes(account))
