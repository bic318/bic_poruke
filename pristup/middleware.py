"""
Keeps each user inside the modules they may use.

Poruke's own views are left as they were; this middleware checks the URL
prefix before the view runs. Public pages (sign-up, privacy, Twilio, portal,
sign-in) are never blocked.
"""
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.utils.translation import gettext as _

from .perms import has, has_any, home_url

PORUKE_VIEW = ("/lists/", "/contacts/", "/compose/", "/messages/", "/import/", "/settings/")
NO_ACCESS = "/korisnici/bez-pristupa/"


class ModuleAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        resp = self._check(request)
        return resp or self.get_response(request)

    def _deny(self, request):
        if request.method != "GET":
            return HttpResponseForbidden(_("You don't have access to that page. Ask the administrator."))
        target = home_url(request.user)
        if not target:
            return redirect(NO_ACCESS)
        messages.error(request, _("You don't have access to that page. Ask the administrator."))
        return redirect(target)

    def _check(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        p = request.path
        if p == NO_ACCESS:
            return None
        if p == "/":
            if has_any(user, "don_enter", "don_view", "don_admin"):
                return redirect("/donacije/")      # Overview first; Poruke lists are at /lists/
            if not has_any(user, "poruke_view", "poruke_replies"):
                target = home_url(user)
                return redirect(target if target and target != "/" else NO_ACCESS)
            if not has(user, "poruke_view"):
                return redirect("/replies/")
            return None
        if p.startswith(PORUKE_VIEW):
            if p.startswith(("/compose/", "/messages/")) and user.managed_lists.exists():
                return None  # list managers send to their own lists, as before
            return None if has(user, "poruke_view") else self._deny(request)
        if p.startswith("/replies/"):
            return None if has(user, "poruke_replies") else self._deny(request)
        if p.startswith("/donacije/"):
            return None if has_any(user, "don_enter", "don_view", "don_admin") else self._deny(request)
        if p.startswith("/kalendar/"):
            return None if has_any(user, "cal_view", "cal_edit") else self._deny(request)
        if p.startswith("/ljudi/"):
            return None if has_any(user, "ppl_view", "ppl_private", "ppl_review") else self._deny(request)
        if p.startswith("/korisnici/"):
            return None if user.is_superuser else self._deny(request)
        return None
