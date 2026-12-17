"""Adding levels to the organisation tree, with what each new company gets."""
from django.db import transaction

from org import matrix
from org.models import CompanyProfile, CountryPack, OrgNode, PeopleGroup

DEFAULT_COMPANY_GROUPS = [("Board", "The directors of the company.")]


@transaction.atomic
def create_company(name, user=None, **profile):
    """A company with its profile (South Africa pack unless told otherwise), the default 5 x 5 impact matrix, a
    Board group and the default meeting types. Refused beyond the licences' company limit (core/licence.py)."""
    node = OrgNode(level=OrgNode.COMPANY, name=name)
    node.full_clean()
    node.save()
    country = profile.pop("country", "ZA")
    CompanyProfile.objects.create(node=node, country=country, country_pack=CountryPack.latest(country), **profile)
    matrix.create_default(node, user)
    for group_name, description in DEFAULT_COMPANY_GROUPS:
        PeopleGroup.objects.get_or_create(node=node, name=group_name, defaults={"description": description})
    from cadence.setup import create_default_types

    create_default_types(node)
    from compliance.services import create_default_types as create_compliance_types

    create_compliance_types(node)
    return node


@transaction.atomic
def create_child(parent, level, name):
    node = OrgNode(parent=parent, level=level, name=name)
    node.full_clean()
    node.save()
    return node
