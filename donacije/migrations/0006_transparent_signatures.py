"""Make already uploaded signature pictures see-through (paper background removed)."""
from django.db import migrations


def forwards(apps, schema_editor):
    from donacije.services.images import transparent_signature

    Signer = apps.get_model("donacije", "Signer")
    for s in Signer.objects.exclude(signature=""):
        new = transparent_signature(s.signature)
        if new != s.signature:
            s.signature = new
            s.save(update_fields=["signature"])


class Migration(migrations.Migration):
    dependencies = [("donacije", "0005_household_merged_into")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
