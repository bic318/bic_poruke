"""
Imports from Excel/CSV:
- QuickBooks "Sales by Item Detail" report (recognized automatically): items become funds,
  sub-items become sub-funds, invoice numbers become receipt numbers, the memo sets the payment method.
- Any donations table (columns matched by name).
- People / households, including the QuickBooks "Customer Contact List" (Bill to address in one cell).
"""
import csv
import datetime as dt
import io
import re
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l

from poruke.services.text import ascii_fold

from ..models import Activity, Donation, DonationLine, Fund, Household, HouseholdMember, Person
from . import core, people as ppl

DON_FIELDS = [
    ("date", _l("Date (required)")), ("amount", _l("Amount (required)")), ("fund", _l("Fund")),
    ("receipt", _l("Receipt / invoice #")), ("name", _l("Donor name")), ("method", _l("Payment method")),
    ("check_no", _l("Check #")), ("memo", _l("Notes / memo")), ("email", "Email"), ("phone", _l("Phone")),
    ("address", _l("Address")), ("city", _l("City")), ("state", _l("State")), ("zip", _l("ZIP")),
]
PEOPLE_FIELDS = [
    ("name", _l("Name (household or person)")), ("first_name", _l("First name")), ("last_name", _l("Last name")),
    ("spouse", _l("Spouse first name")), ("bill_to", _l("Full address in one cell (QuickBooks “Bill to”)")),
    ("address", _l("Address")), ("address2", _l("Address line 2")), ("city", _l("City")), ("state", _l("State")), ("zip", _l("ZIP")),
    ("phone", _l("Phone")), ("phone2", _l("Second phone")), ("email", "Email"), ("email2", _l("Second email")),
    ("notes", _l("Notes")),
]
SYN = {
    "date": ["date", "donationdate", "giftdate", "transactiondate", "received", "paymentdate", "datum"],
    "amount": ["amount", "total", "donation", "giftamount", "amt", "paid", "iznos", "uplaceno"],
    "fund": ["fund", "category", "item", "type", "purpose", "donationtype", "campaign", "designation", "fond", "service", "serviceitem",
             "itemname", "product", "productservice"],
    "receipt": ["receipt", "receiptno", "receiptnumber", "num", "invoice", "invoiceno", "invoicenumber", "broj"],
    "name": ["name", "donor", "donorname", "customer", "customername", "fullname", "household", "ime"],
    "method": ["method", "paymentmethod", "payment", "paymenttype", "paidby", "nacinuplate"],
    "check_no": ["check", "checkno", "checknumber", "chequeno"],
    "memo": ["memo", "notes", "note", "description", "comment", "biljeske"],
    "email": ["email", "emailaddress", "mainemail", "mail"],
    "email2": ["email2", "ccemail", "altemail", "secondemail"],
    "phone": ["phone", "phonenumber", "mainphone", "homephone", "telephone", "telefon"],
    "phone2": ["phone2", "altphone", "alternatephone", "mobile", "cell", "cellphone", "workphone", "mobitel"],
    "first_name": ["firstname", "first", "givenname", "ime"],
    "last_name": ["lastname", "last", "surname", "familyname", "prezime"],
    "spouse": ["spouse", "spousename", "partner", "supruga", "suprug"],
    "bill_to": ["billto", "billingaddress", "fulladdress", "mailingaddress", "billtoaddress"],
    "address": ["address", "address1", "street", "streetaddress", "adresa", "billingstreet"],
    "address2": ["address2", "addressline2", "apt", "suite"],
    "city": ["city", "town", "grad", "billingcity"],
    "state": ["state", "st", "billingstate"],
    "zip": ["zip", "zipcode", "postalcode", "billingzip"],
    "notes": ["notes", "note", "comments"],
}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", ascii_fold(str(s or "")).lower())


