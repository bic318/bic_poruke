"""Repairs automatic family ties left over from an earlier role. Example: someone added as "child"
(head and spouse → parents) and later changed to "grandparent" was both parent and child of the head.
The automatic ties (no date) between each person and their household's head/spouse are rebuilt from
the current roles."""
from django.db import migrations
from django.db.models import Q


def repair(apps, schema_editor):
    HouseholdMember = apps.get_model("donacije", "HouseholdMember")
    Relationship = apps.get_model("donacije", "Relationship")
    homes = {}
    for m in HouseholdMember.objects.filter(end_date__isnull=True):
        homes.setdefault(m.household_id, []).append(m)
    for members in homes.values():
        head = next((m.person_id for m in members if m.role == "head"), None)
        spouse = next((m.person_id for m in members if m.role == "spouse"), None)
        couple = [x for x in (head, spouse) if x]
        if not couple:
            continue
        for m in members:
            p = m.person_id
            if p in couple and m.role in ("head", "spouse"):
                other = [x for x in couple if x != p]
                # head and spouse are never each other's parent
                Relationship.objects.filter(kind="parent", start_date__isnull=True).filter(
                    Q(from_person_id=p, to_person_id__in=other) | Q(to_person_id=p, from_person_id__in=other)).delete()
                continue
            if m.role == "child":       # the child is never the parent of the head/spouse
                Relationship.objects.filter(kind="parent", start_date__isnull=True, from_person_id=p, to_person_id__in=couple).delete()
                for par in couple:
                    if not Relationship.objects.filter(kind="parent", from_person_id=par, to_person_id=p).exists():
                        Relationship.objects.create(kind="parent", from_person_id=par, to_person_id=p)
            elif m.role in ("parent", "grandparent"):     # parent of the head, never their child
                Relationship.objects.filter(kind="parent", start_date__isnull=True, from_person_id__in=couple, to_person_id=p).delete()
                if head and not Relationship.objects.filter(kind="parent", from_person_id=p, to_person_id=head).exists():
                    Relationship.objects.create(kind="parent", from_person_id=p, to_person_id=head)


class Migration(migrations.Migration):
    dependencies = [("donacije", "0011_reactivate_recent_donors")]
    operations = [migrations.RunPython(repair, migrations.RunPython.noop)]
