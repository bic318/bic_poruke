import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from ..models import Donation, Fund
from ..services import core
from ..tests import family, give, user

from . import services as svc
from .models import FundraisingCampaign, FundraisingDonor, FundraisingStart

TODAY = timezone.localdate()
D = Decimal


def campaign(*funds, start=None, end=None, goal="1000", **kw):
    c = FundraisingCampaign.get()
    c.enabled = True
    c.goal = D(goal)
    c.start_date = start if start is not None else TODAY - dt.timedelta(days=30)
    c.end_date = end if end is not None else TODAY + dt.timedelta(days=30)
    for k, v in kw.items():
        setattr(c, k, v)
    c.save()
    c.funds.set(funds)
    return c


class TotalsTests(TestCase):
    def setUp(self):
        self.sadaka = Fund.objects.get(name__startswith="Sadaka")
        self.vakuf = Fund.objects.get(name="Vakuf / Waqf")
        self.mem = Fund.objects.get(is_membership=True)
        self.h1, _p = family("Senad i Amra Hodzic")
        self.h2, _p = family("Hasan Hasic", phone="+13145550199")

    def test_single_and_several_funds(self):
        give(self.h1, "100", self.sadaka)
        give(self.h1, "50", self.vakuf)
        give(self.h2, "400", self.mem)          # not chosen
        c = campaign(self.sadaka)
        self.assertEqual(svc.stats(c)["donated"], D("100"))
        c.funds.set([self.sadaka, self.vakuf])
        st = svc.stats(c)
        self.assertEqual((st["donated"], st["receipts"], st["donors"]), (D("150"), 2, 1))

    def test_only_the_chosen_part_of_a_split_receipt(self):
        d = Donation(date=TODAY, household=self.h1, method="Cash")
        core.save_new(d, [{"fund": self.sadaka, "amount": D("70"), "note": "", "membership_year": None},
                          {"fund": self.mem, "amount": D("400"), "note": "", "membership_year": None}])
        c = campaign(self.sadaka)
        st = svc.stats(c)
        self.assertEqual((st["donated"], st["receipts"]), (D("70"), 1))
        self.assertEqual(svc.latest(c)[0]["amount"], D("70"))

    def test_date_boundaries_are_inclusive(self):
        start, end = TODAY - dt.timedelta(days=10), TODAY - dt.timedelta(days=2)
        for day, amt in ((start - dt.timedelta(days=1), "1"), (start, "10"), (end, "100"), (end + dt.timedelta(days=1), "1000")):
            give(self.h1, amt, self.sadaka, day)
        c = campaign(self.sadaka, start=start, end=end)
        self.assertEqual(svc.stats(c)["donated"], D("110"))

    def test_void_and_deleted_receipts_do_not_count(self):
        a = give(self.h1, "100", self.sadaka)
        b = give(self.h1, "200", self.sadaka)
        give(self.h1, "300", self.sadaka)
        c = campaign(self.sadaka)
        self.assertEqual(svc.stats(c)["donated"], D("600"))
        core.void(a, "bounced check")
        self.client.force_login(user("boss", superuser=True))
        self.client.post(f"/donacije/{b.key}/obrisi/", {"reason": "test"})
        self.assertEqual(svc.stats(c)["donated"], D("300"))       # recalculated, nothing stored

    def test_starting_amount_goal_and_cap(self):
        give(self.h1, "700", self.sadaka)
        c = campaign(self.sadaka, goal="1000", start_amount=D("200"))
        st = svc.stats(c)
        self.assertEqual((st["total"], st["pct"], st["remaining"], st["reached"]), (D("900"), 90, D("100"), False))
        give(self.h2, "250", self.sadaka)
        st = svc.stats(c)
        self.assertEqual((st["total"], st["pct"], st["bar"], st["remaining"]), (D("1150"), 115, 100, D("0")))
        self.assertTrue(st["reached"] and st["exceeded"])
        self.assertEqual(st["over_txt"], "$150")

    def test_rankings_combine_and_respect_privacy(self):
        give(self.h1, "100", self.sadaka)
        give(self.h1, "150", self.sadaka)
        give(self.h2, "200", self.sadaka)
        anon = Donation(date=TODAY, method="Cash")          # no household
        core.save_new(anon, [{"fund": self.sadaka, "amount": D("500"), "note": "", "membership_year": None}])
        c = campaign(self.sadaka)
        top = svc.top_donors(c)
        self.assertEqual([(r["name"], r["amount"]) for r in top],
                         [("Anonimni donator", D("500")), ("Senad i Amra Hodzic", D("250")), ("Hasan Hasic", D("200"))])
        FundraisingDonor.objects.create(household=self.h1, hide_name=True)
        FundraisingDonor.objects.create(household=self.h2, public_name="Porodica Hasić", hide_amount=True)
        top = svc.top_donors(c)
        self.assertEqual([r["name"] for r in top], ["Anonimni donator", "Anonimni donator", "Porodica Hasić"])
        self.assertTrue(top[2]["hide_amount"])
        self.assertEqual(svc.stats(c)["donated"], D("950"))      # anonymous gifts still count


