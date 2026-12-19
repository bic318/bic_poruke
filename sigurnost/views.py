import os
import secrets
import tempfile

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST

from . import backup, gdrive, lockout, totp, twofa
from .alerts import client_ip, record
from .models import BackupRun, SecurityEvent, SecuritySettings, TwoFactor

User = get_user_model()


def _admin(request):
    if not request.user.is_superuser:
        raise PermissionDenied(_("Only the administrator can open this page."))


class SettingsForm(forms.ModelForm):
    class Meta:
        model = SecuritySettings
        fields = ["alert_phones", "alert_on_lockout", "delete_limit", "backup_enabled", "backup_hour"]
        widgets = {"alert_phones": forms.Textarea(attrs={"rows": 3, "placeholder": "314-555-0100"})}

    def clean_backup_hour(self):
        h = self.cleaned_data["backup_hour"]
        if h > 23:
            raise forms.ValidationError(_("Use an hour from 0 to 23."))
        return h

    def clean_alert_phones(self):
        from poruke.services.phones import try_normalize

        bad = [ln.strip() for ln in self.cleaned_data["alert_phones"].replace(",", "\n").splitlines()
               if ln.strip() and not try_normalize(ln.strip())[0]]
        if bad:
            raise forms.ValidationError(_("Not a valid US phone number: %(p)s") % {"p": ", ".join(bad)})
        return self.cleaned_data["alert_phones"]

    def clean_delete_limit(self):
        n = self.cleaned_data["delete_limit"]
        if n < 1:
            raise forms.ValidationError(_("At least 1."))
        return n


@login_required
def home(request):
    _admin(request)
    s = SecuritySettings.get()
    form = SettingsForm(request.POST or None, instance=s)
    if request.method == "POST" and form.is_valid():
        form.save()
        record("settings", _("Security settings changed."), request=request)
        messages.success(request, _("Saved."))
        return redirect("sig_home")
    runs = list(BackupRun.objects.all()[:20])
    users = []
    for u in User.objects.filter(is_active=True).order_by("username"):
        tf = TwoFactor.objects.filter(user=u, confirmed_at__isnull=False).first()
        users.append({"u": u, "required": twofa.required(u), "on": tf is not None, "since": tf.confirmed_at if tf else None,
                      "codes_left": len(tf.recovery) if tf else 0})
    last_ok = BackupRun.objects.filter(status="ok").order_by("-finished_at").first()
    return render(request, "sigurnost/home.html", {
        "nav": "security", "form": form, "s": s, "runs": runs, "users": users, "last_ok": last_ok,
        "busy": BackupRun.objects.filter(status__in=["queued", "running"]).exists(),
        "google_ready": gdrive.configured(), "passphrase_ok": backup.passphrase_ok(),
        "redirect_uri": request.build_absolute_uri(reverse("sig_drive_callback")),
        "locked": lockout.locked_now(), "events": SecurityEvent.objects.select_related("user")[:60],
        "keep": (backup.KEEP_DAILY, backup.KEEP_WEEKLY, backup.KEEP_MONTHLY), "phones": s.phones(),
        "twofa_on": _twofa_on(),
    })


@login_required
@require_POST
def backup_now(request):
    _admin(request)
    if not BackupRun.objects.filter(status__in=["queued", "running"]).exists():
        BackupRun.objects.create(trigger="manual", status="queued", requested_by=request.user)
        record("backup_requested", _("Backup started by hand."), request=request)
    messages.success(request, _("The backup starts within a minute and takes about a minute. This page shows when it is done."))
    return redirect("sig_home")


@login_required
@require_POST
def backup_download(request):
    """The same encrypted backup, straight to this computer (works without Google Drive)."""
    _admin(request)
    if not backup.passphrase_ok():
        messages.error(request, _("Set BACKUP_PASSPHRASE (at least 12 characters) in the Render environment first."))
        return redirect("sig_home")
    tmp = tempfile.mkdtemp()
    js, zp = os.path.join(tmp, backup.INNER), os.path.join(tmp, backup.file_name())
    try:
        backup.dump_json(js)
        backup.make_zip(js, zp, backup.passphrase())
    finally:
        if os.path.exists(js):
            os.remove(js)
    f = open(zp, "rb")
    os.remove(zp)       # the open file stays readable; nothing is left on the server
    os.rmdir(tmp)
    record("backup_download", _("A full backup was made for download to a computer."), request=request, text=True)
    return FileResponse(f, as_attachment=True, filename=os.path.basename(zp), content_type="application/zip")


