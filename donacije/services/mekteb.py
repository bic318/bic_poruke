"""Families from BIC Mekteb (mekteb.bicstl.com → Učenici → Izvoz u Excel).

The Mekteb export has one row per student: Ime, Prezime, Datum rođenja, Spol, Grupa, Adresa,
Zdravstvene napomene, Napomene, then "Roditelj 1 ime / prezime / srodstvo / telefon / email" and
the same for Roditelj 2. Health notes, notes and the group are never read.

Students who share a parent (same phone or email) form one family. A family is matched to a
household by a parent's phone, then email, then the parent's name (name-only matches must be
confirmed). The plan is a list of changes the administrator ticks before anything is saved.
"""
import datetime as dt
import re
import unicodedata
from collections import Counter

from django.db import transaction
from django.utils import timezone

from ..models import Activity, Household, HouseholdMember, Person
from . import imports
from . import people as ppl


def _key(text):
    t = str(text or "").replace("đ", "dj").replace("Đ", "Dj")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return "".join(ch for ch in t if ch.isalnum())


def _fold(text):
    return _key(text)


COLS = {"ime": "first", "prezime": "last", "datumrodjenja": "dob", "spolmz": "gender", "spol": "gender", "adresa": "address"}
for _i in range(1, 5):
    COLS.update({f"roditelj{_i}ime": f"g{_i}_first", f"roditelj{_i}prezime": f"g{_i}_last",
                 f"roditelj{_i}srodstvo": f"g{_i}_rel", f"roditelj{_i}telefon": f"g{_i}_phone", f"roditelj{_i}email": f"g{_i}_email"})

RELATION_ROLE = {"djednana": "grandparent", "djed": "grandparent", "nana": "grandparent", "grandparent": "grandparent",
                 "staratelj": "relative", "guardian": "relative", "ostalo": "relative", "other": "relative"}


def header_index(rows):
    """Row index and {field: column} of a Mekteb student export, or (None, None)."""
    for i, r in enumerate(rows[:10]):
        keys = [_key(c) for c in r]
        if "ime" in keys and "prezime" in keys and "roditelj1telefon" in keys:
            return i, {COLS[k]: j for j, k in enumerate(keys) if k in COLS}
    return None, None


def is_mekteb(rows):
    return header_index(rows)[0] is not None


