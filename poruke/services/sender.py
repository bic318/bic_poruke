"""
Queue and send messages.

Pressing Send creates one Recipient row per person (status "queued").
`manage.py send_queue --loop` (run by bin/start.sh or a Render worker) sends
them at SEND_RATE_PER_SECOND, keeps quiet hours, and stops for the day before
the T-Mobile limit (with the Mekteb reserve kept free).
"""
import logging
import time as pytime
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from ..models import AppSettings, AuditLog, Contact, Message, Recipient
from . import audience as audience_mod
from . import limits
from .backends import get_backend
from .text import count_segments, prepare_for_sending, render, with_footer

log = logging.getLogger("poruke.sender")

# Twilio error codes that mean the number will never work
INVALID_CODES = {"21211", "21614", "30006", "21612"}
# Codes that may be temporary; after 3 in a row the number is marked invalid
SOFT_FAIL_CODES = {"30003", "30005"}
OPTED_OUT_CODE = "21610"


def final_text(body, contact, list_name, s):
    text = with_footer(render(body, contact, list_name, settings.ORG_NAME), s.footer)
    return prepare_for_sending(text, s.transliterate)


def preview(message, s=None):
    """Numbers for the preview screen."""
    s = s or AppSettings.get()
    aud = audience_mod.build(
        message.include_lists.values_list("id", flat=True), message.exclude_lists.values_list("id", flat=True)
    )
    max_seg, min_seg, total_units, sample = 1, None, 0, None
    for c in aud.contacts:
        text = final_text(message.body, c, aud.list_name_for.get(c.id, ""), s)
        seg = count_segments(text).segments
        max_seg = max(max_seg, seg)
        min_seg = seg if min_seg is None else min(min_seg, seg)
        total_units += 1 if message.is_mms else seg
        if sample is None:
            sample = (c, text)
    price = s.mms_price if message.is_mms else s.sms_price
    cost = (Decimal(total_units) * price).quantize(Decimal("0.01"))
    room = limits.room_today(s)
    return {
        "audience": aud,
        "max_segments": max_seg,
        "min_segments": min_seg or max_seg,
        "total_units": total_units,
        "cost": cost,
        "sample": sample,
        "room": room,
        "used_today": limits.used_today(),
        "over_by": max(0, total_units - room),
        "quiet_now": limits.in_quiet_hours(s),
        "next_start": limits.next_allowed_start(s),
    }


@transaction.atomic
def queue_message(message, user=None, when=None):
    """Create recipients and hand the message to the sender."""
    s = AppSettings.get()
    aud = audience_mod.build(
        message.include_lists.values_list("id", flat=True), message.exclude_lists.values_list("id", flat=True)
    )
    rows = []
    for c in aud.contacts:
        text = final_text(message.body, c, aud.list_name_for.get(c.id, ""), s)
        rows.append(Recipient(message=message, contact=c, phone=c.phone, body=text, segments=count_segments(text).segments))
    Recipient.objects.bulk_create(rows, batch_size=500)
    message.urgent = message.urgent or message.include_lists.filter(urgent=True).exists()
    if when and when > timezone.now():
        message.status = Message.Status.SCHEDULED
        message.scheduled_at = when
    else:
        message.status = Message.Status.QUEUED
        message.queued_at = timezone.now()
    message.save()
    AuditLog.log(user, "send" if message.status == Message.Status.QUEUED else "schedule",
                 f"#{message.pk} {message.title} to {len(rows)} people")
    return len(rows)


def send_single(phone, body, contact=None, kind=Message.Kind.REPLY, user=None, pictures=None, add_footer=True):
    """One message sent right away (replies, welcome texts, tests)."""
    s = AppSettings.get()
    text = with_footer(body, s.footer) if add_footer else body
    text = prepare_for_sending(text, s.transliterate)
    msg = Message.objects.create(kind=kind, body=body, status=Message.Status.QUEUED,
                                 created_by=user, queued_at=timezone.now())
    if pictures:
        msg.set_pictures(pictures)
    rec = Recipient.objects.create(message=msg, contact=contact, phone=phone, body=text,
                                   segments=count_segments(text).segments)
    _deliver(rec, msg)
    msg.status = Message.Status.SENT
    msg.finished_at = timezone.now()
    msg.save(update_fields=["status", "finished_at"])
    return rec