def read_rows(data, filename):
    """List of rows (lists). Numbers stay numbers; dates become date objects."""
    name = (filename or "").lower()
    data = bytes(data)
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        return [["" if v is None else v for v in row] for row in ws.iter_rows(values_only=True)]
    if name.endswith(".xls"):
        raise ValueError(_("Save the file as .xlsx (Excel → Save As) and upload it again."))
    for enc in ("utf-8-sig", "cp1250", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def find_qb_header(rows):
    for i, r in enumerate(rows[:30]):
        n = [norm(c) for c in r]
        if "type" in n and "date" in n and "num" in n and "name" in n and n.index("type") > 0:
            return i
    return None


SKIP_TOP = re.compile(r"^(service|inventory|inventorypart|noninventory|noninventorypart|othercharge|discount|payment|salestaxitem|group|itemgroup|subtotal)$")


def flatten_qb(rows, ti):
    """QuickBooks grouped report -> rows [date, num, name, fund path, amount, memo] plus original row numbers."""
    hr = [norm(c) for c in rows[ti]]
    col = lambda k: hr.index(k) if k in hr else -1  # noqa: E731
    tC, dC, nC, nmC, mC, qC, pC, aC = (col(k) for k in ("type", "date", "num", "name", "memo", "qty", "salesprice", "amount"))
    heads, out = [], []
    for ix, r in enumerate(rows[ti + 1:]):
        r = list(r) + [""] * (len(hr) - len(r))
        for c in range(tC):
            v = str(r[c] or "").strip()
            if v:
                del heads[c:]
                if not re.match(r"^total\b", v, re.I):
                    heads.extend([None] * (c - len(heads)) + [v])
        typ = str(r[tC] or "").strip()
        if not typ or r[dC] in ("", None):
            continue
        path = [h for h in heads if h]
        if path and SKIP_TOP.match(norm(path[0])):
            path = path[1:]
        p = path[-2:]
        if p and re.search(r" - other$", p[-1], re.I):
            p = [p[0]] if len(p) > 1 else [re.sub(r" - other$", "", p[0], flags=re.I)]
        amt = r[aC] if aC >= 0 else ""
        if amt in ("", None):
            q, pr = to_amount(r[qC]) if qC >= 0 else None, to_amount(r[pC]) if pC >= 0 else None
            amt = (q * pr) if (q is not None and pr is not None) else ""
        out.append({"row": ti + ix + 2, "date": r[dC], "receipt": r[nC], "name": r[nmC], "fund": " › ".join(p),
                    "amount": amt, "memo": r[mC] if mC >= 0 else "", "type": typ})
    return out


def to_amount(v):
    if v in ("", None):
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v)).quantize(Decimal("0.01"))
    s = str(v).strip()
    neg = s.startswith("(") and s.endswith(")")
    d = core.parse_amount(s.strip("()"))
    if d is None:
        return None
    return -d if neg else d


def to_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)) and 20000 < v < 80000:
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(v))
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})$", s)
    if m:
        y = int(m[3])
        y += 2000 if y < 70 else (1900 if y < 100 else 0)
        try:
            return dt.date(y, int(m[1]), int(m[2]))
        except ValueError:
            return None
    return None


def header_row(rows):
    for i, r in enumerate(rows[:30]):
        if sum(1 for c in r if str(c).strip()) >= 3:
            return i
    return 0


def guess_mapping(headers, fields):
    used, mapping = set(), {}
    for key, _label in fields:
        for i, h in enumerate(headers):
            if i not in used and norm(h) in SYN.get(key, []):
                mapping[key] = i
                used.add(i)
                break
    return mapping


