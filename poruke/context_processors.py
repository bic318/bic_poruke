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

        ctx["unread_replies"] = Inbound.objects.filter(read_at__isnull=True).count()
    return ctx
