"""
Automatic Poruke lists that come from donations and people data.

Each AutoList owns one poruke.ContactList. sync_all() rewrites the list's
members: the Poruke contacts (phones) of the people in matching households.
Poruke's normal rules still apply when sending: opted-out people and people
without consent never get texts.
"""

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from poruke.models import ContactList, Membership

from ..models import AutoList, DonationLine, Household, HouseholdMember, Person
from .membership import paid_by_year

SOURCE_DETAIL = "Automatska lista / automatic list"


def visible_lists(user, qs):
    """Poruke hook: private automatic lists only for users who may see family details."""
    from pristup.perms import has

    if has(user, "ppl_private"):
        return qs
    return qs.exclude(autolist__private=True)


def _name(al, year):
    R = AutoList.Rule
    if al.rule == R.MEMBERS_PAID:
        return _("Members %(y)s — paid") % {"y": year}
    if al.rule == R.MEMBERS_NOT_RENEWED:
        return _("Members %(y1)s — not renewed for %(y2)s") % {"y1": year - 1, "y2": year}
    if al.rule == R.NEW_MEMBERS:
        return _("New members %(y)s") % {"y": year}
    if al.rule == R.DONORS:
        return _("Donors %(y)s") % {"y": year}
    if al.rule == R.FUND_DONORS and al.fund_id:
        return f"{al.fund.name} {year}"
    if al.rule == R.SINGLE_PARENTS:
        return _("Single-parent families")
    if al.rule == R.STUDENTS:
        return _("College students")
    if al.rule == R.SENIORS:
        return _("Seniors (retired)")
    return al.contact_list.name


def _households(al, year):
    R = AutoList.Rule
    active = DonationLine.objects.filter(donation__status="active", donation__household__isnull=False)
    if al.rule == R.MEMBERS_PAID:
        return set(paid_by_year([year])[year])
    if al.rule == R.MEMBERS_NOT_RENEWED:
        p = paid_by_year([year, year - 1])
        return set(p[year - 1]) - set(p[year])
    if al.rule == R.NEW_MEMBERS:
        p = paid_by_year([year, year - 1])
        return set(p[year]) - set(p[year - 1])
    if al.rule == R.DONORS:
        return set(active.filter(donation__date__year=year).values_list("donation__household_id", flat=True))
    if al.rule == R.FUND_DONORS and al.fund_id:
        ids = [al.fund_id] + list(al.fund.children.values_list("pk", flat=True))
        return set(active.filter(donation__date__year=year, fund_id__in=ids).values_list("donation__household_id", flat=True))
    if al.rule == R.SINGLE_PARENTS:
        return set(Household.objects.filter(is_active=True, kind=Household.Kind.SINGLE_PARENT).values_list("pk", flat=True))
    return None


def _contacts_for_households(hids):
    rows = (HouseholdMember.objects.filter(household_id__in=hids, end_date__isnull=True, person__is_deceased=False,
                                           person__contact__isnull=False)
            .select_related("person"))
    adults = set()
    for m in rows:
        if m.person.age is None or m.person.age >= 18:
            adults.add(m.person.contact_id)
    return adults


def _contacts_for_people(al):
    R = AutoList.Rule
    qs = Person.objects.filter(is_deceased=False, contact__isnull=False)
    if al.rule == R.STUDENTS:
        qs = qs.filter(employment=Person.Employment.STUDENT)
    elif al.rule == R.SENIORS:
        qs = qs.filter(employment=Person.Employment.RETIRED)
    else:
        return set()
    return set(qs.values_list("contact_id", flat=True))


def sync(al, today=None):
    year = (today or timezone.localdate()).year + al.year_offset
    hids = _households(al, year)
    if hids is not None:
        contact_ids = _contacts_for_households(hids)
        al.households = len(hids)
    else:
        contact_ids = _contacts_for_people(al)
        al.households = 0
    lst = al.contact_list
    new_name = _name(al, year)[:80]
    if lst.name != new_name and not ContactList.objects.filter(name=new_name).exclude(pk=lst.pk).exists():
        lst.name = new_name
        lst.save(update_fields=["name"])
    with transaction.atomic():
        current = set(Membership.objects.filter(contact_list=lst).values_list("contact_id", flat=True))
        Membership.objects.filter(contact_list=lst, contact_id__in=current - contact_ids).delete()
        Membership.objects.bulk_create(
            [Membership(contact_id=c, contact_list=lst, source=Membership.Source.ADMIN, source_detail=SOURCE_DETAIL)
             for c in contact_ids - current], ignore_conflicts=True)
    al.people_count = len(contact_ids)
    al.last_synced = timezone.now()
    al.save(update_fields=["households", "people_count", "last_synced"])
    return len(contact_ids)


def sync_all():
    for al in AutoList.objects.select_related("contact_list", "fund"):
        sync(al)


def create(rule, fund=None, year_offset=0, private=None, description=""):
    R = AutoList.Rule
    if private is None:
        private = rule in (R.SINGLE_PARENTS, R.STUDENTS, R.SENIORS)
    year = timezone.localdate().year + year_offset
    tmp = AutoList(rule=rule, fund=fund, year_offset=year_offset, private=private)
    base = _name(tmp, year)[:72]
    name, i = base, 2
    while ContactList.objects.filter(name=name).exists():
        name = f"{base} ({i})"
        i += 1
    lst = ContactList.objects.create(name=name, description=description or str(R(rule).label)[:200])
    al = AutoList.objects.create(contact_list=lst, rule=rule, fund=fund, year_offset=year_offset, private=private)
    sync(al)
    return al


def for_rule(rule):
    """The automatic list for a rule (this year), created when it doesn't exist yet."""
    al = AutoList.objects.filter(rule=rule, year_offset=0, fund__isnull=True).select_related("contact_list").first()
    if al:
        sync(al)
        return al
    return create(rule)


def consenting(contact_ids):
    from poruke.models import Contact

    return Contact.objects.filter(pk__in=contact_ids, status=Contact.Status.ACTIVE).exclude(opt_in_source="").count()


def renewals(year=None):
    """Rows for the 'Membership renewals' card: group, households, phones that agreed to texts, list rule."""
    year = year or timezone.localdate().year
    p = paid_by_year([year, year - 1])
    now, last = set(p[year]), set(p[year - 1])
    R = AutoList.Rule
    rows = []
    for key, hids, rule in (("not_renewed", last - now, R.MEMBERS_NOT_RENEWED), ("new", now - last, R.NEW_MEMBERS),
                            ("paid", now, R.MEMBERS_PAID)):
        rows.append({"key": key, "households": len(hids), "phones": consenting(_contacts_for_households(hids)), "rule": rule})
    return {"year": year, "rows": rows}


def ensure_defaults():
    R = AutoList.Rule
    if not AutoList.objects.filter(rule=R.MEMBERS_PAID).exists():
        create(R.MEMBERS_PAID)
    if not AutoList.objects.filter(rule=R.MEMBERS_NOT_RENEWED).exists():
        create(R.MEMBERS_NOT_RENEWED)
    if not AutoList.objects.filter(rule=R.DONORS, year_offset=0).exists():
        create(R.DONORS)
    if not AutoList.objects.filter(rule=R.DONORS, year_offset=-1).exists():
        create(R.DONORS, year_offset=-1)