def prepare(batch):
    """Read the file once: detect QuickBooks, headers and a first column mapping."""
    from . import qb_customers as qbc

    from . import mekteb

    rows = read_rows(batch.data, batch.file_name)
    if mekteb.is_mekteb(rows):
        batch.kind = "mekteb"
        batch.headers, batch.mapping = [], {}
        batch.save()
        return
    raw, cleaned = qbc.find_header(rows), qbc.find_clean_header(rows)
    if raw is not None or cleaned is not None:
        batch.kind = "qb_customers"
        batch.headers, batch.mapping = [], {}
        batch.options = {"format": "raw" if raw is not None else "clean", "inactive": True}
        batch.save()
        return
    ti = find_qb_header(rows)
    if ti is not None and batch.kind != "people":
        batch.kind = "qb_sales"
        batch.headers = []
        batch.mapping = {}
    else:
        hi = header_row(rows)
        batch.headers = [str(c).strip() for c in rows[hi]] if rows else []
        fields = PEOPLE_FIELDS if batch.kind == "people" else DON_FIELDS
        batch.mapping = guess_mapping(batch.headers, fields)
        batch.options = dict(batch.options or {}, header_row=hi)
        if batch.kind != "people" and "receipt" in batch.mapping:
            batch.options["numbers"] = "keep"        # QuickBooks invoice numbers stay the receipt numbers
    batch.save()


def customer_plan(batch):
    """QuickBooks Customer Contact List (raw or the cleaned review file) -> (records, issues)."""
    from . import qb_customers as qbc

    rows = read_rows(batch.data, batch.file_name)
    if (batch.options or {}).get("format") == "clean":
        return qbc.read_clean(rows), []
    return qbc.clean(rows)


def commit_customers(batch, user=None):
    from . import qb_customers as qbc

    recs, issues = customer_plan(batch)
    if not (batch.options or {}).get("inactive", True):
        recs = [r for r in recs if not r["active"].lower().startswith("n")]
    made, upd = qbc.commit(recs, user)
    ppl.reactivate_recent_donors()      # "inactive in QuickBooks" doesn't close a household that still gives
    batch.done = True
    batch.result = {"created": made, "updated": upd, "n_errors": 0, "errors": [], "issues": len(issues)}
    batch.save()
    return made, upd


def records(batch):
    rows = read_rows(batch.data, batch.file_name)
    if batch.kind == "qb_sales":
        ti = find_qb_header(rows)
        return flatten_qb(rows, ti) if ti is not None else []
    hi = (batch.options or {}).get("header_row", 0)
    out = []
    for ix, r in enumerate(rows[hi + 1:]):
        if not any(str(c).strip() for c in r):
            continue
        if re.match(r"^total\b", str(r[0] if r else ""), re.I):
            continue
        rec = {"row": hi + ix + 2}
        for k, i in (batch.mapping or {}).items():
            if i is not None and i != "" and int(i) < len(r):
                rec[k] = r[int(i)]
        out.append(rec)
    return out


class Index:
    """Find existing households by QuickBooks name, name, phone or email."""

    def __init__(self):
        self.by_key, self.by_phone, self.by_email = {}, {}, {}
        hs = list(Household.objects.all())
        self.merged = {h.pk: h.merged_into_id for h in hs if h.merged_into_id}
        for h in hs:
            self.add(h)
        for m in HouseholdMember.objects.filter(end_date__isnull=True).select_related("person"):
            p = m.person
            for ph in p.phones():
                self.by_phone.setdefault(ph, m.household_id)
            for e in (p.email, p.email2):
                if e:
                    self.by_email.setdefault(e.lower(), m.household_id)
        self.cache = {}

    def final(self, pk):
        """A merged household's donations go to the household it was merged into."""
        seen = set()
        while pk in getattr(self, "merged", {}) and pk not in seen:
            seen.add(pk)
            pk = self.merged[pk]
        return pk

    def add(self, h):
        target = self.final(h.pk) if h.pk else h
        for k in {ppl.name_key(h.external_id), ppl.name_key(h.name)}:
            if k and len(k) > 2:
                if h.pk and h.merged_into_id:
                    self.by_key[k] = target          # merged name always points to the new household
                else:
                    self.by_key.setdefault(k, target)

    def find(self, name="", phone="", email=""):
        for k in (ppl.name_key(name),):
            if k and k in self.by_key:
                return self.by_key[k]
        ph = ppl.norm_phone(phone)
        if ph and ph in self.by_phone:
            return self.by_phone[ph]
        if email and email.lower() in self.by_email:
            return self.by_email[email.lower()]
        return None


