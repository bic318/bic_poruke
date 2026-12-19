"""/fundraising (public, no sign-in) and Donation settings → Fundraising (administrators)."""
import csv
import io

from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from ..models import Activity, Household
from ..services import docs
from ..views.common import can, need

from . import services as svc
from .forms import CampaignForm, StartAmountForm
from .models import FundraisingCampaign, FundraisingDonor, FundraisingStart


def _org():
    o = docs.org()
    web = o.get("web") or ""
    return {"name": o["name"], "logo": o["logo"], "phone": o.get("phone"), "email": o.get("email"),
            "address": ", ".join(o.get("address") or []), "web": (web if web.startswith("http") else f"https://{web}") if web else "",
            "web_label": web.replace("https://", "").replace("http://", "").rstrip("/")}


def _is_preview(request):
    return request.GET.get("preview") == "1" and can(request, "don_admin")


@never_cache
def public(request):
    c = FundraisingCampaign.get()
    preview = _is_preview(request)
    ctx = {"c": c, "preview": preview, "org": _org(), "year": timezone.localdate().year,
           "refresh_url": reverse("fundraising_live") + ("?preview=1" if preview else "")}
    if c.enabled or preview:
        ctx.update(svc.public_context(c))
    return render(request, "donacije/fundraising/page.html", ctx)


@never_cache
def live(request):
    """The numbers and lists only; the page fetches this every minute."""
    c = FundraisingCampaign.get()
    if not (c.enabled or _is_preview(request)):
        raise Http404
    return render(request, "donacije/fundraising/_live.html", svc.public_context(c))


def _log(user, action, detail):
    Activity.log(user, action, "fundraising", str(detail)[:400])


@need("don_admin")
def settings_tab(request):
    from ..views.admin import TABS

    c = FundraisingCampaign.get()
    form = CampaignForm(instance=c, prefix="c")
    start_form = StartAmountForm(prefix="s", initial={"new_amount": c.start_amount, "balance_date": c.start_amount_date,
                                                      "note": c.start_amount_note})
    action = request.POST.get("action") if request.method == "POST" else None
    if action == "save":
        form = CampaignForm(request.POST, instance=c, prefix="c")
        if form.is_valid():
            before = {f: getattr(c, f) for f in form.changed_data if f != "funds"}
            old_funds = sorted(c.funds.values_list("pk", flat=True))
            with transaction.atomic():
                obj = form.save(commit=False)
                obj.updated_by = request.user
                obj.save()
                form.save_m2m()
            changes = [f"{f}: {before[f]} → {getattr(obj, f)}" for f in before]
            new_funds = sorted(obj.funds.values_list("pk", flat=True))
            if new_funds != old_funds:
                changes.append("funds: " + ", ".join(f.path for f in obj.funds.all()))
            if changes:
                _log(request.user, "fundraising_settings", "; ".join(changes))
            messages.success(request, _("Saved. The public page shows the change right away."))
            return redirect("fundraising_settings")
        messages.error(request, _("Please check the marked fields."))
    elif action == "start":
        start_form = StartAmountForm(request.POST, prefix="s")
        if start_form.is_valid():
            d = start_form.cleaned_data
            with transaction.atomic():
                c = FundraisingCampaign.objects.select_for_update().get(pk=c.pk)
                FundraisingStart.objects.create(campaign=c, old_amount=c.start_amount, new_amount=d["new_amount"],
                                               balance_date=d["balance_date"], note=d["note"], reason=d["reason"], by=request.user)
                old = c.start_amount
                c.start_amount, c.start_amount_date, c.start_amount_note = d["new_amount"], d["balance_date"], d["note"]
                c.updated_by = request.user
                c.save(update_fields=["start_amount", "start_amount_date", "start_amount_note", "updated_by", "updated_at"])
            _log(request.user, "fundraising_start_amount", f"{old} → {d['new_amount']} · {d['reason']}")
            messages.success(request, _("Starting amount saved and added to the history."))
            return redirect("fundraising_settings")
        messages.error(request, _("Please check the marked fields."))
    elif action == "donors":
        _save_donor_prefs(request)
        return redirect(reverse("fundraising_settings") + "#donors")

    lines = svc._lines(c)
    st = svc.stats(c, lines)
    donors = svc.top_donors(c, lines, limit=10_000)
    hh = {h.pk: h for h in Household.objects.filter(pk__in=[d["household_id"] for d in donors if d["household_id"]])}
    prefs = {p.household_id: p for p in FundraisingDonor.objects.filter(household_id__in=hh.keys())}
    donor_rows = [{"h": hh[d["household_id"]], "amount": d["amount"], "shown": d["name"], "pref": prefs.get(d["household_id"])}
                  for d in donors if d["household_id"] in hh]
    anon_receipts = sum(1 for d in donors if not d["household_id"])
    return render(request, "donacije/fundraising/settings.html", {
        "nav": "don_settings", "tab": "fundraising", "tabs": TABS, "c": c, "form": form, "start_form": start_form,
        "st": st, "by_fund": svc.by_fund(c, lines),
        "adjustments": c.adjustments.select_related("by")[:50], "donor_rows": donor_rows, "anon_receipts": anon_receipts,
        "history": Activity.objects.filter(ref="fundraising").select_related("user")[:30],
        "selected": set(c.funds.values_list("pk", flat=True)),
    })


