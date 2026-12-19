"""Donations: overview, new/edit, receipt, daily log, all donations, members, donor search."""
import datetime as dt
import json
from decimal import Decimal
from urllib.parse import quote

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST
from django.utils import timezone

from poruke.services.phones import display as phone_display

from ..models import Activity, DonSettings, Donation, DonationLine, Fund, Household, Person, Signer
from ..services import core, docs, mailer, membership, people as ppl
from .common import can, need, parse_date


def _year_stats(year, today):
    act = Donation.objects.filter(status="active")
    y = act.filter(date__year=year).aggregate(t=Sum("total"), n=Count("id"), h=Count("household", distinct=True))
    same_day = dt.date(year - 1, today.month, min(today.day, 28))
    py = act.filter(date__year=year - 1, date__lte=same_day).aggregate(t=Sum("total"))
    m = act.filter(date__year=today.year, date__month=today.month).aggregate(t=Sum("total"), n=Count("id"))
    d = act.filter(date=today).aggregate(t=Sum("total"), n=Count("id"))
    return {"year_total": y["t"] or 0, "year_n": y["n"], "year_donors": y["h"], "prev_same": py["t"] or 0,
            "month_total": m["t"] or 0, "month_n": m["n"], "today_total": d["t"] or 0, "today_n": d["n"]}


FUND_PERIODS = [("today", _l("Today")), ("yesterday", _l("Yesterday")), ("week", _l("This week")), ("month", _l("This month")),
                ("lastmonth", _l("Last month")), ("year", _l("Whole year"))]


def fund_period(key, today):
    """(start, end) dates for the 'By fund' card. The week starts on Monday."""
    if key == "today":
        return today, today
    if key == "yesterday":
        y = today - dt.timedelta(days=1)
        return y, y
    if key == "week":
        return today - dt.timedelta(days=today.weekday()), today
    if key == "month":
        return today.replace(day=1), today
    if key == "lastmonth":
        end = today.replace(day=1) - dt.timedelta(days=1)
        return end.replace(day=1), end
    return today.replace(month=1, day=1), today


@need("don_enter", "don_view", "don_admin")
def overview(request):
    today = timezone.localdate()
    year = today.year
    stats = _year_stats(year, today)
    paid = membership.paid_by_year([year, year - 1])
    not_renewed = len(set(paid[year - 1]) - set(paid[year]))
    recent = Donation.objects.select_related("household").prefetch_related("lines__fund")
    if not can(request, "don_view"):        # entry-only: today's receipts and their own, as on the receipt page
        recent = recent.filter(Q(created_at__date=today) | Q(created_by=request.user))
    recent = recent[:12]
    fp = request.GET.get("fp", "year")
    if fp not in dict(FUND_PERIODS):
        fp = "year"
    fstart, fend = fund_period(fp, today)
    by_fund = (DonationLine.objects.filter(donation__status="active", donation__date__gte=fstart, donation__date__lte=fend)
               .values("fund__parent__name", "fund__name").annotate(t=Sum("amount")).order_by("-t"))
    agg = {}
    for r in by_fund:
        k = r["fund__parent__name"] or r["fund__name"]
        agg[k] = agg.get(k, 0) + r["t"]
    funds = sorted(agg.items(), key=lambda kv: -kv[1])
    top = funds[0][1] if funds else 1
    yesterday = today - dt.timedelta(days=1)
    y_stats = Donation.objects.filter(status="active", date=yesterday).aggregate(t=Sum("total"), n=Count("id"))
    from ..models import AutoList

    return render(request, "donacije/overview.html", {
        "nav": "don_home", "s": stats, "year": year, "members_paid": len(paid[year]), "members_last": len(paid[year - 1]),
        "not_renewed": not_renewed, "recent": recent, "funds": [(n, t, int(t / top * 100)) for n, t in funds],
        "today": today, "yesterday": yesterday, "y_total": y_stats["t"] or 0, "y_n": y_stats["n"],
        "fp": fp, "fund_periods": FUND_PERIODS, "fstart": fstart, "fend": fend, "fund_total": sum((t for _n, t in funds), 0),
        "next_number": core.peek_next_number(), "autolists": AutoList.objects.select_related("contact_list")[:6],
        "change": (stats["year_total"] - stats["prev_same"]) / stats["prev_same"] * 100 if stats["prev_same"] else None,
        **trends(),
    })


