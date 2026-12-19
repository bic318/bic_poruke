"""People and households: names, phone matching, links to Poruke contacts."""
import re

from django.db.models import Q

from poruke.models import Contact
from poruke.services.phones import try_normalize
from poruke.services.text import ascii_fold

from ..models import Household, HouseholdMember, Person, Relationship

CONJ = re.compile(r"^(\S+)\s+(?:i|and|&|\+)\s+(.+)$", re.I)
BIZ = re.compile(r"\b(inc|llc|ltd|corp|co|company|foundation|community|engineering|group|association|masjid|mosque|center|centre|church|bank|services|dzemat|džemat|zajednica)\b\.?", re.I)


def norm_phone(raw):
    p, _why = try_normalize(raw) if raw else (None, "")
    return p or ""


def name_key(s):
    s = ascii_fold(s or "").lower()
    s = re.sub(r"\s(i|and|&|\+)\s", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def split_name(full):
    """'Senahid i Mirsada Selimovic' -> people [(Senahid, Selimovic), (Mirsada, Selimovic)], is_org False."""
    full = re.sub(r"\s+", " ", (full or "")).strip()
    if not full:
        return [], False
    if BIZ.search(full):
        return [], True
    if "," in full and not re.search(r"\s(i|and|&)\s", full, re.I):
        parts = [x.strip() for x in full.split(",") if x.strip()]
        if len(parts) == 2 and all(len(x.split()) <= 2 for x in parts):
            return [(parts[1], parts[0])], False
        return [], True
    m = CONJ.match(full)
    if m:
        rest = m.group(2).split(" ")
        spouse_first = rest[0]
        last = " ".join(rest[1:])
        return [(m.group(1), last), (spouse_first, last)], False
    p = full.split(" ")
    last = p.pop() if len(p) > 1 else ""
    return [(" ".join(p), last)], False


def link_contact(person, save=True):
    """Attach the Poruke contact that has this person's phone (never creates contacts)."""
    for ph in person.phones():
        c = Contact.objects.filter(phone=ph).first()
        if c:
            if person.contact_id != c.pk:
                person.contact = c
                if save:
                    person.save(update_fields=["contact", "updated_at"])
            return c
    return None


RECENT_YEARS = 3


def recent_since(today=None, years=RECENT_YEARS):
    from django.utils import timezone

    today = today or timezone.localdate()
    try:
        return today.replace(year=today.year - years)
    except ValueError:          # Feb 29
        return today.replace(year=today.year - years, day=28)


def reactivate_recent_donors(today=None, years=RECENT_YEARS):
    """Households marked inactive (e.g. "inactive in QuickBooks") that gave in the last `years` years
    become active again. Merged households stay closed. Returns how many changed."""
    from ..models import Donation

    ids = (Donation.objects.filter(status="active", date__gte=recent_since(today, years), household__isnull=False)
           .values("household"))
    return Household.objects.filter(pk__in=ids, is_active=False, merged_into__isnull=True).update(is_active=True, closed_reason="")


def link_all_contacts():
    n = 0
    for p in Person.objects.filter(contact__isnull=True).exclude(phone="", phone2=""):
        if link_contact(p):
            n += 1
    return n


def link_family(h, p, role, parent_of=None):
    """Records family ties for someone who joins household h with the given role
    (child → the head and spouse are parents; spouse → married to the head;
    parent / grandparent → parent of the head, so they are grandparents of the head's children)."""
    members = [m for m in h.current_members() if m.person_id != p.pk]
    head = next((m.person for m in members if m.role == "head"), None)
    spouse = next((m.person for m in members if m.role == "spouse"), None)
    # ties made for an earlier role (e.g. "child" before it was changed to "grandparent") would contradict
    # the new one, so the automatic ties (no date) between this person and the head/spouse are made again
    couple = [x.pk for x in (head, spouse) if x]
    if couple:
        Relationship.objects.filter(start_date__isnull=True, kind__in=["parent", "spouse"]).filter(
            Q(from_person=p, to_person_id__in=couple) | Q(to_person=p, from_person_id__in=couple)).delete()
    if role == "spouse" and head:
        Relationship.objects.get_or_create(from_person=head, to_person=p, kind="spouse", start_date=None)
    if role == "child":
        for parent in (head, spouse):
            if parent:
                Relationship.objects.get_or_create(from_person=parent, to_person=p, kind="parent", start_date=None)
    if role in ("parent", "grandparent"):
        if parent_of is None:
            m = h.current_members().filter(person=p).first()
            parent_of = m.parent_of if m else ""
        child = spouse if parent_of == "spouse" and spouse else head
        if child:
            Relationship.objects.get_or_create(from_person=p, to_person=child, kind="parent", start_date=None)
    if role == "head" and spouse:
        Relationship.objects.get_or_create(from_person=p, to_person=spouse, kind="spouse", start_date=None)


def create_household(name, members, user=None, **fields):
    """members: list of (Person, role). Adds spouse link between head and spouse."""
    h = Household.objects.create(name=name, **fields)
    for person, role in members:
        HouseholdMember.objects.create(household=h, person=person, role=role)
    head = next((p for p, r in members if r == "head"), None)
    spouse = next((p for p, r in members if r == "spouse"), None)
    if head and spouse:
        Relationship.objects.get_or_create(from_person=head, to_person=spouse, kind=Relationship.Kind.SPOUSE,
                                           start_date=None)
    return h


def household_from_name(full, external_id="", **fields):
    """A household with its people from a name like 'Alija i Melisa Dzekic' (or an organization)."""
    people, is_org = split_name(full)
    persons = []
    for i, (first, last) in enumerate(people):
        persons.append((Person.objects.create(first_name=first, last_name=last), "head" if i == 0 else "spouse"))
    # Household type stays "not set": QuickBooks doesn't say whether there are children.
    h = create_household(re.sub(r"\s+", " ", full).strip(), persons, external_id=external_id, **fields)
    return h, [p for p, _r in persons]


def search(q, limit=20, include_inactive=False):
    """Households matching a name, phone, email, H-/P- code or QuickBooks name."""
    q = (q or "").strip()
    if not q:
        return []
    qs = Household.objects.filter(merged_into__isnull=True)
    if not include_inactive:
        qs = qs.filter(is_active=True)
    m = re.match(r"^[hH]-?0*(\d+)$", q)
    if m:
        return list(qs.filter(pk=int(m.group(1)))[:limit])
    m = re.match(r"^(?:#|br\.?\s*|no\.?\s*)(\S+)$", q, re.I)
    if m:
        return list(qs.filter(member_no__iexact=m.group(1)).order_by("name_key")[:limit])
    digits = re.sub(r"\D", "", q)
    cond = Q()
    if len(digits) >= 4:
        people = Person.objects.filter(Q(phone__contains=digits) | Q(phone2__contains=digits))
        cond |= Q(members__person__in=people, members__end_date__isnull=True)
    if "@" in q:
        people = Person.objects.filter(Q(email__icontains=q) | Q(email2__icontains=q))
        cond |= Q(members__person__in=people)
    words = [w for w in ascii_fold(q).lower().split() if w]
    if words and len(digits) < 4 and "@" not in q:
        wc = Q()
        for w in words:
            pw = Person.objects.filter(name_key__contains=w)
            wc &= (Q(name_key__contains=w) | Q(members__person__in=pw, members__end_date__isnull=True)
                   | Q(external_id__icontains=w))
        cond |= wc
    if not cond:
        return []
    return list(qs.filter(cond).distinct().order_by("name_key")[:limit])


def search_people(q, limit=20):
    q = (q or "").strip()
    if not q:
        return []
    m = re.fullmatch(r"[Pp]-?\s*(\d+)", q)
    if m:
        return list(Person.objects.filter(pk=int(m.group(1))))
    digits = re.sub(r"\D", "", q)
    if len(digits) >= 4:
        return list(Person.objects.filter(Q(phone__contains=digits) | Q(phone2__contains=digits))[:limit])
    qs = Person.objects.all()
    for w in ascii_fold(q).lower().split():
        qs = qs.filter(Q(name_key__contains=w) | Q(email__icontains=w))
    return list(qs[:limit])
