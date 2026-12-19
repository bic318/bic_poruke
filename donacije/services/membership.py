"""Who paid Članarina (membership) in which year."""
from collections import defaultdict

from ..models import DonationLine, Fund


def membership_funds():
    funds = list(Fund.objects.filter(is_membership=True).values_list("pk", flat=True))
    kids = list(Fund.objects.filter(parent_id__in=funds).values_list("pk", flat=True))
    return set(funds) | set(kids)


def paid_by_year(years):
    """{year: {household_id: {"amount", "date", "number"}}} for active membership lines."""
    years = set(years)
    out = {y: {} for y in years}
    lines = (DonationLine.objects.filter(fund_id__in=membership_funds(), donation__status="active",
                                         donation__household__isnull=False)
             .select_related("donation").order_by("donation__date"))
    for ln in lines:
        y = ln.membership_year or ln.donation.date.year
        if y not in years:
            continue
        rec = out[y].setdefault(ln.donation.household_id, {"amount": 0, "date": ln.donation.date, "number": ln.donation.number,
                                                                           "key": ln.donation.key})
        rec["amount"] += ln.amount
    return out


def member_years(household):
    years = defaultdict(lambda: {"amount": 0, "date": None, "number": None, "key": None})
    lines = (DonationLine.objects.filter(fund_id__in=membership_funds(), donation__status="active", donation__household=household)
             .select_related("donation").order_by("donation__date"))
    for ln in lines:
        y = ln.membership_year or ln.donation.date.year
        r = years[y]
        r["amount"] += ln.amount
        r["date"] = r["date"] or ln.donation.date
        r["number"] = r["number"] or ln.donation.number
        r["key"] = r["key"] or ln.donation.key
    return dict(sorted(years.items(), reverse=True))
