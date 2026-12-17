"""Default groups and roles for a new account. Run inside the account (tenant_context).

Safe to run again: it only adds what is missing, and tops up each default role with permissions for screens added
since (e.g. after a module gets new tables, run `manage.py refresh_default_roles`). It never removes anything an
administrator set up. Roles say WHAT someone may do; org.RoleAssignment says WHERE (company admin, manager,
compliance group at a level).
"""
from django.contrib.auth.models import Permission

# Apps whose permissions an account can hand out.
ACCOUNT_APPS = ["access", "org", "records", "cadence", "compliance"]

DEFAULT_ROLES = {
    "Administrator": "Full access to Admin: organisation, people, groups, roles, rules, security and licences.",
    "Meeting User": "Works with meetings in Cadence Insight (from the meeting screens' permissions).",
    "Compliance User": "Works with requirements, evidence and registers in Company Compliance Insight.",
    "Read Only": "Views everything except cost rates.",
}

DEFAULT_GROUPS = {
    "Administrators": ["Administrator"],
    "Everyone": ["Meeting User", "Compliance User"],
    "Read Only": ["Read Only"],
}

NOT_DEFAULT = {"view_restricted_personal_data"}
# Admin-only parts of Cadence Insight: meeting type rules, calendar connections, seeing every meeting.
ADMIN_ONLY = {"add_meetingtype", "change_meetingtype", "delete_meetingtype", "add_calendarconnection",
              "change_calendarconnection", "delete_calendarconnection", "view_calendarconnection",
              "view_all_meetings",
              # ID numbers and addresses in the registers (POPIA): Administrators only by default
              "view_party_details"}


def _perms(*, apps=ACCOUNT_APPS, actions=None):
    qs = Permission.objects.filter(content_type__app_label__in=apps).exclude(codename__in=NOT_DEFAULT)
    if actions:
        from django.db.models import Q

        q = Q()
        for action in actions:
            q |= Q(codename__startswith=f"{action}_")
        qs = qs.filter(q)
    return qs


def default_role_permissions():
    security_log = Permission.objects.filter(content_type__app_label="accounts", codename="view_securityevent")
    view_core = _perms(apps=["org", "records"], actions=["view"]).exclude(codename="view_rates")
    documents = _perms(apps=["records"], actions=["add"]).filter(codename="add_document")
    return {
        "Administrator": [*_perms(), *security_log],
        "Meeting User": [*_perms(apps=["cadence"]).exclude(codename__in=ADMIN_ONLY), *view_core, *documents],
        "Compliance User": [*_perms(apps=["compliance"]).exclude(codename__in=ADMIN_ONLY), *view_core, *documents],
        "Read Only": [*_perms(actions=["view"]).exclude(codename__in={"view_rates", *ADMIN_ONLY})],
    }


def create_default_groups_and_roles():
    """Create missing default roles and groups, and give each default role the default permissions it has
    never had before (e.g. for new screens). Permissions an administrator removed are not given back."""
    from access.models import AppliedDefault, Role, UserGroup

    roles = {}
    for name, description in DEFAULT_ROLES.items():
        roles[name], _ = Role.objects.get_or_create(name=name, defaults={"description": description})
    for name, perms in default_role_permissions().items():
        applied = set(AppliedDefault.objects.filter(role_name=name).values_list("permission_id", flat=True))
        new = [p for p in perms if p.pk not in applied]
        roles[name].permissions.add(*new)
        AppliedDefault.objects.bulk_create([AppliedDefault(role_name=name, permission=p) for p in new],
                                           ignore_conflicts=True)
    for name, role_names in DEFAULT_GROUPS.items():
        group, _ = UserGroup.objects.get_or_create(name=name)
        group.roles.add(*[roles[r] for r in role_names])


def add_to_group(user, group_name):
    from access.models import UserGroup

    UserGroup.objects.get(name=group_name).members.add(user)
