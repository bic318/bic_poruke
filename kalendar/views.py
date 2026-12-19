import calendar as pycal
import datetime as dt

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST

from donacije.models import Activity, Person
from donacije.services import people as ppl
from donacije.views.common import can, need, parse_date

from .models import Assignment, Event

ROLE_ORDER = {"lead": 0, "helper": 1, "guest": 2}
MONTHS = [_l("January"), _l("February"), _l("March"), _l("April"), _l("May"), _l("June"), _l("July"), _l("August"),
          _l("September"), _l("October"), _l("November"), _l("December")]
DAYS = [_l("Mon"), _l("Tue"), _l("Wed"), _l("Thu"), _l("Fri"), _l("Sat"), _l("Sun")]


class EventForm(forms.ModelForm):
    class Meta:
        model = Event
        fields = ["title", "kind", "date", "start_time", "end_time", "end_date", "location", "details", "is_cancelled"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "details": forms.Textarea(attrs={"rows": 5}),
        }

    def clean(self):
        c = super().clean()
        if c.get("end_date") and c.get("date") and c["end_date"] < c["date"]:
            self.add_error("end_date", _("The last day can't be before the first day."))
        return c


def _events_between(first, last, kind=""):
    qs = Event.objects.filter(date__lte=last).filter(Q(date__gte=first) | Q(end_date__gte=first))
    if kind:
        qs = qs.filter(kind=kind)
    return qs.prefetch_related("assignments__person")


@need("cal_view", "cal_edit")
def month(request):
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET.get("m", "").split("-"))
        first = dt.date(y, m, 1)
    except (ValueError, TypeError):
        first = today.replace(day=1)
    kind = request.GET.get("vrsta", "")
    weeks = pycal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0], weeks[-1][-1]
    by_day = {}
    for e in _events_between(start, end, kind):
        d = max(e.date, start)
        while d <= min(e.last_day, end):
            by_day.setdefault(d, []).append(e)
            d += dt.timedelta(days=1)
    prev_m = (first - dt.timedelta(days=1)).replace(day=1)
    next_m = (first + dt.timedelta(days=32)).replace(day=1)
    upcoming = Event.objects.filter(Q(date__gte=today) | Q(end_date__gte=today), is_cancelled=False)
    if kind:
        upcoming = upcoming.filter(kind=kind)
    return render(request, "kalendar/month.html", {
        "nav": "cal", "first": first, "month_name": MONTHS[first.month - 1], "days": DAYS, "today": today, "kind": kind,
        "weeks": [[{"d": d, "events": by_day.get(d, []), "other": d.month != first.month} for d in w] for w in weeks],
        "prev": f"{prev_m:%Y-%m}", "next": f"{next_m:%Y-%m}", "this": f"{today:%Y-%m}", "kinds": Event.Kind.choices,
        "colors": Event.COLORS, "upcoming": upcoming.prefetch_related("assignments__person")[:8], "can_edit": can(request, "cal_edit"),
    })


@need("cal_view", "cal_edit")
def event_detail(request, pk):
    e = get_object_or_404(Event, pk=pk)
    people = sorted(e.assignments.select_related("person"), key=lambda a: (ROLE_ORDER.get(a.role, 9), a.id))
    return render(request, "kalendar/event.html", {"nav": "cal", "e": e, "people": people, "roles": Assignment.Role.choices,
                                                   "can_edit": can(request, "cal_edit"), "can_people": can(request, "ppl_view") or can(request, "ppl_private")})


@need("cal_edit")
def event_edit(request, pk=None):
    e = get_object_or_404(Event, pk=pk) if pk else None
    initial = {}
    if not e:
        initial["date"] = parse_date(request.GET.get("datum"), timezone.localdate())
    form = EventForm(request.POST or None, instance=e, initial=initial)
    if request.method == "POST" and form.is_valid():
        new = e is None
        e = form.save(commit=False)
        if new:
            e.created_by = request.user
        e.save()
        Activity.log(request.user, "event_new" if new else "event_edit", f"E-{e.pk}", f"{e.date:%m/%d/%Y} {e.title}"[:400])
        messages.success(request, _("Saved. Now add the people for this event.") if new else _("Saved."))
        return redirect("cal_event", pk=e.pk)
    return render(request, "kalendar/event_form.html", {"nav": "cal", "form": form, "e": e})


@need("cal_edit")
@require_POST
def event_delete(request, pk):
    e = get_object_or_404(Event, pk=pk)
    Activity.log(request.user, "event_delete", f"E-{e.pk}", f"{e.date:%m/%d/%Y} {e.title}"[:400])
    m = f"{e.date:%Y-%m}"
    e.delete()
    messages.success(request, _("Event deleted."))
    return redirect(f"/kalendar/?m={m}")


@need("cal_edit")
@require_POST
def event_copy(request, pk):
    """Same event on another day (weekly classes, monthly meetings), with the same people."""
    e = get_object_or_404(Event, pk=pk)
    new_date = parse_date(request.POST.get("datum"))
    if not new_date:
        messages.error(request, _("Choose the date for the copy."))
        return redirect("cal_event", pk=pk)
    people = list(e.assignments.all())
    span = (e.last_day - e.date) if e.end_date else None
    e.pk = None
    e.date, e.end_date = new_date, (new_date + span) if span else None
    e.is_cancelled, e.created_by = False, request.user
    e.save()
    Assignment.objects.bulk_create([Assignment(event=e, person_id=a.person_id, name=a.name, phone=a.phone, role=a.role, task=a.task)
                                    for a in people])
    messages.success(request, _("Copied to %(d)s.") % {"d": f"{new_date:%m/%d/%Y}"})
    return redirect("cal_event", pk=e.pk)


@need("cal_edit")
@require_POST
def assign(request, pk):
    e = get_object_or_404(Event, pk=pk)
    p = Person.objects.filter(pk=request.POST.get("person") or 0).first()
    name = " ".join((request.POST.get("name") or "").split())[:120]
    role = request.POST.get("role") if request.POST.get("role") in ROLE_ORDER else "helper"
    task = (request.POST.get("task") or "").strip()[:160]
    if p:
        a = e.assignments.filter(person=p).first()
        created = a is None
        a = a or Assignment(event=e, person=p)
    elif name:          # someone who isn't in the records: just the name (and phone)
        a = e.assignments.filter(person__isnull=True, name__iexact=name).first()
        created = a is None
        a = a or Assignment(event=e, name=name)
        a.phone = (request.POST.get("phone") or "").strip()[:30] or a.phone
    else:
        messages.error(request, _("Pick a person from the list or type a name."))
        return redirect("cal_event", pk=pk)
    a.role, a.task = role, task
    a.save()
    messages.success(request, (_("%(n)s added.") if created else _("%(n)s updated.")) % {"n": a.display_name})
    return redirect("cal_event", pk=pk)


@need("cal_edit")
@require_POST
def unassign(request, pk, aid):
    a = get_object_or_404(Assignment, pk=aid, event_id=pk)
    a.delete()
    messages.success(request, _("%(n)s removed from the event.") % {"n": a.display_name})
    return redirect("cal_event", pk=pk)


@need("cal_edit")
def person_search(request):
    """Names for the 'add a person' box (no phone numbers or other details)."""
    found = ppl.search_people(request.GET.get("q", ""), 12)
    return JsonResponse({"results": [{"id": p.pk, "name": p.display_name, "household": p.household.name if p.household else "",
                                      "code": p.code} for p in found if not p.is_deceased]})
