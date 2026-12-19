"""Reports and annual tax statements."""

from decimal import Decimal

from django.contrib import messages
from django.db.models import Count, Sum
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST
from django.utils import timezone

from ..models import (Activity, DepositCount, Donation, Fund, Household, HouseholdMember, Signer, StatementBatch,
                      StatementSent)
from ..services import core, docs, mailer, pdf, reports as rep
from .common import default_tax_year, need, parse_date, tax_years
from .donations import trends

class MailtoRedirect(HttpResponseRedirect):
    allowed_schemes = ["mailto"]


def pdf_response(statements, name, download=False):
    data = pdf.statement_pdf(statements)
    if not data:
        from django.http import Http404

        raise Http404(_("No donations in this period."))
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"attachment" if download else "inline"}; filename="{name}"'
    return resp


PRESETS = [("month", _l("This month")), ("lastmonth", _l("Last month")), ("quarter", _l("This quarter")),
           ("ytd", _l("This year")), ("lastyear", _l("Last year")), ("custom", _l("Choose dates"))]


@need("don_view")
def reports(request):
    kind = request.GET.get("kind", "fund")
    if kind not in dict(rep.REPORTS):
        kind = "fund"
    preset = request.GET.get("preset", "ytd")
    if preset == "custom":
        start, end = parse_date(request.GET.get("start")), parse_date(request.GET.get("end"))
    else:
        start, end = rep.preset_range(preset)
    fund = Fund.objects.filter(pk=request.GET.get("fund") or 0).first()
    group = request.GET.get("group", "month")
    by_fund = kind in ("donor", "detail") and request.GET.get("byfund") == "1"
    who = request.GET.get("who", "members")
    if who not in dict(rep.CONTACT_GROUPS):
        who = "members"
    result = rep.run(kind, start, end, fund, group, by_fund=by_fund, who=who)
    title = str(dict(rep.REPORTS)[kind])
    if kind == "contacts":
        sub = str(dict(rep.CONTACT_GROUPS)[who])
    else:
        sub = ((f"{start:%m/%d/%Y} – {end:%m/%d/%Y}" if start and end else _("All dates")) + (f" · {fund.path}" if fund else "")
               + (" · " + _("Grouped by fund") if by_fund else ""))
    if request.GET.get("format") == "xlsx":
        data = rep.xlsx(title, sub, result)
        resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = f'attachment; filename="report-{kind}-{timezone.localdate():%Y%m%d}.xlsx"'
        return resp
    params = request.GET.copy()
    params["format"] = "xlsx"
    ctx = {
        "nav": "don_reports", "kinds": rep.REPORTS, "kind": kind, "presets": PRESETS, "preset": preset, "start": start, "end": end,
        "fund": fund, "funds": Fund.tree(include_inactive=True), "group": group, "r": result, "title": title, "sub": sub,
        "xlsx_url": "?" + params.urlencode(), "print": request.GET.get("print") == "1",
        "by_fund": by_fund, "who": who, "contact_groups": rep.CONTACT_GROUPS,
    }
    if kind == "contacts":
        pass                      # a list of people: no money chart
    elif kind == "method":
        ctx.update(_deposit(request, start, end))
        if request.method == "POST":
            return redirect(request.get_full_path())
    else:
        ctx.update(trends(fund))
    return render(request, "donacije/reports.html", ctx)


def _cash_and_checks(start, end):
    """What the receipts of the period show as cash and as checks (all funds, voided receipts left out)."""
    qs = Donation.objects.filter(status="active")
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    cash, checks = [Decimal("0"), 0], [Decimal("0"), 0]
    for method, total in qs.values_list("method", "total"):
        m = (method or "").lower()
        if "check" in m or "cheque" in m or "ček" in m:
            checks[0] += total
            checks[1] += 1
        elif m.startswith("cash") or m.startswith("gotov"):
            cash[0] += total
            cash[1] += 1
    return cash, checks


def _deposit(request, start, end):
    """'By payment method': count the cash and checks for the period and keep each count (the last 20 are shown)."""
    cash, checks = _cash_and_checks(start, end)
    if request.method == "POST" and start and end:
        c = DepositCount.objects.create(
            start=start, end=end, cash_system=cash[0], checks_system=checks[0], cash_n=cash[1], checks_n=checks[1],
            cash=core.parse_amount(request.POST.get("cash", "")), checks=core.parse_amount(request.POST.get("checks", "")),
            counted_by=request.POST.get("counted_by", "")[:80], verified_by=request.POST.get("verified_by", "")[:80],
            slip=request.POST.get("slip", "")[:40], note=request.POST.get("note", "")[:200], created_by=request.user)
        Activity.log(request.user, "deposit_count", f"{start:%m/%d/%Y}–{end:%m/%d/%Y}",
                     f"cash {c.cash} / {c.cash_system}, checks {c.checks} / {c.checks_system}, slip {c.slip}"[:400])
        ok = not c.cash_diff and not c.checks_diff
        (messages.success if ok else messages.warning)(
            request, _("Count saved.") + " " + (_("Cash and checks match the receipts.") if ok else
                                                 _("The count does not match the receipts – see the difference below.")))
    return {"dep_cash": cash, "dep_checks": checks, "dep_history": DepositCount.objects.select_related("created_by")[:20],
            "dep_can_save": bool(start and end)}


