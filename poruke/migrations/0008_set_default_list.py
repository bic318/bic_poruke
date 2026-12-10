from django.db import migrations


def set_default(apps, schema_editor):
    """Make the list named BIC the default, and put every contact that is on no list onto it."""
    AppSettings = apps.get_model("poruke", "AppSettings")
    ContactList = apps.get_model("poruke", "ContactList")
    Contact = apps.get_model("poruke", "Contact")
    Membership = apps.get_model("poruke", "Membership")
    bic = ContactList.objects.filter(name__iexact="BIC").first()
    if bic is None:
        return
    s, _created = AppSettings.objects.get_or_create(pk=1)
    if s.default_list_id is None:
        s.default_list = bic
        s.save(update_fields=["default_list"])
    lonely = Contact.objects.filter(memberships__isnull=True)
    Membership.objects.bulk_create(
        [Membership(contact=c, contact_list=bic, source="admin", source_detail="Default list") for c in lonely],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [("poruke", "0007_default_list")]
    operations = [migrations.RunPython(set_default, migrations.RunPython.noop)]
