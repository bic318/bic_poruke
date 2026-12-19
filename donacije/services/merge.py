"""Merge households: move donations, people and history from one or more households into another.
The emptied household is kept (closed, "merged into"), so the QuickBooks name still leads imports
to the right household and the move can be traced."""
from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone

from ..models import Activity, Donation, Household, HouseholdMember, PortalRequest, StatementSent


def default_role(m):
    """Role someone gets in the new household unless chosen otherwise (a head can't stay head there)."""
    return "other" if m.role == "head" else m.role


def preview(sources, target, roles=None):
    roles = roles or {}
    target_people = list(target.people()) if target else []
    rows = []
    for h in sources:
        agg = Donation.objects.filter(household=h).aggregate(n=Count("id"), t=Sum("total", default=0))
        members = []
        for m in h.current_members().select_related("person"):
            twin = next((p for p in target_people if _same_person(p, m.person)), None)
            members.append({"m": m, "twin": twin, "role": roles.get(m.person_id) or default_role(m)})
        rows.append({"h": h, "n": agg["n"], "t": agg["t"], "people": len(members), "members": members})
    return rows


def _same_person(a, b):
    return a.name_key and a.name_key == b.name_key


@transaction.atomic
def merge(sources, target, user=None, roles=None):
    from .people import link_family

    roles = roles or {}
    today = timezone.localdate()
    moved_d = moved_p = 0
    target_people = list(target.people())
    for h in sources:
        if h.pk == target.pk:
            continue
        moved_d += Donation.objects.filter(household=h).update(household=target)
        PortalRequest.objects.filter(household=h).update(household=target)
        StatementSent.objects.filter(household=h).update(household=target)
        for m in list(h.current_members()):
            twin = next((p for p in target_people if _same_person(p, m.person)), None)
            if twin:
                for f in ("phone", "phone2", "email", "email2", "birth_date"):
                    if getattr(m.person, f) and not getattr(twin, f):
                        setattr(twin, f, getattr(m.person, f))
                twin.save()
                m.end_date = today
                m.save(update_fields=["end_date"])
            else:
                m.end_date = today
                m.save(update_fields=["end_date"])
                role = roles.get(m.person_id) or default_role(m)
                if role == "head" and target.current_members().filter(role="head").exists():
                    role = "other"      # the household already has a head
                HouseholdMember.objects.create(household=target, person=m.person, role=role, start_date=today)
                link_family(target, m.person, role)
                target_people.append(m.person)
                moved_p += 1
        for f in ("address1", "address2", "city", "state", "zip", "member_no"):
            if getattr(h, f) and not getattr(target, f):
                setattr(target, f, getattr(h, f))
        if h.notes:
            target.notes = (target.notes + "\n" if target.notes else "") + h.notes
        h.merged_into = target
        h.is_active = False
        h.closed_reason = f"Spojeno u / merged into {target.code}"
        h.save()
        Household.objects.filter(merged_into=h).update(merged_into=target)
        Activity.log(user, "household_merge", h.code, f"→ {target.code} {target.name}")
    target.save()
    from . import autolists

    transaction.on_commit(autolists.sync_all)
    return moved_d, moved_p


# --- duplicate people ---------------------------------------------------------------------------

FILL_FIELDS = ("previous_name", "birth_date", "gender", "death_date", "employment", "occupation_category", "occupation",
               "education_level", "education_detail", "can_help", "contact")


def person_preview(dup, keep):
    """What merging `dup` into `keep` does (for the confirmation page)."""
    from ..models import LifeEvent, Relationship

    keep_homes = {m.household_id for m in keep.memberships.all()}
    return {
        "donations": dup.donations.count(),
        "events": LifeEvent.objects.filter(person=dup).count(),
        "relations": Relationship.objects.filter(models_q(dup)).count(),
        "homes": [m for m in dup.memberships.select_related("household") if m.household_id not in keep_homes],
        "same_home": [m for m in dup.memberships.select_related("household") if m.household_id in keep_homes],
        "phones": [_show_phone(p) for p in dup.phones() if p not in keep.phones()],
        "emails": [e for e in (dup.email, dup.email2) if e and e.lower() not in (keep.email.lower(), keep.email2.lower())],
    }


def _show_phone(e164):
    from poruke.services.phones import display

    try:
        return display(e164)
    except Exception:
        return e164


def models_q(p):
    from django.db.models import Q

    return Q(from_person=p) | Q(to_person=p)


@transaction.atomic
def merge_people(dup, keep, user=None):
    """Moves everything from the duplicate `dup` to `keep`, fills `keep`'s empty details from it, then deletes `dup`.
    Returns a short summary dict."""
    from ..models import LifeEvent, Relationship
    from .people import link_contact

    if dup.pk == keep.pk:
        raise ValueError("same")
    out = {"donations": 0, "events": 0, "relations": 0, "homes": 0}
    # contact details: extra phones/emails go to the empty second slot
    for ph in dup.phones():
        if ph not in keep.phones():
            if not keep.phone:
                keep.phone = ph
            elif not keep.phone2:
                keep.phone2 = ph
    for e in (dup.email, dup.email2):
        if e and e.lower() not in (keep.email.lower(), keep.email2.lower()):
            if not keep.email:
                keep.email = e
            elif not keep.email2:
                keep.email2 = e
    for f in FILL_FIELDS:
        if getattr(dup, f) and not getattr(keep, f):
            setattr(keep, f, getattr(dup, f))
    keep.is_deceased = keep.is_deceased or dup.is_deceased
    keep.moved_away = keep.moved_away or dup.moved_away
    if dup.portal_last_login and (not keep.portal_last_login or dup.portal_last_login > keep.portal_last_login):
        keep.portal_last_login = dup.portal_last_login
    if dup.notes and dup.notes not in keep.notes:
        keep.notes = (keep.notes + "\n" if keep.notes else "") + dup.notes
    keep.save()
    # households: keep's own place wins; the duplicate's other homes move over (as history if keep lives elsewhere)
    keep_homes = {m.household_id: m for m in keep.memberships.all()}
    keep_current = keep.memberships.filter(end_date__isnull=True).exists()
    for m in list(dup.memberships.all()):
        if m.household_id in keep_homes:
            mine = keep_homes[m.household_id]
            if m.end_date is None and mine.end_date is not None:      # duplicate still lives there: so does keep
                mine.end_date, mine.role = None, m.role
                mine.save(update_fields=["end_date", "role", "role_order"])
            m.delete()
            continue
        if m.end_date is None and keep_current:
            m.end_date = timezone.localdate()          # keep already lives elsewhere: this becomes history
        m.person = keep
        m.save()
        out["homes"] += 1
    # family ties
    for r in list(Relationship.objects.filter(models_q(dup))):
        a = keep if r.from_person_id == dup.pk else r.from_person
        b = keep if r.to_person_id == dup.pk else r.to_person
        if a.pk == b.pk or Relationship.objects.filter(from_person=a, to_person=b, kind=r.kind, start_date=r.start_date).exists():
            r.delete()
            continue
        r.from_person, r.to_person = a, b
        r.save()
        out["relations"] += 1
    out["events"] = LifeEvent.objects.filter(person=dup).update(person=keep)
    LifeEvent.objects.filter(related=dup).update(related=keep)
    out["donations"] = Donation.objects.filter(person=dup).update(person=keep)
    PortalRequest.objects.filter(person=dup).update(person=keep)
    name, code = dup.display_name, dup.code
    dup.delete()
    link_contact(keep)
    Activity.log(user, "person_merge", keep.code, f"{code} {name} → {keep.code} {keep.display_name}: {out}"[:400])
    return out