@login_required
def drive_connect(request):
    _admin(request)
    if not gdrive.configured():
        messages.error(request, _("Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in the Render environment first (see the steps on this page)."))
        return redirect("sig_home")
    state = secrets.token_urlsafe(24)
    request.session["sig_drive_state"] = state
    return redirect(gdrive.auth_url(request.build_absolute_uri(reverse("sig_drive_callback")), state))


@login_required
def drive_callback(request):
    _admin(request)
    state = request.session.pop("sig_drive_state", None)
    if not state or request.GET.get("state") != state:
        messages.error(request, _("The Google answer didn't match this sign-in. Try connecting again."))
        return redirect("sig_home")
    if request.GET.get("error") or not request.GET.get("code"):
        messages.error(request, _("Google Drive was not connected: %(e)s") % {"e": request.GET.get("error", "?")})
        return redirect("sig_home")
    try:
        token, _access = gdrive.exchange_code(request.GET["code"], request.build_absolute_uri(reverse("sig_drive_callback")))
        email = gdrive.Drive(token).email()
    except gdrive.DriveError as e:
        messages.error(request, _("Google Drive was not connected: %(e)s") % {"e": e})
        return redirect("sig_home")
    s = SecuritySettings.get()
    s.drive_refresh_token, s.drive_email, s.drive_folder_id = token, email, ""
    s.drive_connected_at, s.drive_connected_by = timezone.now(), request.user
    s.save()
    record("drive_connected", _("Google Drive connected for backups (%(e)s).") % {"e": email or "?"}, request=request, text=True)
    messages.success(request, _("Google Drive is connected. The first backup runs tonight, or press “Back up now”."))
    return redirect("sig_home")


@login_required
@require_POST
def drive_disconnect(request):
    _admin(request)
    s = SecuritySettings.get()
    if s.drive_refresh_token:
        gdrive.Drive(s.drive_refresh_token).revoke()
    s.drive_refresh_token = s.drive_email = s.drive_folder_id = ""
    s.drive_connected_at = None
    s.save()
    record("drive_disconnected", _("Google Drive disconnected – no more nightly backups."), request=request, text=True)
    messages.success(request, _("Google Drive is disconnected. Backups already in Drive stay there."))
    return redirect("sig_home")


@login_required
@require_POST
def alert_test(request):
    _admin(request)
    ev = record("alert_test", _("Test alert. Security texts reach this phone."), request=request, text=True)
    if ev.texted:
        messages.success(request, _("Test alert sent to %(n)s phone(s).") % {"n": ev.texted})
    else:
        messages.error(request, _("No text went out. Add a phone above, save, and check that texting works."))
    return redirect("sig_home")


@login_required
@require_POST
def unlock(request):
    _admin(request)
    name = request.POST.get("username", "")
    lockout.clear(name)
    record("unlock", _("Sign-in unlocked for “%(u)s”.") % {"u": name}, request=request)
    messages.success(request, _("“%(u)s” can sign in again.") % {"u": name})
    return redirect("sig_home")


# ---- two-step sign-in (only while SIGURNOST_REQUIRE_2FA is on) -----------------------------

def _twofa_on():
    return bool(getattr(settings, "SIGURNOST_REQUIRE_2FA", False))


def _off(request):
    """Two-step sign-in is switched off: its pages just go on to where the user was headed."""
    return redirect(_next(request))

def _next(request):
    nxt = request.POST.get("next") or request.GET.get("next") or "/"
    return nxt if url_has_allowed_host_and_scheme(nxt, {request.get_host()}, request.is_secure()) else "/"


