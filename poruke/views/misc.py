import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.cache import cache_control
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..forms import JoinForm, SettingsForm
from ..models import AppSettings, AuditLog, Contact, ContactList, MediaFile, Membership, Message
from ..permissions import require_admin
from ..services import inbound, sender

log = logging.getLogger("poruke.webhooks")
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


# --- Settings -----------------------------------------------------------------

@login_required
def settings_view(request):
    require_admin(request.user)
    s = AppSettings.get()
    form = SettingsForm(request.POST or None, instance=s)
    if request.method == "POST" and form.is_valid():
        form.save()
        AuditLog.log(request.user, "settings", "Settings changed")
        messages.success(request, _("Settings saved."))
        return redirect("settings")
    ctx = {"form": form, "nav": "settings", "backend": settings.SMS_BACKEND,
           "webhook": settings.PUBLIC_BASE_URL + "/twilio/odgovor/",
           "status_url": settings.PUBLIC_BASE_URL + "/twilio/status/",
           "audit": AuditLog.objects.select_related("user")[:30]}
    return render(request, "poruke/settings.html", ctx)


# --- Twilio webhooks ----------------------------------------------------------

def _valid_twilio_request(request):
    if settings.TWILIO_SKIP_SIGNATURE or settings.SMS_BACKEND != "twilio":
        return True
    from twilio.request_validator import RequestValidator

    validator = RequestValidator(settings.TWILIO_AUTH_TOKEN)
    url = settings.PUBLIC_BASE_URL + request.path
    return validator.validate(url, request.POST.dict(), request.headers.get("X-Twilio-Signature", ""))


@csrf_exempt
@require_POST
def twilio_inbound(request):
    if not _valid_twilio_request(request):
        log.warning("Rejected inbound webhook with a bad signature")
        return HttpResponseForbidden("Invalid signature")
    inbound.handle_inbound(request.POST.dict())
    return HttpResponse(EMPTY_TWIML, content_type="text/xml")


@csrf_exempt
@require_POST
def twilio_status(request):
    if not _valid_twilio_request(request):
        log.warning("Rejected status webhook with a bad signature")
        return HttpResponseForbidden("Invalid signature")
    inbound.handle_status(request.POST.dict())
    return HttpResponse(status=204)


# --- Pictures (public, so Twilio can fetch them) -----------------------------------

@cache_control(public=True, max_age=60 * 60 * 24 * 30)
def media_file(request, token, ext):
    m = get_object_or_404(MediaFile, token=token)
    if ext != m.ext:
        raise Http404
    resp = HttpResponse(bytes(m.data), content_type=m.content_type)
    resp["Content-Length"] = str(m.size)
    return resp


# --- Public pages -----------------------------------------------------------------

def join(request):
    form = JoinForm(request.POST or None)
    done = opted_out = False
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        when = timezone.localdate()
        contact, created = Contact.objects.get_or_create(phone=d["phone"])
        if not contact.first_name:
            contact.first_name = d["first_name"]
        if not contact.last_name:
            contact.last_name = d["last_name"]
        if contact.status != Contact.Status.OPTED_OUT:
            if not contact.opt_in_source or contact.status == Contact.Status.INVALID:
                contact.status = Contact.Status.ACTIVE
                contact.opt_in_source = _("Web sign-up form · %(date)s") % {"date": date_format(when, "SHORT_DATE_FORMAT")}
                contact.opted_in_at = timezone.now()
        contact.save()
        names = []
        for lst in d["lists"]:
            Membership.objects.get_or_create(contact=contact, contact_list=lst, defaults={
                "source": Membership.Source.WEB, "source_detail": _("Web form")})
            names.append(lst.name)
        AuditLog.log(None, "web_join", f"{contact.phone} -> {', '.join(names)}")
        if contact.status == Contact.Status.ACTIVE:
            sender.send_single(contact.phone, _("Welcome! You'll get STLIC texts for: %(lists)s.") % {"lists": ", ".join(names)},
                               contact=contact, kind=Message.Kind.AUTO)
        done = True
        opted_out = contact.status == Contact.Status.OPTED_OUT
    return render(request, "public/join.html", {"form": form, "done": done, "opted_out": opted_out})


def privacy(request):
    return render(request, "public/privacy.html")


def terms(request):
    return render(request, "public/terms.html", {"lists": ContactList.objects.filter(is_active=True, public_join=True)})


def healthz(request):
    return HttpResponse("ok")
