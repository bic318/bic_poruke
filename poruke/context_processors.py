from django.conf import settings


def app(request):
    ctx = {
        "APP_NAME": settings.APP_NAME,
        "ORG_NAME": settings.ORG_NAME,
        "ORG_FULL_NAME": settings.ORG_FULL_NAME,
        "SMS_LIVE": settings.SMS_BACKEND == "twilio",
        "ORG_CONTACT_EMAIL": settings.ORG_CONTACT_EMAIL,
        "ORG_CONTACT_PHONE": settings.ORG_CONTACT_PHONE,
    }
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from .models import Inbound

        from django.utils.functional import SimpleLazyObject

        from .permissions import can_send

        ctx["unread_replies"] = Inbound.objects.filter(read_at__isnull=True).count()
        ctx["CAN_SEND"] = SimpleLazyObject(lambda: can_send(user))     # only "New message" links people can use
    return ctx