def resolve_fund(raw, funds, new_funds):
    """'Parent › Child' or 'Parent:Child' or 'Name' -> Fund or a planned new fund (dict)."""
    parts = [p.strip() for p in re.split(r"\s*(?:›|:|>)\s*", str(raw or "")) if p.strip()]
    if not parts:
        return None
    n = lambda s: norm(s)  # noqa: E731

    def bits(name):
        return {n(x) for x in re.split(r"/|\s[-–]\s|\s[-–]|[-–]\s", name) if n(x)}

    def same(fund_name, raw_name):
        """'Zekat / Zakaat' matches 'Zekat', 'Zakaat' or 'Zekat / Zakat'; 'Ostalo - Other' matches 'Other / Ostalo'."""
        a, b = n(fund_name), n(raw_name)
        if a == b:
            return True
        return bool(bits(fund_name) & bits(raw_name))

    if len(parts) == 1 and re.search(r"\s[-–]\s", parts[0]):
        # "Donacija / Donation - Omladina / Youth": a sub-fund written with a dash after its parent
        left, right = re.split(r"\s[-–]\s", parts[0], maxsplit=1)
        if any(not f.parent_id and n(f.name) == n(left) for f in funds) or any(
                not f["parent"] and n(f["name"]) == n(left) for f in new_funds.values()):
            parts = [left, right]

    if len(parts) == 1:
        k = n(parts[0])
        hit = (next((f for f in funds if n(f.name) == k), None) or next((f for f in funds if same(f.name, parts[0])), None)
               or (len(k) >= 4 and next((f for f in funds if n(f.name).startswith(k)), None)))
        if hit:
            return hit
        return new_funds.setdefault(("", k), {"name": parts[0], "parent": None})
    pname, cname = parts[-2], parts[-1]
    parent = (next((f for f in funds if not f.parent_id and n(f.name) == n(pname)), None)
              or next((f for f in funds if not f.parent_id and same(f.name, pname)), None))
    if parent:
        child = (next((f for f in funds if f.parent_id == parent.pk and n(f.name) == n(cname)), None)
                 or next((f for f in funds if f.parent_id == parent.pk and same(f.name, cname)), None))
        if child:
            return child
    anyc = next((f for f in funds if n(f.name) == n(cname)), None)
    if anyc:
        return anyc
    if not parent:
        parent = new_funds.setdefault(("", n(pname)), {"name": pname, "parent": None})
    return new_funds.setdefault((n(pname), n(cname)), {"name": cname, "parent": parent})