class PageTests(TestCase):
    def setUp(self):
        self.sadaka = Fund.objects.get(name__startswith="Sadaka")
        self.h, (self.dad, _mom) = family("Senad i Amra Hodzic")
        self.dad.email = "senad@example.com"
        self.dad.save()
        self.h.address1 = "1 Main St"
        self.h.save()
        give(self.h, "250", self.sadaka)

    def test_public_page_without_sign_in(self):
        campaign(self.sadaka, goal="1000", name="Nova faza izgradnje džamije")
        r = self.client.get("/fundraising/")
        self.assertEqual(r.status_code, 200)
        for text in ("Nova faza izgradnje džamije", "Senad i Amra Hodzic", "$250", "25%", "Još $750 do cilja", "Najveći donatori",
                     "Posljednje uplate", "Hvala vam na podršci i povjerenju."):
            self.assertContains(r, text)
        for private in ("senad@example.com", "1 Main St", "5550101", self.h.code):
            self.assertNotContains(r, private)
        self.assertRedirects(self.client.get("/fundraising"), "/fundraising/", status_code=301, fetch_redirect_response=False)
        live = self.client.get("/fundraising/live/")
        self.assertContains(live, "Senad i Amra Hodzic")
        self.assertNotContains(live, "<html")

    def test_switched_off(self):
        campaign(self.sadaka, enabled=False)
        r = self.client.get("/fundraising/")
        self.assertContains(r, "trenutno nije otvorena")
        self.assertNotContains(r, "Senad")
        self.assertEqual(self.client.get("/fundraising/live/").status_code, 404)
        self.client.force_login(user("viewer", "don_view"))
        self.assertNotContains(self.client.get("/fundraising/?preview=1"), "Senad")     # preview is for administrators
        self.client.force_login(user("adm", "don_admin"))
        self.assertContains(self.client.get("/fundraising/?preview=1"), "Senad i Amra Hodzic")

    def test_hidden_parts(self):
        campaign(self.sadaka, show_amounts=False, show_latest=False, show_goal=False)
        r = self.client.get("/fundraising/")
        self.assertNotContains(r, "Posljednje uplate")
        self.assertNotContains(r, 'role="progressbar"')
        self.assertNotContains(r, '<span class="amt">$250')


