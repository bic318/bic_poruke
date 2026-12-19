"""Reports: by fund, date, donor, method, details, lapsed donors, contact info."""
import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.urls import reverse
from django.utils import timezone

from ..models import Donation, DonationLine, Fund, Household, HouseholdMember

class Link(str):
    """Text in a report cell that the page shows as a link (Excel gets the plain text)."""

    def __new__(cls, text, url):
        s = super().__new__(cls, text)
        s.url = url
        return s


REPORTS = [
    ("fund", _l("By fund")), ("date", _l("By date")), ("donor", _l("By donor")),
    ("method", _l("By payment method")), ("detail", _l("Detailed list")), ("contacts", _l("Contact info")),
]

CONTACT_GROUPS = [
    ("members", _l("Members this year")), ("members_prev", _l("Members last year")),
    ("donors", _l("Donors this year")), ("donors_prev", _l("Donors last year")), ("all", _l("All donors")),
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


def run(kind, start, end, fund=None, group="month", by_fund=False, who="members", today=None):
    if kind == "contacts":
        return contacts(who, today)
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
        # funds (categories) in rows, days / months / years in columns
        key = (lambda d: d.isoformat()) if group == "day" else ((lambda d: str(d.year)) if group == "year" else (lambda d: d.strftime("%Y-%m")))
        label = ((lambda k: dt.date.fromisoformat(k).strftime("%m/%d/%Y")) if group == "day" else
                 (lambda k: k) if group == "year" else (lambda k: dt.date.fromisoformat(k + "-01").strftime("%m/%Y")))
        cat = (lambda ln: ln.fund) if fund else (lambda ln: ln.fund.parent or ln.fund)
        cats = sorted({cat(ln) for ln in lines}, key=lambda f: (f.sort_order, f.name))
        periods = sorted({key(ln.donation.date) for ln in lines})
        cell = defaultdict(Decimal)
        for ln in lines:
            cell[(cat(ln).pk, key(ln.donation.date))] += ln.amount
        head = [_("Fund")] + [label(k) for k in periods] + [_("Total")]
        for c in cats:
            vals = [cell.get((c.pk, k), Decimal("0")) for k in periods]
            rows.append([c.name] + vals + [sum(vals, Decimal("0"))])
        foot = [_("Total")] + [sum((cell.get((c.pk, k), Decimal("0")) for c in cats), Decimal("0")) for k in periods] + [total]
        money_cols = set(range(1, 2 + len(periods)))
    elif kind == "donor":
        head = [_("Donor"), "ID", _("Donations"), _("First donation"), _("Last donation"), _("Total"), _("Deductible")]
        money_cols = {5, 6}

        def donor_rows(some_lines, indent=""):
            agg = defaultdict(lambda: {"n": set(), "t": Decimal("0"), "ded": Decimal("0"), "first": None, "last": None, "h": None})
            for ln in some_lines:
                d = ln.donation
                a = agg[d.household_id or "anon"]
                a["h"] = d.household
                a["n"].add(d.pk)
                a["t"] += ln.amount
                if ln.fund.deductible and not d.is_in_kind:
                    a["ded"] += ln.amount
                a["first"] = min(a["first"] or d.date, d.date)
                a["last"] = max(a["last"] or d.date, d.date)
            out = []
            for k, a in sorted(agg.items(), key=lambda kv: -kv[1]["t"]):
                h = a["h"]
                out.append([indent + (h.name if h else _("Anonymous")), h.code if h else "", len(a["n"]), a["first"].strftime("%m/%d/%Y"),
                            a["last"].strftime("%m/%d/%Y"), a["t"], a["ded"]])
            return out

        if by_fund:
            cat = (lambda ln: ln.fund) if fund else (lambda ln: ln.fund.parent or ln.fund)
            groups = defaultdict(list)
            for ln in lines:
                groups[cat(ln)].append(ln)
            donors = set()
            for f in sorted(groups, key=lambda f: (f.sort_order, f.name)):
                some = groups[f]
                bold.add(len(rows))
                rows.append([f.name, "", "", "", "", "", ""])
                part = donor_rows(some, "    ")
                rows.extend(part)
                donors.update(ln.donation.household_id or "anon" for ln in some)
                bold.add(len(rows))
                rows.append([f"{f.name} — {_('total')}", "", len({ln.donation_id for ln in some}), "", "",
                             sum((r[5] for r in part), Decimal("0")), sum((r[6] for r in part), Decimal("0"))])
            ded = sum((ln.amount for ln in lines if ln.fund.deductible and not ln.donation.is_in_kind), Decimal("0"))
            foot = [_("Total") + f" ({len(donors)})", "", len({ln.donation_id for ln in lines}), "", "", total, ded]
        else:
            rows = donor_rows(lines)
            foot = [_("Total") + f" ({len(rows)})", "", len({ln.donation_id for ln in lines}), "", "", total, sum((r[6] for r in rows), Decimal("0"))]
    elif kind == "detail":
        head = [_("Receipt"), _("Date"), _("Donor"), _("Fund"), _("Notes"), _("Payment method"), _("Amount")]

        def detail_rows(some_lines):
            out = []
            for ln in sorted(some_lines, key=lambda x: (x.donation.date, x.donation.series, x.donation.number)):
                d = ln.donation
                out.append([Link("#" + d.receipt_no, reverse("don_detail", args=[d.key])), d.date.strftime("%m/%d/%Y"), d.name,
                            ln.fund.path, ln.note, d.method + (f" #{d.check_no}" if d.check_no else ""), ln.amount])
            return out

        if by_fund:
            # one block per fund (main fund, or the exact fund when one fund is picked), each with its subtotal
            cat = (lambda ln: ln.fund) if fund else (lambda ln: ln.fund.parent or ln.fund)
            groups = defaultdict(list)
            for ln in lines:
                groups[cat(ln)].append(ln)
            for f in sorted(groups, key=lambda f: (f.sort_order, f.name)):
                some = groups[f]
                bold.add(len(rows))
                rows.append([f.name, "", "", "", "", "", ""])
                rows.extend(detail_rows(some))
                bold.add(len(rows))
                rows.append([f"{f.name} — {_('total')}", "", "", "", "", "", sum((ln.amount for ln in some), Decimal("0"))])
        else:
            rows = detail_rows(lines)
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


def contact_households(who, today=None):
    """Household ids for the contact info report."""
    from .membership import paid_by_year

    y = (today or timezone.localdate()).year
    if who in ("members", "members_prev"):
        yy = y if who == "members" else y - 1
        return set(paid_by_year([yy])[yy])
    qs = Donation.objects.filter(status="active", household__isnull=False)
    if who == "donors":
        qs = qs.filter(date__year=y)
    elif who == "donors_prev":
        qs = qs.filter(date__year=y - 1)
    return set(qs.values_list("household_id", flat=True))


def contacts(who, today=None):
    """Each living adult (18+, or age not known) of the chosen households, with their contact details.
    Everyone is listed, also when the address, phone or email is blank."""
    from poruke.services.phones import display

    hids = contact_households(who, today)
    hh = {h.pk: h for h in Household.objects.filter(pk__in=hids, merged_into__isnull=True)}
    seen, people = set(), []
    for m in (HouseholdMember.objects.filter(household_id__in=hh.keys(), end_date__isnull=True, person__is_deceased=False)
              .select_related("person").order_by("household__name_key", "role_order", "person__birth_date", "person__first_name")):
        p = m.person
        if p.pk in seen or (p.age is not None and p.age < 18):
            continue
        seen.add(p.pk)
        people.append((p, hh[m.household_id]))
    head = [_("Name"), _("Address"), _("Phone numbers"), _("Emails")]
    rows = [[p.display_name, ", ".join(h.address_lines), ", ".join(display(x) for x in p.phones()),
             ", ".join(e for e in (p.email, p.email2) if e)] for p, h in people]
    foot = [_("%(n)s people in %(h)s households") % {"n": len(rows), "h": len({h.pk for _p, h in people})}, "", "", ""]
    return {"head": head, "rows": rows, "foot": foot, "money": set(), "num": set(), "bold": set(), "total": Decimal("0")}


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
