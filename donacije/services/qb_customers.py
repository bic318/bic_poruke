"""
QuickBooks "Customer Contact List" -> households and people.

`clean(rows)` turns the raw QuickBooks export into one tidy record per QuickBooks customer
(plus a list of things to check). The same records can be written to an Excel file
(`to_xlsx`), corrected there by the office, and read back (`read_clean`), so what you
review is exactly what gets imported. `commit(records)` saves them in bulk.

What is cleaned:
- names: "Abaz i Vezirka Beganovic" -> Abaz + Vezirka Beganovic; "Adem Kostjerevac i Haseda Pehlic"
  -> two people with their own last names; organizations and card placeholders get no people.
- address: lines that only repeat the name are dropped; ZIP keeps its leading zero; when the
  street columns are empty, Ship To, then the one-line "Bill to" are used.
- phones: Phone, Alt. Phone, Primary/Alt. Contact and 10-digit numbers typed into Fax.
- emails: "mailto:" and "@@" fixed, lower-case, checked; Cc Email becomes the second email.
- the Fax column holds the member/application number ("066", "TREBA PRISTUPNICA") -> member number.
- card numbers ("Visa 9115", "Credit Card - 2368") are never imported.
"""
import io
import re
from collections import defaultdict

from django.db import transaction

from poruke.services.phones import try_normalize
from poruke.services.text import ascii_fold

from ..models import Activity, Household, HouseholdMember, Person, Relationship

CONJ = re.compile(r"\s*(?:,|\s(?:i|and|&)\s)\s*", re.I)
ORG = re.compile(r"\b(inc|llc|l\.l\.c|ltd|corp|co|company|foundation|community|communit|center|centre|islamic|cultural|church|bank|"
                 r"services|dzemat|džemat|zajednica|logistics|trucking|transport|construction|development|cleaning|law firm|"
                 r"restaurant|market|prodavnica|express|school|association|subsidiary|trailers?|home prep|d[zž]enaz\w*|tevhid\w*|"
                 r"iftar\w*|fond\w*|donacij\w*|razno|misc\w*|gotovina|cash|d[zž]amij\w*|mesd[zž]id\w*)\b", re.I)
CARD = re.compile(r"\b(visa|master ?card|mc|amex|american express|american expres|credit card|card|debit)\b", re.I)
ANON = re.compile(r"^(anonimno|anonymous|anonim|nepoznat\w*|unknown)\b", re.I)
EMAIL_RE = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9.-]+\.[a-z]{2,}$")
STREET_WORD = re.compile(r"\b(apt|unit|suite|ste|po box|box|rd|road|dr|drive|ave|avenue|st|street|ln|lane|ct|court|blvd|way|pl|place|"
                         r"cir|circle|pkwy|hwy|trl|ter|terrace)\b\.?", re.I)
CSZ = re.compile(r"^(?P<city>[A-Za-z .'-]+?)\s*,?\s+(?P<state>[A-Za-z]{2})\.?\s*,?\s*(?P<zip>\d{5}(?:-\d{4})?)$")

# Columns of the cleaned file: key, header (Bosnian / English)
COLUMNS = [
    ("qb_name", "QuickBooks ime / QuickBooks name"),
    ("active", "Aktivan / Active"),
    ("household", "Ime na uplatnici / Name on receipts"),
    ("member_no", "Broj člana / Member no."),
    ("p1_first", "Osoba 1 ime / Person 1 first"),
    ("p1_last", "Osoba 1 prezime / Person 1 last"),
    ("p1_phone", "Osoba 1 telefon / Person 1 phone"),
    ("p1_phone2", "Osoba 1 telefon 2 / Person 1 phone 2"),
    ("p1_email", "Osoba 1 email / Person 1 email"),
    ("p1_email2", "Osoba 1 email 2 / Person 1 email 2"),
    ("p2_first", "Osoba 2 ime / Person 2 first"),
    ("p2_last", "Osoba 2 prezime / Person 2 last"),
    ("p2_role", "Osoba 2 uloga / Person 2 role"),
    ("p2_phone", "Osoba 2 telefon / Person 2 phone"),
    ("p2_email", "Osoba 2 email / Person 2 email"),
    ("others", "Ostali u domaćinstvu / Others in household"),
    ("address1", "Adresa / Address"),
    ("address2", "Adresa 2 / Address 2"),
    ("city", "Grad / City"),
    ("state", "Država / State"),
    ("zip", "ZIP"),
    ("notes", "Bilješke / Notes"),
]
ROLE_WORDS = {"spouse": "supružnik / spouse", "other": "član / member"}