def _date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    m = re.match(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\.?\s*$", str(v or ""))
    if m:
        try:
            return dt.date(int(m[3]), int(m[2]), int(m[1]))
        except ValueError:
            return None
    return imports.to_date(v)


def students(rows):
    hi, cols = header_index(rows)
    if hi is None:
        return []
    out = []
    for n, r in enumerate(rows[hi + 1:], start=hi + 2):
        def g(f):
            j = cols.get(f)
            return str(r[j]).strip() if j is not None and j < len(r) and r[j] not in (None, "") else ""
        first, last = g("first"), g("last")
        if not (first or last):
            continue
        guardians = []
        for i in range(1, 5):
            gf, gl, ph, em = g(f"g{i}_first"), g(f"g{i}_last"), ppl.norm_phone(g(f"g{i}_phone")), g(f"g{i}_email").lower()
            if gf or gl or ph or em:
                guardians.append({"first": gf, "last": gl or last, "rel": _key(g(f"g{i}_rel")), "phone": ph, "email": em})
        j = cols.get("dob")
        gender = {"m": "m", "z": "f", "f": "f"}.get(_key(g("gender"))[:1], "")
        out.append({"row": n, "first": first, "last": last, "dob": _date(r[j]) if j is not None and j < len(r) else None,
                    "gender": gender, "address": g("address"), "guardians": guardians})
    return out


def families(studs):
    """Students sharing a parent phone or email (siblings) become one family."""
    parent = list(range(len(studs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    seen = {}
    for i, s in enumerate(studs):
        for g in s["guardians"]:
            for k in (g["phone"] and "p" + g["phone"], g["email"] and "e" + g["email"]):
                if k:
                    if k in seen:
                        parent[find(i)] = find(seen[k])
                    else:
                        seen[k] = i
    groups = {}
    for i, s in enumerate(studs):
        groups.setdefault(find(i), []).append(s)
    out = []
    for kids in groups.values():
        gs = []
        for s in kids:
            for g in s["guardians"]:
                same = next((x for x in gs if (g["phone"] and g["phone"] == x["phone"]) or (g["email"] and g["email"] == x["email"])
                             or (_fold(g["first"]) and _fold(g["first"]) == _fold(x["first"]) and _fold(g["last"]) == _fold(x["last"]))), None)
                if same:
                    for f in ("phone", "email", "first", "last", "rel"):
                        same[f] = same[f] or g[f]
                else:
                    gs.append(dict(g))
        addr = Counter(s["address"] for s in kids if s["address"]).most_common(1)
        out.append({"kids": kids, "guardians": gs, "address": addr[0][0] if addr else ""})
    out.sort(key=lambda f: (_fold(f["kids"][0]["last"]), _fold(f["kids"][0]["first"])))
    return out


class _Lookup:
    def __init__(self):
        self.phone, self.email, self.name = {}, {}, {}
        for m in (HouseholdMember.objects.filter(end_date__isnull=True, household__merged_into__isnull=True,
                                                 household__is_active=True).select_related("person")):
            p = m.person
            for ph in p.phones():
                self.phone.setdefault(ph, set()).add(m.household_id)
            for e in (p.email, p.email2):
                if e:
                    self.email.setdefault(e.lower(), set()).add(m.household_id)
            k = ppl.name_key(f"{p.first_name} {p.last_name}")
            if k:
                self.name.setdefault(k, set()).add(m.household_id)

    def match(self, fam):
        hits = Counter()
        how = {}
        for g in fam["guardians"]:
            for hid in self.phone.get(g["phone"], ()) if g["phone"] else ():
                hits[hid] += 2
                how.setdefault(hid, "phone")
            for hid in self.email.get(g["email"], ()) if g["email"] else ():
                hits[hid] += 2
                how.setdefault(hid, "email")
        if not hits:
            for g in fam["guardians"]:
                for hid in self.name.get(ppl.name_key(f"{g['first']} {g['last']}"), ()):
                    hits[hid] += 1
                    how.setdefault(hid, "name")
        if not hits:
            return None, None, False
        (hid, top), *rest = hits.most_common()
        unsure = how[hid] == "name" or (rest and rest[0][1] == top)
        return hid, how[hid], unsure


def _addr_parts(text):
    p = imports.parse_bill_to(text)
    return {"address1": p.get("address", "")[:120], "address2": p.get("address2", "")[:120], "city": p.get("city", "")[:60],
            "state": p.get("state", "")[:20], "zip": p.get("zip", "")[:12]}


def _addr_str(h):
    return ", ".join(x for x in (h.address1, h.address2, h.city, f"{h.state} {h.zip}".strip()) if x)


def _same_child(p, kid):
    if _fold(p.first_name) != _fold(kid["first"]):
        return False
    return _fold(p.last_name) == _fold(kid["last"]) or (p.birth_date and p.birth_date == kid["dob"])


def _find_guardian(people_, g):
    for p in people_:
        if g["phone"] and g["phone"] in p.phones():
            return p
        if g["email"] and g["email"] in (p.email.lower(), p.email2.lower()):
            return p
    for p in people_:
        if _fold(p.first_name) and _fold(p.first_name) == _fold(g["first"]) and _fold(p.last_name) == _fold(g["last"]):
            return p
    return None


def plan(rows):
    """Families with their match and the proposed changes. Each change: {id, kind, text, old, new, on}."""
    look = _Lookup()
    fams = families(students(rows))
    hh = {h.pk: h for h in Household.objects.filter(pk__in={look.match(f)[0] for f in fams} - {None})}
    out = []
    for fi, fam in enumerate(fams):
        hid, how, unsure = look.match(fam)
        h = hh.get(hid)
        changes = []
        fam.update(h=h, how=how, unsure=unsure, changes=changes, idx=fi)
        out.append(fam)
        if not h:
            changes.append({"id": f"{fi}:new", "kind": "new", "on": False, "new": _new_name(fam)})
            continue
        members = list(h.current_members())
        people_ = [m.person for m in members]
        roles = {m.role for m in members}
        on = not unsure
        for gi, g in enumerate(fam["guardians"]):
            p = _find_guardian(people_, g)
            label = f"{g['first']} {g['last']}".strip()
            if not p:
                role = RELATION_ROLE.get(g["rel"]) or ("head" if "head" not in roles else "spouse" if "spouse" not in roles else "relative")
                roles.add(role)
                changes.append({"id": f"{fi}:g{gi}:add", "kind": "add_parent", "on": on, "who": label, "role": role,
                                "new": " · ".join(x for x in (g["phone"] and ppl_phone(g["phone"]), g["email"]) if x)})
                continue
            if g["phone"] and g["phone"] not in p.phones():
                changes.append({"id": f"{fi}:g{gi}:phone", "kind": "phone", "on": on, "who": p.display_name,
                                "old": ppl_phone(p.phone) if p.phone else "", "new": ppl_phone(g["phone"])})
            if g["email"] and g["email"] not in (p.email.lower(), p.email2.lower()):
                changes.append({"id": f"{fi}:g{gi}:email", "kind": "email", "on": on, "who": p.display_name, "old": p.email, "new": g["email"]})
        for ki, kid in enumerate(fam["kids"]):
            p = next((x for x in people_ if _same_child(x, kid)), None)
            name = f"{kid['first']} {kid['last']}"
            if not p:
                changes.append({"id": f"{fi}:k{ki}:add", "kind": "add_child", "on": on, "who": name,
                                "new": kid["dob"].strftime("%m/%d/%Y") if kid["dob"] else ""})
            elif kid["dob"] and p.birth_date != kid["dob"]:
                changes.append({"id": f"{fi}:k{ki}:dob", "kind": "dob", "on": on, "who": p.display_name,
                                "old": p.birth_date.strftime("%m/%d/%Y") if p.birth_date else "", "new": kid["dob"].strftime("%m/%d/%Y")})
        if fam["address"]:
            new = _addr_parts(fam["address"])
            old = _addr_str(h)
            if _fold(new["address1"]) != _fold(h.address1) or (new["zip"] and new["zip"][:5] != (h.zip or "")[:5]):
                changes.append({"id": f"{fi}:addr", "kind": "address", "on": on, "old": old, "new": fam["address"]})
    return out


def ppl_phone(e164):
    from poruke.services.phones import display

    try:
        return display(e164)
    except Exception:
        return e164


def _new_name(fam):
    gs = [g for g in fam["guardians"] if g["first"]][:2]
    if not gs:
        return f"{fam['kids'][0]['last']} ({fam['kids'][0]['first']})"
    if len(gs) == 2 and _fold(gs[0]["last"]) == _fold(gs[1]["last"]):
        return f"{gs[0]['first']} i {gs[1]['first']} {gs[0]['last']}"
    return " i ".join(f"{g['first']} {g['last']}" for g in gs)


def summary(fams):
    c = Counter()
    for f in fams:
        c["families"] += 1
        c["matched" if f["h"] and not f["unsure"] else "check" if f["h"] else "unmatched"] += 1
        c["kids"] += len(f["kids"])
        for ch in f["changes"]:
            c[ch["kind"]] += 1
    return c


def _add_person(h, first, last, role, today, **fields):
    p = Person.objects.create(first_name=first[:80], last_name=last[:80], **fields)
    HouseholdMember.objects.create(household=h, person=p, role=role, start_date=today)
    ppl.link_family(h, p, role)
    ppl.link_contact(p)
    return p


@transaction.atomic
def apply(rows, chosen, user=None):
    """Applies the ticked changes (ids from plan). Returns a Counter of what was done."""
    chosen = set(chosen)
    today = timezone.localdate()
    done = Counter()
    for fam in plan(rows):
        mine = [c for c in fam["changes"] if c["id"] in chosen]
        if not mine:
            continue
        h = fam["h"]
        if mine[0]["kind"] == "new":
            parts = _addr_parts(fam["address"]) if fam["address"] else {}
            h = Household.objects.create(name=_new_name(fam)[:200], **{k: v for k, v in parts.items() if v})
            roles = []
            for g in fam["guardians"]:
                role = RELATION_ROLE.get(g["rel"]) or ("head" if "head" not in roles else "spouse" if "spouse" not in roles else "relative")
                roles.append(role)
                _add_person(h, g["first"], g["last"], role, today, phone=g["phone"], email=g["email"][:254])
            for kid in fam["kids"]:
                _add_person(h, kid["first"], kid["last"], "child", today, birth_date=kid["dob"], gender=kid["gender"])
            Activity.log(user, "mekteb_new_household", h.code, h.name)
            done["new"] += 1
            done["add_child"] += len(fam["kids"])
            continue
        if h.locked:                # read-only household: no changes from the Mekteb list
            continue
        people_ = list(h.people())
        for c in mine:
            kind = c["kind"]
            if kind == "add_parent":
                g = fam["guardians"][int(c["id"].split(":g")[1].split(":")[0])]
                people_.append(_add_person(h, g["first"], g["last"], c["role"], today, phone=g["phone"], email=g["email"][:254]))
            elif kind in ("phone", "email"):
                g = fam["guardians"][int(c["id"].split(":g")[1].split(":")[0])]
                p = _find_guardian(people_, g) or next((x for x in people_ if x.display_name == c["who"]), None)
                if not p:
                    continue
                if kind == "phone":
                    if p.phone and not p.phone2:
                        p.phone2 = p.phone          # keep the old number as the second phone
                    p.phone = g["phone"]
                    p.save(update_fields=["phone", "phone2"])
                    ppl.link_contact(p)
                else:
                    if p.email and not p.email2:
                        p.email2 = p.email
                    p.email = g["email"][:254]
                    p.save(update_fields=["email", "email2"])
            elif kind == "add_child":
                kid = fam["kids"][int(c["id"].split(":k")[1].split(":")[0])]
                people_.append(_add_person(h, kid["first"], kid["last"], "child", today, birth_date=kid["dob"], gender=kid["gender"]))
            elif kind == "dob":
                kid = fam["kids"][int(c["id"].split(":k")[1].split(":")[0])]
                p = next((x for x in people_ if _same_child(x, kid)), None)
                if p:
                    p.birth_date = kid["dob"]
                    p.save(update_fields=["birth_date"])
            elif kind == "address":
                parts = _addr_parts(fam["address"])
                for k, v in parts.items():
                    setattr(h, k, v)
                h.save()
            done[kind] += 1
        Activity.log(user, "mekteb_update", h.code, ", ".join(c["kind"] for c in mine)[:400])
    from . import autolists

    transaction.on_commit(autolists.sync_all)
    return done
