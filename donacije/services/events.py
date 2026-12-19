"""
Life events. Each kind changes the records in a predictable way; preview()
lists those changes in plain words before anything is saved.
"""

from django.db import transaction
from django.utils.translation import gettext as _
from django.utils import timezone

from ..models import Activity, Category, Household, HouseholdMember, LifeEvent, Person, Relationship

K = LifeEvent.Kind


def _end_membership(person, date, household=None):
    qs = person.memberships.filter(end_date__isnull=True)
    if household:
        qs = qs.filter(household=household)
    for m in qs:
        m.end_date = date
        m.save(update_fields=["end_date"])
    return qs


def refresh_household_kind(h):
    """Re-derive household type after people come or go (only when it's set and clearly changed)."""
    people = [p for p in h.people() if not p.is_deceased]
    adults = [p for p in people if p.age is None or p.age >= 18]
    kids = [p for p in people if p.age is not None and p.age < 18]
    roles = {m.person_id: m.role for m in h.current_members()}
    children_role = [p for p in people if roles.get(p.pk) == "child"]
    if not people:
        h.is_active = False
        h.closed_reason = h.closed_reason or "no members"
    elif len(adults) == 1 and (kids or children_role):
        h.kind = Household.Kind.SINGLE_PARENT
    elif len(adults) == 1 and not kids and not children_role:
        old = adults[0]
        h.kind = Household.Kind.SENIOR if (old.age or 0) >= 65 else Household.Kind.SINGLE
    elif len(adults) >= 2 and h.kind in (Household.Kind.SINGLE_PARENT, Household.Kind.SINGLE, Household.Kind.SENIOR):
        h.kind = Household.Kind.TWO_PARENT if (kids or children_role) else Household.Kind.COUPLE
    h.save()


def _new_or_existing_household(data, person, date):
    if data.get("target") == "existing" and data.get("household_id"):
        return Household.objects.get(pk=data["household_id"])
    name = data.get("household_name") or person.display_name
    return Household.objects.create(
        name=name, address1=data.get("address1", ""), address2=data.get("address2", ""), city=data.get("city", ""),
        state=data.get("state", ""), zip=data.get("zip", ""), delivery=Household.Delivery.EMAIL if person.email else Household.Delivery.MAIL)


def preview(kind, person, data):
    """Plain-language list of what saving will change: [(ok_or_warn, text)]."""
    h = person.household
    hname = h.name if h else _("no household")
    out = []
    if kind == K.BIRTH:
        out.append(("ok", _("A new person is added to %(h)s as a child, linked to %(p)s%(other)s.") % {
            "h": hname, "p": person.first_name, "other": (" " + _("and") + " " + person.spouse().first_name) if person.spouse() else ""}))
        out.append(("ok", _("If the household was a couple, its type becomes a family with children.")))
    elif kind == K.MARRIAGE:
        out.append(("ok", _("%(p)s is linked to the spouse; both keep their own history.") % {"p": person.first_name}))
        out.append(("ok", _("Choose whether they start a new household, or one joins the other's household.")))
    elif kind == K.COLLEGE:
        out.append(("ok", _("Employment status becomes Student; school and program are saved.")))
        out.append(("ok", _("%(p)s stays in %(h)s: going away to college is not moving out.") % {"p": person.first_name, "h": hname}))
        out.append(("ok", _("Added to the automatic College students list, if you use one.")))
        if not person.contact_id or not (person.contact and person.contact.can_receive):
            out.append(("warn", _("No SMS consent of their own yet — they won't be texted until they agree.")))
    elif kind == K.GRADUATION:
        out.append(("ok", _("Education level is updated; status changes from Student if you choose a new one.")))
    elif kind == K.NEW_JOB:
        out.append(("ok", _("Employment status, occupation category and occupation are updated.")))
    elif kind == K.RETIREMENT:
        out.append(("ok", _("Employment status becomes Retired; the old occupation is kept as “former”.")))
        out.append(("ok", _("The household may now qualify for the retiree membership rate.")))
    elif kind == K.MOVES_OUT:
        out.append(("ok", _("%(p)s leaves %(h)s. The time there stays in the history.") % {"p": person.first_name, "h": hname}))
        out.append(("ok", _("Links to parents stay as they are.")))
        out.append(("ok", _("Past donations stay with %(h)s, so its tax statements don't change.") % {"h": hname}))
        out.append(("warn", _("%(h)s's membership no longer covers %(p)s.") % {"h": hname, "p": person.first_name}))
        out.append(("ok", _("Poruke: phones keep their lists and consent. Nothing is sent automatically.")))
    elif kind == K.DIVORCE:
        out.append(("ok", _("The marriage link gets an end date; both people keep their history.")))
        out.append(("ok", _("The person who leaves gets their own household; the type of the old household is updated (e.g. single parent).")))
    elif kind == K.DEATH:
        out.append(("ok", _("%(p)s is marked deceased. The record and all giving history are kept.") % {"p": person.display_name}))
        out.append(("ok", _("Their record becomes read-only; an administrator can unlock it.")))
        hh = person.household
        if hh and not any(x.person_id != person.pk and not x.person.is_deceased for x in hh.current_members()):
            out.append(("ok", _("%(p)s is the last living member: the household is kept (closed and read-only) with all its receipts and statements.")
                        % {"p": person.display_name}))
        out.append(("ok", _("Their phone is opted out of every SMS list, so they are never texted again.")))
        out.append(("ok", _("The household's name on receipts changes to what you enter; this year's tax statement goes to the household.")))
        out.append(("warn", _("Nothing is texted to the family automatically.")))
    elif kind == K.MOVED_AWAY:
        out.append(("ok", _("%(p)s is marked as moved away.") % {"p": person.first_name}))
        out.append(("ok", _("If the whole household moved, it is closed (history kept).")))
    else:
        out.append(("ok", _("The event is added to the timeline.")))
    return out


