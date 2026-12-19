"""Security log and text alerts to the phones on the Security page."""
import logging

from django.utils import timezone

from .models import SecurityEvent, SecuritySettings

log = logging.getLogger("sigurnost")
MAX_TEXTS_PER_HOUR = 20      # never flood the phones, whatever happens


def client_ip(request):
    if request is None:
        return ""
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", ""))[:64]


def record(kind, detail="", user=None, request=None, text=False):
    """Write a security event; with text=True also text it to the alert phones."""
    u = user if getattr(user, "is_authenticated", False) else None
    if u is None and request is not None and getattr(request.user, "is_authenticated", False):
        u = request.user
    ev = SecurityEvent.objects.create(kind=kind, user=u, detail=str(detail)[:500], ip=client_ip(request))
    if text:
        ev.texted = _text(ev)
        if ev.texted:
            ev.save(update_fields=["texted"])
    return ev


def _text(ev):
    phones = SecuritySettings.get().phones()
    if not phones:
        return 0
    since = timezone.now() - timezone.timedelta(hours=1)
    sent = sum(SecurityEvent.objects.filter(at__gte=since, texted__gt=0).values_list("texted", flat=True))
    if sent >= MAX_TEXTS_PER_HOUR:
        return 0
    try:
        from poruke.models import Message
        from poruke.services.sender import send_single
    except Exception:  # noqa: BLE001
        return 0
    who = f" ({ev.user.get_username()})" if ev.user_id else ""
    body = f"BIC Portal – sigurnost / security{who}: {ev.detail}"[:600]
    n = 0
    for phone in phones:
        try:
            send_single(phone, body, kind=Message.Kind.REPLY, add_footer=False)
            n += 1
        except Exception:  # noqa: BLE001 - an alert must never break the action it reports
            log.exception("security alert to %s failed", phone)
    return n


def count(kind, user, minutes=60):
    since = timezone.now() - timezone.timedelta(minutes=minutes)
    return SecurityEvent.objects.filter(kind=kind, user=user, at__gte=since).count()