def _s(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _key(s):
    return re.sub(r"[^a-z0-9]", "", ascii_fold(_s(s)).lower())


def _nice(s):
    """'AMELA KENJAR' / 'amela kenjar' -> 'Amela Kenjar'; mixed case is left alone."""
    s = _s(s)
    if s and (s == s.lower() or s == s.upper()) and re.search(r"[A-Za-z]", s):
        def word(w):
            if w.lower() in ("i", "and"):
                return w.lower()
            return "-".join(x[:1].upper() + x[1:].lower() for x in w.split("-"))
        return " ".join(word(w) for w in s.split(" "))
    return s


def _phone(v):
    s = _s(v)
    if not s or CARD.search(s) or "@" in s:
        return ""
    if len(re.sub(r"\D", "", s)) < 10:
        return ""
    p, _err = try_normalize(s)
    return p or ""


def _email(v):
    s = _s(v).lower().replace("mailto:", "").replace(" ", "")
    s = re.sub(r"@+", "@", s).strip(".,;")
    if s.count("@") > 1:      # "a@gmail.coma@gmail.com"
        m = re.match(r"^[^@]+@[^@]+?\.(?:com|net|org|edu|gov|us|info|biz|me|ba|de|co)(?=[^.a-z]|[a-z0-9._%+'-]+@|$)", s)
        if m:
            s = m.group(0)
    return s


def find_header(rows):
    for i, r in enumerate(rows[:15]):
        keys = {_key(c) for c in r}
        if {"customer", "billto", "street1"} <= keys:
            return i
    return None


def find_clean_header(rows):
    want = _key(COLUMNS[0][1])
    for i, r in enumerate(rows[:10]):
        if any(_key(c) == want for c in r):
            return i
    return None


def split_people(customer, first_col, last_col):
    """[(first, last)] for a QuickBooks customer name; [] for organizations, cards and anonymous."""
    s = _s(customer)
    if not s or ANON.match(s) or re.search(r"\d", s) or "@" in s or ORG.search(s) or CARD.search(s):
        return []
    s = re.sub(r"\(.*?\)", "", s).strip()
    s = re.sub(r"\s*-\s*", "-", s)
    segs = [x for x in CONJ.split(s) if x and x.strip(" -")]
    F, L = _s(first_col), re.sub(r"\s*-\s*", "-", _s(last_col))
    if L and (CONJ.search(L) or re.search(r"\d", L)):
        L = ""
    if len(segs) <= 1:
        toks = s.split(" ")
        if F and L and _key(f"{F} {L}") == _key(s) and not CONJ.search(F):
            return [(_nice(F), _nice(L))]
        if len(toks) == 1:
            return [(_nice(toks[0]), _nice(L))] if L and _key(L) != _key(toks[0]) else [(_nice(toks[0]), "")]
        if L and _key(toks[0]) == _key(L):          # "Brkic Ibrahim"
            return [(_nice(" ".join(toks[1:])), _nice(toks[0]))]
        if L and _key(s).endswith(_key(L)) and len(L.split()) > 1:
            return [(_nice(s[: len(s) - len(L)].strip()), _nice(L))]
        return [(_nice(" ".join(toks[:-1])), _nice(toks[-1]))]
    # several names: the last segment carries the shared last name
    last_seg = segs[-1].split(" ")
    shared = ""
    if L and len(L.split()) == 1 and len(last_seg) >= 2 and _key(last_seg[-1]).endswith(_key(L)):
        shared = last_seg[-1]                  # "Mehmedovic-Halilovic" when QuickBooks says "Halilovic"
        last_first = " ".join(last_seg[:-1])
    elif L and _key(segs[-1]).endswith(_key(L)) and _key(segs[-1]) != _key(L):
        shared = L
        last_first = segs[-1][: len(segs[-1]) - len(L)].strip() if segs[-1].lower().endswith(L.lower()) else " ".join(last_seg[:-len(L.split())])
    elif len(last_seg) >= 2:
        shared = last_seg[-1]
        last_first = " ".join(last_seg[:-1])
    else:
        last_first = segs[-1]
        shared = L
    out = []
    first_toks = segs[0].split(" ")
    if L and len(first_toks) >= 2 and _key(first_toks[0]) == _key(L):     # "Brkic Ibrahim i Mensura"
        segs[0] = " ".join(first_toks[1:])
        shared = shared or L
        if _key(shared) != _key(L):
            last_first, shared = segs[-1], L
    for seg in segs[:-1]:
        toks = seg.split(" ")
        if len(toks) >= 2 and not (shared and _key(toks[-1]) == _key(shared)):
            out.append((" ".join(toks[:-1]), toks[-1]))   # "Adem Kostjerevac i Haseda Pehlic"
        else:
            out.append((seg if len(toks) < 2 else " ".join(toks[:-1]), shared))
    out.append((last_first, shared))
    if not shared and len(out) >= 2 and out[0][1]:
        out = [(f, la or out[0][1]) for f, la in out]
    return [(_nice(f), _nice(la)) for f, la in out if f]


def _address(d, names):
    """Returns (address1, address2, city, state, zip, source)."""
    name_keys = {k for k in names if k}

    def lines(prefix):
        out = []
        for n in ("Street1", "Street2", "Street3", "Street4"):
            v = _s(d.get(f"{prefix}{n}")).strip(" ,")
            if not v:
                continue
            k = _key(v)
            if k in name_keys or (not re.search(r"\d", v) and not STREET_WORD.search(v) and len(v.split()) <= 6):
                continue
            out.append(v)
        return out

    def csz(prefix):
        city = _s(d.get(f"{prefix}City")).strip(" ,.")
        state = _s(d.get(f"{prefix}State")).strip(" ,.").upper()
        z = d.get(f"{prefix}Zip")
        z = f"{int(z):05d}" if isinstance(z, (int, float)) and z else _s(z)
        return city, state[:20], z[:12]

    for prefix, src in (("", "bill"), ("Ship To ", "ship")):
        ls = lines(prefix)
        city, state, z = csz(prefix)
        if ls and not city:
            m = CSZ.match(ls[-1])
            if m and len(ls) > 1:
                ls.pop()
                city, state, z = m["city"].strip(), m["state"].upper(), m["zip"]
        if not ls and re.search(r"\d", city):        # street typed into City
            ls, city = [city], ""
        if ls:
            return ls[0], ", ".join(ls[1:]), _nice(city) if city.isupper() or city.islower() else city, state, z, src
        if city and src == "bill":
            return "", "", city, state, z, src
    # one-line Bill to: "Name 123 Main St St Louis, MO 63123"
    bill = _s(d.get("Bill to"))
    rest = bill
    cust = _s(d.get("Customer"))
    if cust and rest.lower().startswith(cust.lower()):
        rest = rest[len(cust):].strip(" ,")
    if re.search(r"\d", rest):
        m = re.search(r",?\s*([A-Za-z]{2})\.?\s*,?\s*(\d{5}(?:-\d{4})?)\s*$", rest)
        state = z = city = ""
        if m:
            state, z = m.group(1).upper(), m.group(2)
            rest = rest[: m.start()].strip(" ,")
            stl = re.search(r"\s((?:st\.?|saint)\s*louis)$", rest, re.I)
            if stl:
                rest, city = rest[: stl.start()].strip(" ,"), stl.group(1)
            elif "," in rest:
                rest, city = [x.strip() for x in rest.rsplit(",", 1)]
        else:
            m = re.search(r"\s(\d{5})\s*$", rest)
            if m:
                z = m.group(1)
                rest = rest[: m.start()].strip(" ,")
        return rest, "", city, state, z, "billto"
    return "", "", "", "", "", ""


def clean(rows):
    """Raw QuickBooks rows -> (records, issues). issues: [(qb_name, problem, detail)]."""
    hi = find_header(rows)
    head = [_s(c) for c in rows[hi]]
    recs, issues = [], []
    seen = {}
    for r in rows[hi + 1:]:
        d = dict(zip(head, list(r) + [None] * (len(head) - len(r))))
        qb = _s(d.get("Customer"))
        if not qb:
            continue
        dup = seen.get(qb.lower())
        active = _s(d.get("Active")).lower() != "no"
        company = _s(d.get("Company"))
        F, L = _s(d.get("First Name")), _s(d.get("Last Name"))
        people = split_people(qb, F, L)
        is_card = bool(CARD.search(qb) and re.search(r"\d", qb))
        is_org = not people and not is_card and not ANON.match(qb) and bool(ORG.search(qb) or company)
        if is_org and F and L and not CONJ.search(F) and _key(F) not in _key(qb) and not re.search(r"\d", f"{F}{L}"):
            people = [(_nice(F), _nice(L))]           # contact person of a business
        rec = {k: "" for k, _h in COLUMNS}
        rec.update(qb_name=qb, active="Da / Yes" if active else "Ne / No", household=qb)
        if people:
            rec["p1_first"], rec["p1_last"] = people[0]
        if len(people) >= 2:
            rec["p2_first"], rec["p2_last"] = people[1]
            rec["p2_role"] = ROLE_WORDS["spouse"] if len(people) == 2 else ROLE_WORDS["other"]
        if len(people) > 2:
            rec["others"] = "; ".join(f"{f} {la}".strip() for f, la in people[2:])
            issues.append((qb, "Više od 2 imena / More than 2 names", "uloge provjeriti / check roles"))
        # phones
        phones, notes = [], []
        for col in ("Phone", "Alt. Phone", "Primary Contact", "Alt. Contact", "Fax"):
            raw = d.get(col)
            s = _s(raw)
            if not s:
                continue
            p = _phone(raw)
            if p:
                if p not in phones:
                    phones.append(p)
                if col == "Fax":
                    issues.append((qb, "Telefon u koloni Fax / Phone in Fax column", s))
            elif col in ("Phone", "Alt. Phone") and not CARD.search(s):
                issues.append((qb, "Neispravan telefon / Bad phone", s))
        # emails
        emails = []
        for col in ("Email", "Cc Email", "Alt. Contact"):
            s = _s(d.get(col))
            if not s or ("@" not in s and col != "Email"):
                continue
            for part in re.split(r"[;,/ ]+(?=\S+@)", s):
                e = _email(part)
                if not e:
                    continue
                if EMAIL_RE.match(e):
                    if e not in emails:
                        emails.append(e)
                    if e != part.strip().lower():
                        issues.append((qb, "Email ispravljen / Email fixed", f"{part.strip()} → {e}"))
                elif CARD.search(part):
                    issues.append((qb, "Broj kartice preskočen / Card number not imported", ""))
                else:
                    issues.append((qb, "Neispravan email / Bad email", part.strip()))
        # member number from Fax
        fax = d.get("Fax")
        if fax not in (None, "") and not _phone(fax):
            rec["member_no"] = f"{int(fax):03d}" if isinstance(fax, (int, float)) else _s(fax)
        # others: text in contact columns, child, note
        for col in ("Primary Contact", "Alt. Contact"):
            s = _s(d.get(col))
            if s and not _phone(s) and "@" not in s and not CARD.search(s) and not re.fullmatch(r"[\d\s()+.-]+", s):
                notes.append(f"{col}: {s}")
        if _s(d.get("Dijete")):
            notes.append(f"Dijete / child: {_s(d.get('Dijete'))}")
        if _s(d.get("Note")):
            notes.append(_s(d.get("Note")))
        if company and _key(company) != _key(qb):
            notes.append(f"Firma / company: {company}")
        # assign phones and emails to people
        p2 = bool(rec["p2_first"])
        if phones:
            rec["p1_phone"] = phones[0]
        rest = phones[1:]
        if p2 and rest:
            rec["p2_phone"] = rest.pop(0)
        if rest:
            rec["p1_phone2"] = rest.pop(0)
        if emails:
            rec["p1_email"] = emails[0]
        rest = emails[1:]
        if p2 and rest:
            rec["p2_email"] = rest.pop(0)
        if rest:
            rec["p1_email2"] = rest.pop(0)
        if not people and (phones or emails):
            if is_org:
                notes.append("Kontakt firme / company contact: " + ", ".join(phones + emails))
        # address
        keys = {_key(qb), _key(company), _key(f"{F} {L}")} | {_key(f"{f} {la}") for f, la in people}
        a1, a2, city, state, z, src = _address(d, keys)
        rec.update(address1=a1, address2=a2, city=city, state=state, zip=z)
        if src == "billto":
            issues.append((qb, "Adresa iz „Bill to“ – provjeriti / Address from one-line Bill to – check", a1))
        if a1 and not (city and state and z) and active:
            issues.append((qb, "Nepotpuna adresa / Incomplete address", " ".join(x for x in (a1, city, state, z) if x)))
        if state and state != "MO" and active:
            issues.append((qb, "Van Missourija / Outside Missouri", f"{city} {state}"))
        rec["notes"] = "\n".join(notes)
        if not people and not is_org:
            rec.update(address1="", address2="", city="", state="", zip="")
        if rec["household"] and people and (qb == qb.lower() or qb == qb.upper()):
            rec["household"] = _nice(qb)
        if any(len(f.split()) > 2 for f, _la in people) or any(len(la.split()) > 2 for _f, la in people):
            issues.append((qb, "Provjeriti imena / Check names", "; ".join(f"{f} | {la}" for f, la in people)))
        if dup is not None:
            for k, v in rec.items():
                if v and not dup.get(k):
                    dup[k] = v
            if not active:
                pass
            elif dup["active"].startswith("Ne"):
                dup["active"] = rec["active"]
            issues.append((qb, "Isto ime dva puta – spojeno / Same name twice – merged", ""))
            continue
        seen[qb.lower()] = rec
        if is_card:
            issues.append((qb, "Kartica, ne osoba / Card, not a person", "uvozi se da uplate imaju gdje / imported so its donations have a home"))
        elif not people and not is_org and not ANON.match(qb):
            issues.append((qb, "Ime nije razdvojeno na osobe / Name not split into people", f"First: {F} · Last: {L}"))
        if any(CARD.search(_s(d.get(c))) and re.search(r"\d{4}", _s(d.get(c))) for c in ("Alt. Contact", "Cc Email", "Primary Contact")):
            issues.append((qb, "Broj kartice preskočen / Card number not imported", ""))
        if active and people and not (phones or emails or a1):
            issues.append((qb, "Nema kontakta / No contact details", ""))
        recs.append(rec)
    # same phone or email on different customers
    by = defaultdict(list)
    for rec in recs:
        for k in ("p1_phone", "p1_phone2", "p2_phone", "p1_email", "p1_email2", "p2_email"):
            if rec[k]:
                by[rec[k]].append(rec["qb_name"])
    for val, names in by.items():
        names = sorted(set(names))
        if len(names) > 1:
            issues.append((names[0], "Isti telefon/email kod više imena / Same phone or email on several names", f"{val}: " + " | ".join(names)))
    return recs, issues


def read_clean(rows):
    """Read back the cleaned file (possibly corrected by hand)."""
    hi = find_clean_header(rows)
    head = [_key(c) for c in rows[hi]]
    keymap = {_key(h): k for k, h in COLUMNS}
    recs = []
    for r in rows[hi + 1:]:
        rec = {k: "" for k, _h in COLUMNS}
        for h, v in zip(head, r):
            if h in keymap:
                k = keymap[h]
                if k == "zip" and isinstance(v, (int, float)) and v:
                    rec[k] = f"{int(v):05d}"
                elif k.endswith("phone") or k.endswith("phone2"):
                    rec[k] = _phone(v) or _s(v)
                elif "email" in k:
                    rec[k] = _email(v)
                else:
                    rec[k] = _s(v) if k != "notes" else str(v or "").strip()
        if rec["qb_name"] or rec["household"]:
            recs.append(rec)
    return recs


def to_xlsx(recs, issues):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Za uvoz"
    ws.append([h for _k, h in COLUMNS])
    hdr = PatternFill("solid", fgColor="0B3D2A")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = hdr
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[1].height = 32
    from poruke.services.phones import display

    for rec in recs:
        row = []
        for k, _h in COLUMNS:
            v = rec.get(k, "")
            if ("phone" in k) and v.startswith("+1"):
                v = display(v)
            row.append(v)
        ws.append(row)
    widths = {"qb_name": 30, "household": 30, "notes": 40, "address1": 28, "p1_email": 28, "p2_email": 26, "p1_email2": 24, "others": 26}
    for i, (k, _h) in enumerate(COLUMNS, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(k, 15)
        if k == "zip" or "phone" in k or k == "member_no":
            for cell in ws[get_column_letter(i)][1:]:
                cell.number_format = "@"
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    inactive = PatternFill("solid", fgColor="EEEEEE")
    for row in ws.iter_rows(min_row=2):
        if str(row[1].value).startswith("Ne"):
            for c in row:
                c.fill = inactive

    ws2 = wb.create_sheet("Provjeriti")
    ws2.append(["QuickBooks ime / name", "Šta / What", "Detalji / Details"])
    for c in ws2[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = hdr
    for qb, what, det in sorted(issues, key=lambda x: (x[1], x[0].lower())):
        ws2.append([qb, what, det])
    for col, w in (("A", 34), ("B", 52), ("C", 70)):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = ws2.dimensions

    ws3 = wb.create_sheet("Sažetak")
    st = stats(recs)
    cnt = defaultdict(int)
    for _qb, what, _d in issues:
        cnt[what] += 1
    lines = [("Kupaca u QuickBooksu / customers", st["households"]), ("Aktivnih / active", st["active"]),
             ("Neaktivnih (uvoze se kao zatvorena) / inactive (imported as closed)", st["inactive"]),
             ("Osoba / people", st["people"]), ("S telefonom / with phone", st["with_phone"]),
             ("S emailom / with email", st["with_email"]), ("S adresom / with address", st["with_address"]),
             ("S brojem člana / with member no.", st["with_member_no"]), ("", "")]
    lines += [(what, n) for what, n in sorted(cnt.items(), key=lambda kv: -kv[1])]
    ws3.append(["", ""])
    for a, b in lines:
        ws3.append([a, b])
    ws3.column_dimensions["A"].width = 70
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def stats(recs):
    return {
        "households": len(recs),
        "active": sum(1 for r in recs if not r["active"].lower().startswith("n")),
        "inactive": sum(1 for r in recs if r["active"].lower().startswith("n")),
        "people": sum(bool(r["p1_first"]) + bool(r["p2_first"]) + len([x for x in r["others"].split(";") if x.strip()]) for r in recs),
        "with_phone": sum(1 for r in recs if r["p1_phone"] or r["p2_phone"] or r["p1_phone2"]),
        "with_email": sum(1 for r in recs if r["p1_email"] or r["p2_email"]),
        "with_address": sum(1 for r in recs if r["address1"]),
        "with_member_no": sum(1 for r in recs if r["member_no"]),
    }


def _norm_phone_field(v):
    if not v:
        return ""
    if v.startswith("+1"):
        return v
    return _phone(v)


@transaction.atomic
def commit(recs, user=None):
    """Create households and people in bulk. Existing households (same QuickBooks name) only get
    missing details filled in. Returns (created, updated)."""
    from . import autolists

    existing = {}
    for h in Household.objects.all():
        for k in (h.external_id.lower(), h.name.lower()):
            if k:
                existing.setdefault(k, h)
    new_h, plan, updated = [], [], 0
    for rec in recs:
        qb = rec["qb_name"] or rec["household"]
        h = existing.get(qb.lower()) or existing.get((rec["household"] or "").lower())
        fields = {"address1": rec["address1"][:160], "address2": rec["address2"][:160], "city": rec["city"][:80],
                  "state": rec["state"][:20], "zip": rec["zip"][:12], "member_no": rec["member_no"][:40], "notes": rec["notes"]}
        if h:
            if h.locked:            # read-only household (e.g. a donor who passed away): the import leaves it as it is
                continue
            changed = False
            for f, v in fields.items():
                if v and not getattr(h, f):
                    setattr(h, f, v)
                    changed = True
            if not h.external_id:
                h.external_id = qb[:160]
                changed = True
            if changed:
                h.save()
                updated += 1
            continue
        active = not rec["active"].lower().startswith("n")
        emails = [rec["p1_email"], rec["p2_email"], rec["p1_email2"]]
        h = Household(name=(rec["household"] or qb)[:160], external_id=qb[:160], is_active=active,
                      closed_reason="" if active else "Neaktivan u QuickBooksu / inactive in QuickBooks",
                      delivery=Household.Delivery.EMAIL if any(emails) else (Household.Delivery.MAIL if rec["address1"] else Household.Delivery.HAND),
                      **fields)
        h.name_key = ascii_fold(h.sort_name).lower()
        new_h.append(h)
        existing[qb.lower()] = h
        plan.append((h, rec))
    Household.objects.bulk_create(new_h, batch_size=500)

    persons, links = [], []
    for h, rec in plan:
        group = []
        if rec["p1_first"] or rec["p1_last"]:
            group.append((Person(first_name=rec["p1_first"][:80], last_name=rec["p1_last"][:80], phone=_norm_phone_field(rec["p1_phone"]),
                                 phone2=_norm_phone_field(rec["p1_phone2"]), email=rec["p1_email"][:254], email2=rec["p1_email2"][:254]), "head"))
        if rec["p2_first"] or rec["p2_last"]:
            r2 = rec["p2_role"].lower()
            role = "other" if any(w in r2 for w in ("član", "clan", "member", "other", "ostal")) else "spouse"
            group.append((Person(first_name=rec["p2_first"][:80], last_name=rec["p2_last"][:80], phone=_norm_phone_field(rec["p2_phone"]),
                                 email=rec["p2_email"][:254]), role))
        for name in [x.strip() for x in rec["others"].split(";") if x.strip()]:
            parts = name.rsplit(" ", 1)
            group.append((Person(first_name=parts[0][:80], last_name=(parts[1] if len(parts) > 1 else "")[:80]), "other"))
        for p, role in group:
            p.name_key = ascii_fold(f"{p.last_name} {p.first_name}").lower().strip()
            persons.append(p)
            links.append((h, p, role))
    Person.objects.bulk_create(persons, batch_size=500)
    HouseholdMember.objects.bulk_create(
        [HouseholdMember(household=h, person=p, role=role, role_order=HouseholdMember.ROLE_ORDER.get(role, 6)) for h, p, role in links],
        batch_size=500)
    heads = {h.pk: p for h, p, role in links if role == "head"}
    Relationship.objects.bulk_create([Relationship(from_person=heads[h.pk], to_person=p, kind=Relationship.Kind.SPOUSE)
                                      for h, p, role in links if role == "spouse" and h.pk in heads], batch_size=500)
    # link to Poruke contacts by phone
    from poruke.models import Contact

    by_phone = dict(Contact.objects.values_list("phone", "pk"))
    to_link = []
    for p in persons:
        cid = by_phone.get(p.phone) or by_phone.get(p.phone2)
        if cid:
            p.contact_id = cid
            to_link.append(p)
    Person.objects.bulk_update(to_link, ["contact"], batch_size=500)
    Activity.log(user, "import_people", "QuickBooks", f"{len(new_h)} created, {updated} updated")
    transaction.on_commit(autolists.sync_all)
    return len(new_h), updated
