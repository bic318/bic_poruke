"""US phone numbers: normalize to E.164 (+13145550142) and display as (314) 555-0142."""
import re

import phonenumbers
from django.utils.translation import gettext as _


class PhoneError(ValueError):
    pass


def normalize(raw):
    """Return +1XXXXXXXXXX or raise PhoneError with a short reason."""
    value = (raw or "").strip()
    if not value:
        raise PhoneError(_("Empty"))
    if re.search(r"[/;]|\bor\b", value, re.I) and len(re.findall(r"\d", value)) > 11:
        raise PhoneError(_("Two numbers in one cell"))
    if re.search(r"\b(ext|x)\.?\s*\d+$", value, re.I):
        value = re.sub(r"\s*(ext|x)\.?\s*\d+$", "", value, flags=re.I)
    try:
        parsed = phonenumbers.parse(value, "US")
    except phonenumbers.NumberParseException:
        raise PhoneError(_("Not a phone number"))
    if parsed.country_code != 1:
        raise PhoneError(_("Not a US number"))
    if not phonenumbers.is_possible_number(parsed):
        digits = len(str(parsed.national_number))
        raise PhoneError(_("Too short") if digits < 10 else _("Too long"))
    if not phonenumbers.is_valid_number(parsed):
        raise PhoneError(_("Not a valid US number"))
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def try_normalize(raw):
    try:
        return normalize(raw), ""
    except PhoneError as exc:
        return None, str(exc)


def display(e164):
    digits = re.sub(r"\D", "", e164 or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return e164 or ""


def digits_only(value):
    return re.sub(r"\D", "", value or "")
