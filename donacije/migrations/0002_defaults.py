"""Starting data: funds (from BIC's QuickBooks items), default signer, people categories."""
from django.db import migrations

FUNDS = [
    # name, deductible, restricted, is_membership, children
    ("Članarina / Membership", True, False, True, []),
    ("Donacija / Donation", True, False, False, ["Omladina / Youth", "Other / Ostalo"]),
    ("Sadaka / Sadaqa", True, False, False, []),
    ("Zekat / Zakaat", True, True, False, []),
    ("Vitre / Sadaqatu-l-fitr", True, True, False, []),
    ("Kurban / Qurbani", True, True, False, []),
    ("Vakuf / Waqf", True, False, False, ["Vakuf ostalo / Waqf other"]),
    ("Mekteb / Weekend School", True, False, False, []),
    ("Sergija / Donation box", True, False, False, []),
    ("Fond solidarnosti / Solidarity fund", True, False, False, []),
    ("Fond za djecu – jetimi / Orphans fund", True, False, False, []),
    ("PTO fond", True, False, False, []),
]
OCC = ["Construction & trades", "Transportation & trucking", "Healthcare", "Manufacturing", "Information technology",
       "Business owner / retail", "Education", "Finance, accounting & legal", "Food service & hospitality",
       "Government & military", "Other"]
EDU = ["High school", "Trade school", "Associate", "Bachelor's", "Master's", "Doctorate"]


def forwards(apps, schema_editor):
    Fund = apps.get_model("donacije", "Fund")
    Signer = apps.get_model("donacije", "Signer")
    Category = apps.get_model("donacije", "Category")
    DonSettings = apps.get_model("donacije", "DonSettings")
    ReceiptCounter = apps.get_model("donacije", "ReceiptCounter")
    DonSettings.objects.get_or_create(pk=1)
    ReceiptCounter.objects.get_or_create(pk=1)
    if not Fund.objects.exists():
        for i, (name, ded, res, mem, kids) in enumerate(FUNDS):
            f = Fund.objects.create(name=name, deductible=ded, restricted=res, is_membership=mem, sort_order=i * 10)
            for j, k in enumerate(kids):
                Fund.objects.create(name=k, parent=f, deductible=ded, restricted=res, sort_order=j)
    if not Signer.objects.exists():
        Signer.objects.create(name="Imam", is_default=True)   # change in Settings → Signers
    if not Category.objects.exists():
        for i, n in enumerate(OCC):
            Category.objects.create(kind="occupation", name=n, sort_order=i)
        for i, n in enumerate(EDU):
            Category.objects.create(kind="education", name=n, sort_order=i)


class Migration(migrations.Migration):
    dependencies = [("donacije", "0001_initial")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