class SettingsTabTests(TestCase):
    def setUp(self):
        self.sadaka = Fund.objects.get(name__startswith="Sadaka")
        self.vakuf = Fund.objects.get(name="Vakuf / Waqf")
        self.h, _p = family("Senad i Amra Hodzic")
        give(self.h, "250", self.sadaka)

    def form(self, **kw):
        data = {"action": "save", "c-enabled": "on", "c-name": "Akcija", "c-headline": "Zajedno", "c-subtitle": "",
                "c-start_date": (TODAY - dt.timedelta(days=5)).isoformat(), "c-end_date": (TODAY + dt.timedelta(days=5)).isoformat(),
                "c-goal": "5000", "c-funds": [self.sadaka.pk, self.vakuf.pk], "c-show_top": "on", "c-show_latest": "on",
                "c-show_ranks": "on", "c-show_amounts": "on", "c-show_dates": "on", "c-show_goal": "on",
                "c-anonymous_name": "Anonimni donator", "c-top_count": "20", "c-latest_count": "20", "c-currency": "USD",
                "c-alert_p25": "on", "c-alert_ending_days": "7", "c-description": ""}
        data.update(kw)
        return data

    def test_only_donation_administrators(self):
        self.client.force_login(user("viewer", "don_view"))
        self.assertEqual(self.client.get("/donacije/postavke/fundraising/").status_code, 403)
        self.assertEqual(self.client.get("/donacije/postavke/fundraising/izvoz.xlsx").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/donacije/postavke/fundraising/").status_code, 302)

    def test_save_settings_and_funds(self):
        from ..models import Activity

        self.client.force_login(user("adm", "don_admin"))
        page = self.client.get("/donacije/postavke/fundraising/")
        self.assertContains(page, 'class="dn-tabs"')
        self.assertContains(page, f'value="{self.sadaka.pk}"')
        self.assertRedirects(self.client.post("/donacije/postavke/fundraising/", self.form()), "/donacije/postavke/fundraising/",
                             fetch_redirect_response=False)
        c = FundraisingCampaign.get()
        self.assertTrue(c.enabled)
        self.assertEqual(set(c.funds.all()), {self.sadaka, self.vakuf})
        self.assertTrue(Activity.objects.filter(action="fundraising_settings").exists())
        bad = self.client.post("/donacije/postavke/fundraising/", self.form(**{"c-funds": [], "c-end_date": "2000-01-01"}))
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(set(FundraisingCampaign.get().funds.all()), {self.sadaka, self.vakuf})      # unchanged

    def test_starting_amount_history(self):
        self.client.force_login(user("adm", "don_admin"))
        r = self.client.post("/donacije/postavke/fundraising/", {"action": "start", "s-new_amount": "15000", "s-balance_date": "2026-11-30",
                                                            "s-note": "Prije akcije", "s-reason": "Saldo s računa"})
        self.assertEqual(r.status_code, 302)
        self.client.post("/donacije/postavke/fundraising/", {"action": "start", "s-new_amount": "15500", "s-reason": "Ispravka"})
        self.assertEqual(FundraisingCampaign.get().start_amount, D("15500"))
        hist = list(FundraisingStart.objects.order_by("at").values_list("old_amount", "new_amount", "reason", "by__username"))
        self.assertEqual(hist, [(D("0"), D("15000"), "Saldo s računa", "adm"), (D("15000"), D("15500"), "Ispravka", "adm")])
        self.client.post("/donacije/postavke/fundraising/", {"action": "start", "s-new_amount": "1"})      # no reason: refused
        self.assertEqual(FundraisingCampaign.get().start_amount, D("15500"))

    def test_donor_display_and_export(self):
        campaign(self.sadaka)
        self.client.force_login(user("adm", "don_admin"))
        self.client.post("/donacije/postavke/fundraising/", {"action": "donors", "hid": [self.h.pk], f"name_{self.h.pk}": "Porodica Hodžić",
                                                        f"noamt_{self.h.pk}": "1"})
        p = FundraisingDonor.objects.get(household=self.h)
        self.assertEqual((p.public_name, p.hide_amount, p.hide_name), ("Porodica Hodžić", True, False))
        x = self.client.get("/donacije/postavke/fundraising/izvoz.xlsx")
        self.assertEqual(x["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        csv = self.client.get("/donacije/postavke/fundraising/izvoz.csv").content.decode("utf-8-sig")
        self.assertIn("Senad i Amra Hodzic", csv)
        self.assertIn("Porodica Hodžić", csv)


class AlertTests(TestCase):
    def test_each_alert_once(self):
        sadaka = Fund.objects.get(name__startswith="Sadaka")
        h, _p = family()
        give(h, "600", sadaka)
        c = campaign(sadaka, goal="1000", end=TODAY + dt.timedelta(days=3))
        due = dict(svc.due_alerts(c))
        self.assertIn("p50", due)
        self.assertIsNone(due["p25"])            # two thresholds at once: one text
        self.assertIn("ending", due)
        svc.mark_sent(c, due.keys())
        self.assertEqual(svc.due_alerts(c), [])
        give(h, "500", sadaka)
        self.assertEqual([k for k, t in svc.due_alerts(c) if t], ["reached"])