def trends(fund=None):
    """Context for the 'Last 12 months' chart and the 'Membership renewals' card."""
    from ..services import autolists, reports

    return {"months": reports.last_12_months(fund=fund), "renew": autolists.renewals()}


@need("don_view")
def list_message(request, rule):
    """'Text reminder' / 'Text welcome': open Poruke's New message with the matching automatic list chosen."""
    from pristup.perms import has

    from ..models import AutoList
    from ..services import autolists

    if rule not in dict(AutoList.Rule.choices) or not (has(request.user, "poruke_view") or request.user.is_staff):
        raise PermissionDenied
    al = autolists.for_rule(rule)
    return redirect(f"/compose/?list={al.contact_list_id}")


def _lines_from_post(post):
    funds = {f.pk: f for f in Fund.objects.select_related("parent")}
    lines, errors = [], []
    for fid, amt, note, my in zip(post.getlist("fund"), post.getlist("amount"), post.getlist("note"),
                                  post.getlist("membership_year") or [""] * len(post.getlist("fund"))):
        if not fid and not amt:
            continue
        try:
            f = funds[int(fid)]
        except (KeyError, ValueError):
            errors.append(_("Choose a fund for every line."))
            continue
        a = core.parse_amount(amt)
        if a is None:
            errors.append(_("“%(v)s” is not an amount.") % {"v": amt})
            continue
        if a <= 0:
            errors.append(_("Amounts must be more than zero."))
            continue
        is_mem = f.is_membership or (f.parent_id and f.parent.is_membership)
        year = None
        if is_mem:
            try:
                year = int(my) if my else None
            except ValueError:
                year = None
        lines.append({"fund": f, "amount": a, "note": note.strip()[:200], "membership_year": year})
    if not lines and not errors:
        errors.append(_("Add at least one fund and amount."))
    return lines, errors


def _donor_from_post(request):
    """Returns (household, person, donor_name, error). May create a new household."""
    p = request.POST
    mode = p.get("donor_mode", "existing")
    if mode == "anonymous":
        return None, None, p.get("anon_name", "").strip()[:160], None
    if mode == "new":
        name = p.get("new_name", "").strip()
        if not name:
            return None, None, "", _("Enter the new donor's name.")
        h, persons = ppl.household_from_name(name, address1=p.get("new_address", "").strip()[:160],
                                             city=p.get("new_city", "").strip()[:80], state=p.get("new_state", "").strip()[:20],
                                             zip=p.get("new_zip", "").strip()[:12])
        if persons:
            first = persons[0]
            first.phone = ppl.norm_phone(p.get("new_phone"))
            first.email = p.get("new_email", "").strip()[:254]
            first.save()
            ppl.link_contact(first)
        return h, (persons[0] if persons else None), "", None
    hid = p.get("household")
    if not hid:
        return None, None, "", _("Choose a donor, add a new one, or mark the donation anonymous.")
    h = Household.objects.filter(pk=hid).first()
    if not h:
        return None, None, "", _("That donor no longer exists.")
    person = Person.objects.filter(pk=p.get("person") or 0).first()
    return h, person, "", None


def _form_ctx(request, d=None, lines=None, errors=None):
    s = DonSettings.get()
    today = timezone.localdate()
    return {
        "nav": "don_new" if not (d and d.pk) else "don_all", "d": d, "errors": errors or [],
        "funds": Fund.tree(), "methods": s.method_list, "signers": Signer.objects.filter(is_active=True),
        "default_signer": Signer.default(), "today": today, "next_number": core.peek_next_number(),
        "lines": lines or [{"fund": None, "amount": "", "note": "", "membership_year": None}],
        "years": [today.year + 1, today.year, today.year - 1],
        "rates": {"family": s.rate_family, "single": s.rate_single, "reduced": s.rate_reduced},
        "membership_ids": sorted(membership.membership_funds()),
        "post": request.POST if request.method == "POST" else {}, "preset": None,
        "household_id": request.POST.get("household", "") if request.method == "POST" else (d.household_id if d and d.household_id else ""),
        "person_id": request.POST.get("person", "") if request.method == "POST" else (d.person_id if d and d.person_id else ""),
        "anon_name": request.POST.get("anon_name", "") if request.method == "POST" else (d.donor_name if d else ""),
    }


