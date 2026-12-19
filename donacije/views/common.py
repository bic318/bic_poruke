import datetime as dt
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext as _
from django.utils import timezone

from pristup.perms import has, has_any


def need(*keys):
    """View needs any one of these access keys."""

    def deco(view):
        @login_required
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not has_any(request.user, *keys):
                raise PermissionDenied(_("You don't have access to that page. Ask the administrator."))
            return view(request, *args, **kwargs)

        return inner

    return deco


def can(request, key):
    return has(request.user, key)


def parse_date(s, default=None):
    if not s:
        return default
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d.%m.%Y", "%d.%m.%Y."):
        try:
            return dt.datetime.strptime(str(s).strip(), fmt).date()
        except ValueError:
            continue
    return default


def tax_years(today=None):
    """Years offered for tax statements: last year first after Dec 31, plus earlier years that have donations."""
    from .. import models

    t = today or timezone.localdate()
    first = models.Donation.objects.order_by("date").values_list("date", flat=True).first()
    lo = first.year if first else t.year - 1
    return list(range(t.year, min(lo, t.year - 1) - 1, -1))


def default_tax_year(today=None):
    t = today or timezone.localdate()
    return t.year - 1 if t.month <= 6 else t.year


def read_only_stop(request, *records, back="/"):
    """If any record is read-only, say so and go back instead of changing it. Returns a redirect or None."""
    from django.contrib import messages
    from django.shortcuts import redirect

    for r in records:
        if r is not None and getattr(r, "read_only", False):
            messages.error(request, _("%(name)s is read-only, so nothing was changed. An administrator can unlock it on its page.")
                           % {"name": getattr(r, "name", None) or getattr(r, "display_name", "")})
            return redirect(back)
    return None
