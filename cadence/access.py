"""Who may see and do what with a meeting (on top of the Django permissions from the account's roles).

- See: people invited or holding a role in it, managers and company admins at its level or above, anyone with
  `cadence.view_all_meetings`, system administrators.
- Run (edit set-up and agenda, drive the room): owner, organiser, chair, secretary (with `cadence.change_meeting`),
  and company admins at its level.
- Approve: the chair (chair approval), a manager or company admin at its level (size approval).
"""
from django.db.models import Q

from org.models import OrgNode, Person, RoleAssignment


def person_of(user):
    return Person.for_user(user)


def _role_nodes(person, roles):
    if person is None:
        return OrgNode.objects.none()
    q = Q(pk__in=[])
    for a in person.role_assignments.filter(role__in=roles).select_related("node"):
        q |= Q(path__startswith=a.node.path)
    return OrgNode.objects.filter(q)


def visible_meetings(user, qs=None):
    from cadence.models import Meeting

    qs = Meeting.objects.all() if qs is None else qs
    if user.is_superuser or user.has_perm("cadence.view_all_meetings"):
        return qs
    person = person_of(user)
    if person is None:
        return qs.none()
    nodes = _role_nodes(person, [RoleAssignment.MANAGER, RoleAssignment.COMPANY_ADMIN])
    return qs.filter(Q(attendees__person=person) | Q(owner=person) | Q(organiser=person) | Q(chair=person)
                     | Q(secretary=person) | Q(node__in=nodes)).distinct()


def can_see(user, meeting):
    return visible_meetings(user).filter(pk=meeting.pk).exists()


def is_admin_at(person, node):
    return person is not None and person.has_role(RoleAssignment.COMPANY_ADMIN, node)


def can_run(user, meeting):
    """May change the set-up and agenda, and drive the room."""
    if user.is_superuser:
        return True
    if not user.has_perm("cadence.change_meeting"):
        return False
    person = person_of(user)
    if person is None:
        return False
    return person in meeting.people_in_roles() or is_admin_at(person, meeting.node)


def can_approve_as_chair(user, meeting):
    person = person_of(user)
    return person is not None and meeting.chair_id == person.pk


def can_approve_size(user, meeting):
    person = person_of(user)
    if person is None:
        return False
    return (person.has_role(RoleAssignment.MANAGER, meeting.node)
            or person.has_role(RoleAssignment.COMPANY_ADMIN, meeting.node))


def can_update_item(user, item):
    """The responsible person, or whoever runs its home meeting."""
    person = person_of(user)
    if person is not None and item.responsible_id == person.pk:
        return True
    return can_run(user, item.home_meeting)


def is_manager(user):
    """Sees the manager figures (Home manager view, attendance and punctuality): a manager or company admin at some
    level, anyone with cadence.view_all_meetings, system administrators."""
    if user.is_superuser or user.has_perm("cadence.view_all_meetings"):
        return True
    person = person_of(user)
    return person is not None and person.role_assignments.filter(
        role__in=[RoleAssignment.MANAGER, RoleAssignment.COMPANY_ADMIN]).exists()


def managed_nodes(user):
    """The levels whose manager figures this user may see (every level for system administrators and
    cadence.view_all_meetings)."""
    if user.is_superuser or user.has_perm("cadence.view_all_meetings"):
        return OrgNode.objects.filter(active=True)
    return _role_nodes(person_of(user), [RoleAssignment.MANAGER, RoleAssignment.COMPANY_ADMIN]).filter(active=True)
