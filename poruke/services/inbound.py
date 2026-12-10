"""Incoming texts (replies, STOP/START/HELP, join keywords) and delivery status callbacks."""
import logging
import re

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from ..models import Contact, ContactList, Inbound, Membership, Message, Recipient
from .phones import try_normalize
from .sender import apply_error_to_contact, send_single

log = logging.getLogger("poruke.inbound")

# Twilio's default opt-out handling words (Advanced Opt-Out sends OptOutType too)
STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "OPTOUT", "REVOKE"}
START_WORDS = {"START", "UNSTOP", "YES"}
HELP_WORDS = {"HELP", "INFO"}

STATUS_MAP = {
    "accepted": "sent", "queued": "sent", "sending": "sent", "sent": "sent",
    "delivered": "delivered", "read": "delivered",
    "undelivered": "undelivered", "failed": "failed", "canceled": "failed",
}
FINAL_RANK = {"queued": 0, "sent": 1, "undelivered": 2, "failed": 2, "delivered": 3}


def _word(body):
    return re.sub(r"[^A-Z0-9]", "", (body or "").strip().upper())


def handle_inbound(params):
    raw_from = params.get("From", "")
    phone, _why = try_normalize(raw_from)
    phone = phone or raw_from
    body = (params.get("Body") or "").strip()
    sid = params.get("MessageSid") or params.get("SmsSid") or None
    if sid and Inbound.objects.filter(twilio_sid=sid).exists():
        return None  # Twilio retried; already handled

    media = []
    for i in range(int(params.get("NumMedia") or 0)):
        url = params.get(f"MediaUrl{i}")
        if url:
            media.append({"url": url, "type": params.get(f"MediaContentType{i}", "")})

    contact = Contact.objects.filter(phone=phone).first()
    word = _word(body)
    opt_type = (params.get("OptOutType") or "").upper()
    if not opt_type:
        opt_type = "STOP" if word in STOP_WORDS else "START" if word in START_WORDS else "HELP" if word in HELP_WORDS else ""

    note, keyword_list = "", None
    when = date_format(timezone.localtime(), "SHORT_DATETIME_FORMAT")
    created_now = False
    if opt_type == "STOP":
        if contact is None:
            contact = Contact.objects.create(phone=phone)
            created_now = True
        contact.opt_out(_("Replied %(word)s on %(when)s") % {"word": word or "STOP", "when": when})
        note = _("Opted out of all lists · Twilio sent the confirmation")
    elif opt_type == "START":
        if contact is None:
            contact = Contact.objects.create(phone=phone)
            created_now = True
        contact.opt_in(_("Texted %(word)s · %(when)s") % {"word": word or "START", "when": when}, note=_("Opted back in on %(when)s") % {"when": when})
        note = _("Opted back in · Twilio sent the confirmation")
    elif opt_type == "HELP":
        note = _("Asked for HELP · Twilio sent the help text")
    else:
        keyword_list = ContactList.objects.filter(keyword=word, is_active=True).first() if word else None
        if keyword_list:
            note = _join_by_keyword(keyword_list, phone, contact, word)
            contact = Contact.objects.filter(phone=phone).first()
    reaction = not opt_type and not keyword_list and is_reaction(body) and not media
    if reaction:
        note = _("Reaction · no answer needed")

    if created_now:
        from .defaults import ensure_default_list

        ensure_default_list([contact])
    return Inbound.objects.create(
        phone=phone, contact=contact, body=body, media_urls=media, twilio_sid=sid,
        opt_out_type=opt_type, keyword_list=keyword_list, system_note=note,
        read_at=timezone.now() if opt_type in ("STOP", "START", "HELP") else None,
        no_reply_needed=bool(opt_type or keyword_list or reaction),
        in_reply_to=answered_message(phone),
    )


def answered_message(phone, before=None):
    """The latest list or one-person message sent to this number: the one a reply answers.
    Staff replies and automatic texts don't count, so a whole back-and-forth stays under the original message."""
    from django.db.models import F, Q

    from ..models import Message, Recipient

    before = before or timezone.now()
    rec = (Recipient.objects.filter(phone=phone, message__kind=Message.Kind.BROADCAST)
           .exclude(status__in=[Recipient.Status.QUEUED, Recipient.Status.CANCELLED])
           .filter(Q(sent_at__lte=before) | Q(sent_at__isnull=True, created_at__lte=before))
           .order_by(F("sent_at").desc(nulls_last=True), "-created_at").select_related("message").first())
    return rec.message if rec else None


REACTION_PATTERNS = [
    # iPhone and Android "tapbacks" sent to phones that can't show them, e.g. 👍 to “Selam…”, Liked “…”
    re.compile(r"^(Liked|Loved|Disliked|Laughed at|Emphasi[sz]ed|Questioned)\s+[“\"']", re.I),
    re.compile(r"^Removed (a|an) \w+( \S+)? from [“\"']", re.I),
    re.compile(r"^Reacted\s+\S+\s+to\s+[“\"']", re.I),
    re.compile(r"^[^\w\s]{1,8}\s+to\s+[“\"']", re.I),
]


def is_reaction(body):
    """A reaction or emoji-only text (👍, 🙏, ❤️) – nothing to answer."""
    text = (body or "").strip()
    if not text:
        return False
    if any(p.search(text) for p in REACTION_PATTERNS):
        return True
    return len(text) <= 12 and not any(ch.isalnum() for ch in text)


def _join_by_keyword(lst, phone, contact, word):
    source = _("Keyword %(word)s · %(date)s") % {"word": word, "date": date_format(timezone.localdate(), "SHORT_DATE_FORMAT")}
    if contact is None:
        contact = Contact.objects.create(phone=phone, opt_in_source=source, opted_in_at=timezone.now())
    Membership.objects.get_or_create(
        contact=contact, contact_list=lst,
        defaults={"source": Membership.Source.KEYWORD, "source_detail": word},
    )
    if contact.status == Contact.Status.OPTED_OUT:
        return _("Added to %(list)s, but they had opted out. They must text START before they can get texts.") % {"list": lst.name}
    if not contact.opt_in_source:
        contact.opt_in_source = source
        contact.opted_in_at = timezone.now()
        contact.save()
    welcome = lst.welcome_text or _("Welcome to the %(list)s list from STLIC!") % {"list": lst.name}
    send_single(phone, welcome, contact=contact, kind=Message.Kind.AUTO)
    return _("Joined %(list)s by keyword %(word)s · consent recorded · welcome text sent") % {"list": lst.name, "word": word}


def handle_status(params):
    sid = params.get("MessageSid") or params.get("SmsSid")
    status = STATUS_MAP.get((params.get("MessageStatus") or params.get("SmsStatus") or "").lower())
    if not sid or not status:
        return None
    rec = Recipient.objects.select_related("contact").filter(twilio_sid=sid).first()
    if rec is None:
        return None
    if FINAL_RANK.get(status, 0) >= FINAL_RANK.get(rec.status, 0) or status in ("failed", "undelivered"):
        rec.status = status
    code = params.get("ErrorCode") or ""
    if code:
        rec.error_code = str(code)
        rec.error_message = (params.get("ErrorMessage") or "")[:200]
        apply_error_to_contact(rec.contact, code)
    elif status == "delivered" and rec.contact and rec.contact.failure_count:
        rec.contact.failure_count = 0
        rec.contact.save(update_fields=["failure_count", "last_name_key", "updated_at"])
    rec.save(update_fields=["status", "error_code", "error_message", "updated_at"])
    return rec
