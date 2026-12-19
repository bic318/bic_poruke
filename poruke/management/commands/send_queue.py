import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from poruke import hooks
from poruke.services.sender import process_queue

log = logging.getLogger("poruke.sender")


class Command(BaseCommand):
    help = "Send queued messages. Use --loop to keep running (Render web service or worker)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running and check every few seconds.")
        parser.add_argument("--interval", type=int, default=10, help="Seconds between checks in --loop mode.")

    def handle(self, *args, **opts):
        if not opts["loop"]:
            n = process_queue()
            self.stdout.write(f"Sent {n} text(s).")
            hooks.run_background_jobs()
            return
        self.stdout.write("Sender loop started.")
        while True:
            try:
                close_old_connections()
                n = process_queue(max_seconds=55)
                if n:
                    log.info("Sent %s text(s)", n)
                hooks.run_background_jobs(max_seconds=40)
            except Exception:  # keep the loop alive; the error is logged
                log.exception("Sender loop error")
            time.sleep(opts["interval"])
