"""Every contact stays on at least one list: anyone left on no list goes to the default list (STLIC)."""
from django.utils.translation import gettext as _

from ..models import AppSettings, Contact, Membership


def default_list():
    lst = AppSettings.get().default_list
    return lst if lst and lst.is_active else None


def ensure_default_list(contacts):
    """Put each of these contacts (objects or ids) that is on no list onto the default list.
    Returns how many were added."""
    lst = default_list()
    if lst is None:
        return 0
    ids = [getattr(c, "pk", c) for c in contacts]
    lonely = list(Contact.objects.filter(pk__in=ids, memberships__isnull=True))
    Membership.objects.bulk_create(
        [Membership(contact=c, contact_list=lst, source=Membership.Source.ADMIN, source_detail=_("Default list"))
         for c in lonely],
        ignore_conflicts=True,
    )
    return len(lonely)
