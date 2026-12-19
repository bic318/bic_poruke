"""People and households, life events, portal review queue."""

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST

from ..models import Activity, Category, Donation, Household, HouseholdMember, LifeEvent, Person, PortalRequest
from ..services import events, membership, people as ppl
from .common import read_only_stop, can, need, parse_date


class HouseholdForm(forms.ModelForm):
    class Meta:
        model = Household
        fields = ["name", "member_no", "address1", "address2", "city", "state", "zip", "kind", "membership_category", "delivery", "external_id",
                  "notes", "is_active"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *a, private=True, **kw):
        super().__init__(*a, **kw)
        if not private:
            for f in ("kind", "notes"):
                self.fields.pop(f)


class PersonForm(forms.ModelForm):
    birth_date = forms.DateField(label=_l("Date of birth"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    death_date = forms.DateField(label=_l("Date of death"), required=False, widget=forms.DateInput(attrs={"type": "date"}))

    class Meta:
        model = Person
        fields = ["first_name", "last_name", "previous_name", "birth_date", "gender", "phone", "phone2", "email", "email2",
                  "employment", "occupation_category", "occupation", "education_level", "education_detail", "can_help",
                  "is_deceased", "death_date", "moved_away", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    PRIVATE = ("birth_date", "gender", "employment", "occupation_category", "occupation", "education_level", "education_detail",
               "can_help", "is_deceased", "death_date", "moved_away", "notes", "previous_name")

    def __init__(self, *a, private=True, **kw):
        super().__init__(*a, **kw)
        if private:
            self.fields["occupation_category"].queryset = Category.objects.filter(kind="occupation", is_active=True)
            self.fields["education_level"].queryset = Category.objects.filter(kind="education", is_active=True)
        else:
            for f in self.PRIVATE:
                self.fields.pop(f, None)

    def clean_phone(self):
        return self._phone("phone")

    def clean_phone2(self):
        return self._phone("phone2")

    def _phone(self, f):
        raw = self.cleaned_data.get(f, "")
        if not raw:
            return ""
        p = ppl.norm_phone(raw)
        if not p:
            raise forms.ValidationError(_("Not a valid US phone number."))
        return p


@need("ppl_view", "ppl_private")
def people_home(request):
    q = request.GET.get("q", "").strip()
    show = request.GET.get("show", "active")
    kind = request.GET.get("kind", "")
    if q:
        ids = [h.pk for h in ppl.search(q, limit=500, include_inactive=True)]
        qs = Household.objects.filter(pk__in=ids)
    else:
        qs = Household.objects.all()
    if show == "active" and not q:      # a search finds closed households too (e.g. a deceased donor's)
        qs = qs.filter(is_active=True)
    elif show == "closed":
        qs = qs.filter(is_active=False)
    elif show == "cards":
        qs = qs.filter(merged_into__isnull=True, name__iregex=CARD_NAMES)
    if kind and can(request, "ppl_private"):
        qs = qs.filter(kind=kind)
    year = timezone.localdate().year
    qs = qs.annotate(n_people=Count("members", filter=Q(members__end_date__isnull=True), distinct=True),
                     last_donation=Max("donations__date", filter=Q(donations__status="active"))).order_by("name_key")
    page = Paginator(qs, 500 if show == "cards" else 50).get_page(request.GET.get("page"))
    paid = membership.paid_by_year([year])[year]
    params = request.GET.copy()
    params.pop("page", None)
    counts = {"all": Household.objects.count(), "active": Household.objects.filter(is_active=True).count(),
              "people": Person.objects.filter(is_deceased=False).count(),
              "linked": Person.objects.filter(contact__isnull=False).count()}
    return render(request, "donacije/people.html", {
        "nav": "ppl", "page": page, "q": q, "show": show, "kind": kind, "kinds": Household.Kind.choices, "paid": paid, "year": year,
        "params": params.urlencode(), "counts": counts, "private": can(request, "ppl_private"), "can_merge": can(request, "don_admin"),
        "pending": PortalRequest.objects.filter(status="pending").count() if can(request, "ppl_review") else 0,
    })


# QuickBooks customers that stand for a card or a number, not a family ("Visa 0034", "Card 1880", "0444")
CARD_NAMES = r"(visa|viza|master ?card|card|amex|american expres|(^| )mc )[^0-9]*[0-9]{3,}|^[0-9 ]+$"


@need("don_admin")
def merge_households(request):
    from ..services import merge

    ids = [int(x) for x in (request.POST.getlist("h") or request.GET.getlist("h")) if str(x).isdigit()]
    sources = list(Household.objects.filter(pk__in=ids).order_by("name_key"))
    q = request.POST.get("target") or request.GET.get("target", "")
    target = None
    if q:
        found = ppl.search(q, limit=1, include_inactive=True)
        target = found[0] if found else None
    sources = [h for h in sources if not target or h.pk != target.pk]
    roles = {int(k[5:]): v for k, v in request.POST.items() if k.startswith("role_") and k[5:].isdigit()
             and v in dict(HouseholdMember.Role.choices)}
    if request.method == "POST" and request.POST.get("go") == "merge" and target and sources:
        if stop := read_only_stop(request, target, *sources, back=f"/ljudi/d/{target.pk}/"):
            return stop
        n, p = merge.merge(sources, target, request.user, roles=roles)
        messages.success(request, _("Moved %(n)s donations and %(p)s people into %(t)s. The old households are closed and marked “merged”.")
                         % {"n": n, "p": p, "t": target.name})
        return redirect("ppl_household", pk=target.pk)
    rows = merge.preview(sources, target, roles) if sources else []
    return render(request, "donacije/merge.html", {
        "nav": "ppl", "rows": rows, "target": target, "q": q, "ids": [h.pk for h in sources],
        "n": sum(r["n"] for r in rows), "t": sum((r["t"] for r in rows), 0),
        "target_n": target.donations.count() if target else 0, "roles": HouseholdMember.Role.choices,
    })


@need("ppl_view", "ppl_private")
def household_detail(request, pk):
    h = get_object_or_404(Household, pk=pk)
    current = list(h.current_members())
    past = list(h.members.filter(end_date__isnull=False).select_related("person"))
    donations = h.donations.select_related().prefetch_related("lines__fund")
    years = {}
    for g in Donation.objects.filter(household=h, status="active").values("date__year").annotate(t=Sum("total"), n=Count("id")):
        years[g["date__year"]] = g
    show_money = can(request, "don_view") or can(request, "don_enter")
    events_ = []
    if can(request, "ppl_private"):
        ids = [m.person_id for m in current] + [m.person_id for m in past]
        events_ = LifeEvent.objects.filter(person_id__in=ids).select_related("person")[:30]
    return render(request, "donacije/household.html", {
        "nav": "ppl", "h": h, "current": current, "past": past, "donations": donations[:15] if show_money else [],
        "years": sorted(years.values(), key=lambda g: -g["date__year"]) if show_money else [],
        "member_years": membership.member_years(h) if show_money else {}, "show_money": show_money,
        "events": events_, "private": can(request, "ppl_private"), "roles": None if h.locked else HouseholdMember.Role.choices,
        "may_lock": _may_lock(request),
        "head_p": next((m.person for m in current if m.role == "head"), None),
        "spouse_p": next((m.person for m in current if m.role == "spouse"), None),
        "requests": PortalRequest.objects.filter(household=h, status="pending") if can(request, "ppl_review") else [],
    })


@need("ppl_view", "ppl_private")
def household_edit(request, pk=None):
    h = get_object_or_404(Household, pk=pk) if pk else Household()
    if pk and (stop := read_only_stop(request, h, back=f"/ljudi/d/{h.pk}/")):
        return stop
    form = HouseholdForm(request.POST or None, instance=h, private=can(request, "ppl_private"))
    if request.method == "POST" and form.is_valid():
        h = form.save()
        Activity.log(request.user, "household_edit" if pk else "household_new", h.code, h.name)
        if not pk:
            first = request.POST.get("first_name", "").strip()
            last = request.POST.get("last_name", "").strip()
            if first or last:
                p = Person.objects.create(first_name=first, last_name=last, phone=ppl.norm_phone(request.POST.get("phone")),
                                          email=request.POST.get("email", "").strip()[:254])
                HouseholdMember.objects.create(household=h, person=p, role="head", start_date=timezone.localdate())
                ppl.link_contact(p)
        messages.success(request, _("Saved."))
        return redirect("ppl_household", pk=h.pk)
    return render(request, "donacije/household_form.html", {"nav": "ppl", "form": form, "h": h})


@need("ppl_view", "ppl_private")
def member_add(request, pk):
    """Add a person to a household (new person or an existing one)."""
    h = get_object_or_404(Household, pk=pk)
    if stop := read_only_stop(request, h, back=f"/ljudi/d/{h.pk}/"):
        return stop
    form = PersonForm(request.POST or None, private=can(request, "ppl_private"))
    if request.method == "POST":
        role = request.POST.get("role", "other")
        existing = Person.objects.filter(pk=request.POST.get("existing") or 0).first()
        if stop := read_only_stop(request, existing, back=f"/ljudi/d/{h.pk}/"):
            return stop
        if existing:
            for m in existing.memberships.filter(end_date__isnull=True):
                m.end_date = timezone.localdate()
                m.save()
            HouseholdMember.objects.create(household=h, person=existing, role=role, start_date=timezone.localdate())
            p = existing
        elif form.is_valid() and (form.cleaned_data.get("first_name") or form.cleaned_data.get("last_name")):
            p = form.save()
            HouseholdMember.objects.create(household=h, person=p, role=role, start_date=timezone.localdate())
        else:
            return render(request, "donacije/person_form.html", {"nav": "ppl", "form": form, "h": h, "adding": True,
                                                                 "roles": HouseholdMember.Role.choices})
        ppl.link_family(h, p, role)
        ppl.link_contact(p)
        Activity.log(request.user, "member_add", h.code, p.display_name)
        messages.success(request, _("Added %(name)s.") % {"name": p.display_name})
        return redirect("ppl_household", pk=h.pk)
    return render(request, "donacije/person_form.html", {"nav": "ppl", "form": form, "h": h, "adding": True,
                                                         "roles": HouseholdMember.Role.choices})


@need("ppl_view", "ppl_private")
@require_POST
def member_role(request, pk):
    """Change someone's role in the household (e.g. Other → Child). Links them to the parents/spouse."""
    m = get_object_or_404(HouseholdMember, pk=pk, end_date__isnull=True)
    if stop := read_only_stop(request, m.household, m.person, back=f"/ljudi/d/{m.household_id}/"):
        return stop
    role = request.POST.get("role", "")
    if role not in dict(HouseholdMember.Role.choices):
        return redirect("ppl_household", pk=m.household_id)
    old = m.role
    parent_of = request.POST.get("parent_of", m.parent_of)
    if role in ("parent", "grandparent") and parent_of in ("head", "spouse") and parent_of != m.parent_of and role == old:
        m.parent_of = parent_of
        m.save(update_fields=["parent_of"])
        ppl.link_family(m.household, m.person, role, parent_of)
        Activity.log(request.user, "member_parent_of", m.household.code, f"{m.person.display_name}: {parent_of}")
        messages.success(request, _("Saved."))
        return redirect("ppl_household", pk=m.household_id)
    if role != old:
        note = ""
        if role == "head":      # one head per household: the previous head becomes "Other"
            for other in m.household.current_members().filter(role="head").exclude(pk=m.pk):
                other.role = "other"
                other.save(update_fields=["role", "role_order"])
                note = " " + _("%(name)s is now “Other”; change it if needed.") % {"name": other.person.display_name}
        m.role = role
        m.save(update_fields=["role", "role_order"])
        ppl.link_family(m.household, m.person, role)
        Activity.log(request.user, "member_role", m.household.code, f"{m.person.display_name}: {old} → {role}")
        messages.success(request, _("%(name)s is now “%(role)s”.") % {"name": m.person.display_name, "role": m.get_role_display()} + note)
    return redirect("ppl_household", pk=m.household_id)


@need("ppl_view", "ppl_private")
def person_detail(request, pk):
    p = get_object_or_404(Person.objects.select_related("contact", "occupation_category", "education_level"), pk=pk)
    private = can(request, "ppl_private")
    h = p.household
    tree = None
    if private:
        # each person shows once, and never as their own relative (guards against wrongly entered ties)
        seen = {p.pk}

        def once(people_):
            out = []
            for x in people_:
                if x.pk not in seen:
                    seen.add(x.pk)
                    out.append(x)
            return out
        parents = once(p.parents())
        spouse = p.spouse()
        if spouse:
            seen.add(spouse.pk)
        children = once(p.children())
        grandparents = once([gp for par in parents for gp in par.parents()])
        grandchildren = once([gc for c in children for gc in c.children()])
        tree = {"grandparents": grandparents, "parents": parents, "spouse": spouse if spouse and spouse.pk != p.pk else None,
                "siblings": once(p.siblings()), "children": children, "grandchildren": grandchildren}
    homes = p.memberships.select_related("household").order_by("-end_date", "-start_date")
    return render(request, "donacije/person.html", {
        "nav": "ppl", "p": p, "h": h, "private": private, "tree": tree, "homes": homes, "read_only": p.read_only,
        "may_lock": _may_lock(request),
        "events": p.events.select_related("related") if private else [],
        "kinds": LifeEvent.Kind.choices, "lists": p.contact.memberships.select_related("contact_list") if p.contact_id else [],
        "donations": p.donations.filter(status="active")[:10] if (can(request, "don_view")) else [],
    })


@need("ppl_view", "ppl_private")
def person_edit(request, pk):
    p = get_object_or_404(Person, pk=pk)
    if stop := read_only_stop(request, p, back=f"/ljudi/o/{p.pk}/"):
        return stop
    form = PersonForm(request.POST or None, instance=p, private=can(request, "ppl_private"))
    m = p.membership()
    if request.method == "POST" and form.is_valid():
        was_dead = Person.objects.get(pk=p.pk).is_deceased
        p = form.save()
        if m and request.POST.get("role") and request.POST["role"] != m.role:
            m.role = request.POST["role"]
            m.save()
            ppl.link_family(m.household, p, m.role)
        if p.is_deceased and not was_dead and p.contact_id:
            p.contact.opt_out(note="Preminuo/la / deceased")
        ppl.link_contact(p)
        Activity.log(request.user, "person_edit", p.code, p.display_name)
        messages.success(request, _("Saved."))
        return redirect("ppl_person", pk=p.pk)
    return render(request, "donacije/person_form.html", {"nav": "ppl", "form": form, "p": p, "h": p.household,
                                                         "roles": HouseholdMember.Role.choices, "role": m.role if m else ""})


@need("ppl_private")
def person_merge(request, pk):
    """Two records for the same person: pick the other one, choose which to keep, merge."""
    from ..services import merge

    p = get_object_or_404(Person, pk=pk)
    q = request.GET.get("q", "").strip()
    found = [x for x in ppl.search_people(q, 15) if x.pk != p.pk] if q else []
    other = Person.objects.filter(pk=request.GET.get("other") or request.POST.get("other") or 0).exclude(pk=p.pk).first()
    ctx = {"nav": "ppl", "p": p, "q": q, "found": found, "other": other}
    if other:
        keep_id = int(request.POST.get("keep") or request.GET.get("keep") or 0)
        if keep_id not in (p.pk, other.pk):      # default: the one with more history
            score = lambda x: (x.donations.count() + x.events.count(), -x.pk)  # noqa: E731
            keep_id = max((p, other), key=score).pk
        keep, dup = (p, other) if keep_id == p.pk else (other, p)
        if request.method == "POST" and request.POST.get("go") == "merge":
            if stop := read_only_stop(request, keep, dup, back=f"/ljudi/o/{p.pk}/"):
                return stop
            empty_homes = [m.household for m in dup.memberships.filter(end_date__isnull=True).select_related("household")
                           if m.household.current_members().count() == 1 and not keep.memberships.filter(household=m.household).exists()]
            out = merge.merge_people(dup, keep, request.user)
            messages.success(request, _("%(dup)s was merged into %(keep)s: %(d)s donations, %(e)s life events and %(h)s households moved.")
                             % {"dup": dup.code, "keep": keep.display_name, "d": out["donations"], "e": out["events"], "h": out["homes"]})
            for h in empty_homes:
                messages.warning(request, _("%(h)s now has nobody in it. If it was the same family, merge it into the other household.")
                                 % {"h": f"{h.name} ({h.code})"})
            return redirect("ppl_person", pk=keep.pk)
        ctx.update(keep=keep, dup=dup, pv=merge.person_preview(dup, keep))
    return render(request, "donacije/person_merge.html", ctx)


class ReadOnlyRecord(Exception):
    pass


def _event_data(post, kind):
    keys = ["child_first_name", "child_last_name", "child_gender", "spouse_first_name", "spouse_last_name", "spouse_previous_name",
            "household", "household_name", "address1", "address2", "city", "state", "zip", "school", "program", "employment",
            "occupation", "can_help", "where", "leaver", "remaining_name", "role", "category", "title", "target"]
    d = {k: post.get(k, "").strip() for k in keys if post.get(k, "").strip()}
    for k in ("spouse_id", "household_id", "level_id", "category_id"):
        v = post.get(k, "")
        if v.isdigit():
            d[k] = int(v)
    if post.get("whole_household"):
        d["whole_household"] = True
    d["with_ids"] = [int(x) for x in post.getlist("with") if x.isdigit()]
    return d


@need("ppl_private")
def life_event(request, pk):
    p = get_object_or_404(Person, pk=pk)
    if stop := read_only_stop(request, p, back=f"/ljudi/o/{p.pk}/"):
        return stop
    kind = request.POST.get("kind") or request.GET.get("kind") or "milestone"
    if kind not in dict(LifeEvent.Kind.choices):
        kind = "milestone"
    if request.method == "POST":
        date = parse_date(request.POST.get("date"), timezone.localdate())
        data = _event_data(request.POST, kind)
        if kind == "birth" and not data.get("child_first_name"):
            messages.error(request, _("Enter the baby's first name."))
        elif kind == "marriage" and not (data.get("spouse_id") or data.get("spouse_first_name")):
            messages.error(request, _("Choose or enter the spouse."))
        else:
            ev = events.apply(kind, p, date, data, user=request.user, source=request.POST.get("source", "")[:160],
                              note=request.POST.get("note", ""))
            messages.success(request, _("Saved: %(t)s") % {"t": ev.label})
            return redirect("ppl_person", pk=p.pk)
    h = p.household
    return render(request, "donacije/life_event.html", {
        "nav": "ppl", "p": p, "h": h, "kind": kind, "kinds": LifeEvent.Kind.choices, "effects": events.preview(kind, p, request.POST or {}),
        "today": timezone.localdate(), "others": [m.person for m in h.current_members() if m.person_id != p.pk] if h else [],
        "occupations": Category.objects.filter(kind="occupation", is_active=True),
        "levels": Category.objects.filter(kind="education", is_active=True), "employment": Person.Employment.choices,
        "categories": Household.Category.choices, "post": request.POST,
    })


@need("ppl_private")
@require_POST
def event_delete(request, pk):
    ev = get_object_or_404(LifeEvent, pk=pk)
    person = ev.person
    if stop := read_only_stop(request, person, back=f"/ljudi/o/{person.pk}/"):
        return stop
    Activity.log(request.user, "life_event_delete", person.code, ev.label)
    ev.delete()
    messages.success(request, _("Removed the event from the timeline. Changes it made to the records stay; edit them if needed."))
    return redirect("ppl_person", pk=person.pk)


@need("ppl_review")
def review(request):
    status = request.GET.get("status", "pending")
    qs = PortalRequest.objects.select_related("person", "household", "reviewed_by")
    qs = qs.filter(status=status) if status in ("pending", "approved", "declined") else qs
    return render(request, "donacije/review.html", {"nav": "ppl_review", "rows": qs[:100], "status": status,
                                                    "counts": dict(PortalRequest.objects.values_list("status").annotate(n=Count("id")))})


@need("ppl_review")
@require_POST
def review_action(request, pk):
    r = get_object_or_404(PortalRequest, pk=pk, status="pending")
    act = request.POST.get("action")
    if act == "approve":
        try:
            _apply_request(r, request)
        except ReadOnlyRecord:
            messages.error(request, _("This record is read-only, so the update was not applied. An administrator can unlock it first."))
            return redirect("ppl_review")
        r.status = "approved"
        messages.success(request, _("Approved and saved."))
    elif act == "decline":
        r.status = "declined"
        messages.success(request, _("Declined. Nothing was changed."))
    else:
        return redirect("ppl_review")
    r.reviewed_by = request.user
    r.reviewed_at = timezone.now()
    r.review_note = request.POST.get("review_note", "")[:200]
    r.save()
    Activity.log(request.user, f"portal_{r.status}", r.person.code, r.get_kind_display())
    return redirect("ppl_review")


def _apply_request(r, request):
    d = r.data or {}
    if (r.household and r.household.read_only) or (r.person and r.person.read_only):
        raise ReadOnlyRecord
    if r.kind == "address" and r.household:
        h = r.household
        for f in ("address1", "address2", "city", "state", "zip"):
            if f in d:
                setattr(h, f, d[f][:160])
        h.save()
    elif r.kind == "details":
        p = r.person
        for f in ("email", "email2"):
            if f in d:
                setattr(p, f, d[f][:254])
        if d.get("phone2"):
            p.phone2 = ppl.norm_phone(d["phone2"]) or p.phone2
        p.save()
    elif r.kind == "event":
        kind = d.get("kind", "milestone")
        target = Person.objects.filter(pk=d.get("person_id") or 0).first() or r.person
        date = parse_date(d.get("date"), timezone.localdate())
        events.apply(kind, target, date, d, user=request.user, source=_("Donor portal: %(name)s") % {"name": r.person.display_name},
                     note=r.message)


@need("ppl_private")
def people_settings(request):
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "add":
            name = request.POST.get("name", "").strip()
            kind = request.POST.get("kind")
            if name and kind in ("occupation", "education"):
                Category.objects.get_or_create(kind=kind, name=name[:120])
        elif act == "toggle":
            c = get_object_or_404(Category, pk=request.POST.get("pk"))
            c.is_active = not c.is_active
            c.save()
        elif act == "rename":
            c = get_object_or_404(Category, pk=request.POST.get("pk"))
            c.name = request.POST.get("name", c.name).strip()[:120] or c.name
            c.save()
        messages.success(request, _("Saved."))
        return redirect("ppl_settings")
    counts = {}
    for f in ("occupation_category", "education_level"):
        for row in Person.objects.values(f).annotate(n=Count("id")):
            if row[f]:
                counts[row[f]] = counts.get(row[f], 0) + row["n"]
    return render(request, "donacije/people_settings.html", {
        "nav": "ppl_settings", "occ": Category.objects.filter(kind="occupation"), "edu": Category.objects.filter(kind="education"),
        "counts": counts, "employment": Person.Employment.choices, "kinds": Household.Kind.choices, "events": LifeEvent.Kind.choices,
    })


@need("ppl_view", "ppl_private")
@require_POST
def link_contacts(request):
    n = ppl.link_all_contacts()
    from ..services import autolists

    autolists.sync_all()
    messages.success(request, _("Linked %(n)s more people to their Poruke phone contacts.") % {"n": n})
    return redirect("ppl")


@need("ppl_view", "ppl_private")
def person_search(request):
    from django.http import JsonResponse

    return JsonResponse({"results": [{"id": p.pk, "name": p.display_name, "phone": p.phone_display,
                                      "household": p.household.name if p.household else ""}
                                     for p in ppl.search_people(request.GET.get("q", ""), 10)]})


def _may_lock(request):
    return can(request, "ppl_private") or can(request, "don_admin")


@need("ppl_view", "ppl_private")
@require_POST
def household_lock(request, pk):
    """Make a household read-only, or (administrators only) unlock it. Logged."""
    h = get_object_or_404(Household, pk=pk)
    reason = (request.POST.get("reason") or "").strip()[:200]
    if request.POST.get("action") == "unlock":
        if not request.user.is_superuser:
            messages.error(request, _("Only an administrator can unlock a read-only record."))
            return redirect("ppl_household", pk=h.pk)
        if not reason:
            messages.error(request, _("Write why it is unlocked."))
            return redirect("ppl_household", pk=h.pk)
        h.locked, h.locked_reason, h.locked_at, h.locked_by = False, "", None, None
        h.save(update_fields=["locked", "locked_reason", "locked_at", "locked_by", "updated_at"])
        Activity.log(request.user, "household_unlock", h.code, reason)
        messages.success(request, _("%(h)s can be changed again.") % {"h": h.name})
    else:
        if not _may_lock(request):
            messages.error(request, _("You don't have access to that page. Ask the administrator."))
            return redirect("ppl_household", pk=h.pk)
        h.locked, h.locked_reason, h.locked_at, h.locked_by = True, reason, timezone.now(), request.user
        h.save(update_fields=["locked", "locked_reason", "locked_at", "locked_by", "updated_at"])
        Activity.log(request.user, "household_lock", h.code, reason)
        messages.success(request, _("%(h)s is now read-only.") % {"h": h.name})
    return redirect("ppl_household", pk=h.pk)


@need("ppl_view", "ppl_private")
@require_POST
def person_lock(request, pk):
    """Make one person read-only (e.g. deceased), or (administrators only) unlock them. Logged."""
    p = get_object_or_404(Person, pk=pk)
    reason = (request.POST.get("reason") or "").strip()[:200]
    if request.POST.get("action") == "unlock":
        if not request.user.is_superuser:
            messages.error(request, _("Only an administrator can unlock a read-only record."))
            return redirect("ppl_person", pk=p.pk)
        if not reason:
            messages.error(request, _("Write why it is unlocked."))
            return redirect("ppl_person", pk=p.pk)
        p.locked = False
        p.save(update_fields=["locked", "updated_at"])
        Activity.log(request.user, "person_unlock", p.code, reason)
        messages.success(request, _("%(h)s can be changed again.") % {"h": p.display_name})
    else:
        if not _may_lock(request):
            messages.error(request, _("You don't have access to that page. Ask the administrator."))
            return redirect("ppl_person", pk=p.pk)
        p.locked = True
        p.save(update_fields=["locked", "updated_at"])
        Activity.log(request.user, "person_lock", p.code, reason)
        messages.success(request, _("%(h)s is now read-only.") % {"h": p.display_name})
    return redirect("ppl_person", pk=p.pk)
