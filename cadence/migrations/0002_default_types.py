"""Companies made before meeting types existed get the default types (cadence/setup.py)."""
from django.db import migrations


def add_types(apps, schema_editor):
    if schema_editor.connection.schema_name == "public":
        return
    from cadence.setup import DEFAULT_TYPES

    OrgNode = apps.get_model("org", "OrgNode")
    MeetingType = apps.get_model("cadence", "MeetingType")
    PeopleGroup = apps.get_model("org", "PeopleGroup")
    for company in OrgNode.objects.filter(level="company"):
        for spec in DEFAULT_TYPES:
            spec = dict(spec)
            group_name = spec.pop("group", None)
            if MeetingType.objects.filter(company=company, name__iexact=spec["name"]).exists():
                continue
            group = PeopleGroup.objects.filter(node=company, name=group_name).first() if group_name else None
            MeetingType.objects.create(company=company, default_group=group, **spec)


class Migration(migrations.Migration):
    dependencies = [("cadence", "0001_initial"), ("org", "0002_country_packs")]
    operations = [migrations.RunPython(add_types, migrations.RunPython.noop)]
