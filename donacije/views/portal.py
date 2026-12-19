"""Donor portal at /donor/: sign in with last name + phone and a text-message code, see giving, print receipts and
tax statements, and send family news or new details to the office for review."""
from functools import wraps

from django.contrib import messages
from django.db.models import Count, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from django.utils import timezone

from ..models import Donation, DonSettings, LifeEvent, Person, PortalRequest
from ..services import docs, membership, portal

PORTAL_EVENTS = ["birth", "marriage", "college", "graduation", "new_job", "retirement", "moves_out", "moved_away", "death", "milestone"]


def signed_in(view):
    @wraps(view)
    def inner(request, *a, **kw):
        if not DonSettings.get().portal_enabled:
            return render(request, "donacije/portal/closed.html", status=503)
        person = portal.current(request)
        if not person:
            return redirect("portal")
        request.portal_person = person
        return view(request, *a, **kw)

    return inner


def _ctx(request, **kw):
    p = request.portal_person
    s = DonSettings.get()
    return {"me": p, "h": p.household, "org": docs.org(s), "pending": PortalRequest.objects.filter(household=p.household, status="pending").count(), **kw}


def start(request):
    s = DonSettings.get()
    if not s.portal_enabled:
        return render(request, "donacije/portal/closed.html", status=503)
    if portal.current(request):
        request.portal_person = portal.current(request)
        return home(request)
    error = ""
    if request.method == "POST":
        last = request.POST.get("last_name", "").strip()[:80]
        ok, phone, why = portal.request_code(request.POST.get("phone", ""), last)
        if why == "invalid":
            error = _("Enter a 10-digit US phone number.")
        elif why == "no_last_name":
            error = _("Enter your last name.")
        elif why == "too_many":
            error = _("Too many codes were asked for this number. Try again in an hour.")
        elif why == "send_failed":
            error = _("We couldn't send the text right now. Try again in a few minutes.")
        else:
            request.session["portal_phone"] = phone
            request.session["portal_last"] = last
            return redirect("portal_code")
    return render(request, "donacije/portal/start.html", {"org": docs.org(s), "error": error})


def code(request):
    phone = request.session.get("portal_phone")
    if not phone:
        return redirect("portal")
    error = ""
    if request.method == "POST":
        person = portal.check_code(phone, request.POST.get("code"), request.session.get("portal_last", ""))
        if person:
            portal.login(request, person, remember=bool(request.POST.get("remember")))
            request.session.pop("portal_phone", None)
            request.session.pop("portal_last", None)
            return redirect("portal")
        error = _("That code isn't right or has expired. Check the text, or ask for a new code.")
    from poruke.services.phones import display

    return render(request, "donacije/portal/code.html", {"org": docs.org(), "phone": display(phone), "last4": phone[-4:], "error": error})


@require_POST
def sign_out(request):
    portal.logout(request)
    return redirect("portal")


@signed_in
def home(request):
    p = request.portal_person
    h = p.household
    year = timezone.localdate().year
    donations = Donation.objects.filter(household=h, status="active")
    ytd = donations.filter(date__year=year).aggregate(t=Sum("total"), n=Count("id"))
    last_year = donations.filter(date__year=year - 1).aggregate(t=Sum("total"))
    mem = membership.member_years(h)
    s = DonSettings.get()
    cat = h.membership_category or h.suggested_category()
    return render(request, "donacije/portal/home.html", _ctx(
        request, nav="home", recent=donations.prefetch_related("lines__fund")[:5], ytd=ytd, last_year=last_year["t"] or 0, year=year,
        member_now=mem.get(year), member_last=mem.get(year - 1), rate=s.rate_for(cat),
        category=dict(h.Category.choices).get(cat, ""), people=[x for x in h.people() if not x.is_deceased]))


@signed_in
def donations(request):
    h = request.portal_person.household
    years = list(Donation.objects.filter(household=h, status="active").dates("date", "year", order="DESC"))
    years = [d.year for d in years]
    try:
        year = int(request.GET.get("year") or (years[0] if years else timezone.localdate().year))
    except ValueError:
        year = timezone.localdate().year
    donations = Donation.objects.filter(household=h, status="active", date__year=year).prefetch_related("lines__fund")
    total = donations.aggregate(t=Sum("total"))["t"] or 0
    can_statement = year < timezone.localdate().year
    return render(request, "donacije/portal/donations.html", _ctx(request, nav="donations", donations=donations, years=years, year=year,
                                                                   total=total, can_statement=can_statement))