def _apply_post(d, request):
    p = request.POST
    d.date = parse_date(p.get("date"), timezone.localdate())
    d.method = p.get("method", "Cash")[:60]
    d.check_no = p.get("check_no", "").strip()[:30]
    d.reference = p.get("reference", "").strip()[:120]
    d.memo = p.get("memo", "").strip()[:300]
    d.signer = Signer.objects.filter(pk=p.get("signer") or 0).first()
    d.noncash_desc = p.get("noncash_desc", "").strip()[:200]
    d.goods_desc = p.get("goods_desc", "").strip()[:200]
    d.goods_value = core.parse_amount(p.get("goods_value")) or Decimal("0")


@need("don_enter")
def new(request):
    if request.method == "POST":
        lines, errors = _lines_from_post(request.POST)
        d = Donation()
        _apply_post(d, request)
        if d.date > timezone.localdate() + dt.timedelta(days=1):
            errors.append(_("The date is in the future."))
        if not errors:
            h, person, anon, err = _donor_from_post(request)
            if err:
                errors.append(err)
        if errors:
            return render(request, "donacije/donation_form.html", _form_ctx(request, d, lines, errors))
        d.household, d.person, d.donor_name = h, person, anon
        if h and not d.donor_name:
            d.donor_name = ""
        core.save_new(d, lines, request.user)
        messages.success(request, _("Saved receipt #%(n)s · %(amount)s") % {"n": d.receipt_no, "amount": core.money(d.total)})
        nxt = request.POST.get("next")
        if nxt == "print":
            return redirect("don_receipt", number=d.key)
        if nxt == "another":
            return redirect("don_new")
        return redirect("don_detail", number=d.key)
    ctx = _form_ctx(request)
    hid = request.GET.get("household")
    if hid:
        ctx["preset"] = Household.objects.filter(pk=hid).first()
        ctx["household_id"] = ctx["preset"].pk if ctx["preset"] else ""
    return render(request, "donacije/donation_form.html", ctx)


def _get(number):
    k = Donation.split_key(number)
    if not k:
        raise Http404
    return get_object_or_404(Donation.objects.select_related("household", "signer", "person", "created_by"), series=k[0], number=k[1])


def _check_enter_only(request, d):
    """Users who may only record donations see today's receipts and the ones they entered."""
    if not can(request, "don_view") and timezone.localtime(d.created_at).date() != timezone.localdate() and d.created_by_id != request.user.pk:
        raise Http404


@need("don_enter", "don_view")
def detail(request, number):
    d = _get(number)
    _check_enter_only(request, d)
    to, subject, body = docs.receipt_email(d)
    h = d.household
    phones = []
    if h:
        for person in h.adults():
            if person.contact_id and person.contact.can_receive:
                phones.append(person)
    from ..models import Activity

    history = Activity.objects.filter(ref=f"#{d.key}").select_related("user")[:20]
    return render(request, "donacije/donation_detail.html", {
        "nav": "don_all", "d": d, "lines": d.lines.select_related("fund", "fund__parent"),
        "mailto": f"mailto:{quote(to)}?subject={quote(subject)}&body={quote(body)}", "email_to": to,
        "sms_people": phones, "sms_text": docs.sms_receipt_text(d), "history": history,
        "can_admin": can(request, "don_admin"), "email_ready": mailer.ready(),
    })