@transaction.atomic
def apply(kind, person, date, data, user=None, source="", note=""):
    """Save a life event and apply its effects. Returns the LifeEvent."""
    from . import autolists

    data = dict(data or {})
    related = None
    title = ""
    h = person.household

    if kind == K.BIRTH:
        child = Person.objects.create(first_name=data.get("child_first_name", "").strip(),
                                      last_name=data.get("child_last_name") or person.last_name,
                                      gender=data.get("child_gender", ""), birth_date=date)
        if h:
            HouseholdMember.objects.create(household=h, person=child, role="child", start_date=date)
        Relationship.objects.create(from_person=person, to_person=child, kind=Relationship.Kind.PARENT, start_date=date)
        other = person.spouse()
        if other:
            Relationship.objects.create(from_person=other, to_person=child, kind=Relationship.Kind.PARENT, start_date=date)
        if h and h.kind in (Household.Kind.COUPLE, ""):
            h.kind = Household.Kind.TWO_PARENT if other else Household.Kind.SINGLE_PARENT
            h.save(update_fields=["kind", "updated_at"])
        LifeEvent.objects.create(person=child, kind=K.BIRTH, date=date, source=source,
                                 created_by=user if getattr(user, "is_authenticated", False) else None)
        related = child
        title = child.first_name

    elif kind == K.MARRIAGE:
        if data.get("spouse_id"):
            spouse = Person.objects.get(pk=data["spouse_id"])
        else:
            spouse = Person.objects.create(first_name=data.get("spouse_first_name", "").strip(),
                                           last_name=data.get("spouse_last_name", "").strip(),
                                           previous_name=data.get("spouse_previous_name", "").strip())
        Relationship.objects.create(from_person=person, to_person=spouse, kind=Relationship.Kind.SPOUSE, start_date=date)
        how = data.get("household", "none")
        if how == "new":
            _end_membership(person, date)
            _end_membership(spouse, date)
            nh = _new_or_existing_household(data, person, date)
            nh.kind = Household.Kind.COUPLE
            nh.save()
            HouseholdMember.objects.create(household=nh, person=person, role="head", start_date=date)
            HouseholdMember.objects.create(household=nh, person=spouse, role="spouse", start_date=date)
        elif how == "join" and h:
            _end_membership(spouse, date)
            HouseholdMember.objects.create(household=h, person=spouse, role="spouse", start_date=date)
        related = spouse
        title = f"{spouse.first_name} {spouse.previous_name or spouse.last_name}".strip()

    elif kind == K.COLLEGE:
        person.employment = Person.Employment.STUDENT
        person.education_detail = " · ".join(x for x in [data.get("school", ""), data.get("program", "")] if x)
        if data.get("level_id"):
            person.education_level_id = data["level_id"]
        person.save()
        title = " · ".join(x for x in [data.get("school", ""), data.get("program", "")] if x)

    elif kind == K.GRADUATION:
        if data.get("level_id"):
            person.education_level_id = data["level_id"]
        if data.get("school") or data.get("program"):
            person.education_detail = " · ".join(x for x in [data.get("program", ""), data.get("school", ""), str(date.year)] if x)
        if data.get("employment"):
            person.employment = data["employment"]
        elif person.employment == Person.Employment.STUDENT:
            person.employment = ""
        person.save()
        title = " · ".join(x for x in [data.get("program", ""), data.get("school", "")] if x)

    elif kind == K.NEW_JOB:
        person.employment = data.get("employment") or Person.Employment.FULL_TIME
        if data.get("category_id"):
            person.occupation_category_id = data["category_id"]
        if data.get("occupation"):
            person.occupation = data["occupation"]
        if data.get("can_help"):
            person.can_help = data["can_help"]
        person.save()
        title = data.get("occupation") or ""

    elif kind == K.RETIREMENT:
        if person.occupation and not person.occupation.startswith(_("former") + " "):
            person.occupation = f"{_('former')} {person.occupation}"[:120]
        person.employment = Person.Employment.RETIRED
        person.save()
        title = ""

    elif kind == K.MOVES_OUT:
        old = h
        _end_membership(person, date)
        nh = _new_or_existing_household(data, person, date)
        HouseholdMember.objects.create(household=nh, person=person, role=data.get("role") or "head", start_date=date)
        for pid in data.get("with_ids", []):
            other = Person.objects.get(pk=pid)
            _end_membership(other, date)
            HouseholdMember.objects.create(household=nh, person=other, role="spouse" if other == person.spouse() else "relative",
                                           start_date=date)
        refresh_household_kind(nh)
        if old:
            refresh_household_kind(old)
        if data.get("category"):
            nh.membership_category = data["category"]
            nh.save(update_fields=["membership_category"])
        title = nh.name
        data["new_household_id"] = nh.pk

    elif kind == K.DIVORCE:
        spouse = person.spouse()
        for link in person.spouse_links():
            link.end_date = date
            link.save(update_fields=["end_date"])
        leaver = spouse if data.get("leaver") == "spouse" else (person if data.get("leaver") == "person" else None)
        if leaver and h:
            _end_membership(leaver, date, h)
            nh = _new_or_existing_household(dict(data, household_name=data.get("household_name") or leaver.display_name), leaver, date)
            HouseholdMember.objects.create(household=nh, person=leaver, role="head", start_date=date)
            refresh_household_kind(nh)
            if h.name and data.get("remaining_name"):
                h.name = data["remaining_name"]
            refresh_household_kind(h)
        related = spouse
        title = ""

    elif kind == K.DEATH:
        person.is_deceased = True
        person.death_date = date
        person.locked = True            # read-only from now on; an administrator can unlock
        person.save()
        if person.contact_id:
            c = person.contact
            c.opt_out(note="Preminuo/la / deceased")
            c.memberships.all().delete()
        last = h and not any(x.person_id != person.pk and not x.person.is_deceased for x in h.current_members())
        if last:
            # the last living member: the household stays, with them in it, as a closed read-only record
            # (it is not hidden or emptied; all receipts and statements stay with it)
            if data.get("household_name"):
                h.name = data["household_name"]
            h.is_active = False
            h.closed_reason = "Preminuo/la / deceased"
            h.locked, h.locked_at = True, timezone.now()
            h.locked_by = user if getattr(user, "is_authenticated", False) else None
            h.locked_reason = _("%(p)s passed away (%(d)s).") % {"p": person.display_name, "d": date.strftime("%m/%d/%Y")}
            h.save()
        elif h:
            m = person.memberships.filter(end_date__isnull=True, household=h).first()
            was_head = m and m.role == "head"
            if m:
                m.end_date = date
                m.save(update_fields=["end_date"])
            if was_head:
                nxt = next((x for x in h.current_members() if not x.person.is_deceased and (x.person.age is None or x.person.age >= 18)), None)
                if nxt:
                    nxt.role = "head"
                    nxt.save()
            if data.get("household_name"):
                h.name = data["household_name"]
            refresh_household_kind(h)
        title = ""

    elif kind == K.MOVED_AWAY:
        person.moved_away = True
        person.save(update_fields=["moved_away", "updated_at"])
        if h and data.get("whole_household"):
            for m in h.current_members():
                if m.person_id != person.pk:
                    m.person.moved_away = True
                    m.person.save(update_fields=["moved_away", "updated_at"])
            h.is_active = False
            h.closed_reason = _("Moved away")
            h.save()
        title = data.get("where", "")

    else:
        title = data.get("title") or ""

    ev = LifeEvent.objects.create(person=person, kind=kind, date=date, title=title[:200], data=data, related=related,
                                  source=source, note=note, created_by=user if getattr(user, "is_authenticated", False) else None)
    Activity.log(user, "life_event", person.code, f"{ev.kind}: {title}")
    transaction.on_commit(autolists.sync_all)
    return ev


def default_categories():
    """Occupation categories and education levels offered the first time."""
    occ = ["Construction & trades", "Transportation & trucking", "Healthcare", "Manufacturing", "Information technology",
           "Business owner / retail", "Education", "Finance, accounting & legal", "Food service & hospitality",
           "Government & military", "Other"]
    edu = ["High school", "Trade school", "Associate", "Bachelor's", "Master's", "Doctorate"]
    for i, n in enumerate(occ):
        Category.objects.get_or_create(kind="occupation", name=n, defaults={"sort_order": i})
    for i, n in enumerate(edu):
        Category.objects.get_or_create(kind="education", name=n, defaults={"sort_order": i})


def today():
    return timezone.localdate()
