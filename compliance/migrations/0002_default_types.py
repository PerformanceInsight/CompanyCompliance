"""Default compliance types (compliance/pack.py DEFAULT_TYPES) for the companies that existed before this module."""
from django.db import migrations

TYPES = ["Legal", "Financial", "Tax", "Governance", "Health and Safety"]


def add_types(apps, schema_editor):
    OrgNode = apps.get_model("org", "OrgNode")
    ComplianceType = apps.get_model("compliance", "ComplianceType")
    for company in OrgNode.objects.filter(level="company"):
        for name in TYPES:
            ComplianceType.objects.get_or_create(company=company, name=name)


class Migration(migrations.Migration):
    dependencies = [("compliance", "0001_initial"), ("org", "0001_initial")]
    operations = [migrations.RunPython(add_types, migrations.RunPython.noop)]
