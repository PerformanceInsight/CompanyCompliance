"""What each module's plan allows: features and read-only (tiers Free, Starter, Professional, Enterprise per module).

Reused from Safety Compliance Insight, per module. The licence's certificate lists the features the module's tier
includes (each tier has the lower tiers' features too); the limits (companies, users) are in core/licence.py.

- `has(account, module, name)`: the module's plan includes a feature. Everything is allowed when licences are off
  (LICENSING_URL empty), and for a paid certificate issued before tiers had features.
- `feature_required(module, name)`: a view the plan must include; otherwise a page says which plan adds it.
- Read-only: a module with more than its plan allows (a lapse to the free tier, or a downgrade) may still be viewed,
  exported and downloaded, but nothing in it can be added or changed until the account is back within the limits
  or has a bigger licence (`ReadOnlyMiddleware`). The shared core screens stay open (they are how an account gets
  back within its limits: deactivating companies or taking users' access away), and adding a company or a user
  beyond a limit is refused there anyway (core/licence.py check_room). Reminders of that module pause meanwhile.
  Nothing is ever deleted.
"""
from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect, render

from core import modules

# Per module, name: (what it is, the first tier that has it). Keep in step with the licensing service's catalogue
# (licensing/catalogue.py) once the Cadence and Compliance tiers are agreed; empty until then.
FEATURES = {
    modules.CADENCE: {},
    modules.COMPLIANCE: {},
}


def features_of(module):
    return FEATURES.get(module, {})


def features(account, module):
    """The plan's feature names, or None for "everything" (licences off, or a certificate without features)."""
    from core.licence import enabled

    if not enabled() or account is None:
        return None
    sub = account.current_subscription(module)
    if sub is None:
        return set()
    return sub.features


def has(account, module, name) -> bool:
    found = features(account, module)
    return found is None or name in found


def label(name, module=None) -> str:
    for mod, feats in FEATURES.items():
        if (module is None or mod == module) and name in feats:
            return feats[name][0]
    return name.replace("_", " ").capitalize()


def tier_of(name, module=None) -> str:
    for mod, feats in FEATURES.items():
        if (module is None or mod == module) and name in feats:
            return feats[name][1]
    return ""


def feature_required(module, name):
    """For views: the module's plan must include the feature, else a page explains which plan adds it."""
    def decorate(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            account = getattr(request, "account", None)
            if account is not None and not has(account, module, name):
                return upgrade_page(request, module, name)
            return view(request, *args, **kwargs)
        return wrapper
    return decorate


def upgrade_page(request, module, name):
    account = getattr(request, "account", None)
    sub = account.current_subscription(module) if account else None
    return render(request, "core/upgrade.html", {
        "feature": label(name, module), "tier": tier_of(name, module), "plan": sub.plan if sub else "Free",
        "module": modules.get(module), "can_manage": request.user.has_perm("access.manage_account_users"),
    }, status=403)


# -- read-only when over the limits

def over_limits(account, module):
    """[{name, used, limit}] for every limit the module is over (empty when licences are off)."""
    from core.licence import COUNTERS, enabled, usage

    if not enabled() or account is None:
        return []
    sub = account.current_subscription(module)
    if sub is None:
        return []
    used = usage(account, module)
    out = []
    for key, name in COUNTERS.items():
        cap = sub.limit(key)
        if cap is not None and used.get(key, 0) > cap:
            out.append({"key": key, "name": name, "used": used[key], "limit": cap})
    return out


def read_only(account, module) -> bool:
    return bool(over_limits(account, module))


def read_only_text(module, over) -> str:
    parts = [f"{o['used']} {o['name']} (the plan allows {o['limit']})" for o in over]
    return (f"{modules.get(module).name} is read-only: this account has " + "; ".join(parts) + ". You can still "
            "view, export and download everything. Deactivate some, or add a bigger licence on the Licence page, "
            "to carry on.")


def read_only_notes(account):
    """One sentence per module that is read-only."""
    notes = []
    for m in modules.available(account):
        over = over_limits(account, m.key)
        if over:
            notes.append(read_only_text(m.key, over))
    return notes


SAFE = {"GET", "HEAD", "OPTIONS"}


class ReadOnlyMiddleware:
    """After LicenceMiddleware: a module over its plan's limits can't change anything in its own screens (URL
    namespace of the module). Each page shows why (context processor `core.context_processors.app`)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        account = getattr(request, "account", None)
        if request.method in SAFE or account is None or request.user.is_superuser:
            return None
        module = modules.of_request(request)
        if module is None:
            return None
        over = over_limits(account, module.key)
        if not over:
            return None
        messages.error(request, read_only_text(module.key, over))
        return redirect(request.META.get("HTTP_REFERER") or "/")
