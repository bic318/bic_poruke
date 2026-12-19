"""
Access rights, grouped by module.

A superuser ("Administrator") can do everything. Every other user gets the
parts ticked on their user page. Poruke admins (is_staff) keep full access to
Poruke as before; list managers can still send to their lists.
"""
from django.utils.translation import gettext_lazy as _

MODULES = [
    ("poruke", _("Messages (Poruke)"), [
        ("poruke_view", _("Lists, contacts and sent messages")),
        ("poruke_replies", _("Replies")),
    ]),
    ("donacije", _("Donations"), [
        ("don_enter", _("Record donations, daily log, print and send receipts")),
        ("don_view", _("All donations, reports, members and tax statements")),
        ("don_admin", _("Funds, signers, numbering, imports and voiding receipts")),
    ]),
    ("ljudi", _("People"), [
        ("ppl_view", _("Households and contact details")),
        ("ppl_private", _("Family details: life events, work, household type")),
        ("ppl_review", _("Approve updates sent from the donor portal")),
    ]),
    ("kalendar", _("Calendar"), [
        ("cal_view", _("See the calendar of events")),
        ("cal_edit", _("Add and change events and the people on them")),
    ]),
]
ALL_KEYS = [k for _m, _l, items in MODULES for k, _x in items]


def has(user, key):
    """True if the user may use this part. Superusers may use everything."""
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if user.is_superuser:
        return True
    if key.startswith("poruke_") and user.is_staff:
        return True
    return user.has_perm(f"pristup.{key}")


def has_any(user, *keys):
    return any(has(user, k) for k in keys)


def module_access(user):
    """Booleans for templates: ACCESS.don_enter, ACCESS.donacije (any part), ..."""
    acc = {k: has(user, k) for k in ALL_KEYS}
    acc["poruke"] = acc["poruke_view"] or acc["poruke_replies"]
    acc["donacije"] = acc["don_enter"] or acc["don_view"] or acc["don_admin"]
    acc["ljudi"] = acc["ppl_view"] or acc["ppl_private"] or acc["ppl_review"]
    acc["kalendar"] = acc["cal_view"] or acc["cal_edit"]
    acc["admin"] = bool(getattr(user, "is_superuser", False))
    return acc


def home_url(user):
    """Where a user lands after signing in: the first module they may use."""
    acc = module_access(user)
    if acc["donacije"]:
        return "/donacije/"      # donations Overview is everyone's first page
    if acc["poruke"]:
        return "/"
    if acc["ljudi"]:
        return "/ljudi/"
    if acc["kalendar"]:
        return "/kalendar/"
    if acc["admin"]:
        return "/korisnici/"
    return None
