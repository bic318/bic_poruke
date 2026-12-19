"""Receipts: numbering, saving, voiding."""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from ..models import Activity, Donation, DonationLine, ReceiptCounter


def money(v):
    return f"${Decimal(v or 0):,.2f}"


def parse_amount(value):
    """'400', '400.00', '400,00', '1,250.50', '1.250,50', '$1,000' -> Decimal; None if it isn't an amount.
    Bosnian writes 400,00 and 1.250,50; English writes 400.00 and 1,250.50 – both are read correctly."""
    import re

    s = re.sub(r"[\s$]", "", str(value if value is not None else ""))
    if not s:
        return None
    neg = s.startswith("-")
    s = s.lstrip("-")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif "." in s and re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        d = Decimal(s).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return -d if neg else d


OUTLIER_GAP = 10000   # a jump this big above the rest is a stray number, not where the count goes on
OUTLIER_MAX = 50      # ...as long as only a handful of receipts sit up there


def regular_top(numbers):
    """Highest receipt number of the regular run. A few receipts far above the rest (for example
    99916013 from an old QuickBooks file) do not decide where new numbers continue."""
    nums = sorted(set(numbers))
    while len(nums) > 1:
        cut = None
        for i in range(len(nums) - 1, max(0, len(nums) - 1 - OUTLIER_MAX), -1):
            if nums[i] - nums[i - 1] > OUTLIER_GAP:
                cut = i
                break
        if cut is None or cut < len(nums) - cut:
            break
        nums = nums[:cut]
    return nums[-1] if nums else 0


def deleted_numbers():
    """Plain receipt numbers that belonged to receipts an administrator deleted (kept in the log)."""
    out = set()
    for ref in Activity.objects.filter(action="donation_delete").values_list("ref", flat=True):
        r = ref.lstrip("#")
        if r.isdigit():
            out.add(int(r))
    return out


def _free(n, gone):
    """First number from n on that no receipt has used (looks ahead in blocks, so a long used stretch is quick)."""
    while True:
        used = set(Donation.objects.filter(series="", number__gte=n, number__lt=n + 2000).values_list("number", flat=True)) | gone
        for k in range(n, n + 2000):
            if k not in used:
                return k
        n += 2000


def peek_next_number():
    c = ReceiptCounter.objects.filter(pk=1).first()
    return _free(c.next_number if c else 1001, deleted_numbers())


def take_number():
    """Inside a transaction: the next unused receipt number, never reused."""
    counter, _c = ReceiptCounter.objects.select_for_update().get_or_create(pk=1)
    n = _free(counter.next_number, deleted_numbers())
    counter.next_number = n + 1
    counter.save(update_fields=["next_number"])
    return n


def take_numbers(count):
    """Inside a transaction: `count` unused receipt numbers in order (for imports)."""
    counter, _c = ReceiptCounter.objects.select_for_update().get_or_create(pk=1)
    used = set(Donation.objects.filter(series="", number__gte=counter.next_number).values_list("number", flat=True))
    used |= deleted_numbers()
    out, n = [], counter.next_number
    while len(out) < count:
        if n not in used:
            out.append(n)
        n += 1
    counter.next_number = n
    counter.save(update_fields=["next_number"])
    return out


def bump_counter_past(n):
    counter, _c = ReceiptCounter.objects.select_for_update().get_or_create(pk=1)
    if counter.next_number <= n:
        counter.next_number = n + 1
        counter.save(update_fields=["next_number"])


def bump_counter_past_regular():
    """After an import that kept its numbers: continue after the regular run, ignoring stray huge numbers."""
    bump_counter_past(regular_top(Donation.objects.filter(series="").values_list("number", flat=True)))


def save_new(donation, lines, user=None):
    """donation: unsaved Donation; lines: list of dicts {fund, amount, note, membership_year}."""
    from . import autolists

    with transaction.atomic():
        donation.number = take_number()
        donation.created_by = user if getattr(user, "is_authenticated", False) else None
        donation.total = sum((Decimal(ln["amount"]) for ln in lines), Decimal("0"))
        donation.save()
        DonationLine.objects.bulk_create([DonationLine(donation=donation, **ln) for ln in lines])
        Activity.log(user, "donation_new", f"#{donation.key}", f"{donation.name} · {money(donation.total)}")
        h = donation.household
        if h and not h.is_active and not h.merged_into_id:
            from .people import recent_since

            if donation.date >= recent_since():      # a new donation reopens the household
                h.is_active, h.closed_reason = True, ""
                h.save(update_fields=["is_active", "closed_reason"])
    autolists.sync_all()
    return donation


def save_edit(donation, lines, user=None, before=None):
    from . import autolists

    with transaction.atomic():
        donation.total = sum((Decimal(ln["amount"]) for ln in lines), Decimal("0"))
        donation.save()
        donation.lines.all().delete()
        DonationLine.objects.bulk_create([DonationLine(donation=donation, **ln) for ln in lines])
        Activity.log(user, "donation_edit", f"#{donation.key}", f"{before or ''} → {money(donation.total)}")
    autolists.sync_all()
    return donation


