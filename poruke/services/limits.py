"""
T-Mobile daily limit and quiet hours.

T-Mobile caps texts per brand (EIN) per day and resets at midnight Pacific.
Mekteb shares STLIC's EIN, so a reserve is kept free for it.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Case, IntegerField, Sum, When
from django.utils import timezone

PACIFIC = ZoneInfo("America/Los_Angeles")
CENTRAL = ZoneInfo("America/Chicago")


def pacific_day_start(now=None):
    now = (now or timezone.now()).astimezone(PACIFIC)
    return datetime.combine(now.date(), time(0, 0), tzinfo=PACIFIC)


def next_pacific_midnight(now=None):
    return pacific_day_start(now) + timedelta(days=1)


def used_today(now=None):
    from ..models import Recipient

    start = pacific_day_start(now)
    agg = (
        Recipient.objects.filter(sent_at__gte=start)
        .exclude(status__in=["failed", "cancelled", "queued"])
        .aggregate(
            units=Sum(
                Case(
                    When(message__media__isnull=False, then=1),
                    default="segments",
                    output_field=IntegerField(),
                )
            )
        )
    )
    return agg["units"] or 0


def room_today(app_settings, now=None):
    return max(0, app_settings.daily_limit - app_settings.mekteb_reserve - used_today(now))


def in_quiet_hours(app_settings, now=None):
    local = (now or timezone.now()).astimezone(CENTRAL).time()
    return not (app_settings.quiet_start <= local < app_settings.quiet_end)


def next_allowed_start(app_settings, now=None):
    now_local = (now or timezone.now()).astimezone(CENTRAL)
    start_today = datetime.combine(now_local.date(), app_settings.quiet_start, tzinfo=CENTRAL)
    if now_local.time() < app_settings.quiet_start:
        return start_today
    return start_today + timedelta(days=1)