def media_urls_for(msg):
    return [m.public_url for m in msg.pictures()] if msg.is_mms else []


def _deliver(rec, msg, media_urls=None):
    if media_urls is None:
        media_urls = media_urls_for(msg)
    result = get_backend().send(rec.phone, rec.body, media_urls)
    rec.sent_at = timezone.now()
    if result.ok:
        rec.status = result.status
        rec.twilio_sid = result.sid
    else:
        rec.status = Recipient.Status.FAILED
        rec.error_code = result.error_code
        rec.error_message = result.error_message
        apply_error_to_contact(rec.contact, result.error_code)
    rec.save(update_fields=["status", "twilio_sid", "sent_at", "error_code", "error_message", "updated_at"])
    return result


def apply_error_to_contact(contact, code):
    if not contact or not code:
        return
    code = str(code)
    if code == OPTED_OUT_CODE:
        contact.opt_out(_("Twilio 21610: this number had replied STOP"))
    elif code in INVALID_CODES:
        contact.status = Contact.Status.INVALID
        contact.status_note = _("Twilio error %(code)s") % {"code": code}
        contact.save(update_fields=["status", "status_note", "last_name_key", "updated_at"])
    elif code in SOFT_FAIL_CODES:
        contact.failure_count += 1
        if contact.failure_count >= 3:
            contact.status = Contact.Status.INVALID
            contact.status_note = _("Unreachable 3 times in a row (last error %(code)s)") % {"code": code}
        contact.save(update_fields=["status", "status_note", "failure_count", "last_name_key", "updated_at"])


def _release_scheduled(now):
    Message.objects.filter(status=Message.Status.SCHEDULED, scheduled_at__lte=now).update(
        status=Message.Status.QUEUED, queued_at=now
    )


def _finish_done_messages():
    for msg in Message.objects.filter(status=Message.Status.QUEUED):
        if not msg.recipients.filter(status=Recipient.Status.QUEUED).exists():
            msg.status = Message.Status.SENT
            msg.finished_at = timezone.now()
            msg.save(update_fields=["status", "finished_at"])


def process_queue(max_seconds=None, batch_size=20):
    """Send what is due. Returns how many texts were handed to the backend."""
    started = pytime.monotonic()
    delay = 1.0 / max(settings.SEND_RATE_PER_SECOND, 0.1)
    sent = 0
    while True:
        now = timezone.now()
        s = AppSettings.get()
        _release_scheduled(now)
        room = limits.room_today(s, now)
        quiet = limits.in_quiet_hours(s, now)
        progressed = False
        for msg in Message.objects.filter(status=Message.Status.QUEUED).order_by("queued_at", "id"):
            if quiet and not msg.urgent:
                continue
            urls = media_urls_for(msg)
            with transaction.atomic():
                batch = list(
                    Recipient.objects.select_for_update(skip_locked=True)
                    .filter(message=msg, status=Recipient.Status.QUEUED)
                    .select_related("contact")
                    .order_by("id")[:batch_size]
                )
                for rec in batch:
                    units = 1 if msg.is_mms else rec.segments
                    if units > room:
                        break
                    if rec.contact and rec.contact.status != Contact.Status.ACTIVE:
                        rec.status = Recipient.Status.CANCELLED
                        rec.error_message = _("Opted out or invalid before sending")
                        rec.save(update_fields=["status", "error_message", "updated_at"])
                        continue
                    _deliver(rec, msg, urls)
                    room -= units
                    sent += 1
                    progressed = True
                    pytime.sleep(delay)
            if max_seconds and pytime.monotonic() - started > max_seconds:
                break
        _finish_done_messages()
        if not progressed or (max_seconds and pytime.monotonic() - started > max_seconds):
            return sent


def cancel_remaining(message, user=None):
    n = message.recipients.filter(status=Recipient.Status.QUEUED).update(
        status=Recipient.Status.CANCELLED, error_message=_("Cancelled by admin")
    )
    message.status = Message.Status.CANCELLED if not message.recipients.exclude(
        status=Recipient.Status.CANCELLED).exists() else Message.Status.SENT
    message.finished_at = timezone.now()
    message.save(update_fields=["status", "finished_at"])
    AuditLog.log(user, "cancel", f"#{message.pk}: {n} not sent")
    return n
