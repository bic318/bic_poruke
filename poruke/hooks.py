"""
Extension points for add-on apps (e.g. donacije). Poruke works without them.

list_filters: functions (user, queryset_of_ContactList) -> queryset. Used to hide
lists from users who may not see them (e.g. private automatic lists).

background_jobs: functions (max_seconds) -> int, called by the sender loop
(`manage.py send_queue --loop`) after each round of texts, e.g. emailing tax statements.
"""
import logging

list_filters = []
background_jobs = []


def run_background_jobs(max_seconds=40):
    done = 0
    for job in background_jobs:
        try:
            done += job(max_seconds=max_seconds) or 0
        except Exception:  # one add-on's problem must not stop the texts
            logging.getLogger("poruke.sender").exception("Background job %s failed", getattr(job, "__name__", job))
    return done


def visible_lists(user, qs):
    for f in list_filters:
        qs = f(user, qs)
    return qs
