"""Who must use two-step sign-in, and whether this session has passed it."""
from django.utils import timezone

from . import totp
from .models import TwoFactor

SESSION_KEY = "sig_2fa"


def required(user):
    """Administrators, Poruke administrators and anyone who can delete receipts or undo imports."""
    if not getattr(user, "is_authenticated", False):
        return False
    return bool(user.is_superuser or user.is_staff or user.has_perm("pristup.don_admin"))


def enrolled(user):
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    return tf


def passed(request):
    return request.session.get(SESSION_KEY) == request.user.pk


def mark_passed(request):
    request.session[SESSION_KEY] = request.user.pk
    request.session.cycle_key()


def check_code(tf, code):
    """A 6-digit app code or an unused recovery code. Returns 'app', 'recovery' or None."""
    step = totp.verify(tf.secret, code, tf.last_step)
    if step:
        tf.last_step = step
        tf.save(update_fields=["last_step"])
        return "app"
    h = totp.hash_code(code)
    if h in (tf.recovery or []):
        tf.recovery = [x for x in tf.recovery if x != h]
        tf.save(update_fields=["recovery"])
        return "recovery"
    return None


def enable(user, secret):
    codes = totp.new_recovery_codes()
    TwoFactor.objects.update_or_create(user=user, defaults={
        "secret": secret, "confirmed_at": timezone.now(), "last_step": totp.now_step(), "recovery": [totp.hash_code(c) for c in codes]})
    return codes


def reset(user):
    TwoFactor.objects.filter(user=user).delete()
