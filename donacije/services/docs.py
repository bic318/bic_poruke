"""Data for the bilingual receipt and the annual tax statement."""
from decimal import Decimal

from django.templatetags.static import static
from django.utils.html import escape, linebreaks

from ..models import Donation, DonSettings, Signer
from .core import money


def org(s=None):
    s = s or DonSettings.get()
    csz = ", ".join(x for x in [s.org_city, " ".join(x for x in [s.org_state, s.org_zip] if x)] if x)
    return {"name": s.org_name, "address": [x for x in [s.org_address1, s.org_address2, csz] if x],
            "phone": s.org_phone, "phone2": s.org_phone2, "email": s.org_email, "web": s.org_website, "ein": s.ein,
            "logo": s.logo or static("donacije/logo.png"), "seal": s.seal or ""}


def _fmt(text, **kw):
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text


def paragraphs(text, **kw):
    return linebreaks(escape(_fmt(text, **kw)))


def receipt(d, s=None):
    s = s or DonSettings.get()
    h = d.household
    signer = d.signer or Signer.default()
    lines = list(d.lines.select_related("fund"))
    non_ded = [ln.fund.name for ln in lines if not ln.fund.deductible]
    if d.goods_value:
        goods = (f"Donator je za ovu uplatu od {money(d.total)} primio {escape(d.goods_desc or 'robu/usluge')} procijenjene vrijednosti "
                 f"{money(d.goods_value)}. / In exchange for this contribution of {money(d.total)}, the donor received "
                 f"{escape(d.goods_desc or 'goods or services')} with an estimated fair market value of {money(d.goods_value)}. "
                 f"The amount deductible for federal income tax purposes is limited to <b>{money(d.total - d.goods_value)}</b>.")
    else:
        goods = escape(s.no_goods)
    if d.is_in_kind:
        goods = ("Nenovčana donacija – organizacija ne procjenjuje vrijednost. / Non-cash contribution – the organization does not "
                 "place a value on non-cash donations. ") + goods
    if non_ded and not d.is_in_kind:
        goods += "<br><i>" + escape(", ".join(non_ded)) + ": nije porezno odbitno / not tax-deductible.</i>"
    return {
        "d": d, "org": org(s), "signer": signer, "lines": lines,
        "filler": max(40, 190 - len(lines) * 20),
        "donor_name": d.name, "donor_address": h.address_lines if h else [],
        "thanks": paragraphs(s.receipt_thanks, org_name=s.org_name, ein=s.ein),
        "goods": goods, "receipt_no": d.receipt_no,
    }


def statement_data(household, year):
    donations = list(Donation.objects.filter(household=household, status="active", date__year=year)
                 .prefetch_related("lines__fund__parent").order_by("date", "series", "number"))
    cash = goods = nonded = Decimal("0")
    ded = Decimal("0")
    inkind = 0
    for g in donations:
        if g.is_in_kind:
            inkind += 1
            continue
        cash += g.total
        goods += g.goods_value or 0
        nonded += sum((ln.amount for ln in g.lines.all() if not ln.fund.deductible), Decimal("0"))
        ded += g.deductible_amount()
    return {"donations": donations, "groups": by_fund(donations), "cash": cash, "goods": goods, "nonded": nonded, "ded": ded, "inkind": inkind}


def by_fund(donations):
    """Donations grouped by fund (category), in the order the funds are listed, each with its subtotal.
    A receipt split over two funds shows up under both, with each part's amount."""
    groups = {}
    for g in donations:
        for ln in g.lines.all():
            f = ln.fund
            grp = groups.get(f.pk)
            if not grp:
                top = f.parent or f
                grp = groups[f.pk] = {"fund": f, "name": f.path, "deductible": f.deductible, "rows": [], "total": Decimal("0"),
                                      "order": (top.sort_order, top.name.lower(), 1 if f.parent_id else 0, f.sort_order, f.name.lower())}
            grp["rows"].append({"donation": g, "amount": ln.amount, "note": ln.note, "in_kind": g.is_in_kind})
            if not g.is_in_kind:
                grp["total"] += ln.amount
    return sorted(groups.values(), key=lambda x: x["order"])


def statement(household, year, signer=None, s=None):
    s = s or DonSettings.get()
    data = statement_data(household, year)
    adults = household.addressees()
    greet = " i ".join(p.first_name for p in adults[:2] if p.first_name) or household.name
    return {
        "h": household, "year": year, "org": org(s), "signer": signer or Signer.default(), "greeting": greet,
        "intro": paragraphs(s.tax_intro, org_name=s.org_name, ein=s.ein, year=year),
        "no_goods": escape(s.tax_no_goods), "closing": paragraphs(s.tax_closing, org_name=s.org_name, ein=s.ein, year=year),
        **data,
    }


def receipt_letter(d, s=None):
    """(to list, subject, body) of the email that goes with the receipt PDF."""
    s = s or DonSettings.get()
    h = d.household
    to = h.emails() if h else []
    subject = f"Uplatnica / Donation receipt #{d.receipt_no} – {s.org_name}"
    rows = "\n".join(f"  {ln.fund.name}{' (' + ln.note + ')' if ln.note else ''}: {money(ln.amount)}" for ln in d.lines.all())
    body = (f"Esselamu alejkum / Assalamu alaikum,\n\nU prilogu je Vaša uplatnica (PDF). / Your receipt is attached (PDF).\n\n"
            f"UPLATNICA ZA DONACIJU / DONATION RECEIPT #{d.receipt_no}\n{s.org_name}\n"
            f"Datum / Date: {d.date:%m/%d/%Y}\nNačin uplate / Payment: {d.method}{' #' + d.check_no if d.check_no else ''}\n\n"
            f"{rows}\n  Ukupno / Total: {money(d.total)}\n\n{_fmt(s.receipt_thanks, org_name=s.org_name, ein=s.ein)}\n\n{s.no_goods}\n\n"
            f"{(d.signer or Signer.default() or '')}\n{s.org_name}")
    return to, subject, body


def receipt_email(d, s=None):
    """(to, subject, body) for a mailto: link (kept short: long links fail in some mail programs)."""
    to, subject, body = receipt_letter(d, s)
    return ",".join(to), subject, body[:1800]


def sms_receipt_text(d, s=None):
    s = s or DonSettings.get()
    from django.conf import settings

    funds = ", ".join(ln.fund.name.split(" / ")[0] for ln in d.lines.all())
    return _fmt(s.sms_receipt, org=getattr(settings, "ORG_NAME", "BIC"), amount=money(d.total), number=d.receipt_no, funds=funds)