@transaction.atomic
def delete(donation, reason, user=None):
    """Remove a receipt (administrator only). It goes to the trash for 30 days and can be restored from
    "Deleted receipts"; the details also stay in the activity log. Its number is not given out again."""
    from django.core import serializers

    from ..models import DeletedDonation

    lines = list(donation.lines.select_related("fund"))
    text = "; ".join(f"{ln.fund.name} {money(ln.amount)}" for ln in lines)
    label = f"{donation.date:%m/%d/%Y} · {donation.name} · {money(donation.total)} · {text}"
    with transaction.atomic():
        DeletedDonation.objects.create(series=donation.series, number=donation.number, label=label[:300], reason=reason[:300],
                                       snapshot=serializers.serialize("json", [donation, *lines]),
                                       deleted_by=user if getattr(user, "is_authenticated", False) else None)
        Activity.log(user, "donation_delete", f"#{donation.key}", f"{label} · {reason}")
        donation.delete()
    from . import autolists

    transaction.on_commit(autolists.sync_all)


class RestoreError(Exception):
    pass


def restore(trashed, user=None):
    """Put a deleted receipt back exactly as it was (same number, date, lines). Returns the Donation."""
    from django.core import serializers

    from ..models import Fund, Household, ImportBatch, Person, Signer

    if not trashed.can_restore:
        raise RestoreError(_("This receipt can no longer be restored."))
    if Donation.objects.filter(series=trashed.series, number=trashed.number).exists():
        raise RestoreError(_("Receipt #%(n)s exists again, so this one can't be put back.") % {"n": trashed.key})
    objs = list(serializers.deserialize("json", trashed.snapshot))
    don = next(o.object for o in objs if isinstance(o.object, Donation))
    if don.household_id and not Household.objects.filter(pk=don.household_id).exists():
        raise RestoreError(_("The household of this receipt no longer exists (it was merged). Enter the receipt again instead."))
    funds = {o.object.fund_id for o in objs if isinstance(o.object, DonationLine)}
    if Fund.objects.filter(pk__in=funds).count() != len(funds):
        raise RestoreError(_("A fund on this receipt was deleted. Enter the receipt again instead."))
    from django.contrib.auth import get_user_model

    User = get_user_model()
    for attr, model in (("person_id", Person), ("signer_id", Signer), ("import_batch_id", ImportBatch),
                        ("created_by_id", User), ("voided_by_id", User)):
        if getattr(don, attr, None) and not model.objects.filter(pk=getattr(don, attr)).exists():
            setattr(don, attr, None)
    with transaction.atomic():
        if Donation.objects.filter(pk=don.pk).exists():
            don.pk = None
        don.save(force_insert=True)
        for o in objs:
            if isinstance(o.object, DonationLine):
                ln = o.object
                ln.pk, ln.donation_id = None, don.pk
                ln.save(force_insert=True)
        trashed.restored_at = timezone.now()
        trashed.restored_by = user if getattr(user, "is_authenticated", False) else None
        trashed.save(update_fields=["restored_at", "restored_by"])
        Activity.log(user, "donation_restore", f"#{don.key}", trashed.label)
    from . import autolists

    transaction.on_commit(autolists.sync_all)
    return don


def purge_trash():
    """Trash older than 30 days is emptied (the activity log keeps the text)."""
    from ..models import DeletedDonation

    DeletedDonation.objects.filter(deleted_at__lt=timezone.now() - timezone.timedelta(days=DeletedDonation.KEEP_DAYS)).delete()


def void(donation, reason, user=None):
    from . import autolists

    donation.status = Donation.Status.VOID
    donation.void_reason = reason[:200]
    donation.voided_at = timezone.now()
    donation.voided_by = user if getattr(user, "is_authenticated", False) else None
    donation.save(update_fields=["status", "void_reason", "voided_at", "voided_by", "updated_at"])
    Activity.log(user, "donation_void", f"#{donation.key}", reason)
    autolists.sync_all()


def guess_method(text, methods=None):
    """Payment method from a QuickBooks memo like 'online', 'cash', 'check #111', 'Venmo'."""
    import re

    from poruke.services.text import ascii_fold

    s = ascii_fold(text or "").lower()
    if not s:
        return None
    if "venmo" in s:
        return "Venmo"
    if "zelle" in s:
        return "Zelle"
    if "paypal" in s:
        return "PayPal"
    if re.search(r"\bach\b|bank transfer|direct deposit", s):
        return "ACH / Bank Transfer"
    if re.search(r"\b(cash|gotovina|kes|kesh)\b", s):
        return "Cash"
    if re.search(r"\bche?c?k|cheque|\bcek\b|^#\s*\d+", s):
        return "Check"
    if re.search(r"[0op]n ?l?ine|online|website", s):
        return "Online"
    if re.search(r"\b(card|visa|mastercard|amex|credit|debit)\b", s):
        return "Credit/Debit Card"
    return None


def guess_check_no(text):
    import re

    s = str(text or "")
    m = re.search(r"#\s*(\d{2,})", s) or re.search(r"che?c?k\.*\s+(?:no\.?\s*)?(\d{2,})", s, re.I)
    return m.group(1) if m else ""