class CodeForm(forms.Form):
    code = forms.CharField(label=_l("Code"), max_length=20,
                           widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric", "autofocus": True}))


@login_required
def twofa_setup(request):
    if not _twofa_on():
        return _off(request)
    user = request.user
    if twofa.enrolled(user) and not twofa.passed(request):
        return redirect(f"{reverse('sig_2fa')}?next={_next(request)}")
    secret = request.session.get("sig_2fa_secret") or totp.new_secret()
    request.session["sig_2fa_secret"] = secret
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if totp.verify(secret, form.cleaned_data["code"]):
            codes = twofa.enable(user, secret)
            request.session.pop("sig_2fa_secret", None)
            twofa.mark_passed(request)
            request.session["sig_2fa_new_codes"] = codes
            record("2fa_on", _("Two-step sign-in turned on."), request=request)
            return redirect(f"{reverse('sig_2fa_codes')}?next={_next(request)}")
        form.add_error("code", _("That code doesn't match. Check the time on your phone and try the newest code."))
    import segno

    uri = totp.otpauth_uri(secret, user.get_username())
    qr = segno.make(uri, error="m").svg_inline(scale=5, dark="#14382A")
    pretty = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
    return render(request, "sigurnost/2fa_setup.html", {"form": form, "qr": qr, "secret": pretty, "next": _next(request),
                                                        "required": twofa.required(user), "bare": True})


@login_required
def twofa_verify(request):
    if not _twofa_on():
        return _off(request)
    user = request.user
    tf = twofa.enrolled(user)
    if tf is None:
        return redirect(f"{reverse('sig_2fa_setup')}?next={_next(request)}")
    if twofa.passed(request):
        return redirect(_next(request))
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        how = twofa.check_code(tf, form.cleaned_data["code"])
        if how:
            twofa.mark_passed(request)
            request.session.pop("sig_2fa_bad", None)
            if how == "recovery":
                record("2fa_recovery", _("A recovery code was used to sign in (%(n)s left).") % {"n": len(tf.recovery)},
                       request=request, text=True)
                messages.warning(request, _("You used a recovery code. %(n)s are left.") % {"n": len(tf.recovery)})
            return redirect(_next(request))
        bad = request.session.get("sig_2fa_bad", 0) + 1
        request.session["sig_2fa_bad"] = bad
        if bad >= 5:
            name = user.get_username()
            lockout.add_failure(name, client_ip(request))
            record("2fa_failed", _("Five wrong two-step codes for “%(u)s” – signed out.") % {"u": name}, request=request, text=True)
            logout(request)
            messages.error(request, _("Too many wrong codes. Sign in again."))
            return redirect("login")
        form.add_error("code", _("That code doesn't match. Try the newest code in the app, or a recovery code."))
    return render(request, "sigurnost/2fa_verify.html", {"form": form, "next": _next(request), "bare": True})


@login_required
def twofa_codes(request):
    if not _twofa_on():
        return _off(request)
    """Recovery codes: shown once right after they are made."""
    tf = twofa.enrolled(request.user)
    if tf is None or not twofa.passed(request):
        return redirect("sig_2fa")
    if request.method == "POST":
        codes = twofa.enable(request.user, tf.secret)
        request.session["sig_2fa_new_codes"] = codes
        record("2fa_codes", _("New recovery codes made."), request=request)
        return redirect(f"{reverse('sig_2fa_codes')}?next={_next(request)}")
    codes = request.session.pop("sig_2fa_new_codes", None)
    return render(request, "sigurnost/2fa_codes.html", {"codes": codes, "left": len(tf.recovery), "next": _next(request), "bare": True})


@login_required
@require_POST
def twofa_reset(request, pk):
    _admin(request)
    u = get_object_or_404(User, pk=pk)
    twofa.reset(u)
    record("2fa_reset", _("Two-step sign-in reset for “%(u)s” – they set it up again at the next sign-in.") % {"u": u.get_username()},
           request=request, text=True)
    messages.success(request, _("Two-step sign-in was reset for %(u)s.") % {"u": u.get_username()})
    return redirect(request.POST.get("back") or "sig_home")