def plan_donations(batch):
    recs = records(batch)
    opts = batch.options or {}
    keep_numbers = opts.get("numbers", "keep" if batch.kind == "qb_sales" else "new") == "keep"
    default_method = opts.get("default_method", "Unspecified")
    funds = list(Fund.objects.select_related("parent"))
    new_funds, groups, errors = {}, {}, []
    idx = Index()
    new_households = {}
    for r in recs:
        rn = r["row"]
        d = to_date(r.get("date"))
        a = to_amount(r.get("amount"))
        if not d:
            errors.append(_("Row %(r)s: date “%(v)s” not understood") % {"r": rn, "v": r.get("date", "")})
            continue
        if a is None and str(r.get("amount") or "").strip():
            errors.append(_("Row %(r)s: amount “%(v)s” is not a number") % {"r": rn, "v": r.get("amount", "")})
            continue
        if not a:
            errors.append(_("Row %(r)s: amount is 0 — skipped") % {"r": rn})
            continue
        if a < 0:
            errors.append(_("Row %(r)s: amount must be more than zero") % {"r": rn})
            continue
        name = re.sub(r"\s+", " ", str(r.get("name") or "")).strip()
        hh = idx.find(name, r.get("phone", ""), str(r.get("email") or "")) if (name or r.get("phone") or r.get("email")) else None
        if hh is None and name:
            hh = new_households.setdefault(ppl.name_key(name), {"name": name, "email": str(r.get("email") or ""),
                                                                "phone": str(r.get("phone") or ""), "address": str(r.get("address") or ""),
                                                                "city": str(r.get("city") or ""), "state": str(r.get("state") or ""),
                                                                "zip": str(r.get("zip") or "")})
        num, series = None, ""
        rc = r.get("receipt")
        rc = str(int(rc)) if isinstance(rc, float) else str(rc or "").strip()
        k = Donation.split_key(rc)
        if k:
            series, num = k
        else:
            m = re.search(r"(\d+)\s*$", rc)
            if m:
                num = int(m.group(1))
        if keep_numbers and not num:
            errors.append(_("Row %(r)s: no receipt number") % {"r": rn})
            continue
        memo = str(r.get("memo") or "").strip()
        method = str(r.get("method") or "").strip()
        method = method or core.guess_method(memo) or default_method
        key = f"n{series}{num}" if num else f"r{rn}"
        g = groups.get(key)
        if not g:
            g = groups[key] = {"num": num, "series": series if keep_numbers else "", "date": d, "household": hh, "name": name, "method": method,
                               "check_no": str(r.get("check_no") or "") or (core.guess_check_no(memo) if "check" in method.lower() else ""),
                               "lines": [], "rows": []}
        fund = resolve_fund(r.get("fund"), funds, new_funds)
        if fund is None:
            fund = next((f for f in funds if f.is_membership is False and not f.parent_id), None)
        g["lines"].append({"fund": fund, "amount": a, "note": memo})
        g["rows"].append(rn)
    glist = sorted(groups.values(), key=lambda g: (g["date"], g["series"], g["num"] or 0))
    done_before = 0
    if keep_numbers:
        existing = {}
        nums = [g["num"] for g in glist]
        for i in range(0, len(nums), 5000):
            for s_, n_, b_ in Donation.objects.filter(number__in=nums[i:i + 5000]).values_list("series", "number", "import_batch_id"):
                existing[(s_, n_)] = b_
        kept = []
        for g in glist:
            k = (g["series"], g["num"])
            if k in existing:
                if existing[k] == batch.pk:
                    done_before += 1          # imported by an earlier part of this same import
                else:
                    errors.append(_("Receipt #%(n)s already exists — skipped") % {"n": f"{g['series']}{g['num']}"})
            else:
                kept.append(g)
        glist = kept
    methods = {}
    for g in glist:
        methods[g["method"]] = methods.get(g["method"], 0) + 1
    total = sum((ln["amount"] for g in glist for ln in g["lines"]), Decimal("0"))
    return {"groups": glist, "errors": errors, "new_funds": list(new_funds.values()), "new_households": new_households,
            "total": total, "methods": methods, "keep_numbers": keep_numbers, "done_before": done_before}


def _fname(f):
    return f.name if isinstance(f, Fund) else f["name"]


def summary(plan):
    return {
        "receipts": len(plan["groups"]), "total": str(plan["total"]), "errors": plan["errors"][:60], "n_errors": len(plan["errors"]),
        "new_funds": [(_fname(f["parent"]) + " › " if f["parent"] else "") + f["name"] for f in plan["new_funds"]],
        "new_households": len(plan["new_households"]),
        "methods": sorted(plan["methods"].items(), key=lambda kv: -kv[1]),
        "sample": [{"num": f"{g['series']}{g['num']}" if g["num"] else "", "date": g["date"].isoformat(),
                    "name": g["household"].name if isinstance(g["household"], Household) else (g["household"]["name"] if isinstance(g["household"], dict) else (Household.objects.get(pk=g["household"]).name if g["household"] else _("Anonymous"))),
                    "funds": ", ".join(_fname(ln["fund"]) for ln in g["lines"]),
                    "method": g["method"], "amount": str(sum(ln["amount"] for ln in g["lines"]))} for g in plan["groups"][:10]],
    }