@need("don_view")
def statements(request):
    years = tax_years()
    try:
        year = int(request.GET.get("year") or default_tax_year())
    except ValueError:
        year = default_tax_year()
    rows = (Donation.objects.filter(status="active", date__year=year, household__isnull=False)
            .values("household").annotate(t=Sum("total"), n=Count("id")).order_by("-t"))
    hs = {h.pk: h for h in Household.objects.filter(pk__in=[r["household"] for r in rows])}
    sent = {}
    for s in StatementSent.objects.filter(year=year):
        sent.setdefault(s.household_id, s)
    q = request.GET.get("q", "").strip()
    match = None
    if q:      # a person's name, phone, email, H-code or #member no.
        from ..services import people as ppl

        match = {h.pk for h in ppl.search(q, limit=2000, include_inactive=True)}
    emails, names = {}, {}
    for hid, e1, e2, first, last in HouseholdMember.objects.filter(
            household__in=hs.keys(), end_date__isnull=True, person__is_deceased=False).order_by("role_order").values_list(
            "household_id", "person__email", "person__email2", "person__first_name", "person__last_name"):
        for e in (e1, e2):
            if e and e.lower() not in [x.lower() for x in emails.setdefault(hid, [])]:
                emails[hid].append(e)
        names.setdefault(hid, []).append(f"{first} {last}".strip())
    out = []
    for r in rows:
        h = hs[r["household"]]
        if match is not None and h.pk not in match:
            continue
        out.append({"h": h, "total": r["t"], "n": r["n"], "sent": sent.get(h.pk), "emails": emails.get(h.pk, []),
                    "names": names.get(h.pk, [])})
    out.sort(key=lambda x: x["h"].name_key)
    return render(request, "donacije/statements.html", {
        "nav": "don_tax", "years": years, "year": year, "rows": out, "q": q, "signers": Signer.objects.filter(is_active=True),
        "default_signer": Signer.default(), "total": sum((r["total"] for r in out), 0),
        "year_open": year >= timezone.localdate().year, "email_ready": mailer.ready(),
        **_batch_context(year),
    })


def _batch_context(year):
    batch = StatementBatch.objects.filter(year=year).first()
    from django.conf import settings

    ctx = {"batch": batch, "preview": mailer.batch_preview(year), "rate": int(mailer.rate_per_minute()),
           "email_server": f"{settings.EMAIL_HOST}:{settings.EMAIL_PORT}" if mailer.ready() else "",
           "email_from": settings.DEFAULT_FROM_EMAIL if mailer.ready() else ""}
    if batch:
        ctx["bc"] = _batch_json(batch)
        ctx["problems"] = list(batch.emails.filter(status__in=["failed", "skipped"]).select_related("household")[:50])
    return ctx


def _batch_json(batch):
    c = batch.counts()
    return {"status": batch.status, "running": batch.running, "note": batch.note, **c,
            "minutes_left": int(c["left"] / mailer.rate_per_minute()) + 1 if c["left"] else 0}


@need("don_view")
@require_POST
def statements_email_all(request):
    year = int(request.POST.get("year") or default_tax_year())
    signer = Signer.objects.filter(pk=request.POST.get("signer") or 0).first() or Signer.default()
    if not mailer.ready():
        messages.error(request, _("Email isn't set up for the site yet."))
    else:
        try:
            b = mailer.start_batch(year, signer, request.user, resend=request.POST.get("resend") == "1")
        except ValueError as e:
            messages.error(request, _("Statements for this year are already being emailed.") if str(e) == "running"
                           else _("Nobody left to email for this year."))
        else:
            messages.success(request, _("Emailing %(n)s statements in the background. You can leave this page.")
                             % {"n": b.emails.count()})
    return redirect(f"/donacije/porezne/?year={year}")


@need("don_view")
@require_POST
def email_test(request):
    to = (request.POST.get("to") or request.user.email or "").strip()
    year = request.POST.get("year") or ""
    if not to:
        messages.error(request, _("Type an email address for the test."))
    elif not mailer.ready():
        messages.error(request, _("Email isn't set up for the site yet."))
    else:
        try:
            how = mailer.send_test(to)
        except Exception as e:
            messages.error(request, _("The email could not be sent: %(e)s") % {"e": f"{type(e).__name__}: {e}"[:400]}
                           + " " + mailer.explain(e))
            return redirect(f"/donacije/porezne/email-provjera/?run=1&year={year}")
        else:
            messages.success(request, _("Test email sent to %(to)s (via %(how)s). Check the inbox and the spam folder.")
                             % {"to": to, "how": how})
    return redirect(f"/donacije/porezne/?year={year}")


