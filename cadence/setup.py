"""Default meeting types every new company starts with (prototype: Board, Shareholders, EXCO, Management, Project).
Admins change them under Admin › Meeting Types. Safe to run again: only adds the ones a company doesn't have."""

DEFAULT_TYPES = [
    {"name": "Board", "body": "board", "default_minutes": 90, "group": "Board", "chair_approves_agenda": True,
     "quorum_basis": "count", "quorum_value": 3, "quorum_of": "key", "inquorate_rule": "adjourn",
     "vote_basis": "per_person",
     "purpose": "Quarterly board meeting: review performance, take the decisions only the board can take.",
     "objectives": "Note the management accounts.\nTake the decisions on the agenda.\nAgree the next meeting.",
     "fixed_points": ["Financial Report", "Compliance Update"]},
    {"name": "Shareholders", "body": "shareholders", "default_minutes": 120, "chair_approves_agenda": True,
     "quorum_basis": "percent", "quorum_value": 25, "quorum_of": "all", "inquorate_rule": "adjourn",
     "vote_basis": "voting_rights", "purpose": "Meeting of the shareholders.",
     "objectives": "Receive the annual financial statements.\nPass the resolutions on the agenda.",
     "fixed_points": ["Annual Financial Statements", "Appointment of the Auditors"]},
    {"name": "EXCO", "body": "other", "default_minutes": 120, "chair_approves_agenda": False,
     "quorum_basis": "percent", "quorum_value": 51, "quorum_of": "key", "inquorate_rule": "discussion",
     "purpose": "Executive committee: run the business, track actions and risks.",
     "objectives": "Review performance against plan.\nDecide on the matters on the agenda.",
     "fixed_points": ["Performance Against Plan"]},
    {"name": "Management", "body": "other", "default_minutes": 60, "chair_approves_agenda": False,
     "quorum_basis": "percent", "quorum_value": 51, "quorum_of": "all", "inquorate_rule": "discussion",
     "purpose": "Management meeting.", "objectives": "", "fixed_points": []},
    {"name": "Project", "body": "other", "default_minutes": 60, "chair_approves_agenda": False,
     "quorum_basis": "count", "quorum_value": 1, "quorum_of": "all", "inquorate_rule": "discussion",
     "purpose": "Project steering: progress, risks and decisions.",
     "objectives": "Review progress.\nAgree actions on risks and issues.", "fixed_points": ["Progress Report"]},
]


def create_default_types(company):
    """Run inside the account's schema. Returns the types added."""
    from cadence.models import MeetingType
    from org.models import PeopleGroup

    added = []
    for spec in DEFAULT_TYPES:
        spec = dict(spec)
        group_name = spec.pop("group", None)
        if MeetingType.objects.filter(company=company, name__iexact=spec["name"]).exists():
            continue
        group = PeopleGroup.objects.filter(node=company, name=group_name).first() if group_name else None
        added.append(MeetingType.objects.create(company=company, default_group=group, **spec))
    return added
