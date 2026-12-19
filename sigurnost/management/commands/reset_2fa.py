from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from sigurnost import twofa
from sigurnost.alerts import record


class Command(BaseCommand):
    help = "Turn off two-step sign-in for a user who lost their phone and recovery codes (they set it up again at the next sign-in)."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, username, **opts):
        u = get_user_model().objects.filter(username__iexact=username).first()
        if not u:
            raise CommandError(f"No user {username}")
        twofa.reset(u)
        record("2fa_reset", f"Two-step sign-in reset for “{u.get_username()}” from the server console.", text=True)
        self.stdout.write(self.style.SUCCESS(f"Reset for {u.get_username()}."))