@transaction.atomic
def commit_donations(batch, user=None, limit=None):
    """Import the planned receipts. With `limit`, only that many are saved per call, so a file with
    tens of thousands of receipts is imported in parts, each one a short request. Returns (saved_now, remaining)."""
    from . import autolists

    plan = plan_donations(batch)
    opts = dict(batch.options or {})
    groups = plan["groups"]
    if not plan["keep_numbers"]:
        groups = groups[opts.get("offset", 0):]
    chunk = groups[:limit] if limit else groups
    remaining = len(groups) - len(chunk)
    # funds: parents first (all of them in the first part; later parts find them)
    made = {}
    for f in sorted(plan["new_funds"], key=lambda f: f["parent"] is not None):
        parent = f["parent"]
        if isinstance(parent, dict):
            parent = made[id(parent)]
        restricted = bool(re.search(r"zakat|zekat|fitr|vitre|fidya|kurban|qurbani", f["name"], re.I))
        member = bool(re.search(r"clanarina|članarina|membership", f["name"], re.I))
        made[id(f)] = Fund.objects.create(name=f["name"][:120], parent=parent, restricted=restricted, is_membership=member,
                                          deductible=not re.search(r"ticket|dinner|tuition|kotizacija", f["name"], re.I))
    # households that this part needs
    hh_made = {}
    for g in chunk:
        info = g["household"]
        if not isinstance(info, dict):
            continue
        k = ppl.name_key(info["name"])
        if k in hh_made:
            continue
        h, persons = ppl.household_from_name(info["name"], external_id=info["name"])
        h.address1, h.city, h.state, h.zip = info["address"], info["city"], info["state"], info["zip"]
        h.save()
        if persons:
            p = persons[0]
            p.phone = ppl.norm_phone(info["phone"])
            p.email = info["email"] if "@" in info["email"] else ""
            p.save()
            ppl.link_contact(p)
        hh_made[k] = h
    # bulk: thousands of receipts in a few queries
    existing = Household.objects.in_bulk([g["household"] for g in chunk if isinstance(g["household"], int)])
    by_user = user if getattr(user, "is_authenticated", False) else None
    numbers = [g["num"] for g in chunk] if plan["keep_numbers"] else core.take_numbers(len(chunk))
    series = [g["series"] for g in chunk] if plan["keep_numbers"] else [""] * len(chunk)
    dons = []
    for g, number, ser in zip(chunk, numbers, series):
        hh = g["household"]
        if isinstance(hh, dict):
            hh = hh_made[ppl.name_key(hh["name"])]
        elif isinstance(hh, int):
            hh = existing[hh]
        dons.append(Donation(series=ser, number=number, date=g["date"], household=hh, donor_name="" if hh else g["name"][:160],
                             method=g["method"][:60], check_no=g["check_no"][:30], source="import", import_batch=batch,
                             created_by=by_user, total=sum((ln["amount"] for ln in g["lines"]), Decimal("0"))))
    Donation.objects.bulk_create(dons, batch_size=1000)
    if any(d.pk is None for d in dons):      # databases that don't return ids
        ids = {(s_, n_): pk for s_, n_, pk in Donation.objects.filter(import_batch=batch).values_list("series", "number", "pk")}
        for d in dons:
            d.pk = ids[(d.series, d.number)]
    all_lines = []
    for don, g in zip(dons, chunk):
        merged = {}
        for ln in g["lines"]:
            f = ln["fund"] if isinstance(ln["fund"], Fund) else made[id(ln["fund"])]
            key = (f.pk, ln["note"])
            if key in merged:
                merged[key].amount += ln["amount"]
            else:
                merged[key] = DonationLine(donation=don, fund=f, amount=ln["amount"], note=ln["note"][:200],
                                           membership_year=g["date"].year if f.is_membership or (f.parent_id and f.parent.is_membership) else None)
        all_lines.extend(merged.values())
    DonationLine.objects.bulk_create(all_lines, batch_size=2000)
    n = len(dons)
    plain = [num for num, ser in zip(numbers, series) if not ser]
    if plan["keep_numbers"] and plain:
        core.bump_counter_past_regular()
    opts["imported"] = opts.get("imported", 0) + n
    opts["imported_total"] = str(Decimal(opts.get("imported_total", "0")) + sum((d.total for d in dons), Decimal("0")))
    opts["new_households"] = opts.get("new_households", 0) + len(hh_made)
    if not plan["keep_numbers"]:
        opts["offset"] = opts.get("offset", 0) + n
    batch.options = opts
    if remaining == 0:
        batch.done = True
        batch.result = dict(summary(plan), imported=opts["imported"], total=opts["imported_total"],
                            new_households=opts["new_households"], receipts=opts["imported"])
        Activity.log(user, "import_donations", batch.file_name, f"{opts['imported']} receipts, {opts['new_households']} new households")
        ppl.reactivate_recent_donors()
        transaction.on_commit(autolists.sync_all)
    batch.save()
    return n, remaining