@need("don_enter", "don_view")
@require_POST
def email_receipt(request, number):
    """Sends the receipt PDF from the site (when email is set up); the Mail-program link stays as the fallback."""
    d = _get(number)
    _check_enter_only(request, d)
    if not mailer.ready():
        messages.error(request, _("Email isn't set up for the site yet (EMAIL_HOST and the other email settings on Render)."))
        return redirect("don_detail", number=d.key)
    try:
        to = mailer.send_receipt(d, request.user)
    except ValueError as e:
        messages.error(request, _("A void receipt can't be emailed.") if str(e) == "void"
                       else _("This donor has no email address."))
    except Exception as e:     # SMTP problems: show them, don't crash
        messages.error(request, _("The email could not be sent: %(e)s") % {"e": str(e)[:300]} + " " + mailer.explain(e))
    else:
        messages.success(request, _("Receipt #%(n)s (PDF) emailed to %(to)s.") % {"n": d.receipt_no, "to": ", ".join(to)})
    return redirect("don_detail", number=d.key)


@need("don_enter", "don_view")
def receipt(request, number):
    d = _get(number)
    _check_enter_only(request, d)
    ctx = docs.receipt(d)
    if request.GET.get("format") == "pdf":
        return _pdf(ctx, request.GET.get("dl") == "1")
    ctx["copies"] = 2 if request.GET.get("copies") == "2" else 1
    return render(request, "donacije/print_receipt.html", ctx)


def _pdf(ctx, download=False):
    from django.http import HttpResponse

    from ..services import pdf

    resp = HttpResponse(pdf.receipt_pdf(ctx), content_type="application/pdf")
    resp["Content-Disposition"] = f'{"attachment" if download else "inline"}; filename="{pdf.receipt_filename(ctx)}"'
    return resp


@need("don_admin")
def edit(request, number):
    d = _get(number)
    if d.is_void:
        messages.error(request, _("A void receipt can't be changed."))
        return redirect("don_detail", number=number)
    if request.method == "POST":
        lines, errors = _lines_from_post(request.POST)
        before = core.money(d.total)
        _apply_post(d, request)
        if not errors:
            h, person, anon, err = _donor_from_post(request)
            if err:
                errors.append(err)
        if errors:
            return render(request, "donacije/donation_form.html", _form_ctx(request, d, lines, errors))
        d.household, d.person, d.donor_name = h, person, anon
        core.save_edit(d, lines, request.user, before=before)
        messages.success(request, _("Receipt #%(n)s updated.") % {"n": d.receipt_no})
        return redirect("don_detail", number=d.key)
    lines = [{"fund": ln.fund, "amount": ln.amount, "note": ln.note, "membership_year": ln.membership_year} for ln in d.lines.all()]
    ctx = _form_ctx(request, d, lines)
    ctx["preset"] = d.household
    return render(request, "donacije/donation_form.html", ctx)


@need("don_admin")
@require_POST
def void(request, number):
    d = _get(number)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, _("Write why the receipt is void."))
        return redirect("don_detail", number=number)
    core.void(d, reason, request.user)
    messages.success(request, _("Receipt #%(n)s is void. The number stays used.") % {"n": d.receipt_no})
    return redirect("don_detail", number=number)


@login_required
@require_POST
def delete(request, number):
    """Administrator only: remove a receipt for good (mistakes, test entries, duplicates)."""
    if not request.user.is_superuser:
        raise PermissionDenied
    d = _get(number)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, _("Write why the receipt is deleted."))
        return redirect("don_detail", number=d.key)
    no = d.receipt_no
    guard = _security()
    if guard:
        limit = guard["settings"].get().delete_limit
        if guard["count"]("receipt_deleted", request.user) >= limit:
            if not guard["count"]("delete_brake", request.user):
                guard["record"]("delete_brake", _("Stopped: %(u)s tried to delete more than %(n)s receipts in an hour.")
                                % {"u": request.user.get_username(), "n": limit}, request=request, text=True)
            messages.error(request, _("You deleted %(n)s receipts in the last hour, the most allowed. Try later or ask the administrator to raise the limit on the Security page.") % {"n": limit})
            return redirect("don_detail", number=d.key)
    label = f"#{no} · {d.date:%m/%d/%Y} · {d.name} · {core.money(d.total)}"
    core.delete(d, reason, request.user)
    if guard:
        guard["record"]("receipt_deleted", _("Receipt deleted: %(r)s. Reason: %(why)s") % {"r": label, "why": reason[:120]},
                        request=request, text=True)
    messages.success(request, _("Receipt #%(n)s was deleted. It is in the trash on “Deleted receipts” and can be restored for 30 days.") % {"n": no})
    return redirect("don_all")


