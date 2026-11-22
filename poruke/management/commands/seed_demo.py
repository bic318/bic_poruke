"""
Fill an empty database with sample lists, contacts and templates for trying the app.
Run only locally:  python manage.py seed_demo
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from poruke.models import Contact, ContactList, Inbound, Membership, Template

LISTS = [
    ("Announcements", "Everyone who wants general news", "STLIC", True, False),
    ("Janaza notices", "Urgent, may send outside quiet hours", "DZENAZA", True, True),
    ("Members", "Dues-paying members", None, False, False),
    ("Sisters", "Sisters' programs and halaqa", "SESTRE", True, False),
    ("Youth", "Ages 14–25", "OMLADINA", True, False),
    ("Volunteers", "Events, iftar, cleanup", "VOLONTER", True, False),
    ("Board", "Board of directors", None, False, False),
]

CONTACTS = [
    ("Amina", "Hodžić", "+13145550142", "active", ["Announcements", "Volunteers", "Sisters"]),
    ("Emir", "Begić", "+13145557720", "active", ["Volunteers", "Youth"]),
    ("Alma", "Begić", "+13145557731", "active", ["Sisters"]),
    ("Lejla", "Mujić", "+16365553391", "active", ["Announcements", "Janaza notices"]),
    ("Haris", "Kovačević", "+13145555508", "active", ["Announcements"]),
    ("Selma", "Delić", "+16185552047", "active", ["Volunteers", "Announcements", "Sisters"]),
    ("Adnan", "Softić", "+13145559910", "invalid", ["Announcements"]),
    ("Merima", "Tahirović", "+13145556634", "opted_out", ["Announcements", "Volunteers"]),
    ("Tarik", "Valjevac", "+16365552290", "active", ["Volunteers"]),
    ("Kenan", "Avdić", "+16365551185", "active", ["Volunteers", "Members"]),
    ("Jasmina", "Salihović", "+13145553017", "active", ["Members", "Board", "Announcements", "Janaza notices"]),
    ("", "", "+13145558841", "active", ["Announcements"]),
    ("Dženana", "Ibrahimović", "+13145554410", "active", ["Sisters", "Janaza notices", "Members"]),
    ("Nermin", "Čaušević", "+16365559902", "active", ["Youth", "Announcements"]),
]

TEMPLATES = [
    ("Volunteers needed", "Selam {ime}! {org} needs volunteers for [EVENT] on [DATE]. Sign up: [FULL LINK]"),
    ("Event reminder", "Selam {ime}! Reminder: [EVENT] is on [DATE] at [TIME] at {org}. See you there!"),
    ("Janaza notice", "{org}: Janaza namaz for [NAME] will be held [DAY] after [PRAYER] at the masjid. Inna lillahi wa inna ilayhi raji'un."),
    ("Schedule change", "{org}: [PROGRAM] on [DATE] is moved to [NEW TIME]. Hvala!"),
]


class Command(BaseCommand):
    help = "Add sample lists, contacts and templates (for local testing only)."

    def handle(self, *args, **opts):
        if Contact.objects.exists():
            raise CommandError("The database already has contacts; seed_demo only runs on an empty database.")
        lists = {}
        for name, desc, kw, public, urgent in LISTS:
            lists[name] = ContactList.objects.create(
                name=name, description=desc, keyword=kw, public_join=public, urgent=urgent,
                welcome_text=f"Welcome to the STLIC {name} list!" if kw else "",
            )
        for first, last, phone, status, names in CONTACTS:
            c = Contact.objects.create(
                first_name=first, last_name=last, phone=phone, status=status,
                opt_in_source="Textedly subscriber", opted_in_at=timezone.now(),
                status_note="Replied STOP" if status == "opted_out" else ("Twilio error 30006" if status == "invalid" else ""),
            )
            for n in names:
                Membership.objects.create(contact=c, contact_list=lists[n], source="import", source_detail="Demo data")
        for name, body in TEMPLATES:
            Template.objects.get_or_create(name=name, defaults={"body": body})
        amina = Contact.objects.get(phone="+13145550142")
        Inbound.objects.create(phone=amina.phone, contact=amina, body="Count me in, insha'Allah. Can I bring my son (15)?")
        Inbound.objects.create(phone="+16185554420", body="Is the masjid open for Fajr on Thanksgiving?")
        self.stdout.write(self.style.SUCCESS(f"Added {len(LISTS)} lists, {len(CONTACTS)} contacts, {len(TEMPLATES)} templates."))
