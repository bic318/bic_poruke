from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class SecuritySettings(models.Model):
    """One row: where alerts go, the delete brake, and the Google Drive connection for backups."""

    alert_phones = models.TextField(_("Phones for security alerts"), blank=True,
                                    help_text=_("One per line. A text goes here when receipts are deleted, an import is undone, "
                                                "a sign-in is locked, someone is made administrator or a backup fails."))
    delete_limit = models.PositiveIntegerField(_("Receipts one user may delete per hour"), default=10)
    alert_on_lockout = models.BooleanField(_("Text the alert phones when a sign-in is locked"), default=True,
                                           help_text=_("After 5 wrong passwords for one username (or 20 from one address)."))
    backup_enabled = models.BooleanField(_("Nightly backup on"), default=True)
    backup_hour = models.PositiveSmallIntegerField(_("Backup time (hour, Chicago time)"), default=2,
                                                   help_text=_("0–23. The backup runs once a day after this hour."))
    drive_refresh_token = models.TextField(blank=True)
    drive_email = models.CharField(max_length=254, blank=True)
    drive_folder_id = models.CharField(max_length=200, blank=True)
    drive_connected_at = models.DateTimeField(null=True, blank=True)
    drive_connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = _("Security settings")

    @classmethod
    def get(cls):
        obj, _c = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def drive_connected(self):
        return bool(self.drive_refresh_token)

    def phones(self):
        from poruke.services.phones import try_normalize

        out = []
        for line in self.alert_phones.replace(",", "\n").splitlines():
            p = try_normalize(line.strip())[0] if line.strip() else None
            if p and p not in out:
                out.append(p)
        return out


class BackupRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", _("Waiting")
        RUNNING = "running", _("Running")
        OK = "ok", _("Done")
        FAILED = "failed", _("Failed")

    trigger = models.CharField(max_length=10, default="nightly")      # nightly / manual
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    file_name = models.CharField(max_length=120, blank=True)
    size_bytes = models.BigIntegerField(default=0)
    drive_file_id = models.CharField(max_length=200, blank=True)
    summary = models.CharField(max_length=300, blank=True)
    removed_old = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class FailedLogin(models.Model):
    username = models.CharField(max_length=150, db_index=True)
    ip = models.CharField(max_length=64, blank=True, db_index=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)


class TwoFactor(models.Model):
    """Two-step sign-in with an authenticator app (time-based 6-digit codes)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="twofactor")
    secret = models.CharField(max_length=64)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(default=0)            # the last code used can't be used again
    recovery = models.JSONField(default=list, blank=True)   # hashes of one-time recovery codes


class SecurityEvent(models.Model):
    """What happened: locks, alerts, two-step changes, deletes counted by the brake, backups."""

    kind = models.CharField(max_length=30, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    detail = models.CharField(max_length=500, blank=True)
    ip = models.CharField(max_length=64, blank=True)
    texted = models.PositiveSmallIntegerField(default=0)     # how many alert texts went out
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-at"]
