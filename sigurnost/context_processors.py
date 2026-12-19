from django.utils import timezone


def warnings(request):
    """A red line at the top of every page for administrators when backups aren't working."""
    user = getattr(request, "user", None)
    if not (user is not None and user.is_authenticated and user.is_superuser):
        return {}
    from django.utils.functional import SimpleLazyObject

    return {"SECURITY_WARN": SimpleLazyObject(lambda: _warn())}


def _warn():
    from django.utils.translation import gettext as _

    from . import backup, gdrive
    from .models import BackupRun, SecuritySettings

    s = SecuritySettings.get()
    if not s.backup_enabled:
        return _("Nightly backups are turned off.")
    if not (gdrive.configured() and s.drive_connected and backup.passphrase_ok()):
        return _("Nightly backups are not set up yet.")
    last = BackupRun.objects.filter(status="ok").order_by("-finished_at").first()
    if last is None:
        return "" if BackupRun.objects.exists() is False else _("No backup has finished yet.")
    if timezone.now() - last.finished_at > timezone.timedelta(hours=36):
        return _("The last good backup is from %(d)s.") % {"d": timezone.localtime(last.finished_at).strftime("%m/%d/%Y %H:%M")}
    return ""
