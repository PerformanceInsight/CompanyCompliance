"""Load the country packs (South Africa, version 1) into each account."""
from django.db import migrations


def load(apps, schema_editor):
    from org.country_packs import PACKS

    CountryPack = apps.get_model("org", "CountryPack")
    for pack in PACKS:
        CountryPack.objects.update_or_create(
            country=pack["country"], version=pack["version"],
            defaults={"name": pack["name"], "defaults": pack["defaults"], "published": pack["published"]})


class Migration(migrations.Migration):
    dependencies = [("org", "0001_initial")]
    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
