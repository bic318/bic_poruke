"""Refresh automatic Poruke lists and link people to Poruke contacts by phone.

Lists already update after every donation and life event; run this on January 1
(or any time) so the year in the list names rolls over even before the first donation:

    python manage.py donacije_sync
"""
from django.core.management.base import BaseCommand

from donacije.services import autolists, people


class Command(BaseCommand):
    help = "Link people to Poruke contacts and refresh the automatic lists."

    def handle(self, *args, **options):
        n = people.link_all_contacts()
        autolists.sync_all()
        self.stdout.write(f"Linked {n} people; automatic lists refreshed.")
