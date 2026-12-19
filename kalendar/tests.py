import datetime as dt

from django.test import TestCase
from django.utils import timezone

from donacije.tests import family, user

from .models import Assignment, Event


class CalendarTests(TestCase):
    def setUp(self):
        self.h, (self.dad, self.mom) = family("Abaz i Vezirka Beganovic")
        self.today = timezone.localdate()

    def test_access(self):
        self.client.force_login(user("nobody", "ppl_view"))
        self.assertEqual(self.client.get("/kalendar/").status_code, 302)
        self.client.force_login(user("viewer", "cal_view"))
        page = self.client.get("/kalendar/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "/kalendar/novo/")
        self.assertEqual(self.client.post("/kalendar/novo/", {"title": "x"}).status_code, 403)

    def test_add_event_assign_people_copy(self):
        self.client.force_login(user("ed", "cal_edit", "ppl_view"))
        r = self.client.post("/kalendar/novo/", {"title": "Iftar", "kind": "community", "date": self.today.isoformat(),
                                                 "start_time": "17:30", "location": "Džamija", "details": "Hrana za 200 osoba"})
        e = Event.objects.get()
        self.assertRedirects(r, f"/kalendar/d/{e.pk}/", fetch_redirect_response=False)
        month = self.client.get(f"/kalendar/?m={self.today:%Y-%m}")
        self.assertContains(month, "Iftar")
        # someone from the records, with role and task
        found = self.client.get("/kalendar/osobe/?q=Abaz").json()["results"]
        self.assertEqual(found[0]["id"], self.dad.pk)
        self.client.post(f"/kalendar/d/{e.pk}/osoba/", {"person": self.dad.pk, "name": "Abaz Beganovic", "role": "lead", "task": "hrana"})
        # someone who is not in the records: just a name and phone
        self.client.post(f"/kalendar/d/{e.pk}/osoba/", {"person": "", "name": "Kemal Gost", "phone": "314-555-0111", "role": "helper"})
        got = {(a.display_name, a.role, a.task, a.person_id is None) for a in e.assignments.all()}
        self.assertEqual(got, {("Abaz Beganovic", "lead", "hrana", False), ("Kemal Gost", "helper", "", True)})
        page = self.client.get(f"/kalendar/d/{e.pk}/")
        self.assertContains(page, "Kemal Gost")
        self.assertContains(page, "Hrana za 200 osoba")
        # shows on the person's page
        self.assertContains(self.client.get(f"/ljudi/o/{self.dad.pk}/"), "Iftar")
        # copy to next week keeps the people
        nxt = self.today + dt.timedelta(days=7)
        self.client.post(f"/kalendar/d/{e.pk}/kopiraj/", {"datum": nxt.isoformat()})
        copy = Event.objects.get(date=nxt)
        self.assertEqual(copy.assignments.count(), 2)
        # remove a person, delete the event
        a = Assignment.objects.get(event=e, name="Kemal Gost")
        self.client.post(f"/kalendar/d/{e.pk}/osoba/{a.pk}/ukloni/")
        self.assertEqual(e.assignments.count(), 1)
        self.client.post(f"/kalendar/d/{e.pk}/obrisi/")
        self.assertFalse(Event.objects.filter(pk=e.pk).exists())

    def test_multi_day_event_on_each_day(self):
        first = self.today.replace(day=1)
        Event.objects.create(title="Kamp", date=first, end_date=first + dt.timedelta(days=2))
        self.client.force_login(user("v", "cal_view"))
        page = self.client.get(f"/kalendar/?m={first:%Y-%m}")
        days = [c for w in page.context["weeks"] for c in w if c["events"]]
        self.assertEqual(len(days), 3)
