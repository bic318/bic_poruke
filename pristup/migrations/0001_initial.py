from django.db import migrations, models


def grant_existing_users(apps, schema_editor):
    """Everyone who could use Poruke before keeps using it: read lists/contacts/sent and replies."""
    from django.apps import apps as global_apps
    from django.contrib.auth.management import create_permissions

    create_permissions(global_apps.get_app_config("pristup"), verbosity=0)
    Permission = apps.get_model("auth", "Permission")
    User = apps.get_model("auth", "User")
    perms = list(Permission.objects.filter(content_type__app_label="pristup", codename__in=["poruke_view", "poruke_replies"]))
    for u in User.objects.filter(is_active=True):
        u.user_permissions.add(*perms)


class Migration(migrations.Migration):
    initial = True
    dependencies = [("auth", "0012_alter_user_first_name_max_length"), ("contenttypes", "0002_remove_content_type_name")]

    operations = [
        migrations.CreateModel(
            name="Access",
            fields=[("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID"))],
            options={
                "managed": False,
                "default_permissions": (),
                "permissions": [
                    ("poruke_view", "Lists, contacts and sent messages"),
                    ("poruke_replies", "Replies"),
                    ("don_enter", "Record donations, daily log, print and send receipts"),
                    ("don_view", "All donations, reports, members and tax statements"),
                    ("don_admin", "Funds, signers, numbering, imports and voiding receipts"),
                    ("ppl_view", "Households and contact details"),
                    ("ppl_private", "Family details: life events, work, household type"),
                    ("ppl_review", "Approve updates sent from the donor portal"),
                ],
            },
        ),
        migrations.RunPython(grant_existing_users, migrations.RunPython.noop),
    ]
