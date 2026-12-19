"""Sign-in lockout: 5 wrong passwords for one username (or 20 from one address) in 15 minutes
locks sign-in for that username (or address) until the 15 minutes have passed."""
from django.utils import timezone

from .models import FailedLogin

WINDOW_MIN = 15
PER_USER = 5
PER_IP = 20


def _since():
    return timezone.now() - timezone.timedelta(minutes=WINDOW_MIN)


def norm(username):
    return (username or "").strip().lower()[:150]


def is_locked(username, ip=""):
    since = _since()
    if FailedLogin.objects.filter(username=norm(username), at__gte=since).count() >= PER_USER:
        return True
    return bool(ip) and FailedLogin.objects.filter(ip=ip, at__gte=since).count() >= PER_IP


def add_failure(username, ip=""):
    """Record a wrong password. True when this failure is the one that locks the username or address."""
    FailedLogin.objects.create(username=norm(username), ip=ip or "")
    since = _since()
    n_user = FailedLogin.objects.filter(username=norm(username), at__gte=since).count()
    n_ip = FailedLogin.objects.filter(ip=ip, at__gte=since).count() if ip else 0
    return n_user == PER_USER or n_ip == PER_IP


def clear(username):
    FailedLogin.objects.filter(username=norm(username)).delete()


def locked_now():
    """Usernames locked at the moment, with the number of recent failures."""
    from django.db.models import Count

    rows = (FailedLogin.objects.filter(at__gte=_since()).values("username").annotate(n=Count("id")).filter(n__gte=PER_USER))
    return [(r["username"], r["n"]) for r in rows]


def purge_old(days=30):
    FailedLogin.objects.filter(at__lt=timezone.now() - timezone.timedelta(days=days)).delete()