def _security():
    """The security add-on's alert and counting helpers, if it is installed."""
    try:
        from sigurnost.alerts import count, record
        from sigurnost.models import SecuritySettings
    except ImportError:
        return None
    return {"record": record, "count": count, "settings": SecuritySettings}


@login_required
def deleted(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    from ..models import Activity, DeletedDonation

    core.purge_trash()
    return render(request, "donacije/deleted.html", {
        "nav": "don_all", "trash": DeletedDonation.objects.select_related("deleted_by", "restored_by")[:300],
        "rows": Activity.objects.filter(action__in=["donation_delete", "donation_restore"]).select_related("user")[:300]})


@login_required
@require_POST
def restore(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    from ..models import DeletedDonation

    t = get_object_or_404(DeletedDonation, pk=pk)
    try:
        d = core.restore(t, request.user)
    except core.RestoreError as e:
        messages.error(request, str(e))
        return redirect("don_deleted")
    guard = _security()
    if guard:
        guard["record"]("receipt_restored", _("Receipt restored from the trash: #%(n)s") % {"n": d.receipt_no}, request=request)
    messages.success(request, _("Receipt #%(n)s is back.") % {"n": d.receipt_no})
    return redirect("don_detail", number=d.key)


@need("don_enter")
@require_POST
def sms(request, number):
    from poruke.models import Message
    from poruke.services.sender import send_single

    from ..models import Activity

    d = _get(number)
    person = get_object_or_404(Person, pk=request.POST.get("person"))
    if not (person.contact_id and person.contact.can_receive):
        messages.error(request, _("%(name)s hasn't agreed to texts, so no receipt was texted.") % {"name": person.display_name})
        return redirect("don_detail", number=number)
    send_single(person.contact.phone, docs.sms_receipt_text(d), contact=person.contact, kind=Message.Kind.REPLY, user=request.user)
    Activity.log(request.user, "receipt_sms", f"#{d.key}", person.phone_display)
    messages.success(request, _("Receipt texted to %(name)s.") % {"name": person.display_name})
    return redirect("don_detail", number=number)


@need("don_view")
def all_donations(request):
    qs = Donation.objects.select_related("household").prefetch_related("lines__fund")
    q = request.GET.get("q", "").strip()
    start, end = parse_date(request.GET.get("start")), parse_date(request.GET.get("end"))
    fund = Fund.objects.filter(pk=request.GET.get("fund") or 0).first()
    method = request.GET.get("method", "")
    status = request.GET.get("status", "")
    if q:
        k = Donation.split_key(q)
        if k:
            qs = qs.filter(Q(series=k[0], number=k[1]) | Q(check_no=q.lstrip("#")))
        else:
            hs = ppl.search(q, limit=200, include_inactive=True)
            qs = qs.filter(Q(household__in=hs) | Q(donor_name__icontains=q) | Q(memo__icontains=q) | Q(lines__note__icontains=q)).distinct()
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    if fund:
        qs = qs.filter(lines__fund_id__in=[fund.pk] + list(fund.children.values_list("pk", flat=True))).distinct()
    if method:
        qs = qs.filter(method=method)
    if status in ("active", "void"):
        qs = qs.filter(status=status)
    total = qs.filter(status="active").aggregate(t=Sum("total"))["t"] or 0
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "donacije/all.html", {
        "nav": "don_all", "page": page, "q": q, "start": start, "end": end, "fund": fund, "method": method, "status": status,
        "funds": Fund.tree(include_inactive=True), "methods": DonSettings.get().method_list, "total": total,
        "params": params.urlencode(), "filtered": bool(q or start or end or fund or method or status),
    })


@need("don_enter", "don_view")
def daily(request, day=None):
    d = parse_date(day, timezone.localdate()) if day else timezone.localdate()
    qs = Donation.objects.filter(date=d)
    if not can(request, "don_view"):     # entry-only: receipts entered today and their own (the ones they may open)
        qs = qs.filter(Q(created_at__date=timezone.localdate()) | Q(created_by=request.user))
    rows = list(qs.select_related("household", "created_by").prefetch_related("lines__fund")
                .order_by("-series", "-number"))      # newest receipt first
    active = [r for r in rows if not r.is_void]
    by_method = {}
    for r in active:
        by_method.setdefault(r.method, [0, Decimal("0")])
        by_method[r.method][0] += 1
        by_method[r.method][1] += r.total
    by_fund = {}
    for r in active:
        for ln in r.lines.all():
            k = ln.fund.path
            by_fund[k] = by_fund.get(k, Decimal("0")) + ln.amount
    return render(request, "donacije/daily.html", {
        "nav": "don_daily", "day": d, "prev": d - dt.timedelta(days=1), "next": d + dt.timedelta(days=1), "today": timezone.localdate(),
        "rows": rows, "total": sum((r.total for r in active), Decimal("0")), "n": len(active),
        "by_method": sorted(by_method.items(), key=lambda kv: -kv[1][1]), "by_fund": sorted(by_fund.items(), key=lambda kv: -kv[1]),
        "print": request.GET.get("print") == "1",
    })


@need("don_view")
def members(request):
    today = timezone.localdate()
    try:
        year = int(request.GET.get("year") or today.year)
    except ValueError:
        year = today.year
    show = request.GET.get("show", "paid")
    years = [year - 2, year - 1, year]
    paid = membership.paid_by_year(years)
    s = DonSettings.get()
    if show == "not_renewed":
        ids = set(paid[year - 1]) - set(paid[year])
    elif show == "new":
        ids = set(paid[year]) - set(paid[year - 1])
    elif show == "all":
        ids = set(paid[year]) | set(paid[year - 1]) | set(paid[year - 2])
    else:
        ids = set(paid[year])
    hs = Household.objects.filter(pk__in=ids).order_by("name_key")
    q = request.GET.get("q", "").strip()
    if q:
        found = {h.pk for h in ppl.search(q, limit=500, include_inactive=True)}
        hs = hs.filter(pk__in=found)
    rows = []
    for h in hs:
        expected = s.rate_for(h.membership_category or h.suggested_category())
        got = paid[year].get(h.pk)
        rows.append({"h": h, "years": [paid[y].get(h.pk) for y in years], "expected": expected,
                     "short": expected and got and got["amount"] < expected})
    cnt = {y: len(paid[y]) for y in years}
    return render(request, "donacije/members.html", {
        "nav": "don_members", "rows": rows, "year": year, "years": years, "show": show, "q": q, "cnt": cnt,
        "not_renewed": len(set(paid[year - 1]) - set(paid[year])), "today": today, "s": s,
        "total_paid": sum((v["amount"] for v in paid[year].values()), 0),
    })


def _donor_item(h, paid, year, s, digits=""):
    """One donor for the donor box on the donation form."""
    people = h.people()
    last = h.donations.filter(status="active").order_by("-date").first()
    cat = h.membership_category or h.suggested_category()
    match = ""
    if len(digits) >= 4:
        m = next((p for p in people for ph in p.phones() if digits in ph), None)
        if m:
            match = _("Phone matches %(name)s") % {"name": m.display_name}
    return {
        "id": h.pk, "code": h.code, "name": h.name, "address": ", ".join(h.address_lines),
        "people": [{"id": p.pk, "name": p.display_name, "phone": phone_display(p.phone) if p.phone else "",
                    "phones": [phone_display(x) for x in (p.phone, p.phone2) if x],
                    "emails": [x for x in (p.email, p.email2) if x],
                    "sms": bool(p.contact_id and p.contact.can_receive)} for p in people if not p.is_deceased],
        "member_now": h.pk in paid[year], "member_last": h.pk in paid[year - 1],
        "category": str(Household.Category(cat).label) if cat else "", "rate": str(s.rate_for(cat) or ""),
        "last": f"{last.date:%m/%d/%Y} · {core.money(last.total)}" if last else "", "match": match,
    }


@need("don_enter", "don_view", "ppl_view")
def donor_search(request):
    """JSON for the donor box on the donation form. Matches names, phones, emails, H-codes, QuickBooks names."""
    q = request.GET.get("q", "")
    year = timezone.localdate().year
    hs = ppl.search(q, limit=12)
    paid = membership.paid_by_year([year, year - 1]) if hs else {year: {}, year - 1: {}}
    s = DonSettings.get()
    digits = "".join(ch for ch in q if ch.isdigit())
    out = [_donor_item(h, paid, year, s, digits) for h in hs]
    return JsonResponse({"results": out})


class ContactAddressForm(forms.ModelForm):
    class Meta:
        model = Household
        fields = ["address1", "address2", "city", "state", "zip"]


class ContactPersonForm(forms.ModelForm):
    class Meta:
        model = Person
        fields = ["phone", "phone2", "email", "email2"]

    def clean_phone(self):
        return self._phone("phone")

    def clean_phone2(self):
        return self._phone("phone2")

    def _phone(self, f):
        raw = (self.cleaned_data.get(f) or "").strip()
        if not raw:
            return ""
        p = ppl.norm_phone(raw)
        if not p:
            raise forms.ValidationError(_("Not a valid US phone number."))
        return p


@need("ppl_view", "ppl_private")
def donor_contact(request, hid):
    """Address, phones and emails of a household, read and saved from the donation form without leaving it.
    A phone number may belong to several people and households, so it is never refused for being used elsewhere."""
    h = get_object_or_404(Household, pk=hid)
    people = [p for p in h.people() if not p.is_deceased]
    if request.method != "POST":
        return JsonResponse({
            "household": {f: getattr(h, f) or "" for f in ContactAddressForm.Meta.fields},
            "people": [{"id": p.pk, "name": p.display_name, "phone": phone_display(p.phone) if p.phone else "",
                        "phone2": phone_display(p.phone2) if p.phone2 else "", "email": p.email or "", "email2": p.email2 or ""}
                       for p in people]})
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"errors": {"": [_("Something went wrong. Try again.")]}}, status=400)
    if h.read_only:
        return JsonResponse({"errors": {"": [_("%(name)s is read-only, so nothing was changed. An administrator can unlock it on its page.")
                                              % {"name": h.name}]}}, status=400)
    hform = ContactAddressForm({f: str((data.get("household") or {}).get(f, getattr(h, f) or "")) for f in ContactAddressForm.Meta.fields},
                               instance=Household.objects.get(pk=h.pk))
    sent = {str(x.get("id")): x for x in data.get("people") or [] if isinstance(x, dict)}
    pforms = [(p, ContactPersonForm({f: str(sent[str(p.pk)].get(f, "")) for f in ContactPersonForm.Meta.fields},
                                    instance=Person.objects.get(pk=p.pk))) for p in people if str(p.pk) in sent]
    errors = {f"h-{k}": v for k, v in hform.errors.items()} if not hform.is_valid() else {}
    for p, f in pforms:
        if not f.is_valid():
            errors.update({f"p{p.pk}-{k}": v for k, v in f.errors.items()})
    if errors:
        return JsonResponse({"errors": errors}, status=400)
    changes = []
    with transaction.atomic():
        for f in hform.changed_data:
            changes.append(f"{h.code} {f}: {getattr(h, f) or '—'} → {hform.cleaned_data[f] or '—'}")
        if hform.changed_data:
            h = hform.save()
        for p, f in pforms:
            changed = [k for k in f.changed_data if (getattr(p, k) or "") != (f.cleaned_data[k] or "")]
            if changed:
                for k in changed:
                    changes.append(f"{p.code} {k}: {getattr(p, k) or '—'} → {f.cleaned_data[k] or '—'}")
                f.save()
                ppl.link_contact(f.instance)
    for c in changes:
        Activity.log(request.user, "contact_edit", h.code, c)
    year = timezone.localdate().year
    h = Household.objects.get(pk=h.pk)
    return JsonResponse({"ok": True, "changed": len(changes),
                         "donor": _donor_item(h, membership.paid_by_year([year, year - 1]), year, DonSettings.get())})
