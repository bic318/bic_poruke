"""Administrators must pass two-step sign-in before any page (including /admin/) opens."""
from django.conf import settings
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _

from . import twofa

OPEN = ("/sigurnost/2fa/", "/logout/", "/login/", "/static/", "/i18n/", "/healthz", "/favicon", "/korisnici/bez-pristupa/")


class TwoFactorMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (getattr(settings, "SIGURNOST_REQUIRE_2FA", True) and user is not None and user.is_authenticated
                and not request.path.startswith(OPEN)
                and not twofa.passed(request) and (twofa.required(user) or twofa.enrolled(user))):
            if request.method != "GET" or request.headers.get("x-requested-with") == "XMLHttpRequest":
                return HttpResponseForbidden(_("Enter your two-step sign-in code first."))
            target = reverse("sig_2fa_setup" if not twofa.enrolled(user) else "sig_2fa")
            return redirect(f"{target}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)
