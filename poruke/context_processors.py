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
        from .models import AppSettings, Inbound
        from .services.limits import used_today

        s = AppSettings.get()
        used = used_today()
        ctx.update(
            {
                "unread_replies": Inbound.objects.filter(read_at__isnull=True).count(),
                "limit_used": used,
                "limit_total": s.daily_limit,
                "limit_pct": min(100, round(used * 100 / s.daily_limit)) if s.daily_limit else 0,
            }
        )
    return ctx
