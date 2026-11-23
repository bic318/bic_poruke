"""
Import contacts from CSV or Excel (e.g. a Textedly export).

Rules:
- Phones are normalized to +1XXXXXXXXXX; anything else is reported and skipped.
- The same number twice in a file is merged (lists combined).
- People who opted out (in the file or already in the app) stay opted out.
- A contact without an opt-in source is saved but can't be texted until consent is recorded.
"""
import csv
import io
import re
from datetime import datetime

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l

from ..models import AuditLog, Contact, ContactList, Membership
from .phones import try_normalize

FIELDS = [
    ("", _l("Don't import")),
    ("phone", _l("Phone")),
    ("first_name", _l("First name")),
    ("last_name", _l("Last name")),
    ("full_name", _l("Full name (split into first/last)")),
    ("email", "Email"),
    ("lists", _l("Lists (comma separated)")),
    ("status", _l("Consent status")),
    ("opt_in_date", _l("Opt-in date")),
    ("opt_in_source", _l("Opt-in source")),
    ("language", _l("Language")),
]

GUESSES = {
    "phone": ["phone", "phone number", "mobile", "cell", "mobile number", "number", "telefon", "broj"],
    "first_name": ["first name", "first", "firstname", "given name", "ime"],
    "last_name": ["last name", "last", "lastname", "surname", "family name", "prezime"],
    "full_name": ["name", "full name", "contact name", "ime i prezime"],
    "email": ["email", "e-mail", "email address"],
    "lists": ["groups", "group", "lists", "list", "tags", "liste"],
    "status": ["status", "subscription status", "subscribed", "opt in status", "opt-in status"],
    "opt_in_date": ["created at", "created", "opt in date", "opt-in date", "subscribed at", "date added", "joined"],
    "opt_in_source": ["source", "opt in source", "opt-in source"],
    "language": ["language", "jezik", "lang"],
}

OPTED_OUT_VALUES = {"unsubscribed", "opted out", "opted-out", "optout", "opt-out", "stop", "stopped", "inactive",
                    "no", "false", "0", "blocked", "unsubscribe"}


class ImportError_(ValueError):
    pass


