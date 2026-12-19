"""Nightly backup: every table exported, packed in a password-protected ZIP (AES-256), uploaded to
Google Drive, and old copies thinned out to 7 daily, 4 weekly and 12 monthly backups.

The ZIP opens on a Mac with Keka or The Unarchiver (Archive Utility can't open AES ZIPs) using the
BACKUP_PASSPHRASE set on Render. `manage.py restore_backup <file>` loads it into an empty database."""
import datetime as dt
import logging
import os
import re
import tempfile
import time

from django.core.management import call_command
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from . import gdrive
from .alerts import record
from .models import BackupRun, SecuritySettings

log = logging.getLogger("sigurnost")
NAME_RE = re.compile(r"^bic-backup-(\d{4})-(\d{2})-(\d{2})-(\d{4})\.zip$")
INNER = "bic-backup.json"
EXCLUDE = ["contenttypes", "auth.permission", "sessions", "admin.logentry", "pristup.access", "sigurnost.failedlogin"]
KEEP_DAILY, KEEP_WEEKLY, KEEP_MONTHLY = 7, 4, 12
STUCK_AFTER = dt.timedelta(hours=2)
RETRIES_PER_DAY = 3


def passphrase():
    return os.environ.get("BACKUP_PASSPHRASE", "")


def passphrase_ok():
    return len(passphrase()) >= 12


def file_name(when=None):
    t = timezone.localtime(when)
    return f"bic-backup-{t:%Y-%m-%d-%H%M}.zip"


# ---- making the file -----------------------------------------------------------------------

def dump_json(path):
    call_command("dumpdata", natural_foreign=True, exclude=EXCLUDE, output=path, verbosity=0)


def make_zip(json_path, zip_path, password):
    import pyzipper

    with pyzipper.AESZipFile(zip_path, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(password.encode())
        z.write(json_path, INNER)


def read_zip(zip_path, password, out_path):
    import pyzipper

    with pyzipper.AESZipFile(zip_path) as z:
        z.setpassword(password.encode())
        with z.open(INNER) as src, open(out_path, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)


def summary():
    try:
        from donacije.models import Donation, Household, Person

        return _("%(d)s receipts, %(h)s households, %(p)s people") % {
            "d": f"{Donation.objects.count():,}", "h": f"{Household.objects.count():,}", "p": f"{Person.objects.count():,}"}
    except Exception:  # noqa: BLE001 - donations add-on not installed
        return ""


# ---- which old backups to keep -------------------------------------------------------------

def parse_when(name):
    m = NAME_RE.match(name or "")
    if not m:
        return None
    y, mo, d, hm = m.groups()
    return dt.datetime(int(y), int(mo), int(d), int(hm[:2]), int(hm[2:]))


def keep_set(names):
    """Names to keep: newest per day for the last 7 days that have a backup, newest per week for
    the last 4 weeks, newest per month for the last 12 months. Names not made by us are always kept."""
    dated = sorted(((parse_when(n), n) for n in names if parse_when(n)), reverse=True)
    keep = {n for n in names if not parse_when(n)}
    for key, limit in ((lambda w: w.date(), KEEP_DAILY), (lambda w: w.isocalendar()[:2], KEEP_WEEKLY),
                       (lambda w: (w.year, w.month), KEEP_MONTHLY)):
        seen = []
        for when, n in dated:
            k = key(when)
            if k not in seen:
                if len(seen) == limit:
                    break
                seen.append(k)
                keep.add(n)
    return keep


# ---- running ------------------------------------------------------------------------------

def run(backup_run):
    s = SecuritySettings.get()
    r = backup_run
    r.status, r.started_at, r.error = BackupRun.Status.RUNNING, timezone.now(), ""
    r.save(update_fields=["status", "started_at", "error"])
    t0 = time.time()
    try:
        if not passphrase_ok():
            raise RuntimeError(_("Set BACKUP_PASSPHRASE (at least 12 characters) in the Render environment first."))
        if not (gdrive.configured() and s.drive_connected):
            raise RuntimeError(_("Google Drive is not connected."))
        drive = gdrive.Drive(s.drive_refresh_token)
        with tempfile.TemporaryDirectory() as tmp:
            js, zp = os.path.join(tmp, INNER), os.path.join(tmp, file_name())
            dump_json(js)
            make_zip(js, zp, passphrase())
            os.remove(js)
            r.file_name, r.size_bytes, r.summary = os.path.basename(zp), os.path.getsize(zp), summary()
            folder = drive.ensure_folder(s.drive_folder_id)
            if folder != s.drive_folder_id:
                SecuritySettings.objects.filter(pk=s.pk).update(drive_folder_id=folder)
            r.drive_file_id = drive.upload(zp, r.file_name, folder)
        files = drive.list(folder)
        keep = keep_set([f["name"] for f in files]) | {r.file_name}
        removed = 0
        for f in files:
            if f["name"] not in keep:
                drive.trash(f["id"])
                removed += 1
        r.removed_old = removed
        r.status = BackupRun.Status.OK
    except Exception as e:  # noqa: BLE001 - recorded, shown on the Security page and texted
        log.exception("backup failed")
        r.status, r.error = BackupRun.Status.FAILED, str(e)[:2000]
        record("backup_failed", _("Backup failed: %(e)s") % {"e": str(e)[:200]}, text=True)
    r.finished_at = timezone.now()
    r.save()
    log.info("backup %s in %.0fs", r.status, time.time() - t0)
    return r


def _due_nightly(s, now):
    local = timezone.localtime(now)
    if not s.backup_enabled or local.hour < s.backup_hour:
        return False
    if not (s.drive_connected and gdrive.configured() and passphrase_ok()):
        return False
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    today = BackupRun.objects.filter(trigger="nightly", created_at__gte=start)
    if today.filter(status__in=["ok", "running", "queued"]).exists():
        return False
    tries = today.filter(status="failed")
    if tries.count() >= RETRIES_PER_DAY:
        return False
    last = tries.order_by("-created_at").first()
    return not last or now - last.created_at >= dt.timedelta(hours=1)


def take_next(now=None):
    """The run to do now (a waiting manual one, or tonight's), claimed so only one process runs it."""
    now = now or timezone.now()
    BackupRun.objects.filter(status="running", started_at__lt=now - STUCK_AFTER).update(
        status="failed", error="Stopped before it finished (the server restarted).", finished_at=now)
    with transaction.atomic():
        SecuritySettings.objects.select_for_update().get_or_create(pk=1)
        s = SecuritySettings.objects.get(pk=1)
        if BackupRun.objects.filter(status="running").exists():
            return None
        r = BackupRun.objects.filter(status="queued").order_by("created_at").first()
        if r is None and _due_nightly(s, now):
            r = BackupRun.objects.create(trigger="nightly", status="queued")
        if r:
            BackupRun.objects.filter(pk=r.pk).update(status="running", started_at=now)
        return r


_last_check = [0.0]


def background_job(max_seconds=40):
    """Called by the sender loop. Looks at most once a minute; a backup itself takes about a minute."""
    if time.time() - _last_check[0] < 60:
        return 0
    _last_check[0] = time.time()
    r = take_next()
    if not r:
        return 0
    run(r)
    from . import lockout

    lockout.purge_old()
    return 1
