"""Reports: by fund, date, donor, method, details, lapsed donors."""
import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.urls import reverse
from django.utils import timezone

from ..models import Donation, DonationLine, Fund

class Link(str):
    """Text in a report cell that the page shows as a link (Excel gets the plain text)."""

    def __new__(cls, text, url):
        s = super().__new__(cls, text)
        s.url = url
        return s


REPORTS = [
    ("fund", _l("By fund")), ("date", _l("By date")), ("donor", _l("By donor")),
    ("method", _l("By payment method")), ("detail", _l("Detailed list")),
]


def preset_range(p, today=None):
    t = today or timezone.localdate()
    y, m = t.year, t.month
    if p == "today":
        return t, t
    if p == "month":
        start = t.replace(day=1)
        nxt = (start + dt.timedelta(days=32)).replace(day=1)
        return start, nxt - dt.timedelta(days=1)
    if p == "lastmonth":
        end = t.replace(day=1) - dt.timedelta(days=1)
        return end.replace(day=1), end
    if p == "ytd":
        return dt.date(y, 1, 1), t
    if p == "lastyear":
        return dt.date(y - 1, 1, 1), dt.date(y - 1, 12, 31)
    if p == "quarter":
        q = (m - 1) // 3 * 3 + 1
        start = dt.date(y, q, 1)
        end = (dt.date(y + (q + 2) // 12, (q + 2) % 12 + 1, 1) - dt.timedelta(days=1)) if q < 10 else dt.date(y, 12, 31)
        return start, end
    return None, None


def _fund_ids(fund):
    if not fund:
        return None
    return [fund.pk] + list(fund.children.values_list("pk", flat=True))


def lines_in(start, end, fund=None):
    qs = DonationLine.objects.filter(donation__status="active").select_related("donation", "fund", "fund__parent", "donation__household")
    if start:
        qs = qs.filter(donation__date__gte=start)
    if end:
        qs = qs.filter(donation__date__lte=end)
    ids = _fund_ids(fund)
    if ids:
        qs = qs.filter(fund_id__in=ids)
    return qs


def run(kind, start, end, fund=None, group="month"):
    lines = list(lines_in(start, end, fund))
    total = sum((ln.amount for ln in lines), Decimal("0"))
    pct = (lambda v: f"{(v / total * 100):.1f}%" if total else "—")
    rows, head, foot, money_cols, bold = [], [], [], set(), set()
    if kind == "fund":
        agg = defaultdict(lambda: {"n": 0, "t": Decimal("0"), "donors": set()})
        for ln in lines:
            a = agg[ln.fund_id]
            a["n"] += 1
            a["t"] += ln.amount
            a["donors"].add(ln.donation.household_id or f"a{ln.donation_id}")
        funds = {f.pk: f for f in Fund.objects.select_related("parent")}
        tops = defaultdict(list)
        for fid in agg:
            f = funds[fid]
            tops[f.parent_id or f.pk].append(fid)
        head = [_("Fund"), _("Deductible"), _("Donations"), _("Donors"), _("Total"), _("% of total")]
        yn = lambda f: _("Yes") if f.deductible else _("No")  # noqa: E731
        order = sorted(tops, key=lambda t: -sum(agg[i]["t"] for i in tops[t]))
        for tid in order:
            ids = tops[tid]
            top = funds[tid]
            kids = [i for i in ids if i != tid]
            tt = sum(agg[i]["t"] for i in ids)
            if not kids:
                a = agg[tid]
                rows.append([top.name, yn(top), a["n"], len(a["donors"]), a["t"], pct(a["t"])])
                continue
            if tid in agg:
                a = agg[tid]
                rows.append([f"{top.name} ({_('direct')})", yn(top), a["n"], len(a["donors"]), a["t"], pct(a["t"])])
            for k in sorted(kids, key=lambda i: -agg[i]["t"]):
                a = agg[k]
                rows.append([f"    ↳ {funds[k].name}", yn(funds[k]), a["n"], len(a["donors"]), a["t"], pct(a["t"])])
            bold.add(len(rows))
            rows.append([f"{top.name} — {_('total')}", "", sum(agg[i]["n"] for i in ids), "", tt, pct(tt)])
        foot = [_("Total"), "", len(lines), "", total, "100%" if total else ""]
        money_cols = {4}
    elif kind == "method":
        agg = defaultdict(lambda: {"n": set(), "t": Decimal("0")})
        for ln in lines:
            a = agg[ln.donation.method]
            a["n"].add(ln.donation_id)
            a["t"] += ln.amount
        head = [_("Payment method"), _("Receipts"), _("Total"), _("% of total")]
        rows = [[k, len(v["n"]), v["t"], pct(v["t"])] for k, v in sorted(agg.items(), key=lambda kv: -kv[1]["t"])]
        foot = [_("Total"), len({ln.donation_id for ln in lines}), total, "100%" if total else ""]
        money_cols = {2}
    elif kind == "date":
        key = (lambda d: d.isoformat()) if group == "day" else ((lambda d: str(d.year)) if group == "year" else (lambda d: d.strftime("%Y-%m")))
        cols = sorted({(ln.fund.parent or ln.fund) for ln in lines} if not fund else {ln.fund for ln in lines}, key=lambda f: (f.sort_order, f.name))
        agg = defaultdict(lambda: {"n": set(), "c": defaultdict(Decimal), "t": Decimal("0")})
        for ln in lines:
            a = agg[key(ln.donation.date)]
            a["n"].add(ln.donation_id)
            col = ln.fund if fund else (ln.fund.parent or ln.fund)
            a["c"][col.pk] += ln.amount
            a["t"] += ln.amount
        head = [{"day": _("Date"), "year": _("Year")}.get(group, _("Month")), _("Receipts")] + [c.name for c in cols] + [_("Total")]
        for k in sorted(agg):
            a = agg[k]
            label = dt.date.fromisoformat(k).strftime("%m/%d/%Y") if group == "day" else (k if group == "year" else dt.date.fromisoformat(k + "-01").strftime("%m/%Y"))
            rows.append([label, len(a["n"])] + [a["c"].get(c.pk, Decimal("0")) for c in cols] + [a["t"]])
        foot = [_("Total"), len({ln.donation_id for ln in lines})] + [sum((r[2 + i] for r in rows), Decimal("0")) for i in range(len(cols))] + [total]
        money_cols = set(range(2, 3 + len(cols)))
    elif kind == "donor":
        agg = defaultdict(lambda: {"n": set(), "t": Decimal("0"), "ded": Decimal("0"), "first": None, "last": None, "h": None})
        for ln in lines:
            d = ln.donation
            a = agg[d.household_id or "anon"]
            a["h"] = d.household
            a["n"].add(d.pk)
            a["t"] += ln.amount
            if ln.fund.deductible and not d.is_in_kind:
                a["ded"] += ln.amount
            a["first"] = min(a["first"] or d.date, d.date)
            a["last"] = max(a["last"] or d.date, d.date)
        head = [_("Donor"), "ID", _("Donations"), _("First donation"), _("Last donation"), _("Total"), _("Deductible")]
        for k, a in sorted(agg.items(), key=lambda kv: -kv[1]["t"]):
            h = a["h"]
            rows.append([h.name if h else _("Anonymous"), h.code if h else "", len(a["n"]), a["first"].strftime("%m/%d/%Y"),
                         a["last"].strftime("%m/%d/%Y"), a["t"], a["ded"]])
        foot = [_("Total") + f" ({len(rows)})", "", len({ln.donation_id for ln in lines}), "", "", total, sum((r[6] for r in rows), Decimal("0"))]
        money_cols = {5, 6}
    elif kind == "detail":
        head = [_("Receipt"), _("Date"), _("Donor"), _("Fund"), _("Notes"), _("Payment method"), _("Amount")]
        for ln in sorted(lines, key=lambda x: (x.donation.date, x.donation.series, x.donation.number)):
            d = ln.donation
            rows.append([Link("#" + d.receipt_no, reverse("don_detail", args=[d.key])), d.date.strftime("%m/%d/%Y"), d.name,
                         ln.fund.path, ln.note, d.method + (f" #{d.check_no}" if d.check_no else ""), ln.amount])
        foot = [_("Total"), "", "", "", "", "", total]
        money_cols = {6}
    elif kind == "lapsed":
        s = start or dt.date(timezone.localdate().year, 1, 1)
        py = s.year - 1
        now_ids = set(Donation.objects.filter(status="active", date__gte=s, date__lte=end or timezone.localdate()).values_list("household_id", flat=True))
        prev = lines_in(dt.date(py, 1, 1), dt.date(py, 12, 31), fund)
        agg = defaultdict(lambda: {"n": set(), "t": Decimal("0"), "last": None, "h": None})
        for ln in prev:
            d = ln.donation
            if not d.household_id or d.household_id in now_ids:
                continue
            a = agg[d.household_id]
            a["h"] = d.household
            a["n"].add(d.pk)
            a["t"] += ln.amount
            a["last"] = max(a["last"] or d.date, d.date)
        head = [_("Donor"), "ID", _("Donations") + f" {py}", _("Total") + f" {py}", _("Last donation")]
        rows = [[a["h"].name, a["h"].code, len(a["n"]), a["t"], a["last"].strftime("%m/%d/%Y")] for a in sorted(agg.values(), key=lambda a: -a["t"])]
        foot = [f"{len(rows)}", "", "", sum((r[3] for r in rows), Decimal("0")), ""]
        money_cols = {3}
    num_cols = {i for i, v in enumerate(foot) if isinstance(v, (int, Decimal))} | money_cols
    return {"head": head, "rows": rows, "foot": foot, "money": money_cols, "num": num_cols, "bold": bold, "total": total}


def xlsx(title, sub, rep):
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = title[:31].replace("/", "-")
    ws.append([title])
    ws.append([sub])
    ws.append([])
    ws.append([str(h) for h in rep["head"]])
    for c in ws[4]:
        c.font = Font(bold=True)
    for r in rep["rows"]:
        ws.append([float(v) if isinstance(v, Decimal) else v for v in r])
    ws.append([float(v) if isinstance(v, Decimal) else v for v in rep["foot"]])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(45, max(10, *(len(str(c.value or "")) + 2 for c in col[3:200])))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def last_12_months(today=None, fund=None):
    """[(month start date, total, receipts)] for the 12 months ending with the current month."""
    t = today or timezone.localdate()
    y, m = t.year, t.month
    months = []
    for i in range(11, -1, -1):
        mm, yy = m - i, y
        while mm <= 0:
            mm += 12
            yy -= 1
        months.append(dt.date(yy, mm, 1))
    start = months[0]
    qs = DonationLine.objects.filter(donation__status="active", donation__date__gte=start, donation__date__lte=t)
    ids = _fund_ids(fund)
    if ids:
        qs = qs.filter(fund_id__in=ids)
    totals, counts = defaultdict(Decimal), defaultdict(set)
    for d, did, amt in qs.values_list("donation__date", "donation_id", "amount"):
        k = dt.date(d.year, d.month, 1)
        totals[k] += amt
        counts[k].add(did)
    top = max([totals[k] for k in months] + [Decimal("1")])
    return [{"month": k, "total": totals[k], "n": len(counts[k]), "pct": int(totals[k] * 100 / top), "short": short_money(totals[k])}
            for k in months]


def short_money(v):
    """$548k, $27k, $4.9k, $650 – fits above a narrow bar."""
    v = float(v or 0)
    if v >= 1_000_000:
        return f"${v / 1_000_000:.1f}M"
    if v >= 10_000:
        return f"${v / 1000:.0f}k"
    if v >= 1000:
        return f"${v / 1000:.1f}k"
    return f"${v:.0f}" if v else ""
