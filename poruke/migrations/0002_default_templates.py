from django.db import migrations

TEMPLATES = [
    ("Volunteers needed", "Selam {ime}! {org} needs volunteers for [EVENT] on [DATE]. Sign up: [FULL LINK]"),
    ("Event reminder", "Selam {ime}! Reminder: [EVENT] is on [DATE] at [TIME] at {org}. See you there!"),
    ("Janaza notice", "{org}: Janaza namaz for [NAME] will be held [DAY] after [PRAYER] at the masjid. Inna lillahi wa inna ilayhi raji'un."),
    ("Schedule change", "{org}: [PROGRAM] on [DATE] is moved to [NEW TIME]. Hvala!"),
]


def add(apps, schema_editor):
    Template = apps.get_model("poruke", "Template")
    if not Template.objects.exists():
        for name, body in TEMPLATES:
            Template.objects.create(name=name, body=body)


class Migration(migrations.Migration):
    dependencies = [("poruke", "0001_initial")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
