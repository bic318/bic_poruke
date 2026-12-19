from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver
from django.utils.translation import gettext as _

from . import lockout
from .alerts import client_ip, record


@receiver(user_login_failed)
def _failed(sender, credentials, request=None, **kwargs):
    username = (credentials or {}).get("username") or ""
    if not username:
        return
    ip = client_ip(request)
    if lockout.add_failure(username, ip):
        from .models import SecuritySettings

        record("login_locked", _("Sign-in locked for “%(u)s” after too many wrong passwords (address %(ip)s).")
               % {"u": lockout.norm(username), "ip": ip or "?"}, request=None, text=SecuritySettings.get().alert_on_lockout)


@receiver(user_logged_in)
def _ok(sender, request, user, **kwargs):
    lockout.clear(user.get_username())
    if request is not None and hasattr(request, "session"):
        request.session.pop("sig_2fa", None)      # every new sign-in asks for the code again