@signed_in
def receipt(request, number):
    k = Donation.split_key(number)
    if not k:
        raise Http404
    d = get_object_or_404(Donation, series=k[0], number=k[1], status="active")
    if d.household_id != request.portal_person.household.pk:
        raise Http404
    if request.GET.get("format") == "pdf":
        from .donations import _pdf

        return _pdf(docs.receipt(d), download=True)
    return render(request, "donacije/print_receipt.html", dict(docs.receipt(d), copies=1, portal=True))


@signed_in
def statement(request, year):
    h = request.portal_person.household
    if year >= timezone.localdate().year:
        raise Http404
    d = docs.statement(h, year)
    if not d["donations"]:
        raise Http404
    if request.GET.get("format") == "pdf":
        from .reports import pdf_response
        from ..services import pdf

        return pdf_response([d], pdf.filename(d), download=True)
    return render(request, "donacije/print_statement.html", {"docs": [d], "year": year, "portal": True, "pdf_ok": True})


@signed_in
def family(request):
    p = request.portal_person
    h = p.household
    people = [m for m in h.current_members() if not m.person.is_deceased]
    kind = request.POST.get("kind") or request.GET.get("kind") or ""
    if kind and kind not in PORTAL_EVENTS:
        kind = ""
    if request.method == "POST" and kind:
        about = Person.objects.filter(pk=request.POST.get("person") or 0).first()
        if about and about.household != h:
            about = None
        data = {"kind": kind, "date": request.POST.get("date", ""), "person_id": about.pk if about else p.pk,
                "person_name": about.display_name if about else p.display_name}
        for k in ("child_first_name", "child_gender", "spouse_first_name", "spouse_last_name", "school", "program", "occupation",
                  "address1", "city", "state", "zip", "where", "title"):
            v = request.POST.get(k, "").strip()
            if v:
                data[k] = v[:160]
        if kind == "moves_out":
            data["target"] = "new"
        portal.submit(p, "event", data, request.POST.get("message", ""), urgent=(kind == "death"))
        messages.success(request, _("Thank you! The office will look at it and update your family's record."))
        return redirect("portal_family")
    kinds = [(k, lbl) for k, lbl in LifeEvent.Kind.choices if k in PORTAL_EVENTS]
    mine = PortalRequest.objects.filter(household=h).order_by("-created_at")[:10]
    return render(request, "donacije/portal/family.html", _ctx(request, nav="family", people=people, kind=kind, kinds=kinds,
                                                                mine=mine, today=timezone.localdate()))


@signed_in
def details(request):
    p = request.portal_person
    contact = p.contact
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "address":
            data = {k: request.POST.get(k, "").strip()[:160] for k in ("address1", "address2", "city", "state", "zip")}
            portal.submit(p, "address", data, request.POST.get("message", ""))
            messages.success(request, _("Thank you! The office will update your address."))
        elif act == "contact":
            data = {k: request.POST.get(k, "").strip()[:254] for k in ("email", "email2", "phone2") if request.POST.get(k, "").strip()}
            portal.submit(p, "details", data, "")
            messages.success(request, _("Thank you! The office will update your details."))
        elif act == "sms_on":
            from poruke.models import Contact

            from ..services.people import link_contact

            if not contact:
                contact, _c = Contact.objects.get_or_create(phone=p.phone or p.phone2, defaults={"first_name": p.first_name, "last_name": p.last_name,
                                                                                     "email": p.email})
                link_contact(p)
            contact.opt_in("Donor portal / portal za donatore")
            messages.success(request, _("You will get texts from the džemat again."))
        elif act == "sms_off" and contact:
            contact.opt_out(note="Donor portal")
            messages.success(request, _("You won't get texts any more. You can turn them back on here."))
        return redirect("portal_details")
    return render(request, "donacije/portal/details.html", _ctx(request, nav="details", contact=contact,
                                                                 lists=contact.memberships.select_related("contact_list") if contact else []))