def _save_donor_prefs(request):
    ids = [int(x) for x in request.POST.getlist("hid") if x.isdigit()]
    changed = 0
    for h in Household.objects.filter(pk__in=ids):
        hide_name = request.POST.get(f"anon_{h.pk}") == "1"
        hide_amount = request.POST.get(f"noamt_{h.pk}") == "1"
        name = (request.POST.get(f"name_{h.pk}") or "").strip()[:80]
        pref = FundraisingDonor.objects.filter(household=h).first()
        now = (hide_name, hide_amount, name)
        if pref and (pref.hide_name, pref.hide_amount, pref.public_name) == now:
            continue
        if not pref and now == (False, False, ""):
            continue
        pref = pref or FundraisingDonor(household=h)
        pref.hide_name, pref.hide_amount, pref.public_name, pref.updated_by = hide_name, hide_amount, name, request.user
        pref.save()
        changed += 1
        _log(request.user, "fundraising_donor", f"{h.code}: anonymous={hide_name}, hide amount={hide_amount}, name={name!r}")
    messages.success(request, _("Donor display saved (%(n)s changed).") % {"n": changed})


@need("don_admin")
def export(request, fmt):
    c = FundraisingCampaign.get()
    head, rows = svc.export_rows(c)
    st = svc.stats(c)
    stamp = timezone.localdate().strftime("%Y%m%d")
    _log(request.user, "fundraising_export", f"{fmt} · {len(rows)} rows")
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(head)
        for r in rows:
            w.writerow([x.strftime("%m/%d/%Y") if hasattr(x, "strftime") else x for x in r])
        resp = HttpResponse("\ufeff" + buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="fundraising-{stamp}.csv"'
        return resp
    if fmt != "xlsx":
        raise Http404
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = _("Summary")[:31]
    for label, value in [(_("Campaign"), c.name), (_("Start date"), c.start_date), (_("End date"), c.end_date),
                         (_("Goal"), float(st["goal"])), (_("Starting amount"), float(st["start"])),
                         (_("Donations in the campaign"), float(st["donated"])), (_("Current total"), float(st["total"])),
                         (_("Percent of the goal"), st["pct"] / 100), (_("Remaining"), float(st["remaining"])),
                         (_("Receipts counted"), st["receipts"]), (_("Donors"), st["donors"]),
                         (_("Average donation"), float(st["average"]))]:
        ws.append([str(label), value])
    ws.append([])
    ws.append([str(_("Fund")), str(_("Receipts")), str(_("Total"))])
    for r in svc.by_fund(c):
        ws.append([r["fund"].path, r["receipts"], float(r["total"])])
    for col, width in (("A", 30), ("B", 22), ("C", 14)):
        ws.column_dimensions[col].width = width
    ws2 = wb.create_sheet(_("Donations")[:31])
    ws2.append([str(h) for h in head])
    for cell in ws2[1]:
        cell.font = Font(bold=True)
    for r in rows:
        ws2.append([float(x) if hasattr(x, "as_tuple") else x for x in r])
    for col, width in zip("ABCDEFGH", (10, 12, 30, 9, 30, 28, 14, 12)):
        ws2.column_dimensions[col].width = width
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="fundraising-{stamp}.xlsx"'
    return resp
