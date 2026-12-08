"""Who gets a message: included lists, minus excluded lists, minus people who can't be texted.
Or one person (contact_id), with the same checks."""
from dataclasses import dataclass, field

from ..models import Contact, Membership


@dataclass
class Audience:
    on_lists: int = 0            # memberships in the included lists
    duplicates: int = 0          # same person on more than one included list
    left_out: int = 0            # on an excluded list
    opted_out: int = 0
    invalid: int = 0
    missing_consent: int = 0
    contacts: list = field(default_factory=list)
    list_name_for: dict = field(default_factory=dict)  # contact id -> first included list name

    @property
    def count(self):
        return len(self.contacts)


def _sort(a, contacts):
    for c in contacts:
        if c.status == Contact.Status.OPTED_OUT:
            a.opted_out += 1
        elif c.status == Contact.Status.INVALID:
            a.invalid += 1
        elif not c.opt_in_source:
            a.missing_consent += 1
        else:
            a.contacts.append(c)
    return a


def build(include_ids, exclude_ids=(), contact_id=None):
    a = Audience()
    if contact_id:
        return _sort(a, Contact.objects.filter(pk=contact_id))
    include_ids = list(include_ids)
    if not include_ids:
        return a
    rows = (
        Membership.objects.filter(contact_list_id__in=include_ids, contact_list__is_active=True)
        .select_related("contact_list")
        .order_by("contact_list__name")
        .values_list("contact_id", "contact_list__name")
    )
    for contact_id, list_name in rows:
        a.on_lists += 1
        a.list_name_for.setdefault(contact_id, list_name)
    unique_ids = set(a.list_name_for)
    a.duplicates = a.on_lists - len(unique_ids)

    if exclude_ids:
        excluded = set(
            Membership.objects.filter(contact_list_id__in=list(exclude_ids), contact_id__in=unique_ids).values_list(
                "contact_id", flat=True
            )
        )
        a.left_out = len(excluded)
        unique_ids -= excluded

    return _sort(a, Contact.objects.filter(id__in=unique_ids).order_by("last_name_key", "first_name", "id"))
