"""The two modules on the shared core, each licensed separately (one licence per module).

- Cadence Insight (`cadence`): meetings. Company Compliance Insight (`compliance`).
- An account may use a module when it has a licence for it, or always while licences are off (LICENSING_URL empty).
  With licences on, a module without a licence gets its free licence the first time an Administrator opens the
  account (core/licence.py `fall_back`), so a module is never locked: over its limits it is read-only.
- A person (org.Person) is given access per module; users count per module against that module's licence.
- Each module's screens live under its own URL namespace (`cadence:`, `compliance:`), so read-only and the brand in
  the top bar follow the section the page belongs to.
"""
from dataclasses import dataclass

from django.conf import settings

CADENCE, COMPLIANCE = "cadence", "compliance"


@dataclass(frozen=True)
class Module:
    key: str
    setting_name: str
    logo: str            # static file for the brand mark in the top bar
    person_field: str    # org.Person field: has access to this module

    @property
    def name(self):
        return getattr(settings, self.setting_name)

    @property
    def product(self):
        return settings.LICENSING_MODULES[self.key]["product"]

    @property
    def api_key(self):
        return settings.LICENSING_MODULES[self.key]["api_key"]


MODULES = {
    CADENCE: Module(CADENCE, "CADENCE_NAME", "core/img/logo-cadence.svg", "cadence_access"),
    COMPLIANCE: Module(COMPLIANCE, "COMPLIANCE_NAME", "core/img/logo-compliance.svg", "compliance_access"),
}


def get(key) -> Module:
    return MODULES[key]


def all_modules():
    return list(MODULES.values())


def available(account):
    """Modules this account may use: every module with a licence, or all while licences are off."""
    from core.licence import enabled

    if account is None:
        return []
    if not enabled():
        return all_modules()
    have = set(account.subscriptions.exclude(licence_id="").values_list("module", flat=True))
    return [m for m in all_modules() if m.key in have]


def for_user(request):
    """Modules the signed-in user may use in the current account: licensed, and the person has access to it.
    System administrators see every licensed module."""
    account = getattr(request, "account", None)
    mods = available(account)
    user = request.user
    if not mods or user.is_superuser:
        return mods
    from org.models import Person

    person = Person.objects.filter(user=user).first()
    if person is None:
        return []
    return [m for m in mods if getattr(person, m.person_field)]


def of_request(request):
    """The module whose section this page is in (by URL namespace), or None for the shared core screens."""
    match = getattr(request, "resolver_match", None)
    if match and match.namespace in MODULES:
        return MODULES[match.namespace]
    return None
