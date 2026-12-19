import datetime as dt
import os
import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import backup, lockout, totp
from .models import BackupRun, FailedLogin, SecurityEvent, SecuritySettings, TwoFactor

PW = "a-long-password-1"


def make_user(name, *perms, superuser=False):
    u = User.objects.create_user(name, password=PW, is_superuser=superuser)
    if perms:
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="pristup", codename__in=perms))
    return User.objects.get(pk=u.pk)


class TotpTests(TestCase):
    SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"   # RFC 6238 test key "12345678901234567890"

    def test_rfc_vectors_and_no_replay(self):
        self.assertEqual(totp.code_at(self.SECRET, 59 // 30), "287082")
        self.assertEqual(totp.code_at(self.SECRET, 1111111109 // 30), "081804")
        step = totp.verify(self.SECRET, "081804", t=1111111109)
        self.assertEqual(step, 1111111109 // 30)
        self.assertIsNone(totp.verify(self.SECRET, "081804", last_step=step, t=1111111109))   # same code twice: refused
        self.assertIsNone(totp.verify(self.SECRET, "000000", t=1111111109))
        self.assertTrue(totp.otpauth_uri(totp.new_secret(), "alija").startswith("otpauth://totp/"))


class LockoutTests(TestCase):
    def setUp(self):
        self.u = make_user("alija", "don_enter")

    def login(self, pw):
        # wrong tries typed with a capital letter still count against "alija"
        return self.client.post("/login/", {"username": "alija" if pw == PW else "Alija", "password": pw})

    def test_five_wrong_passwords_lock_even_the_right_one(self):
        for _i in range(5):
            self.assertEqual(self.login("wrong").status_code, 200)
        self.assertEqual(FailedLogin.objects.filter(username="alija").count(), 5)
        self.assertTrue(SecurityEvent.objects.filter(kind="login_locked").exists())
        r = self.login(PW)
        self.assertContains(r, "15")                                  # the "locked for 15 minutes" message
        self.assertNotIn("_auth_user_id", self.client.session)
        lockout.clear("alija")
        self.assertEqual(self.login(PW).status_code, 302)

    def test_lock_expires_and_good_sign_in_clears(self):
        for _i in range(4):
            self.login("wrong")
        self.assertEqual(self.login(PW).status_code, 302)
        self.assertFalse(FailedLogin.objects.filter(username="alija").exists())
        for _i in range(5):
            FailedLogin.objects.create(username="alija", at=timezone.now() - dt.timedelta(minutes=16))
        self.assertFalse(lockout.is_locked("alija"))

    def test_lockout_text_can_be_turned_off(self):
        s = SecuritySettings.get()
        s.alert_phones = "314-555-0100"
        s.save()
        for _i in range(5):
            self.login("wrong")
        self.assertEqual(SecurityEvent.objects.get(kind="login_locked").texted, 1)      # on by default
        lockout.clear("alija")
        SecuritySettings.objects.update(alert_on_lockout=False)
        for _i in range(5):
            self.login("wrong")
        locks = SecurityEvent.objects.filter(kind="login_locked").order_by("at")
        self.assertEqual([e.texted for e in locks], [1, 0])                             # still logged, not texted

    def test_admin_site_is_covered_too(self):
        for _i in range(5):
            self.client.post("/admin/login/", {"username": "alija", "password": "wrong"})
        self.assertTrue(lockout.is_locked("alija"))


@override_settings(SIGURNOST_REQUIRE_2FA=True)
class TwoFactorTests(TestCase):
    def setUp(self):
        self.admin = make_user("boss", superuser=True)

    def setup_2fa(self):
        self.client.force_login(self.admin)
        r = self.client.get("/donacije/")
        self.assertRedirects(r, "/sigurnost/2fa/postavi/?next=%2Fdonacije%2F", fetch_redirect_response=False)
        page = self.client.get("/sigurnost/2fa/postavi/?next=/donacije/")
        self.assertContains(page, "<svg")
        secret = self.client.session["sig_2fa_secret"]
        r = self.client.post("/sigurnost/2fa/postavi/", {"code": totp.code_at(secret, totp.now_step()), "next": "/donacije/"})
        self.assertRedirects(r, "/sigurnost/2fa/kodovi/?next=/donacije/", fetch_redirect_response=False)
        codes = self.client.get(r["Location"]).context["codes"]
        self.assertEqual(len(codes), 10)
        return secret, codes

    def test_setup_then_code_at_each_sign_in(self):
        secret, codes = self.setup_2fa()
        self.assertEqual(self.client.get("/donacije/").status_code, 200)
        self.client.logout()
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get("/donacije/"), "/sigurnost/2fa/?next=%2Fdonacije%2F", fetch_redirect_response=False)
        self.assertEqual(self.client.post("/donacije/nova/", {}).status_code, 403)        # no saving before the code
        self.assertEqual(self.client.get("/admin/").status_code, 302)                      # Django admin too
        TwoFactor.objects.filter(user=self.admin).update(last_step=0)
        r = self.client.post("/sigurnost/2fa/", {"code": totp.code_at(secret, totp.now_step()), "next": "/donacije/"})
        self.assertRedirects(r, "/donacije/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/donacije/").status_code, 200)

    def test_recovery_code_works_once_and_texts_alert(self):
        secret, codes = self.setup_2fa()
        for _round in range(2):
            self.client.logout()
            self.client.force_login(self.admin)
            r = self.client.post("/sigurnost/2fa/", {"code": codes[0], "next": "/"})
            if _round == 0:
                self.assertEqual(r.status_code, 302)
            else:
                self.assertEqual(r.status_code, 200)        # already used
        self.assertTrue(SecurityEvent.objects.filter(kind="2fa_recovery").exists())

    def test_five_wrong_codes_sign_out(self):
        self.setup_2fa()
        self.client.logout()
        self.client.force_login(self.admin)
        for _i in range(5):
            r = self.client.post("/sigurnost/2fa/", {"code": "123456", "next": "/"})
        self.assertRedirects(r, "/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(SecurityEvent.objects.filter(kind="2fa_failed").exists())

    def test_who_needs_it(self):
        clerk = make_user("clerk", "don_enter", "don_view")
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/donacije/").status_code, 200)        # no code needed
        deleter = make_user("acct", "don_admin")
        self.client.force_login(deleter)
        self.assertEqual(self.client.get("/donacije/").status_code, 302)        # can undo imports: code needed

    def test_admin_resets_someone(self):
        self.setup_2fa()
        other = make_user("acct", "don_admin")
        TwoFactor.objects.create(user=other, secret=totp.new_secret(), confirmed_at=timezone.now())
        self.client.post(f"/sigurnost/2fa/reset/{other.pk}/")
        self.assertFalse(TwoFactor.objects.filter(user=other).exists())
        self.assertTrue(SecurityEvent.objects.filter(kind="2fa_reset").exists())


@override_settings(SIGURNOST_REQUIRE_2FA=False)
class TwoFactorOffTests(TestCase):
    def test_off_by_default_admins_go_straight_in(self):
        from django.conf import settings as dj

        self.assertFalse(dj.SIGURNOST_REQUIRE_2FA)
        admin = make_user("boss", superuser=True)
        TwoFactor.objects.create(user=admin, secret=totp.new_secret(), confirmed_at=timezone.now())   # even if set up earlier
        self.client.force_login(admin)
        self.assertEqual(self.client.get("/donacije/").status_code, 200)
        self.assertRedirects(self.client.get("/sigurnost/2fa/postavi/?next=/donacije/"), "/donacije/", fetch_redirect_response=False)
        page = self.client.get("/sigurnost/")
        self.assertNotContains(page, "/sigurnost/2fa/kodovi/")
        self.assertNotContains(page, "/sigurnost/2fa/reset/")


class KeepTests(TestCase):
    def test_rotation_keeps_7_daily_4_weekly_12_monthly(self):
        start = dt.datetime(2025, 1, 1, 2, 0)
        names = [f"bic-backup-{start + dt.timedelta(days=i):%Y-%m-%d-%H%M}.zip" for i in range(500)]
        names += ["bic-backup-2026-05-15-1430.zip", "notes.txt"]           # a second one that day, and a foreign file
        keep = backup.keep_set(names)
        self.assertIn("bic-backup-2026-05-15-1430.zip", keep)          # newest of the last day
        self.assertNotIn(names[499], keep)                                 # the earlier one that day goes
        self.assertIn("notes.txt", keep)
        ours = [n for n in keep if n.startswith("bic-")]
        self.assertLessEqual(len(ours), 7 + 4 + 12)
        self.assertGreaterEqual(len(ours), 12)
        newest_days = sorted(names[:500])[-7:-1]
        self.assertTrue(set(newest_days) <= keep)
        months = {n[11:18] for n in ours}
        self.assertEqual(len(months), 12)


class FakeDrive:
    files = {}

    def __init__(self, token):
        pass

    def ensure_folder(self, folder_id=""):
        return "folder1"

    def upload(self, path, name, folder):
        import shutil

        keep = os.path.join(tempfile.gettempdir(), "sig-test-" + name)
        shutil.copy(path, keep)
        FakeDrive.files[name] = keep
        return "file-" + name

    def list(self, folder):
        return [{"id": "file-" + n, "name": n} for n in FakeDrive.files]

    def trash(self, file_id):
        FakeDrive.files.pop(file_id[5:], None)

    def email(self):
        return "admin@bicstl.com"


@mock.patch.dict(os.environ, {"BACKUP_PASSPHRASE": "correct horse battery", "GOOGLE_CLIENT_ID": "id", "GOOGLE_CLIENT_SECRET": "x"})
@mock.patch("sigurnost.gdrive.Drive", FakeDrive)
class BackupTests(TestCase):
    def setUp(self):
        FakeDrive.files = {f"bic-backup-2024-0{m}-01-0200.zip": "" for m in range(1, 10)}    # old ones, rotated away
        FakeDrive.files.update({f"bic-backup-2025-{m:02d}-01-0200.zip": "" for m in range(1, 13)})
        s = SecuritySettings.get()
        s.drive_refresh_token, s.alert_phones = "tok", "314-555-0100"
        s.save()
        from donacije.models import Donation, Fund
        from donacije.services import core, people

        h, _p = people.household_from_name("Senad i Amra Hodzic")
        core.save_new(Donation(date=timezone.localdate(), household=h, method="Cash"),
                      [{"fund": Fund.objects.first(), "amount": Decimal("150"), "note": "", "membership_year": None}])

    def test_backup_runs_encrypted_and_rotates(self):
        r = backup.run(BackupRun.objects.create(trigger="manual"))
        self.assertEqual(r.status, "ok", r.error)
        self.assertGreater(r.size_bytes, 1000)
        self.assertTrue(r.summary.startswith("1 "), r.summary)        # 1 receipt (in either language)
        path = FakeDrive.files[r.file_name]
        out = os.path.join(tempfile.mkdtemp(), "x.json")
        with self.assertRaises(RuntimeError):
            backup.read_zip(path, "wrong password", out)
        backup.read_zip(path, "correct horse battery", out)
        with open(out) as f:
            self.assertIn('"donacije.donation"', f.read())
        self.assertNotIn("bic-backup-2024-01-01-0200.zip", FakeDrive.files)        # older than 12 months: trashed
        self.assertIn("bic-backup-2025-12-01-0200.zip", FakeDrive.files)
        self.assertGreater(r.removed_old, 0)
        call_command("restore_backup", path, "--check", stdout=open(os.devnull, "w"))

    def test_failure_is_recorded_and_texted(self):
        with mock.patch.dict(os.environ, {"BACKUP_PASSPHRASE": "short"}):
            r = backup.run(BackupRun.objects.create(trigger="nightly"))
        self.assertEqual(r.status, "failed")
        ev = SecurityEvent.objects.get(kind="backup_failed")
        self.assertEqual(ev.texted, 1)

    def test_nightly_schedule(self):
        s = SecuritySettings.get()
        tz = timezone.get_current_timezone()
        early = timezone.make_aware(dt.datetime(2026, 12, 14, 1, 30), tz)
        late = timezone.make_aware(dt.datetime(2026, 12, 14, 2, 5), tz)
        self.assertIsNone(backup.take_next(early))
        with mock.patch("django.utils.timezone.now", return_value=late):
            r = backup.take_next(late)
            self.assertIsNotNone(r)
            BackupRun.objects.filter(pk=r.pk).update(status="ok", created_at=late)
            self.assertIsNone(backup.take_next(late + dt.timedelta(hours=3)))            # once a day
        s.backup_enabled = False
        s.save()
        manual = BackupRun.objects.create(trigger="manual", status="queued")
        self.assertEqual(backup.take_next().pk, manual.pk)                            # by hand still works

    def test_download_and_page(self):
        admin = make_user("boss", superuser=True)
        self.client.force_login(admin)
        page = self.client.get("/sigurnost/")
        self.assertContains(page, "/sigurnost/drive/povratak/")
        r = self.client.post("/sigurnost/backup/preuzmi/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        data = b"".join(r.streaming_content)
        self.assertEqual(data[:2], b"PK")
        self.assertTrue(SecurityEvent.objects.filter(kind="backup_download", texted=1).exists())
        self.assertEqual(self.client.post("/sigurnost/backup/sada/").status_code, 302)
        self.assertTrue(BackupRun.objects.filter(status="queued", trigger="manual").exists())
        clerk = make_user("clerk", "don_enter")
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/sigurnost/").status_code, 403)

    def test_drive_connect_flow(self):
        admin = make_user("boss", superuser=True)
        self.client.force_login(admin)
        r = self.client.get("/sigurnost/drive/spoji/")
        self.assertIn("accounts.google.com", r["Location"])
        self.assertIn("drive.file", r["Location"])
        state = self.client.session["sig_drive_state"]
        bad = self.client.get("/sigurnost/drive/povratak/", {"state": "nope", "code": "c"})
        self.assertEqual(bad.status_code, 302)
        with mock.patch("sigurnost.gdrive.exchange_code", return_value=("refresh-1", "access")):
            self.client.get("/sigurnost/drive/spoji/")
            state = self.client.session["sig_drive_state"]
            self.client.get("/sigurnost/drive/povratak/", {"state": state, "code": "c"})
        s = SecuritySettings.get()
        self.assertEqual((s.drive_refresh_token, s.drive_email), ("refresh-1", "admin@bicstl.com"))


class TrashAndBrakeTests(TestCase):
    def setUp(self):
        from donacije.models import Donation, Fund
        from donacije.services import core, people

        self.h, _p = people.household_from_name("Senad i Amra Hodzic")
        self.f1, self.f2 = Fund.objects.all()[:2]
        self.make = lambda amt="150": core.save_new(Donation(date=timezone.localdate(), household=self.h, method="Check", check_no="77"), [
            {"fund": self.f1, "amount": Decimal(amt), "note": "x", "membership_year": None},
            {"fund": self.f2, "amount": Decimal("25"), "note": "", "membership_year": None}])
        self.admin = make_user("boss", superuser=True)
        self.client.force_login(self.admin)
        s = SecuritySettings.get()
        s.alert_phones, s.delete_limit = "314-555-0100", 2
        s.save()

    def test_delete_to_trash_and_restore_exactly(self):
        from donacije.models import DeletedDonation, Donation

        d = self.make()
        num, total = d.number, d.total
        r = self.client.post(f"/donacije/{d.key}/obrisi/", {"reason": "duplicate"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Donation.objects.filter(number=num).exists())
        t = DeletedDonation.objects.get(number=num)
        self.assertContains(self.client.get("/donacije/obrisane/"), f"/donacije/obrisane/{t.pk}/vrati/")
        self.assertEqual(SecurityEvent.objects.get(kind="receipt_deleted").texted, 1)
        self.client.post(f"/donacije/obrisane/{t.pk}/vrati/")
        back = Donation.objects.get(number=num)
        self.assertEqual((back.total, back.check_no, back.household_id, back.lines.count()), (total, "77", self.h.pk, 2))
        self.assertEqual(sorted(back.lines.values_list("amount", flat=True)), [Decimal("25"), Decimal("150")])
        r = self.client.post(f"/donacije/obrisane/{t.pk}/vrati/")
        self.assertEqual(Donation.objects.filter(number=num).count(), 1)             # not twice

    def test_trash_empties_after_30_days(self):
        from donacije.models import DeletedDonation
        from donacije.services import core

        d = self.make()
        core.delete(d, "test", self.admin)
        DeletedDonation.objects.update(deleted_at=timezone.now() - dt.timedelta(days=31))
        self.assertFalse(DeletedDonation.objects.get().can_restore)
        core.purge_trash()
        self.assertFalse(DeletedDonation.objects.exists())

    def test_brake_stops_mass_deleting(self):
        from donacije.models import Donation

        ds = [self.make(str(100 + i)) for i in range(4)]
        for d in ds[:2]:
            self.client.post(f"/donacije/{d.key}/obrisi/", {"reason": "x"})
        self.client.post(f"/donacije/{ds[2].key}/obrisi/", {"reason": "x"})
        self.assertTrue(Donation.objects.filter(pk=ds[2].pk).exists())               # third in an hour: refused
        self.assertEqual(SecurityEvent.objects.filter(kind="delete_brake").count(), 1)
        self.client.post(f"/donacije/{ds[3].key}/obrisi/", {"reason": "x"})
        self.assertEqual(SecurityEvent.objects.filter(kind="delete_brake").count(), 1)  # one text, not one per try

    def test_new_administrator_alert_and_text_cap(self):
        from poruke.models import Recipient

        self.client.post("/korisnici/novi/", {"username": "newboss", "password": "another-password-9", "is_active": "on", "is_superuser": "on"})
        ev = SecurityEvent.objects.get(kind="admin_granted")
        self.assertEqual(ev.texted, 1)
        self.assertTrue(Recipient.objects.filter(phone="+13145550100").exists())
        from .alerts import record

        for _i in range(30):
            record("x", "flood", text=True)
        self.assertLessEqual(sum(SecurityEvent.objects.values_list("texted", flat=True)), 20)
