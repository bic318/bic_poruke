"""One-time fix: households marked inactive (mostly "inactive in QuickBooks") that gave in the
last 3 years become active again. From now on this happens automatically after imports and new gifts."""
import datetime as dt

from django.db import migrations


def reactivate(apps, schema_editor):
    Household = apps.get_model("donacije", "Household")
    Donation = apps.get_model("donacije", "Donation")
    today = dt.date.today()
    try:
        since = today.replace(year=today.year - 3)
    except ValueError:
        since = today.replace(year=today.year - 3, day=28)
    ids = Donation.objects.filter(status="active", date__gte=since, household__isnull=False).values("household")
    Household.objects.filter(pk__in=ids, is_active=False, merged_into__isnull=True).update(is_active=True, closed_reason="")


class Migration(migrations.Migration):
    dependencies = [("donacije", "0010_mekteb_import")]
    operations = [migrations.RunPython(reactivate, migrations.RunPython.noop)]