def batch_on_site(batch):
    """What an import left on the site: receipts, total, first and last date."""
    from django.db.models import Count, Max, Min, Sum

    return Donation.objects.filter(import_batch=batch).aggregate(n=Count("id"), t=Sum("total"), first=Min("date"), last=Max("date"))


def undo_batch(batch, user=None, chunk=2000):
    """Deletes every receipt this import created (and their lines). Logged; receipt numbers are not reused
    by new receipts, but a new import of the file can bring the same numbers back. Returns how many were deleted."""
    from . import autolists

    info = batch_on_site(batch)
    ids = list(Donation.objects.filter(import_batch=batch).values_list("pk", flat=True))
    for i in range(0, len(ids), chunk):
        part = ids[i:i + chunk]
        with transaction.atomic():      # only lines point at receipts, so a plain delete is safe and fast
            q = DonationLine.objects.filter(donation_id__in=part)
            q._raw_delete(q.db)
            q = Donation.objects.filter(pk__in=part)
            q._raw_delete(q.db)
    opts = dict(batch.options or {})
    opts["undone"] = timezone.now().isoformat()
    opts["undone_count"] = len(ids)
    batch.options = opts
    batch.done = True
    batch.save(update_fields=["options", "done"])
    Activity.log(user, "import_undo", batch.file_name[:60],
                 f"{len(ids)} receipts deleted · {info['t'] or 0} · {info['first']} – {info['last']} · import of {batch.created_at:%m/%d/%Y %H:%M}")
    transaction.on_commit(autolists.sync_all)
    return len(ids)


def parse_bill_to(text, name=""):
    lines = [x.strip() for x in re.split(r"\r?\n|;", str(text or "")) if x.strip()]
    out = {}
    if not lines:
        return out
    if len(lines) == 1:
        parts = [x.strip() for x in lines[0].split(",")]
        m = re.match(r"^([A-Za-z]{2})\.?\s+(\d{5}(?:-\d{4})?)$", parts[-1]) if parts else None
        if m and len(parts) >= 3:
            out.update(state=m[1].upper(), zip=m[2], city=parts[-2], address=", ".join(parts[:-2]))
        else:
            out["address"] = lines[0]
        return out
    if not re.search(r"\d", lines[0]) and len(lines) >= 3:
        out["name_line"] = lines.pop(0)
    m = re.match(r"^(.*?),?\s+([A-Za-z]{2})\.?\s+(\d{5}(?:-\d{4})?)$", lines[-1])
    if m:
        out.update(city=m[1].rstrip(",").strip(), state=m[2].upper(), zip=m[3])
        lines.pop()
    out["address"] = lines[0] if lines else ""
    out["address2"] = ", ".join(lines[1:])
    return out


