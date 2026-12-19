"""Fundraising totals, donor rankings and latest donations, always computed from the donation records.

Counted: lines of active (not void, not deleted) receipts, in the chosen funds, dated inside the campaign
dates. In-kind gifts have no cash value and are left out. Each receipt line is counted once; nothing is
stored, so a new, edited, voided or deleted receipt shows on the next page load.
"""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from ..models import DonationLine

from .models import FundraisingCampaign, FundraisingDonor

SYMBOLS = {"USD": ("$", True), "EUR": ("€", False), "BAM": ("KM", False)}     # (symbol, symbol first)
MONTHS = ["januar", "februar", "mart", "april", "maj", "juni", "juli", "august", "septembar", "oktobar", "novembar", "decembar"]


def fmt_money(v, currency="USD"):
    """$68,450 · $1,250.50 · 1.250,00 € – no cents when the amount is whole dollars."""
    v = Decimal(v or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sym, first = SYMBOLS.get(currency, ("$", True))
    whole = v == v.to_integral_value()
    if first:
        num = f"{v:,.0f}" if whole else f"{v:,.2f}"
        return f"-{sym}{num[1:]}" if num.startswith("-") else f"{sym}{num}"
    num = (f"{v:,.0f}" if whole else f"{v:,.2f}").replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{num} {sym}"


def fmt_date(d):
    return f"{d.day}. {MONTHS[d.month - 1]} {d.year}." if d else ""


def relative_day(d, today=None):
    t = today or timezone.localdate()
    n = (t - d).days
    if n <= 0:
        return _("today")
    if n == 1:
        return _("yesterday")
    if n < 7:
        return ngettext("%(n)s day ago", "%(n)s days ago", n) % {"n": n}
    return f"{d.day}. {MONTHS[d.month - 1][:3]}." + ("" if d.year == t.year else f" {d.year}.")


def eligible_lines(c=None):
    """The receipt lines that count toward the campaign (a queryset; never changes any record)."""
    c = c or FundraisingCampaign.get()
    fund_ids = list(c.funds.values_list("pk", flat=True))
    qs = DonationLine.objects.filter(donation__status="active", fund_id__in=fund_ids)
    if c.start_date:
        qs = qs.filter(donation__date__gte=c.start_date)
    if c.end_date:
        qs = qs.filter(donation__date__lte=c.end_date)
    return qs


def _lines(c):
    """Counted lines, loaded; in-kind gifts (no cash value, known from the payment method) are left out."""
    return [ln for ln in eligible_lines(c).select_related("donation", "donation__household", "fund", "fund__parent")
            .order_by("donation__date", "donation_id", "pk") if not ln.donation.is_in_kind]


def stats(c=None, lines=None):
    c = c or FundraisingCampaign.get()
    lines = _lines(c) if lines is None else lines
    donated = sum((ln.amount for ln in lines), Decimal("0"))
    total = c.start_amount + donated
    goal = c.goal or Decimal("0")
    pct = int((total * 100 / goal).to_integral_value(rounding="ROUND_FLOOR")) if goal > 0 else 0
    receipts = {ln.donation_id for ln in lines}
    donors = {ln.donation.household_id or f"r{ln.donation_id}" for ln in lines}
    cur = c.currency
    out = {
        "total": total, "donated": donated, "start": c.start_amount, "goal": goal, "pct": pct, "bar": max(0, min(pct, 100)),
        "remaining": max(goal - total, Decimal("0")), "over": max(total - goal, Decimal("0")) if goal > 0 else Decimal("0"),
        "reached": goal > 0 and total >= goal, "exceeded": goal > 0 and total > goal,
        "receipts": len(receipts), "donors": len(donors),
        "average": (donated / len(receipts)).quantize(Decimal("0.01")) if receipts else Decimal("0"),
        "ended": c.ended, "not_started": c.not_started,
    }
    out.update({
        "pct_txt": f"{pct}%", "total_txt": fmt_money(total, cur), "goal_txt": fmt_money(goal, cur),
        "remaining_txt": fmt_money(out["remaining"], cur), "over_txt": fmt_money(out["over"], cur),
        "donated_txt": fmt_money(donated, cur), "start_txt": fmt_money(c.start_amount, cur), "average_txt": fmt_money(out["average"], cur),
        "dates_txt": " – ".join(x for x in (fmt_date(c.start_date), fmt_date(c.end_date)) if x),
    })
    return out


def _prefs(household_ids):
    return {p.household_id: p for p in FundraisingDonor.objects.filter(household_id__in=household_ids)}


def public_name(household, pref, c):
    """What the public page calls this donor. Never an address, phone, email or payment detail."""
    if household is None or (pref and pref.hide_name):
        return c.anonymous_name or _("Anonymous donor")
    if pref and pref.public_name.strip():
        return pref.public_name.strip()
    return household.name


def top_donors(c=None, lines=None, limit=None):
    """[{rank, name, amount, amount_txt, hide_amount}] – each household's eligible receipts added together.
    A receipt with no household is its own anonymous donor."""
    c = c or FundraisingCampaign.get()
    lines = _lines(c) if lines is None else lines
    agg = defaultdict(lambda: {"amount": Decimal("0"), "h": None, "first": None})
    for ln in lines:
        d = ln.donation
        a = agg[d.household_id or f"r{d.pk}"]
        a["amount"] += ln.amount
        a["h"] = d.household
        a["first"] = a["first"] or (d.date, d.pk)
    prefs = _prefs([k for k in agg if isinstance(k, int)])
    rows = sorted(agg.items(), key=lambda kv: (-kv[1]["amount"], kv[1]["first"]))[: limit or c.top_count]
    out = []
    for i, (k, a) in enumerate(rows, 1):
        pref = prefs.get(k) if isinstance(k, int) else None
        out.append({"rank": i, "name": public_name(a["h"], pref, c), "amount": a["amount"],
                    "amount_txt": fmt_money(a["amount"], c.currency), "hide_amount": bool(pref and pref.hide_amount),
                    "household_id": k if isinstance(k, int) else None})
    return out


def latest(c=None, lines=None, limit=None, today=None):
    """[{name, date, when, amount, amount_txt, hide_amount}] – newest receipts first; a receipt split
    over several chosen funds shows once, with the part that counts."""
    c = c or FundraisingCampaign.get()
    lines = _lines(c) if lines is None else lines
    per = {}
    for ln in lines:
        d = ln.donation
        r = per.setdefault(d.pk, {"d": d, "amount": Decimal("0")})
        r["amount"] += ln.amount
    rows = sorted(per.values(), key=lambda r: (r["d"].date, r["d"].created_at or timezone.now(), r["d"].pk), reverse=True)
    rows = rows[: limit or c.latest_count]
    prefs = _prefs([r["d"].household_id for r in rows if r["d"].household_id])
    out = []
    for r in rows:
        d = r["d"]
        pref = prefs.get(d.household_id)
        out.append({"name": public_name(d.household, pref, c), "date": d.date, "when": relative_day(d.date, today),
                    "amount": r["amount"], "amount_txt": fmt_money(r["amount"], c.currency),
                    "hide_amount": bool(pref and pref.hide_amount)})
    return out


def by_fund(c=None, lines=None):
    """Reconciliation: receipts and total per chosen fund (funds with nothing yet show zero)."""
    c = c or FundraisingCampaign.get()
    lines = _lines(c) if lines is None else lines
    agg = defaultdict(lambda: {"n": set(), "t": Decimal("0")})
    for ln in lines:
        agg[ln.fund_id]["n"].add(ln.donation_id)
        agg[ln.fund_id]["t"] += ln.amount
    return [{"fund": f, "receipts": len(agg[f.pk]["n"]), "total": agg[f.pk]["t"]}
            for f in sorted(c.funds.select_related("parent"), key=lambda f: ((f.parent or f).sort_order, f.path))]


def public_context(c=None, today=None):
    """Everything the public page needs, and nothing private."""
    c = c or FundraisingCampaign.get()
    lines = _lines(c)
    st = stats(c, lines)
    top = top_donors(c, lines)
    new = latest(c, lines, today=today)
    st["top_sub"] = _("Top %(n)s – by total amount") % {"n": c.top_count}
    st["latest_sub"] = ngettext("%(n)s latest donation", "%(n)s latest donations", c.latest_count) % {"n": c.latest_count}
    more_top, more_new = max(len(top) - 5, 0), max(len(new) - 5, 0)
    st["top_more"] = ngettext("… and %(n)s more donor", "… and %(n)s more donors", more_top) % {"n": more_top}
    st["latest_more"] = ngettext("… and %(n)s more donation", "… and %(n)s more donations", more_new) % {"n": more_new}
    return {"c": c, "st": st, "top": top, "latest": new}


def export_rows(c=None):
    """For staff (Excel/CSV): every counted receipt line, with the real donor and the name the page shows."""
    c = c or FundraisingCampaign.get()
    lines = _lines(c)
    prefs = _prefs({ln.donation.household_id for ln in lines if ln.donation.household_id})
    head = [_("Receipt"), _("Date"), _("Donor"), "ID", _("Shown on the page as"), _("Fund"), _("Payment method"), _("Amount")]
    rows = []
    for ln in sorted(lines, key=lambda x: (x.donation.date, x.donation.series, x.donation.number)):
        d, h = ln.donation, ln.donation.household
        rows.append([d.receipt_no, d.date, d.name, h.code if h else "", public_name(h, prefs.get(d.household_id), c),
                     ln.fund.path, d.method, ln.amount])
    return head, rows


# ---- alerts (texts to the security alert phones), checked by the background loop ----------------

def _alert_key(c):
    return f"{c.goal}|{c.start_date}|{c.end_date}"


def due_alerts(c=None, today=None):
    """[(kind, text)] not sent yet for this goal and these dates."""
    c = c or FundraisingCampaign.get()
    if not c.enabled or c.goal <= 0 or not c.funds.exists():
        return []
    st = stats(c)
    key, sent = _alert_key(c), c.alerts_sent or {}
    out = []
    for kind, on, hit in (("p25", c.alert_p25, st["pct"] >= 25), ("p50", c.alert_p50, st["pct"] >= 50),
                          ("p75", c.alert_p75, st["pct"] >= 75), ("reached", c.alert_reached, st["reached"]),
                          ("exceeded", c.alert_exceeded, st["exceeded"])):
        if on and hit and sent.get(kind) != key:
            out.append((kind, _("Fundraising “%(name)s”: %(pct)s of the goal – %(total)s of %(goal)s.")
                        % {"name": c.name, "pct": st["pct_txt"], "total": st["total_txt"], "goal": st["goal_txt"]}))
    left = c.days_left(today)
    if c.alert_ending and left is not None and 0 <= left <= c.alert_ending_days and sent.get("ending") != key:
        out.append(("ending", ngettext("Fundraising “%(name)s” ends in %(n)s day (%(end)s): %(pct)s of the goal.",
                                       "Fundraising “%(name)s” ends in %(n)s days (%(end)s): %(pct)s of the goal.", left)
                    % {"name": c.name, "n": left, "end": c.end_date.strftime("%m/%d/%Y"), "pct": st["pct_txt"]}))
    # several thresholds passed at once (e.g. a big gift): one text, the highest one
    order = ["p25", "p50", "p75", "reached", "exceeded"]
    money = [a for a in out if a[0] in order]
    if len(money) > 1:
        top = max(money, key=lambda a: order.index(a[0]))
        out = [top] + [a for a in out if a[0] not in order] + [(a[0], None) for a in money if a is not top]
    return out


def mark_sent(c, kinds):
    sent = dict(c.alerts_sent or {})
    for k in kinds:
        sent[k] = _alert_key(c)
    FundraisingCampaign.objects.filter(pk=c.pk).update(alerts_sent=sent)
    c.alerts_sent = sent
