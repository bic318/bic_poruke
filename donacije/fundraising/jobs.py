"""Fundraising alerts: texts to the security alert phones at 25/50/75%, goal reached or exceeded, and
before the end date. Run by the background sender loop (poruke.hooks), at most every few minutes."""
import logging
import time

log = logging.getLogger("donacije.fundraising")
EVERY_SECONDS = 300
_last = 0.0


def check_alerts(max_seconds=None, force=False):
    global _last
    if not force and time.monotonic() - _last < EVERY_SECONDS:
        return 0
    _last = time.monotonic()
    from . import services as svc
    from .models import FundraisingCampaign

    c = FundraisingCampaign.get()
    due = svc.due_alerts(c)
    if not due:
        return 0
    texts = [t for _k, t in due if t]
    sent = 0
    for t in texts:
        sent += _text_alert_phones(t)
    svc.mark_sent(c, [k for k, _t in due])
    from ..models import Activity

    Activity.log(None, "fundraising_alert", "fundraising", " | ".join(texts)[:400])
    return sent


def _text_alert_phones(text):
    """Same phones as the security alerts (Security and backups → Phones for security alerts)."""
    from poruke.models import Message
    from poruke.services.sender import send_single
    from sigurnost.models import SecuritySettings

    n = 0
    for phone in SecuritySettings.get().phones():
        try:
            send_single(phone, f"BIC Portal – {text}"[:600], kind=Message.Kind.REPLY, add_footer=False)
            n += 1
        except Exception:  # noqa: BLE001 - one phone's problem must not stop the others
            log.exception("fundraising alert to %s failed", phone)
    return n