def plan_people(batch):
    recs = records(batch)
    idx = Index()
    create, update, errors = [], [], []
    for r in recs:
        name = re.sub(r"\s+", " ", str(r.get("name") or "")).strip()
        if not name and (r.get("first_name") or r.get("last_name")):
            first = str(r.get("first_name") or "").strip()
            sp = str(r.get("spouse") or "").strip()
            name = (f"{first} i {sp} " if sp else f"{first} ") + str(r.get("last_name") or "").strip()
            name = name.strip()
        if not name:
            errors.append(_("Row %(r)s: no name") % {"r": r["row"]})
            continue
        addr = parse_bill_to(r.get("bill_to")) if r.get("bill_to") else {}
        info = {"name": name, "address": str(r.get("address") or addr.get("address", "")), "address2": str(r.get("address2") or addr.get("address2", "")),
                "city": str(r.get("city") or addr.get("city", "")), "state": str(r.get("state") or addr.get("state", "")).upper(),
                "zip": str(r.get("zip") or addr.get("zip", "")), "phone": ppl.norm_phone(r.get("phone")), "phone2": ppl.norm_phone(r.get("phone2")),
                "email": str(r.get("email") or "").strip(), "email2": str(r.get("email2") or "").strip(), "notes": str(r.get("notes") or "").strip(),
                "receipt_name": addr.get("name_line", "") if re.search(r"\s(and|i|&)\s", addr.get("name_line", "")) else ""}
        found = idx.find(name, info["phone"], info["email"])
        if found:
            update.append((found, info))
        else:
            create.append(info)
            idx.by_key[ppl.name_key(name)] = info
    return {"create": create, "update": update, "errors": errors}


@transaction.atomic
def commit_people(batch, user=None):
    from . import autolists

    plan = plan_people(batch)
    made = upd = 0
    for info in plan["create"]:
        h, persons = ppl.household_from_name(info["name"], external_id=info["name"])
        _fill_household(h, persons, info)
        made += 1
    for hid, info in plan["update"]:
        if isinstance(hid, dict):
            continue
        h = Household.objects.get(pk=hid)
        if _fill_household(h, h.people(), info, only_missing=True):
            upd += 1
    batch.done = True
    batch.result = {"created": made, "updated": upd, "errors": plan["errors"][:60], "n_errors": len(plan["errors"])}
    batch.save()
    Activity.log(user, "import_people", batch.file_name, f"{made} created, {upd} updated")
    transaction.on_commit(autolists.sync_all)
    return made, upd


def _fill_household(h, persons, info, only_missing=False):
    changed = False
    for f_h, f_i in (("address1", "address"), ("address2", "address2"), ("city", "city"), ("state", "state"), ("zip", "zip"), ("notes", "notes")):
        if info.get(f_i) and (not only_missing or not getattr(h, f_h)):
            setattr(h, f_h, info[f_i][:160])
            changed = True
    if info.get("receipt_name") and ppl.name_key(info["receipt_name"]) == ppl.name_key(h.name) and h.name != info["receipt_name"]:
        h.name = info["receipt_name"]
        changed = True
    h.save()
    persons = list(persons)
    head = persons[0] if persons else None
    spouse = persons[1] if len(persons) > 1 else None
    if head is None and (info.get("phone") or info.get("email")):
        head = Person.objects.create(first_name="", last_name=h.name[:80])
        HouseholdMember.objects.create(household=h, person=head, role="head")
    for p, ph, em in ((head, info.get("phone"), info.get("email")), (spouse or head, info.get("phone2"), info.get("email2"))):
        if not p:
            continue
        if ph and ph not in p.phones():
            if not p.phone:
                p.phone = ph
            elif not p.phone2:
                p.phone2 = ph
            changed = True
        if em and "@" in em and em.lower() not in (p.email.lower(), p.email2.lower()):
            if not p.email:
                p.email = em
            elif not p.email2:
                p.email2 = em
            changed = True
        p.save()
        ppl.link_contact(p)
    return changed
