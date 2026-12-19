"""
Donor portal sign-in: phone number -> 6-digit code by text -> session.
Any living household member whose phone (or second phone) is on their record can sign in.
"""
import datetime as dt
import hashlib
import hmac
import logging
import re
import secrets

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from poruke.services.text import ascii_fold

from ..models import DonSettings, Person, PortalCode, PortalRequest
from .people import norm_phone

log = logging.getLogger(__name__)
CODE_MINUTES = 10
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 4
SESSION_KEY = "portal_person"


def _hash(phone, code):
    return hmac.new(settings.SECRET_KEY.encode(), f"{phone}:{code}".encode(), hashlib.sha256).hexdigest()


def _fold(s):
    return re.sub(r"[^a-z]", " ", ascii_fold(s or "").lower()).split()


def last_name_matches(person, last_name):
    """'Hodzic' matches Hodžić, 'Mehmedovic' matches Mehmedovic-Halilovic; the maiden name counts too."""
    want = " ".join(_fold(last_name))
    if not want:
        return False
    for field in (person.last_name, person.previous_name):
        words = _fold(field)
        if words and (want == " ".join(words) or want in words):
            return True
    return False


def people_for_phone(phone, last_name=None):
    if not phone:
        return []
    qs = Person.objects.filter(Q(phone=phone) | Q(phone2=phone), is_deceased=False)
    people = [p for p in qs if p.household is not None]
    if last_name is not None:
        people = [p for p in people if last_name_matches(p, last_name)]
    return people


def request_code(raw_phone, last_name=None):
    """Returns (ok, phone, reason). Says ok even when the phone or last name is unknown, so records can't be probed."""
    phone = norm_phone(raw_phone)
    if not phone:
        return False, "", "invalid"
    if last_name is not None and not _fold(last_name):
        return False, phone, "no_last_name"
    since = timezone.now() - dt.timedelta(hours=1)
    if PortalCode.objects.filter(phone=phone, created_at__gte=since).count() >= MAX_CODES_PER_HOUR:
        return False, phone, "too_many"
    people = people_for_phone(phone, last_name)
    if not people:
        log.info("portal: code asked for unknown phone/last name %s", phone[-4:])
        return True, phone, "unknown"
    code = f"{secrets.randbelow(1000000):06d}"
    PortalCode.objects.create(phone=phone, code_hash=_hash(phone, code), expires_at=timezone.now() + dt.timedelta(minutes=CODE_MINUTES))
    org = getattr(settings, "ORG_NAME", "BIC")
    body = f"{org}: Vaš kod je {code} / Your code is {code}. Važi {CODE_MINUTES} min."
    try:
        from poruke.models import Message
        from poruke.services.sender import send_single

        send_single(phone, body, contact=people[0].contact, kind=Message.Kind.REPLY, add_footer=False)
    except Exception:  # noqa: BLE001 - the user just sees "try again"
        log.exception("portal: could not send code")
        return False, phone, "send_failed"
    return True, phone, "sent"


def check_code(phone, code, last_name=None):
    """Returns the Person (first match) or None."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    pc = PortalCode.objects.filter(phone=phone, used=False, expires_at__gte=timezone.now()).order_by("-created_at").first()
    if not pc or not code:
        return None
    if pc.attempts >= MAX_ATTEMPTS:
        return None
    if not hmac.compare_digest(pc.code_hash, _hash(phone, code)):
        pc.attempts += 1
        pc.save(update_fields=["attempts"])
        return None
    pc.used = True
    pc.save(update_fields=["used"])
    people = people_for_phone(phone, last_name)
    return people[0] if people else None


def login(request, person, remember=True):
    request.session.cycle_key()
    request.session[SESSION_KEY] = person.pk
    request.session.set_expiry(60 * 60 * 24 * 30 if remember else 0)
    person.portal_last_login = timezone.now()
    person.save(update_fields=["portal_last_login"])


def current(request):
    pk = request.session.get(SESSION_KEY)
    if not pk:
        return None
    p = Person.objects.filter(pk=pk, is_deceased=False).first()
    if not p or p.household is None:
        return None
    return p


def logout(request):
    request.session.pop(SESSION_KEY, None)


def submit(person, kind, data, message="", urgent=False):
    req = PortalRequest.objects.create(person=person, household=person.household, kind=kind, data=data, message=message[:2000],
                                       urgent=urgent)
    if urgent:
        s = DonSettings.get()
        phone = norm_phone(s.death_notify_phone)
        if phone:
            try:
                from poruke.models import Message
                from poruke.services.sender import send_single

                who = data.get("person_name") or ""
                send_single(phone, f"Portal: prijavljena smrt / death reported — {who} ({person.household.name}). "
                                   f"Prijavio/la / reported by {person.display_name}, {person.phone_display}.",
                            kind=Message.Kind.REPLY, add_footer=False)
            except Exception:  # noqa: BLE001
                log.exception("portal: could not notify about death")
    return req