@need("don_view")
def email_check(request):
    steps = mailer.diagnose() if mailer.ready() and request.GET.get("run") == "1" else None
    return render(request, "donacije/email_check.html", {"nav": "don_tax", "steps": steps, "ready": mailer.ready(),
                                                         "year": request.GET.get("year", "")})


@need("don_view")
def statements_batch(request, pk):
    batch = get_object_or_404(StatementBatch, pk=pk)
    if request.method == "POST":
        mailer.stop_batch(batch, request.user)
        messages.success(request, _("Stopped. Statements already sent stay sent."))
        return redirect(f"/donacije/porezne/?year={batch.year}")
    return JsonResponse(_batch_json(batch))


@need("don_view")
def statement_print(request, hid=None):
    try:
        year = int(request.GET.get("year") or default_tax_year())
    except ValueError:
        year = default_tax_year()
    signer = Signer.objects.filter(pk=request.GET.get("signer") or 0).first() or Signer.default()
    if hid:
        hs = [get_object_or_404(Household, pk=hid)]
    else:
        ids = [int(x) for x in request.GET.getlist("h") if x.isdigit()]
        qs = Household.objects.filter(pk__in=ids) if ids else Household.objects.filter(
            donations__status="active", donations__date__year=year).distinct()
        if request.GET.get("only") == "mail":
            qs = qs.exclude(delivery="email")
        hs = list(qs.order_by("name_key"))
    if request.GET.get("format") == "pdf" and hs:
        # made one household at a time while the PDF is written (keeps memory low for hundreds of statements)
        gen = (d for d in (docs.statement(h, year, signer) for h in hs) if d["donations"])
        name = f"Potvrda-{year}-{hs[0].code}.pdf" if len(hs) == 1 else f"Potvrde-{year}.pdf"
        return pdf_response(gen, name, download=request.GET.get("dl") == "1")
    docs_ = [docs.statement(h, year, signer) for h in hs]
    docs_ = [d for d in docs_ if d["donations"]]
    return render(request, "donacije/print_statement.html", {"docs": docs_, "year": year, "pdf_ok": True})


@need("don_view")
@require_POST
def statement_mark(request):
    year = int(request.POST.get("year"))
    how = request.POST.get("how", "print")[:10]
    ids = [int(x) for x in request.POST.getlist("h") if x.isdigit()]
    for h in Household.objects.filter(pk__in=ids):
        StatementSent.objects.create(household=h, year=year, how=how, by=request.user)
    Activity.log(request.user, "statements_sent", str(year), f"{len(ids)} · {how}")
    messages.success(request, _("Marked %(n)s statements as sent.") % {"n": len(ids)})
    return redirect(f"{request.POST.get('back') or '/donacije/porezne/'}?year={year}")


@need("don_view")
def statement_email(request, hid):
    """Emails the statement as a PDF (when email is set up, see settings EMAIL_HOST);
    otherwise opens the email program with the statement as text."""
    from urllib.parse import quote

    src = request.POST if request.method == "POST" else request.GET
    try:
        year = int(src.get("year") or default_tax_year())
    except ValueError:
        year = default_tax_year()
    h = get_object_or_404(Household, pk=hid)
    if request.method == "POST" and mailer.ready():
        signer = Signer.objects.filter(pk=request.POST.get("signer") or 0).first() or Signer.default()
        back = f"/donacije/porezne/?year={year}" + (f"&q={quote(request.POST['q'])}" if request.POST.get("q") else "")
        try:
            to = mailer.send_statement(h, year, signer, request.user)
        except ValueError as e:
            messages.error(request, _("%(h)s has no email address.") % {"h": h.name} if str(e) == "no_email"
                           else _("%(h)s has no donations in %(y)s.") % {"h": h.name, "y": year})
        except Exception as e:     # SMTP problems: show them, don't crash
            messages.error(request, _("The email could not be sent: %(e)s") % {"e": str(e)[:300]} + " " + mailer.explain(e))
        else:
            messages.success(request, _("Statement (PDF) emailed to %(to)s.") % {"to": ", ".join(to)})
        return redirect(back)
    # no email server: open the computer's mail program (Mail on a Mac) with the letter filled in;
    # the page downloads the PDF at the same moment, to be dragged into the email
    signer = Signer.objects.filter(pk=request.GET.get("signer") or 0).first() or Signer.default()
    d = docs.statement(h, year, signer)
    StatementSent.objects.create(household=h, year=year, how="email", by=request.user)
    Activity.log(request.user, "statement_mail_app", h.code, str(year))
    return MailtoRedirect(f"mailto:{quote(','.join(h.emails()))}?subject={quote(mailer.statement_subject(d))}"
                          f"&body={quote(mailer.statement_body(d))}")
