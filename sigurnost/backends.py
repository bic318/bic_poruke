from django.contrib.auth.backends import ModelBackend

from . import lockout
from .alerts import client_ip


class LockoutBackend(ModelBackend):
    """The normal username/password check, refused while the username (or address) is locked.
    Covers every sign-in form, including /admin/."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get("username")
        if username and lockout.is_locked(username, client_ip(request)):
            if request is not None:
                request.login_locked = True
            return None
        return super().authenticate(request, username=username, password=password, **kwargs)
