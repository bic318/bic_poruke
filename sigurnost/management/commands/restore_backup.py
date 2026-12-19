"""Open a backup ZIP and (optionally) load it into the database.

  python manage.py restore_backup bic-backup-2026-12-14-0200.zip --check
      Opens the file with BACKUP_PASSPHRASE and counts what is inside. Changes nothing.

  python manage.py restore_backup bic-backup-2026-12-14-0200.zip --replace-everything
      Empties the database this site points at (DATABASE_URL) and loads the backup into it.
      Use it on a NEW, empty database (run `python manage.py migrate` on it first), then point the
      site at that database. The passphrase comes from BACKUP_PASSPHRASE or --passphrase.
"""
import collections
import json
import os
import tempfile

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from sigurnost import backup


class Command(BaseCommand):
    help = "Check or restore an encrypted BIC Portal backup (ZIP)."

    def add_arguments(self, parser):
        parser.add_argument("zipfile")
        parser.add_argument("--passphrase", default="")
        parser.add_argument("--check", action="store_true", help="Only open the file and count what is inside.")
        parser.add_argument("--replace-everything", action="store_true", help="Empty this database and load the backup.")

    def handle(self, *args, zipfile, passphrase, check, replace_everything, **opts):
        pw = passphrase or backup.passphrase()
        if not pw:
            raise CommandError("Give the backup password with --passphrase or BACKUP_PASSPHRASE.")
        if not (check or replace_everything):
            raise CommandError("Add --check (look only) or --replace-everything (empty this database and load the backup).")
        with tempfile.TemporaryDirectory() as tmp:
            js = os.path.join(tmp, backup.INNER)
            try:
                backup.read_zip(zipfile, pw, js)
            except RuntimeError as e:
                raise CommandError(f"Could not open the backup (wrong password?): {e}")
            with open(js, encoding="utf-8") as f:
                counts = collections.Counter(o["model"] for o in json.load(f))
            for model, n in sorted(counts.items(), key=lambda x: -x[1])[:15]:
                self.stdout.write(f"  {n:>8,}  {model}")
            self.stdout.write(f"  {sum(counts.values()):>8,}  rows in all")
            if check:
                return
            self.stdout.write("Emptying the database and loading the backup …")
            call_command("flush", interactive=False, verbosity=0)
            call_command("loaddata", js, verbosity=0)
            self.stdout.write(self.style.SUCCESS("Restored. Sign in with the usernames and passwords from the backup."))
