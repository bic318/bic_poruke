from django.core.management.base import BaseCommand

from sigurnost import backup
from sigurnost.models import BackupRun


class Command(BaseCommand):
    help = "Run a backup to Google Drive right now (the same as the button on the Security page)."

    def handle(self, *args, **opts):
        r = backup.run(BackupRun.objects.create(trigger="manual", status="queued"))
        self.stdout.write(f"{r.status}: {r.file_name} {r.size_bytes:,} bytes {r.error}")
