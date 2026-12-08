"""
Queue and send messages.

Pressing Send creates one Recipient row per person (status "queued") and returns
straight away. Up to 10 people are texted during the request; bigger messages go out
in a background thread, and `manage.py send_queue --loop` (run by bin/start.sh)
picks up anything left over, e.g. after a restart or quiet hours.

Each person is claimed ("sending") before their text goes out, so nobody gets it
twice. If the server restarts mid-text, that one person ends up "unknown", never
resent. Sending keeps quiet hours and stops for the day before the T-Mobile limit
(with the Mekteb reserve kept free).
"""
import datetime as dt
import logging
import threading
import time as pytime
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.translation import gettext as _

from ..models import AppSettings, AuditLog, Contact, Message, Recipient
from . import audience as audience_mod
from . import limits
from .backends import SendResult, get_backend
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


def audience_of(message):
    return audience_mod.build(message.include_lists.values_list("id", flat=True),
                              message.exclude_lists.values_list("id", flat=True),
                              contact_id=message.to_contact_id)


def preview(message, s=None):
    """Numbers for the preview screen."""
    s = s or AppSettings.get()
    aud = audience_of(message)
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
    aud = audience_of(message)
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
                                   segments=count_segments(text).segments,
                                   status=Recipient.Status.SENDING, claimed_at=timezone.now())
    _deliver(rec, msg)
    msg.status = Message.Status.SENT
    msg.finished_at = timezone.now()
    msg.save(update_fields=["status", "finished_at"])
    return rec


def media_urls_for(msg):
    return [m.public_url for m in msg.pictures()] if msg.is_mms else []


def _deliver(rec, msg, media_urls=None):
    """Send one text. Any problem affects only this person; the rest still go out."""
    if media_urls is None:
        media_urls = media_urls_for(msg)
    try:
        result = get_backend().send(rec.phone, rec.body, media_urls)
    except Exception as exc:  # never let one person's error stop the whole message
        log.exception("Sending to %s failed", rec.phone)
        result = SendResult(ok=False, status="failed", error_message=f"Error: {exc.__class__.__name__}"[:200])
    rec.sent_at = timezone.now()
    if result.ok:
        rec.status = result.status
        rec.twilio_sid = result.sid
    elif result.status == "unknown":
        rec.status = Recipient.Status.UNKNOWN
        rec.error_message = _("Unknown whether the text went out (Twilio did not answer). Not resent.")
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


# Small messages go out while the admin waits; bigger ones are sent in the background
INSTANT_LIMIT = 10
# A text claimed this long ago and still not finished: the server restarted mid-send
STALE_CLAIM = dt.timedelta(minutes=5)
LEASE = dt.timedelta(seconds=90)


def _release_scheduled(now):
    Message.objects.filter(status=Message.Status.SCHEDULED, scheduled_at__lte=now).update(
        status=Message.Status.QUEUED, queued_at=now
    )


def recover_stuck(now=None):
    """Texts that were being sent when the server restarted: we can't know if they went out, so we never resend them."""
    now = now or timezone.now()
    return Recipient.objects.filter(status=Recipient.Status.SENDING, claimed_at__lt=now - STALE_CLAIM).update(
        status=Recipient.Status.UNKNOWN, updated_at=now,
        error_message=_("Unknown whether the text went out (the server restarted while sending). Not resent."),
    )


def _finish_done_messages():
    for msg in Message.objects.filter(status=Message.Status.QUEUED):
        if not msg.recipients.filter(status__in=[Recipient.Status.QUEUED, Recipient.Status.SENDING]).exists():
            msg.status = Message.Status.SENT
            msg.finished_at = timezone.now()
            msg.lease_owner, msg.lease_until = "", None
            msg.save(update_fields=["status", "finished_at", "lease_owner", "lease_until"])


def _take_lease(msg_id, owner, now):
    """Only one sender works on a message at a time (another server process or a background thread)."""
    return Message.objects.filter(pk=msg_id, status=Message.Status.QUEUED).filter(
        Q(lease_until__isnull=True) | Q(lease_until__lt=now) | Q(lease_owner=owner)
    ).update(lease_owner=owner, lease_until=now + LEASE) == 1


def _drop_lease(msg_id, owner):
    Message.objects.filter(pk=msg_id, lease_owner=owner).update(lease_owner="", lease_until=None)


def _claim(msg):
    """Mark the next person as "being sent" before texting them, so no one ever gets the text twice."""
    with transaction.atomic():
        rec = (Recipient.objects.select_for_update(skip_locked=True)
               .filter(message=msg, status=Recipient.Status.QUEUED).order_by("id").first())
        if rec is None:
            return None
        rec.status = Recipient.Status.SENDING
        rec.claimed_at = timezone.now()
        rec.save(update_fields=["status", "claimed_at", "updated_at"])
    rec.contact = Contact.objects.filter(pk=rec.contact_id).first() if rec.contact_id else None
    return rec


