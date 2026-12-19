"""One-time fix: an import with a stray receipt number (like 99916013) pushed the receipt counter far
above the regular run. Put the counter back right after the regular run (for example 21888)."""
from django.db import migrations

GAP, MAX = 10000, 50


def regular_top(numbers):
    nums = sorted(set(numbers))
    while len(nums) > 1:
        cut = None
        for i in range(len(nums) - 1, max(0, len(nums) - 1 - MAX), -1):
            if nums[i] - nums[i - 1] > GAP:
                cut = i
                break
        if cut is None or cut < len(nums) - cut:
            break
        nums = nums[:cut]
    return nums[-1] if nums else 0


def forward(apps, schema_editor):
    Counter = apps.get_model("donacije", "ReceiptCounter")
    Donation = apps.get_model("donacije", "Donation")
    Activity = apps.get_model("donacije", "Activity")
    c = Counter.objects.filter(pk=1).first()
    if not c:
        return
    used = set(Donation.objects.filter(series="").values_list("number", flat=True))
    top = regular_top(used)
    if not top or c.next_number <= top + GAP:
        return
    gone = {int(r.lstrip("#")) for r in Activity.objects.filter(action="donation_delete").values_list("ref", flat=True)
            if r.lstrip("#").isdigit()}
    n = top + 1
    while n in used or n in gone:
        n += 1
    old = c.next_number
    c.next_number = n
    c.save(update_fields=["next_number"])
    Activity.objects.create(action="receipt_counter", ref="", detail=f"{old} -> {n} (stray imported number ignored)")


class Migration(migrations.Migration):
    dependencies = [("donacije", "0014_deposit_counts")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
