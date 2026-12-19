from django.db import models

# Plain English names for the Django permission table (the screens use the
# translated labels from perms.MODULES). Keep in step with perms.MODULES.
PERMISSIONS = [
    ("poruke_view", "Lists, contacts and sent messages"),
    ("poruke_replies", "Replies"),
    ("don_enter", "Record donations, daily log, print and send receipts"),
    ("don_view", "All donations, reports, members and tax statements"),
    ("don_admin", "Funds, signers, numbering, imports and voiding receipts"),
    ("ppl_view", "Households and contact details"),
    ("ppl_private", "Family details: life events, work, household type"),
    ("ppl_review", "Approve updates sent from the donor portal"),
    ("cal_view", "See the calendar of events"),
    ("cal_edit", "Add and change events and the people on them"),
]


class Access(models.Model):
    """Holds the access rights as Django permissions (no rows are ever stored)."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = PERMISSIONS