def _unclaim(rec):
    Recipient.objects.filter(pk=rec.pk, status=Recipient.Status.SENDING).update(
        status=Recipient.Status.QUEUED, claimed_at=None)


def pause_reason(msg, s=None, now=None):
    """Why a message that still has people waiting isn't going out right now: None, "quiet" or "limit"."""
    s = s or AppSettings.get()
    now = now or timezone.now()
    if limits.in_quiet_hours(s, now) and not msg.urgent:
        return "quiet"
    nxt = msg.recipients.filter(status=Recipient.Status.QUEUED).order_by("id").first()
    if nxt and (1 if msg.is_mms else nxt.segments) > limits.room_today(s, now):
        return "limit"
    return None


def process_queue(max_seconds=None, batch_size=20, message_id=None):
    """Send what is due. Returns how many texts were handed to the backend.

    message_id: only this message (used by the background thread started from the Send button).
    """
    started = pytime.monotonic()
    delay = 1.0 / max(settings.SEND_RATE_PER_SECOND, 0.1)
    owner = uuid.uuid4().hex
    sent = 0

    def out_of_time():
        return max_seconds and pytime.monotonic() - started > max_seconds

    while True:
        now = timezone.now()
        s = AppSettings.get()
        _release_scheduled(now)
        recover_stuck(now)
        room = limits.room_today(s, now)
        quiet = limits.in_quiet_hours(s, now)
        progressed = False
        queued = Message.objects.filter(status=Message.Status.QUEUED).order_by("queued_at", "id")
        if message_id:
            queued = queued.filter(pk=message_id)
        for msg in queued:
            if quiet and not msg.urgent:
                continue
            if not _take_lease(msg.pk, owner, timezone.now()):
                continue  # someone else is sending this one
            try:
                urls = media_urls_for(msg)
                for _i in range(batch_size):
                    rec = _claim(msg)
                    if rec is None:
                        break
                    units = 1 if msg.is_mms else rec.segments
                    if units > room:
                        _unclaim(rec)  # daily limit: continue after midnight Pacific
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
                    _take_lease(msg.pk, owner, timezone.now())  # still working on it
                    pytime.sleep(delay)
                    if out_of_time():
                        break
            finally:
                _drop_lease(msg.pk, owner)
            if out_of_time():
                break
        _finish_done_messages()
        if not progressed or out_of_time():
            return sent


# ---- Background sending ---------------------------------------------------------------

_running = set()
_running_lock = threading.Lock()


def _background(message_id):
    try:
        process_queue(message_id=message_id)
    except Exception:
        log.exception("Background sending of message #%s stopped", message_id)
    finally:
        with _running_lock:
            _running.discard(message_id)
        connection.close()


def send_in_background(message_id):
    """Start sending a message without making the admin wait. Safe to call many times."""
    if settings.SEND_INLINE:  # tests and local runs without threads
        process_queue(message_id=message_id)
        return True
    with _running_lock:
        if message_id in _running:
            return False
        _running.add(message_id)
    threading.Thread(target=_background, args=(message_id,), daemon=True, name=f"send-{message_id}").start()
    return True


def start_sending(message):
    """After Send: up to INSTANT_LIMIT people right away, the rest in the background."""
    waiting = message.recipients.filter(status=Recipient.Status.QUEUED).count()
    if waiting <= INSTANT_LIMIT:
        process_queue(message_id=message.pk)
    else:
        send_in_background(message.pk)


def resume_if_stalled(message, now=None):
    """Opening a message that should be sending but nobody is working on (e.g. after a restart) restarts it."""
    now = now or timezone.now()
    if message.status != Message.Status.QUEUED or pause_reason(message, now=now):
        return False
    if message.lease_until and message.lease_until > now:
        return False
    if not message.recipients.filter(status=Recipient.Status.QUEUED).exists():
        return False
    return send_in_background(message.pk)


def progress(message):
    """Numbers for "Sending: 180 of 312"."""
    counts = dict(message.recipients.values_list("status").annotate(n=Count("id")).values_list("status", "n"))
    total = sum(n for st, n in counts.items() if st != Recipient.Status.CANCELLED)
    left = counts.get(Recipient.Status.QUEUED, 0) + counts.get(Recipient.Status.SENDING, 0)
    done = total - left
    return {"done": done, "total": total, "left": left, "pct": round(done * 100 / total) if total else 100}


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