def read_table(data, filename):
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(bytes(data)), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        values = [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
    elif name.endswith((".csv", ".txt")):
        raw = bytes(data)
        for enc in ("utf-8-sig", "cp1250", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        values = [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]
    else:
        raise ImportError_(_("Upload a .csv or .xlsx file."))
    values = [r for r in values if any(c for c in r)]
    if not values:
        raise ImportError_(_("The file is empty."))
    headers = [h or f"Column {i + 1}" for i, h in enumerate(values[0])]
    rows = [dict(zip(headers, r + [""] * (len(headers) - len(r)))) for r in values[1:]]
    return headers, rows


def guess_mapping(headers):
    mapping, used = {}, set()
    for h in headers:
        key = re.sub(r"[_\s]+", " ", h.strip().lower())
        for field, options in GUESSES.items():
            if field not in used and key in options:
                mapping[h] = field
                used.add(field)
                break
        else:
            mapping[h] = ""
    if "first_name" in used or "last_name" in used:
        for h, f in mapping.items():
            if f == "full_name":
                mapping[h] = ""
    return mapping


def _split_lists(value):
    return [p.strip() for p in re.split(r"[,;|]", value or "") if p.strip()]


def _parse_date(value):
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y", "%m/%d/%Y %H:%M", "%m/%d/%y", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return timezone.make_aware(datetime.strptime(value[:19], fmt))
        except ValueError:
            continue
    return None


def _row_values(row, mapping):
    out = {}
    for header, field in mapping.items():
        if field:
            out[field] = (row.get(header) or "").strip()
    if out.get("full_name") and not (out.get("first_name") or out.get("last_name")):
        parts = out["full_name"].split()
        out["first_name"] = parts[0] if parts else ""
        out["last_name"] = " ".join(parts[1:])
    return out


def analyze(job, commit=False, user=None):
    headers, rows = read_table(job.data, job.file_name)
    mapping = job.mapping or guess_mapping(headers)
    if "phone" not in mapping.values():
        raise ImportError_(_("Choose which column holds the phone number."))
    opts = job.options or {}
    default_source = (opts.get("default_source") or "").strip()
    target_list = ContactList.objects.filter(pk=opts.get("target_list")).first() if opts.get("target_list") else None

    existing = {c.phone: c for c in Contact.objects.all()}
    lists_by_name = {lst.name.lower(): lst for lst in ContactList.objects.all()}

    merged, order, problems = {}, [], []
    stats = {"rows": len(rows), "new": 0, "existing": 0, "opted_out": 0, "duplicates": 0, "invalid": 0,
             "missing_consent": 0, "kept_opted_out": 0}
    for i, row in enumerate(rows, start=2):  # row 1 is the header
        v = _row_values(row, mapping)
        phone, why = try_normalize(v.get("phone"))
        name = f"{v.get('first_name', '')} {v.get('last_name', '')}".strip() or "—"
        if not phone:
            stats["invalid"] += 1
            problems.append({"row": i, "name": name, "phone": v.get("phone", ""), "problem": why, "kind": "invalid"})
            continue
        if phone in merged:
            stats["duplicates"] += 1
            merged[phone]["lists"] |= set(_split_lists(v.get("lists")))
            first_row = merged[phone]["row"]
            problems.append({"row": i, "name": name, "phone": v.get("phone", ""),
                             "problem": _("Same number as row %(row)s · merged") % {"row": first_row}, "kind": "duplicate"})
            continue
        lists = set(_split_lists(v.get("lists")))
        merged[phone] = {"row": i, "v": v, "lists": lists}
        order.append(phone)

    new_lists = set()
    for phone in order:
        item = merged[phone]
        v = item["v"]
        opted_out = (v.get("status", "").lower() in OPTED_OUT_VALUES)
        source = v.get("opt_in_source") or default_source
        if phone in existing:
            stats["existing"] += 1
            if existing[phone].status == Contact.Status.OPTED_OUT and not opted_out:
                stats["kept_opted_out"] += 1
        else:
            stats["new"] += 1
        if opted_out:
            stats["opted_out"] += 1
        elif not source and not (phone in existing and existing[phone].opt_in_source):
            stats["missing_consent"] += 1
        for ln in item["lists"]:
            if ln.lower() not in lists_by_name:
                new_lists.add(ln)
    stats["will_import"] = stats["new"] + stats["existing"]
    result = {"stats": stats, "problems": problems[:300], "problem_count": len(problems),
              "new_lists": sorted(new_lists), "mapping": mapping,
              "lists_found": sorted({ln for p in order for ln in merged[p]["lists"]})}
    if not commit:
        return result

    from .defaults import ensure_default_list

    with transaction.atomic():
        touched = []
        for ln in sorted(new_lists):
            lists_by_name[ln.lower()] = ContactList.objects.create(name=ln)
        for phone in order:
            item = merged[phone]
            v = item["v"]
            opted_out = v.get("status", "").lower() in OPTED_OUT_VALUES
            source = v.get("opt_in_source") or default_source
            c = existing.get(phone) or Contact(phone=phone)
            for f in ("first_name", "last_name", "email"):
                if v.get(f) and not getattr(c, f):
                    setattr(c, f, v[f][:80] if f != "email" else v[f][:254])
            lang = v.get("language", "").lower()[:2]
            if lang in ("bs", "en") and not c.language:
                c.language = lang
            if source and not c.opt_in_source:
                c.opt_in_source = source[:120]
                c.opted_in_at = _parse_date(v.get("opt_in_date")) or timezone.now()
            if opted_out and c.status != Contact.Status.OPTED_OUT:
                c.status = Contact.Status.OPTED_OUT
                c.opted_out_at = timezone.now()
                c.status_note = (_("Opted out before import (%(file)s)") % {"file": job.file_name})[:200]
            c.save()
            touched.append(c.pk)
            names = set(item["lists"])
            if target_list:
                names.add(target_list.name)
            for ln in names:
                lst = lists_by_name.get(ln.lower()) or target_list
                Membership.objects.get_or_create(
                    contact=c, contact_list=lst,
                    defaults={"source": Membership.Source.IMPORT, "source_detail": job.file_name[:120]},
                )
        result["stats"]["to_default"] = ensure_default_list(touched)
        job.status = job.Status.DONE
        job.result = result
        job.save(update_fields=["status", "result"])
        AuditLog.log(user, "import", f"{job.file_name}: {stats['new']} new, {stats['existing']} updated")
    return result
