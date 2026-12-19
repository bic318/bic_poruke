import datetime as dt
import json
import io
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import TestCase

from poruke.models import Contact, ContactList, Membership, Recipient

from .models import (AutoList, Donation, DonSettings, Fund, Household, HouseholdMember, ImportBatch, Person,
                     PortalCode, PortalRequest, Relationship)
from .services import autolists, core, docs, events, imports, membership, people as ppl
from .services.portal import _hash

TODAY = dt.date.today()


def user(name, *perms, superuser=False, staff=False):
    u = User.objects.create_user(name, password="x" * 12, is_superuser=superuser, is_staff=staff)
    if perms:
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="pristup", codename__in=perms))
    return User.objects.get(pk=u.pk)


def family(name="Senad i Amra Hodzic", phone="+13145550101", phone2=""):
    h, persons = ppl.household_from_name(name)
    persons[0].phone = phone
    persons[0].save()
    if phone2 and len(persons) > 1:
        persons[1].phone = phone2
        persons[1].save()
    return h, persons


def give(h, amount, fund=None, date=None, method="Cash"):
    fund = fund or Fund.objects.get(name__startswith="Sadaka")
    d = Donation(date=date or TODAY, household=h, method=method)
    return core.save_new(d, [{"fund": fund, "amount": Decimal(amount), "note": "", "membership_year": None}])


class NumberingTests(TestCase):
    def test_numbers_go_up_and_are_never_reused(self):
        h, _p = family()
        a = give(h, "10")
        b = give(h, "20")
        self.assertEqual(b.number, a.number + 1)
        core.void(b, "mistake")
        c = give(h, "30")
        self.assertEqual(c.number, b.number + 1)
        self.assertEqual(Donation.objects.get(pk=b.pk).status, "void")

    def test_import_keeps_numbers_and_moves_counter_past_them(self):
        core.bump_counter_past(19460)
        self.assertEqual(core.peek_next_number(), 19461)

    def test_deductible_amount_excludes_goods_and_non_deductible_funds(self):
        h, _p = family()
        nd = Fund.objects.create(name="Dinner ticket", deductible=False)
        d = Donation(date=TODAY, household=h, goods_value=Decimal("25"))
        core.save_new(d, [{"fund": Fund.objects.get(name__startswith="Sadaka"), "amount": Decimal("100"), "note": "", "membership_year": None},
                          {"fund": nd, "amount": Decimal("40"), "note": "", "membership_year": None}])
        self.assertEqual(d.total, Decimal("140"))
        self.assertEqual(d.deductible_amount(), Decimal("75"))


class MembershipAndListsTests(TestCase):
    def setUp(self):
        self.mem = Fund.objects.get(is_membership=True)
        self.h, self.p = family()
        self.c = Contact.objects.create(phone="+13145550101", opt_in_source="test")
        ppl.link_all_contacts()

    def test_paid_and_not_renewed(self):
        give(self.h, "400", self.mem, date=dt.date(TODAY.year - 1, 3, 1))
        paid = membership.paid_by_year([TODAY.year, TODAY.year - 1])
        self.assertIn(self.h.pk, paid[TODAY.year - 1])
        self.assertNotIn(self.h.pk, paid[TODAY.year])

    def test_auto_lists_follow_donations(self):
        autolists.ensure_defaults()
        not_renewed = AutoList.objects.get(rule="not_renewed").contact_list
        paid = AutoList.objects.get(rule="members_paid").contact_list
        give(self.h, "400", self.mem, date=dt.date(TODAY.year - 1, 3, 1))
        self.assertTrue(Membership.objects.filter(contact=self.c, contact_list=not_renewed).exists())
        give(self.h, "400", self.mem)
        self.assertFalse(Membership.objects.filter(contact=self.c, contact_list=not_renewed).exists())
        self.assertTrue(Membership.objects.filter(contact=self.c, contact_list=paid).exists())

    def test_private_lists_hidden_without_family_details_right(self):
        al = autolists.create(AutoList.Rule.SINGLE_PARENTS)
        self.assertTrue(al.private)
        from poruke.hooks import visible_lists

        plain = user("plain", "poruke_view")
        allowed = user("fam", "poruke_view", "ppl_private")
        self.assertNotIn(al.contact_list, visible_lists(plain, ContactList.objects.all()))
        self.assertIn(al.contact_list, visible_lists(allowed, ContactList.objects.all()))


class AccessTests(TestCase):
    def test_modules_are_closed_unless_ticked(self):
        u = user("enter", "don_enter")
        self.client.force_login(u)
        self.assertEqual(self.client.get("/donacije/nova/").status_code, 200)
        self.assertEqual(self.client.get("/donacije/izvjestaji/").status_code, 403)
        self.assertEqual(self.client.get("/ljudi/").status_code, 302)
        self.assertEqual(self.client.get("/contacts/").status_code, 302)
        self.assertRedirects(self.client.get("/"), "/donacije/", fetch_redirect_response=False)

    def test_user_with_nothing_sees_no_access_page(self):
        self.client.force_login(user("none"))
        self.assertRedirects(self.client.get("/"), "/korisnici/bez-pristupa/", fetch_redirect_response=False)

    def test_superuser_manages_users(self):
        admin = user("boss", superuser=True)
        self.client.force_login(admin)
        r = self.client.post("/korisnici/novi/", {"username": "blagajnik", "password": "a-long-password", "is_active": "on",
                                                  "perm": ["don_enter", "don_view"]})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username="blagajnik")
        self.assertTrue(u.has_perm("pristup.don_view"))
        self.assertFalse(u.has_perm("pristup.don_admin"))
        self.client.force_login(user("other", "don_view"))
        self.assertEqual(self.client.get("/korisnici/").status_code, 302)

    def test_people_without_private_right_dont_see_life_events(self):
        h, p = family()
        events.apply("college", p[0], TODAY, {"school": "SLU"})
        self.client.force_login(user("ppl", "ppl_view"))
        r = self.client.get(f"/ljudi/o/{p[0].pk}/")
        self.assertNotContains(r, "SLU")
        self.assertEqual(self.client.get(f"/ljudi/o/{p[0].pk}/dogadjaj/").status_code, 403)


class DonationScreenTests(TestCase):
    def setUp(self):
        self.client.force_login(user("t", "don_enter", "don_view", "don_admin", "ppl_view"))
        self.h, self.p = family()

    def test_record_print_and_void(self):
        f = Fund.objects.get(name__startswith="Sadaka")
        DonSettings.objects.filter(pk=1).update(ein="12-3456789")
        r = self.client.post("/donacije/nova/", {"donor_mode": "existing", "household": self.h.pk, "date": TODAY.isoformat(), "method": "Check",
                                                 "check_no": "1234", "fund": [f.pk], "amount": ["150"], "note": [""], "membership_year": [""],
                                                 "next": "print"})
        d = Donation.objects.get()
        self.assertRedirects(r, f"/donacije/{d.number}/uplatnica/", fetch_redirect_response=False)
        page = self.client.get(f"/donacije/{d.number}/uplatnica/")
        self.assertContains(page, "$150.00")
        self.assertContains(page, "Senad i Amra Hodzic")
        self.assertContains(page, "12-3456789")
        self.client.post(f"/donacije/{d.number}/ponisti/", {"reason": "bounced"})
        self.assertEqual(Donation.objects.get().status, "void")

    def test_new_donor_and_anonymous(self):
        f = Fund.objects.get(name__startswith="Sadaka")
        base = {"date": TODAY.isoformat(), "method": "Cash", "fund": [f.pk], "amount": ["20"], "note": [""], "membership_year": [""]}
        self.client.post("/donacije/nova/", dict(base, donor_mode="new", new_name="Emir Begic", new_phone="314-555-0199"))
        self.assertTrue(Person.objects.filter(first_name="Emir", phone="+13145550199").exists())
        self.client.post("/donacije/nova/", dict(base, donor_mode="anonymous", anon_name=""))
        self.assertEqual(Donation.objects.filter(household__isnull=True).count(), 1)

    def test_donor_search_by_last_digits(self):
        r = self.client.get("/donacije/api/donori/?q=0101").json()
        self.assertEqual(r["results"][0]["id"], self.h.pk)

    def test_tax_statement(self):
        give(self.h, "100", date=dt.date(2025, 2, 1))
        give(self.h, "50", date=dt.date(2025, 9, 1))
        give(self.h, "70", date=dt.date(2026, 1, 5))
        d = docs.statement(self.h, 2025)
        self.assertEqual(d["cash"], Decimal("150"))
        page = self.client.get(f"/donacije/porezne/{self.h.pk}/?year=2025")
        self.assertContains(page, "$150.00")
        self.assertNotContains(page, "$70.00")


class LifeEventTests(TestCase):
    def setUp(self):
        self.h, (self.dad, self.mom) = family("Senad i Amra Hodzic")
        Relationship.objects.get_or_create(from_person=self.dad, to_person=self.mom, kind="spouse", start_date=None)

    def test_birth_adds_child_to_both_parents(self):
        events.apply("birth", self.dad, TODAY, {"child_first_name": "Lejla"})
        kid = Person.objects.get(first_name="Lejla")
        self.assertEqual(kid.household, self.h)
        self.assertEqual({p.pk for p in kid.parents()}, {self.dad.pk, self.mom.pk})

    def test_child_moves_out_keeps_parents_and_history(self):
        events.apply("birth", self.dad, dt.date(2000, 1, 1), {"child_first_name": "Amar"})
        amar = Person.objects.get(first_name="Amar")
        events.apply("moves_out", amar, TODAY, {"household_name": "Amar Hodzic", "city": "St Louis", "category": "single"})
        amar.refresh_from_db()
        self.assertNotEqual(amar.household, self.h)
        self.assertEqual(amar.household.membership_category, "single")
        self.assertIn(self.dad, amar.parents())
        self.assertTrue(HouseholdMember.objects.filter(person=amar, household=self.h, end_date=TODAY).exists())

    def test_death_opts_out_phone(self):
        c = Contact.objects.create(phone="+13145550101", opt_in_source="test")
        ppl.link_contact(self.dad)
        events.apply("death", self.dad, TODAY, {"household_name": "Amra Hodzic"})
        c.refresh_from_db()
        self.dad.refresh_from_db()
        self.h.refresh_from_db()
        self.assertTrue(self.dad.is_deceased)
        self.assertEqual(c.status, "opted_out")
        self.assertEqual(self.h.name, "Amra Hodzic")

    def test_divorce_makes_single_parent(self):
        events.apply("birth", self.dad, dt.date(2015, 1, 1), {"child_first_name": "Ena"})
        events.apply("divorce", self.dad, TODAY, {"leaver": "person"})
        self.h.refresh_from_db()
        self.assertEqual(self.h.kind, Household.Kind.SINGLE_PARENT)

    def test_retirement(self):
        self.dad.occupation = "truck driver"
        self.dad.save()
        events.apply("retirement", self.dad, TODAY, {})
        self.dad.refresh_from_db()
        self.assertEqual(self.dad.employment, "retired")
        self.assertTrue(self.dad.occupation.endswith("truck driver"))


class PortalTests(TestCase):
    def setUp(self):
        self.h, (self.dad, self.mom) = family("Senad i Amra Hodzic", "+13145550101", "+13145550102")
        give(self.h, "100", date=dt.date(TODAY.year - 1, 5, 1))
        other, _p = family("Emir Begic", "+13145550199")
        self.other_donation = give(other, "999")

    def login(self, phone, digits, last="Hodžić"):
        self.client.post("/donor/", {"phone": phone, "last_name": last})
        pc = PortalCode.objects.filter(phone=phone).latest("created_at")
        pc.code_hash = _hash(phone, "123456")
        pc.save()
        return self.client.post("/donor/kod/", {"code": digits, "remember": "1"})

    def test_spouse_can_sign_in_and_sees_household_only(self):
        r = self.login("+13145550102", "123456")
        self.assertRedirects(r, "/donor/", fetch_redirect_response=False)
        home = self.client.get("/donor/")
        self.assertContains(home, "$100.00")
        self.assertEqual(self.client.get(f"/donor/uplatnica/{self.other_donation.number}/").status_code, 404)
        self.assertEqual(self.client.get(f"/donor/porezna/{TODAY.year - 1}/").status_code, 200)
        self.assertEqual(Recipient.objects.filter(phone="+13145550102").count(), 1)

    def test_wrong_code_and_unknown_number(self):
        r = self.login("+13145550102", "000000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/donor/uplate/").status_code, 302)
        self.client.post("/donor/", {"phone": "314-555-0000", "last_name": "Hodzic"})
        self.assertFalse(PortalCode.objects.filter(phone="+13145550000").exists())
        self.assertEqual(Recipient.objects.filter(phone="+13145550000").count(), 0)

    def test_last_name_must_match(self):
        self.client.post("/donor/", {"phone": "+13145550102", "last_name": "Begic"})
        self.assertFalse(PortalCode.objects.exists())
        self.assertEqual(Recipient.objects.filter(phone="+13145550102").count(), 0)
        self.client.post("/donor/", {"phone": "(314) 555-0102", "last_name": " hodzic "})
        self.assertTrue(PortalCode.objects.exists())

    def test_old_portal_address_redirects(self):
        r = self.client.get("/portal/uplate/?year=2025")
        self.assertRedirects(r, "/donor/uplate/?year=2025", fetch_redirect_response=False, status_code=301 if r.status_code == 301 else 302)

    def test_family_news_goes_to_review_then_applies(self):
        self.login("+13145550101", "123456")
        self.client.post("/donor/porodica/", {"kind": "birth", "date": TODAY.isoformat(), "child_first_name": "Lejla"})
        req = PortalRequest.objects.get()
        self.assertFalse(Person.objects.filter(first_name="Lejla").exists())
        reviewer = user("rev", "ppl_review", "ppl_view")
        self.client.force_login(reviewer)
        self.client.post(f"/ljudi/zahtjevi/{req.pk}/", {"action": "approve"})
        self.assertTrue(Person.objects.filter(first_name="Lejla").exists())
        self.assertEqual(PortalRequest.objects.get().status, "approved")

    def test_death_report_is_urgent(self):
        s = DonSettings.get()
        s.death_notify_phone = "314-555-0777"
        s.save()
        self.login("+13145550102", "123456")
        self.client.post("/donor/porodica/", {"kind": "death", "person": self.dad.pk, "date": TODAY.isoformat()})
        self.assertTrue(PortalRequest.objects.get().urgent)
        self.assertEqual(Recipient.objects.filter(phone="+13145550777").count(), 1)


E = ""
QB_ROWS = [
    [E, E, E, "Type", "Date", "Num", "Memo", "Name", "Qty", "Sales Price", "Amount", "Balance"],
    ["Service", E, E, E, E, E, E, E, E, E, E, E],
    [E, "Članarina / Membership", E, E, E, E, E, E, E, E, E, E],
    [E, E, E, "Invoice", dt.datetime(2025, 1, 5), 19001, "check #1001", "Senad i Amra Hodzic", 1, 400, 400, 400],
    [E, E, E, "Invoice", dt.datetime(2025, 1, 6), 19002, "online", "Emir Begic", 1, 200, 200, 600],
    [E, "Total Članarina / Membership", E, E, E, E, E, E, E, E, 600, 600],
    [E, "Vakuf / Waqf", E, E, E, E, E, E, E, E, E, E],
    [E, E, "Vakuf ostalo / Waqf other", E, E, E, E, E, E, E, E, E],
    [E, E, E, "Invoice", dt.datetime(2025, 1, 5), 19001, "Venmo", "Senad i Amra Hodzic", 1, 50, 50, 650],
    [E, E, E, "Invoice", dt.datetime(2025, 2, 1), 19003, E, "Zekira Redzic", E, E, E, 650],
    [E, E, "Total Vakuf ostalo / Waqf other", E, E, E, E, E, E, E, 50, 650],
    ["TOTAL", E, E, E, E, E, E, E, E, E, 650, 650],
]


class ImportTests(TestCase):
    def _xlsx(self, rows):
        from openpyxl import Workbook

        wb = Workbook()
        for r in rows:
            wb.active.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_quickbooks_sales_by_item(self):
        b = ImportBatch.objects.create(kind="donations", file_name="qb.xlsx", data=self._xlsx(QB_ROWS))
        imports.prepare(b)
        self.assertEqual(b.kind, "qb_sales")
        n, remaining = imports.commit_donations(b)
        self.assertEqual((n, remaining), (2, 0))
        d = Donation.objects.get(number=19001)
        self.assertEqual(d.total, Decimal("450"))
        self.assertEqual(d.method, "Check")
        self.assertEqual(d.check_no, "1001")
        self.assertEqual(Donation.objects.get(number=19002).method, "Online")
        self.assertEqual(sorted(ln.fund.name for ln in d.lines.all()), ["Vakuf ostalo / Waqf other", "Članarina / Membership"])
        self.assertEqual(b.result["n_errors"], 1)  # 19003 has no amount
        self.assertEqual(core.peek_next_number(), 19003)  # 19003 had no amount, so it is still free
        self.assertEqual(Fund.objects.filter(name__icontains="Membership").count(), 1)
        self.assertEqual(Household.objects.filter(name="Senad i Amra Hodzic").count(), 1)

    def test_people_csv_with_bill_to(self):
        csv = ("Customer,Bill to,Main Phone,Main Email\n"
               "\"Senad i Amra Hodzic\",\"Senad i Amra Hodzic\n123 Main St\nSt Louis, MO 63123\",314-555-0101,s@example.com\n").encode()
        b = ImportBatch.objects.create(kind="people", file_name="c.csv", data=csv)
        imports.prepare(b)
        self.assertEqual(b.mapping["bill_to"], 1)
        imports.commit_people(b)
        h = Household.objects.get()
        self.assertEqual((h.address1, h.city, h.state, h.zip), ("123 Main St", "St Louis", "MO", "63123"))
        self.assertEqual(h.people()[0].phone, "+13145550101")
        imports.commit_people(ImportBatch.objects.create(kind="people", file_name="c.csv", data=csv, mapping=b.mapping, options=b.options))
        self.assertEqual(Household.objects.count(), 1)


class QuickBooksCustomerTests(TestCase):
    HEAD = [None, "Active", "Customer", "Company", "Prefix", "First Name", "M.I.", "Last Name", "Bill to", "Street1", "Street2",
            "City", "State", "Zip", "Country", "Primary Contact", "Alt. Contact", "Phone", "Alt. Phone", "Fax", "Email", "Cc Email", "Note"]

    def rows(self, *data):
        out = [["Bosnian Islamic Center"], ["Customer Contact List"], ["All Transactions"], self.HEAD]
        for d in data:
            out.append([d.get(h) for h in self.HEAD])
        return out

    def test_name_splitting(self):
        from .services.qb_customers import split_people as sp

        self.assertEqual(sp("Abaz i Vezirka Beganovic", "Abaz", "Beganovic"), [("Abaz", "Beganovic"), ("Vezirka", "Beganovic")])
        self.assertEqual(sp("Adem Kostjerevac i Haseda Pehlic", "Adem", "Kostjerevac"), [("Adem", "Kostjerevac"), ("Haseda", "Pehlic")])
        self.assertEqual(sp("Brkic Ibrahim i Mensura", "Ibrahim i Mensura", "Brkic"), [("Ibrahim", "Brkic"), ("Mensura", "Brkic")])
        self.assertEqual(sp("Mersed i Azra Mehmedovic- Halilovic", "Mersed", "Halilovic"),
                         [("Mersed", "Mehmedovic-Halilovic"), ("Azra", "Mehmedovic-Halilovic")])
        self.assertEqual(sp("amela kenjar", None, None), [("Amela", "Kenjar")])
        self.assertEqual(sp("Card 4744", "Card", 4744), [])
        self.assertEqual(sp("Sarajevo Trucking LLC", None, None), [])
        self.assertEqual(sp("Mevludin Camdzic", None, None), [("Mevludin", "Camdzic")])

    def test_clean_and_import(self):
        from .services import qb_customers as q

        rows = self.rows(
            {"Active": "Yes", "Customer": "Abaz i Vezirka Beganovic", "First Name": "Abaz", "Last Name": "Beganovic",
             "Street1": "Abaz i Vezirka Beganovic", "Street2": "8038 Lakewood Ave", "City": "St Louis", "State": "MO", "Zip": 63123,
             "Phone": "314-402-3131", "Alt. Phone": 3145550102, "Fax": 87, "Email": "mailto:Abaz@@Gmail.com", "Alt. Contact": "Visa 9115"},
            {"Active": "No", "Customer": "Card 2006", "City": "Card", "Zip": 2006},
            {"Active": "Yes", "Customer": "Ena Hodzic", "Fax": "TREBA PRISTUPNICA", "Bill to": "Ena Hodzic 12 Main St St Louis, MO 63116"},
        )
        recs, issues = q.clean(rows)
        a = recs[0]
        self.assertEqual((a["member_no"], a["address1"], a["zip"], a["p1_email"]), ("087", "8038 Lakewood Ave", "63123", "abaz@gmail.com"))
        self.assertEqual((a["p1_phone"], a["p2_phone"]), ("+13144023131", "+13145550102"))
        self.assertNotIn("9115", str(recs) + str(issues))
        self.assertEqual(recs[1]["address1"] + recs[1]["city"], "")
        self.assertEqual((recs[2]["member_no"], recs[2]["address1"], recs[2]["city"], recs[2]["zip"]), ("TREBA PRISTUPNICA", "12 Main St", "St Louis", "63116"))
        # review file round trip
        back = q.read_clean([list(r) for r in __import__("openpyxl").load_workbook(io.BytesIO(q.to_xlsx(recs, issues))).worksheets[0].iter_rows(values_only=True)])
        self.assertEqual([r["qb_name"] for r in back], [r["qb_name"] for r in recs])
        self.assertEqual(back[0]["p1_phone"], "+13144023131")
        self.assertEqual(back[0]["zip"], "63123")
        made, upd = q.commit(back)
        self.assertEqual(made, 3)
        h = Household.objects.get(external_id="Abaz i Vezirka Beganovic")
        self.assertEqual(len(h.people()), 2)
        self.assertEqual(h.people()[0].spouse(), h.people()[1])
        self.assertFalse(Household.objects.get(external_id="Card 2006").is_active)
        self.assertEqual(q.commit(back), (0, 0))

    def test_donations_land_on_imported_households(self):
        from .services import qb_customers as q

        recs, _i = q.clean(self.rows({"Active": "Yes", "Customer": "Senad i Amra Hodzic", "First Name": "Senad", "Last Name": "Hodzic"}))
        q.commit(recs)
        b = ImportBatch.objects.create(kind="donations", file_name="qb.xlsx", data=ImportTests()._xlsx(QB_ROWS))
        imports.prepare(b)
        imports.commit_donations(b)
        self.assertEqual(Household.objects.filter(name="Senad i Amra Hodzic").count(), 1)
        self.assertEqual(Donation.objects.get(number=19001).household.external_id, "Senad i Amra Hodzic")


class FlatSalesImportTests(TestCase):
    """QuickBooks 'Sales by Item Detail' saved as a flat table (Service, Date, Num, Name, Memo, Amount),
    with 'A-' invoice numbers before 2017 that repeat the numbers used later."""

    def test_series_parts_and_dash_subfunds(self):
        from openpyxl import Workbook

        from .views import admin as admin_views

        wb = Workbook()
        ws = wb.active
        ws.append(["Service", "Date", "Num", "Name", "Memo", "Amount"])
        ws.append(["Članarina / Membership", dt.datetime(2010, 3, 7), "A-1", "Alija i Melisa Dzekic", "Vazifa ", 200])
        ws.append(["Vakuf / Waqf", "01/01/17", 1, "Alija i Melisa Dzekic", None, 2000])
        ws.append(["Donacija / Donation - Omladina / Youth", "02/01/17", 2, "Emir Begic", "online", 50])
        ws.append(["Donacija / Donation - Ostalo - Other", "02/01/17", 2, "Emir Begic", "online", 25])
        ws.append(["Donacija / Donation - Umra / Umrah", "03/01/17", 3, "Emir Begic", None, 10])
        ws.append(["Sadaka / Sadaqa", "03/02/17", 4, "Emir Begic", None, None])
        buf = io.BytesIO()
        wb.save(buf)
        self.client.force_login(user("adm", "don_admin", "don_view"))
        self.client.post("/donacije/uvoz/", {"kind": "donations", "file": _named(buf.getvalue())})
        b = ImportBatch.objects.get()
        self.assertEqual(b.options["numbers"], "keep")
        self.assertEqual(b.mapping["fund"], 0)
        old = admin_views.IMPORT_PART
        admin_views.IMPORT_PART = 2          # force several parts
        try:
            form = {f"map_{k}": v for k, v in b.mapping.items()}
            r = self.client.post(f"/donacije/uvoz/{b.pk}/", dict(form, go="commit", numbers="keep", default_method="Unspecified"))
            while r.status_code == 200:
                r = self.client.post(f"/donacije/uvoz/{b.pk}/", {"go": "continue"})
        finally:
            admin_views.IMPORT_PART = old
        self.assertEqual(Donation.objects.count(), 4)
        old_one = Donation.objects.get(series="A-", number=1)
        self.assertEqual((old_one.date.year, old_one.receipt_no, old_one.total), (2010, "A-1", Decimal("200")))
        self.assertEqual(Donation.objects.get(series="", number=1).total, Decimal("2000"))
        two = Donation.objects.get(series="", number=2)
        self.assertEqual(sorted(ln.fund.path for ln in two.lines.all()), ["Donacija / Donation › Omladina / Youth", "Donacija / Donation › Other / Ostalo"])
        self.assertEqual(Donation.objects.get(number=3).lines.get().fund.path, "Donacija / Donation › Umra / Umrah")
        self.assertEqual(core.peek_next_number(), 1001)    # starts at 1001; A- numbers never move it
        self.assertEqual(self.client.get("/donacije/A-1/").status_code, 200)
        self.assertEqual(self.client.get("/donacije/A-1/uplatnica/").status_code, 200)
        self.assertEqual(self.client.get("/donacije/sve/?q=A-1").context["page"].paginator.count, 1)
        b.refresh_from_db()
        self.assertTrue(b.done)
        self.assertEqual(b.result["imported"], 4)


def _named(data, name="Sales_by_Item_Detail.xlsx"):
    f = io.BytesIO(data)
    f.name = name
    return f


class MergeTests(TestCase):
    def test_merge_cards_into_one_household(self):
        target, _p = family("Card Sve zajedno")
        a = Household.objects.create(name="Visa 0034", external_id="Visa 0034")
        b = Household.objects.create(name="Mc 4161", external_id="Mc 4161")
        give(a, "10")
        give(b, "20")
        self.client.force_login(user("adm", "don_admin", "ppl_view"))
        r = self.client.get("/ljudi/?show=cards")
        self.assertEqual({h.name for h in r.context["page"]}, {"Visa 0034", "Mc 4161"})
        r = self.client.get("/ljudi/spoji/", {"h": [a.pk, b.pk], "target": target.code})
        self.assertEqual(r.context["n"], 2)
        self.client.post("/ljudi/spoji/", {"h": [a.pk, b.pk], "target": target.code, "go": "merge"})
        self.assertEqual(target.donations.count(), 2)
        a.refresh_from_db()
        self.assertEqual((a.merged_into, a.is_active), (target, False))
        self.assertEqual(imports.Index().find("Visa 0034"), target.pk)    # later imports land in the target too
        self.assertEqual(ppl.search("Visa 0034", include_inactive=True), [])

    def test_merge_duplicate_family_keeps_one_person(self):
        t, (t1, _t2) = family("Damir i Mirela Cavcic")
        s, (s1, _s2) = family("Damir i Mirela cavcic", phone="+13145550177")
        t1.phone = ""
        t1.save()
        give(s, "5")
        from .services import merge

        merge.merge([s], t)
        t1.refresh_from_db()
        self.assertEqual(t1.phone, "+13145550177")
        self.assertEqual(len(t.people()), 2)
        self.assertEqual(t.donations.count(), 1)


    def test_merge_child_with_role_and_change_role(self):
        from .models import Relationship

        parents, (dad, mom) = family("Abaz i Vezirka Beganovic")
        kid_h, (kid,) = family("Amar Beganovic", phone="+13145550188")
        give(kid_h, "25")
        self.client.force_login(user("adm", "don_admin", "ppl_view"))
        r = self.client.get("/ljudi/spoji/", {"h": [kid_h.pk], "target": parents.code})
        self.assertContains(r, f'name="role_{kid.pk}"')
        self.client.post("/ljudi/spoji/", {"h": [kid_h.pk], "target": parents.code, "go": "merge", f"role_{kid.pk}": "child"})
        m = parents.current_members().get(person=kid)
        self.assertEqual(m.role, "child")
        self.assertEqual(set(Relationship.objects.filter(to_person=kid, kind="parent").values_list("from_person", flat=True)),
                         {dad.pk, mom.pk})
        # change it on the household page
        self.client.post(f"/ljudi/clan/{m.pk}/uloga/", {"role": "relative"})
        m.refresh_from_db()
        self.assertEqual(m.role, "relative")
        self.assertContains(self.client.get(f"/ljudi/d/{parents.pk}/"), f'action="/ljudi/clan/{m.pk}/uloga/"')
        # making someone head turns the old head into "Other"
        self.client.post(f"/ljudi/clan/{m.pk}/uloga/", {"role": "head"})
        self.assertEqual(parents.current_members().get(person=dad).role, "other")


    def test_grandparent_goes_above_head_and_spouse(self):
        from .models import Relationship

        parents, (dad, mom) = family("Abaz i Vezirka Beganovic")
        nana_h, (nana,) = family("Hajra Beganovic", phone="+13145550199")
        give(nana_h, "40")
        self.client.force_login(user("adm", "don_admin", "ppl_view"))
        self.client.post("/ljudi/spoji/", {"h": [nana_h.pk], "target": parents.code, "go": "merge", f"role_{nana.pk}": "grandparent"})
        self.assertEqual([m.role for m in parents.current_members()], ["grandparent", "head", "spouse"])
        self.assertTrue(Relationship.objects.filter(from_person=nana, to_person=dad, kind="parent").exists())
        self.assertEqual(docs.statement(parents, TODAY.year)["greeting"], "Abaz i Vezirka")    # letters still go to the couple


class AmountAndDeleteTests(TestCase):
    def test_bosnian_and_english_amounts(self):
        self.client.force_login(user("t", "don_enter", "don_view", "don_admin"))
        h, _p = family()
        f = Fund.objects.get(name__startswith="Sadaka")
        for raw in ("400,00", "400.00", "1.250,50", "1,250.50"):
            self.client.post("/donacije/nova/", {"donor_mode": "existing", "household": h.pk, "date": TODAY.isoformat(), "method": "Cash",
                                                 "fund": [f.pk], "amount": [raw], "note": [""], "membership_year": [""], "next": "detail"})
        self.assertEqual(sorted(d.total for d in Donation.objects.all()),
                         [Decimal("400"), Decimal("400"), Decimal("1250.50"), Decimal("1250.50")])

    def test_edit_form_in_bosnian_keeps_amount(self):
        from django.utils import translation

        admin = user("boss", superuser=True)
        self.client.force_login(admin)
        h, _p = family()
        d = give(h, "400")
        with translation.override("bs"):
            page = self.client.get(f"/donacije/{d.key}/uredi/", HTTP_ACCEPT_LANGUAGE="bs").content.decode()
        self.assertIn('value="400.00"', page)

    def test_only_administrator_deletes(self):
        h, _p = family()
        d = give(h, "50")
        self.client.force_login(user("adm", "don_admin", "don_view", "don_enter"))
        self.assertEqual(self.client.post(f"/donacije/{d.key}/obrisi/", {"reason": "x"}).status_code, 403)
        self.client.force_login(user("boss", superuser=True))
        self.client.post(f"/donacije/{d.key}/obrisi/", {"reason": "test entry"})
        self.assertFalse(Donation.objects.exists())
        self.assertContains(self.client.get("/donacije/obrisane/"), "test entry")
        self.assertGreater(give(h, "5").number, d.number)      # the number is not given out again


class StatementAndTrendTests(TestCase):
    def test_statement_grouped_and_person_filter(self):
        h, (dad, mom) = family("Abaz i Vezirka Beganovic")
        other, _p = family("Emir Begic", "+13145550199")
        sad = Fund.objects.get(name__startswith="Sadaka")
        vak = Fund.objects.get(name="Vakuf / Waqf")
        give(h, "50", sad, dt.date(2025, 2, 1))
        give(h, "1000", vak, dt.date(2025, 3, 1))
        give(h, "25", sad, dt.date(2025, 4, 1))
        give(other, "10", sad, dt.date(2025, 4, 1))
        d = docs.statement(h, 2025)
        self.assertEqual([(g["fund"].name, len(g["rows"]), g["total"]) for g in d["groups"]],
                         [("Sadaka / Sadaqa", 2, Decimal("75")), ("Vakuf / Waqf", 1, Decimal("1000"))])
        self.client.force_login(user("v", "don_view", "don_enter"))
        r = self.client.get("/donacije/porezne/?year=2025&q=Vezirka")
        self.assertEqual([x["h"] for x in r.context["rows"]], [h])
        self.assertContains(self.client.get(f"/donacije/porezne/{h.pk}/?year=2025"), "subtotal")

    def test_renewals_and_last_12_months(self):
        from .services import autolists, reports as rep

        mem = Fund.objects.get(is_membership=True)
        a, _p = family("A i B Alic", "+13145550111")
        b, _p = family("C i D Becic", "+13145550112")
        Contact.objects.create(phone="+13145550111", opt_in_source="test")
        ppl.link_all_contacts()
        give(a, "400", mem, dt.date(TODAY.year - 1, 3, 1))
        give(b, "400", mem, TODAY)
        rows = {r["key"]: r for r in autolists.renewals()["rows"]}
        self.assertEqual((rows["not_renewed"]["households"], rows["not_renewed"]["phones"]), (1, 1))
        self.assertEqual((rows["new"]["households"], rows["paid"]["households"]), (1, 1))
        months = rep.last_12_months()
        self.assertEqual(len(months), 12)
        self.assertEqual(months[-1]["total"], Decimal("400"))
        self.client.force_login(user("s", "don_view", "poruke_view"))
        r = self.client.get("/donacije/lista/new_members/poruka/")
        self.assertTrue(r["Location"].startswith("/compose/?list="))
        self.assertEqual(AutoList.objects.get(rule="new_members").households, 1)
        self.assertContains(self.client.get("/donacije/"), "dn-months")


class StatementPdfTests(TestCase):
    def setUp(self):
        self.h, (self.dad, _mom) = family("Abaz i Vezirka Beganovic")
        self.dad.email = "abaz@example.com"
        self.dad.save()
        give(self.h, "50", date=dt.date(2025, 2, 1))
        give(self.h, "1000", Fund.objects.get(name="Vakuf / Waqf"), dt.date(2025, 3, 1))
        self.client.force_login(user("v", "don_view", "don_enter"))

    def test_pdf_download(self):
        from .services import pdf

        r = self.client.get(f"/donacije/porezne/{self.h.pk}/?year=2025&format=pdf")
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn(f'filename="Potvrda-2025-{self.h.code}.pdf"', r["Content-Disposition"])
        many = [docs.statement(h, 2025) for h in Household.objects.all()]
        self.assertTrue(pdf.statement_pdf([d for d in many if d["donations"]]).startswith(b"%PDF"))

    def test_email_sends_pdf(self):
        from django.core import mail
        from django.test import override_settings

        with override_settings(EMAIL_READY=True):
            self.assertContains(self.client.get("/donacije/porezne/?year=2025"), "Pošalji PDF")
            r = self.client.post(f"/donacije/porezne/{self.h.pk}/email/", {"year": "2025", "signer": ""})
        self.assertRedirects(r, "/donacije/porezne/?year=2025", fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["abaz@example.com"])
        self.assertIn("$1,050.00", m.body)
        name, content, kind = m.attachments[0]
        self.assertEqual((name, kind), (f"Potvrda-2025-{self.h.code}.pdf", "application/pdf"))
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertTrue(self.h.statements_sent.filter(year=2025, how="email").exists())

    def test_email_without_setup_opens_mail_program(self):
        r = self.client.get(f"/donacije/porezne/{self.h.pk}/email/?year=2025")
        self.assertTrue(r["Location"].startswith("mailto:abaz%40example.com"))
        from urllib.parse import unquote

        self.assertIn("Porezno odbitno / Tax-deductible: $1,050.00", unquote(r["Location"]))
        page = self.client.get("/donacije/porezne/?year=2025")
        self.assertContains(page, "js-mailapp")
        self.assertContains(page, "format=pdf&amp;dl=1")


class EmailAllTests(TestCase):
    def setUp(self):
        from django.test import override_settings

        self.ov = override_settings(EMAIL_READY=True)
        self.ov.enable()
        self.addCleanup(self.ov.disable)
        self.hs = []
        for i, name in enumerate(["Abaz i Vezirka Beganovic", "Emir Begic", "Nema Emaila"]):
            h, people_ = family(name, f"+1314555020{i}")
            if i < 2:
                people_[0].email = f"p{i}@example.com"
                people_[0].save()
            give(h, "100", date=dt.date(2025, 5, 1))
            self.hs.append(h)
        self.client.force_login(user("v", "don_view"))

    def test_email_all_in_background(self):
        from django.core import mail

        from .models import StatementBatch
        from .services import mailer

        self.assertEqual(mailer.batch_preview(2025), {"with_email": 2, "already": 0, "new": 2})
        page = self.client.get("/donacije/porezne/?year=2025")
        self.assertContains(page, "Pošalji svima")
        r = self.client.post("/donacije/porezne/posalji-sve/", {"year": "2025", "signer": ""})
        self.assertRedirects(r, "/donacije/porezne/?year=2025", fetch_redirect_response=False)
        b = StatementBatch.objects.get()
        self.assertEqual((b.status, b.counts()["sent"]), ("done", 2))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["p0@example.com", "p1@example.com"])
        self.assertTrue(all(m.attachments[0][2] == "application/pdf" for m in mail.outbox))
        self.assertEqual(self.client.get(f"/donacije/porezne/slanje/{b.pk}/").json()["sent"], 2)
        # a second click only sends to new ones (none left), unless "send again" is ticked
        with self.assertRaises(ValueError):
            mailer.start_batch(2025)
        mailer.start_batch(2025, resend=True)
        self.assertEqual(len(mail.outbox), 4)

    def test_stop_and_hook(self):
        from django.test import override_settings
        from poruke import hooks

        from .models import StatementBatch
        from .services import mailer

        with override_settings(SEND_INLINE=False):
            b = mailer.start_batch(2025)
        self.assertEqual(b.status, "queued")
        self.client.post(f"/donacije/porezne/slanje/{b.pk}/")
        b.refresh_from_db()
        self.assertEqual(b.status, "stopped")
        b2 = StatementBatch.objects.create(year=2025)
        b2.emails.create(household=self.hs[0])
        self.assertIn(mailer.process_batches, hooks.background_jobs)
        self.assertEqual(hooks.run_background_jobs(), 1)
        b2.refresh_from_db()
        self.assertEqual(b2.status, "done")

    def test_test_email(self):
        from django.core import mail

        r = self.client.post("/donacije/porezne/test-email/", {"to": "me@example.com", "year": "2025"}, follow=True)
        self.assertEqual(mail.outbox[-1].to, ["me@example.com"])
        self.assertContains(r, "me@example.com")


class EmailCheckTests(TestCase):
    def test_check_page_and_backend(self):
        from django.test import override_settings

        from .services import mailer

        self.client.force_login(user("v", "don_view"))
        self.assertContains(self.client.get("/donacije/porezne/email-provjera/"), "EMAIL_HOST")
        self.assertIsNone(mailer._backend())        # tests keep Django's test mailbox
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"):
            self.assertEqual(mailer._backend(), "donacije.smtp_backend.EmailBackend")


def mekteb_file(rows):
    """A workbook laid out like BIC Mekteb's student export."""
    import io

    from openpyxl import Workbook

    head = ["Ime", "Prezime", "Datum rođenja", "Spol (M/Ž)", "Grupa", "Adresa", "Zdravstvene napomene", "Napomene"]
    for i in (1, 2):
        head += [f"Roditelj {i} ime", f"Roditelj {i} prezime", f"Roditelj {i} srodstvo", f"Roditelj {i} telefon", f"Roditelj {i} email"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Učenici"
    ws.append(head)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class MektebImportTests(TestCase):
    def setUp(self):
        self.h, (self.dad, self.mom) = family("Abaz i Vezirka Beganovic", phone="+13145550101")
        self.h.address1, self.h.city, self.h.state, self.h.zip = "1 Old St", "St Louis", "MO", "63123"
        self.h.save()
        self.data = mekteb_file([
            ["Amar", "Beganovic", "05.03.2015", "M", "Grupa 1", "8038 Lakewood Ave, St Louis, MO 63123", "alergija", "x",
             "Abaz", "Beganovic", "Otac", "(314) 555-0101", "", "Vezirka", "Beganovic", "Majka", "314-555-0177", "vezirka@example.com"],
            ["Lejla", "Beganovic", "11.09.2017", "Ž", "Grupa 2", "8038 Lakewood Ave, St Louis, MO 63123", "", "",
             "Vezirka", "Beganovic", "Majka", "314-555-0177", "vezirka@example.com", "", "", "", "", ""],
            ["Dino", "Novi", "01.01.2016", "M", "Grupa 1", "5 New Rd, Affton, MO 63123", "", "",
             "Edin", "Novi", "Otac", "314-555-0999", "edin@example.com", "", "", "", "", ""],
        ])
        self.client.force_login(user("adm", "don_admin", "ppl_view", "ppl_private"))

    def test_plan_and_apply(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from .models import ImportBatch, Relationship

        self.client.post("/donacije/uvoz/", {"kind": "people", "file": SimpleUploadedFile("ucenici-20261213.xlsx", self.data)})
        b = ImportBatch.objects.get()
        self.assertEqual(b.kind, "mekteb")
        page = self.client.get(f"/donacije/uvoz/{b.pk}/")
        st = page.context["st"]
        self.assertEqual((st["families"], st["matched"], st["unmatched"], st["kids"]), (2, 1, 1, 3))
        fam = page.context["matched"][0]
        self.assertEqual(fam["h"], self.h)
        kinds = sorted(c["kind"] for c in fam["changes"])
        self.assertEqual(kinds, ["add_child", "add_child", "address", "email", "phone"])
        self.assertNotContains(page, "alergija")
        ids = [c["id"] for c in fam["changes"]] + [page.context["unmatched"][0]["changes"][0]["id"]]
        self.client.post(f"/donacije/uvoz/{b.pk}/", {"go": "commit", "c": ids})
        roles = {m.person.first_name: m.role for m in self.h.current_members()}
        self.assertEqual(roles, {"Abaz": "head", "Vezirka": "spouse", "Amar": "child", "Lejla": "child"})
        amar = next(p for p in self.h.people() if p.first_name == "Amar")
        self.assertEqual(amar.birth_date, dt.date(2015, 3, 5))
        self.assertEqual(Relationship.objects.filter(to_person=amar, kind="parent").count(), 2)
        self.mom.refresh_from_db()
        self.assertEqual((self.mom.phone, self.mom.email), ("+13145550177", "vezirka@example.com"))
        self.h.refresh_from_db()
        self.assertEqual((self.h.address1, self.h.zip), ("8038 Lakewood Ave", "63123"))
        new = Household.objects.get(name="Edin Novi")
        self.assertEqual(sorted(m.role for m in new.current_members()), ["child", "head"])
        b.refresh_from_db()
        self.assertTrue(b.done)
        # a second import of the same file finds nothing left to do
        from .services import mekteb

        again = mekteb.plan(imports.read_rows(self.data, "x.xlsx"))
        self.assertEqual([c["kind"] for f in again if f["h"] for c in f["changes"]], [])

    def test_name_only_match_is_unticked(self):
        from .services import mekteb

        data = mekteb_file([["Amar", "Beganovic", "", "", "", "", "", "", "Abaz", "Beganovic", "Otac", "", "", "", "", "", "", ""]])
        fams = mekteb.plan(imports.read_rows(data, "x.xlsx"))
        self.assertTrue(fams[0]["unsure"])
        self.assertFalse(any(c["on"] for c in fams[0]["changes"]))


class UndoImportTests(TestCase):
    def test_undo_then_reimport_restores_the_file(self):
        """An import made by the old version merged “A-12899” (2016) into receipt 12899 (2024).
        Undoing it and importing the file again gives the right receipts."""
        from .models import ImportBatch

        h, _p = family("Alija i Melisa Dzekic")
        bad = ImportBatch.objects.create(kind="qb_sales", file_name="old.xlsx", data=b"")
        d = give(h, "10", date=dt.date(2024, 3, 10))
        Donation.objects.filter(pk=d.pk).update(import_batch=bad, number=13897, source="import")
        mine = give(h, "50")       # entered by hand: stays
        self.client.force_login(user("adm", "don_admin", "don_view"))
        page = self.client.get(f"/donacije/uvoz/{bad.pk}/ponisti/")
        self.assertEqual(page.context["info"]["n"], 1)
        self.client.post(f"/donacije/uvoz/{bad.pk}/ponisti/", {"sure": "1"})
        self.assertFalse(Donation.objects.filter(number=13897).exists())
        self.assertTrue(Donation.objects.filter(pk=mine.pk).exists())
        bad.refresh_from_db()
        self.assertTrue(bad.options["undone"])
        # the file again: receipt 13897 is free for its real owner
        import io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["Service", "Date", "Num", "Name", "Memo", "Amount"])
        ws.append(["Donacija / Donation", "03/10/24", 12899, "Alija i Melisa Dzekic", "Online / Square", 10])
        ws.append(["Članarina / Membership", dt.datetime(2016, 2, 5), "A-12899", "Saban i Mirsada Ibisevic", None, 200])
        ws.append(["Vitre / Sadaqatu-l-fitr", "04/08/24", 13897, "Samir i Resiha Jakupovic", "cash", 60])
        buf = io.BytesIO()
        wb.save(buf)
        b = ImportBatch.objects.create(kind="donations", file_name="all.xlsx", data=buf.getvalue())
        imports.prepare(b)
        imports.commit_donations(b)
        got = {(x.series, x.number): (x.date, x.total) for x in Donation.objects.filter(import_batch=b)}
        self.assertEqual(got, {("", 12899): (dt.date(2024, 3, 10), Decimal("10")), ("A-", 12899): (dt.date(2016, 2, 5), Decimal("200")),
                               ("", 13897): (dt.date(2024, 4, 8), Decimal("60"))})
        from .services import membership

        self.assertNotIn(2024, membership.member_years(h))


class PersonMergeTests(TestCase):
    def test_merge_duplicate_person(self):
        from .models import LifeEvent, Person, Relationship

        h, (dad, mom) = family("Abaz i Vezirka Beganovic")
        kid = Person.objects.create(first_name="Amar", last_name="Beganovic", birth_date=dt.date(2015, 3, 5))
        HouseholdMember.objects.create(household=h, person=kid, role="child")
        Relationship.objects.create(from_person=dad, to_person=kid, kind="parent")
        # the same boy again, in his own household from an import, with a phone and a donation
        h2, (twin,) = family("Amar Begovic", phone="+13145550188")
        twin.email = "amar@example.com"
        twin.save()
        g = give(h2, "25")
        Donation.objects.filter(pk=g.pk).update(person=twin)
        LifeEvent.objects.create(person=twin, kind="graduation", date=dt.date(2026, 6, 1), title="High school")
        self.client.force_login(user("adm", "ppl_view", "ppl_private"))
        self.assertContains(self.client.get(f"/ljudi/o/{kid.pk}/spoji/?q=P-{twin.pk}"), "Amar Begovic")
        r = self.client.get(f"/ljudi/o/{kid.pk}/spoji/?other={twin.pk}&keep={kid.pk}")
        self.assertEqual(r.context["dup"], twin)
        r = self.client.post(f"/ljudi/o/{kid.pk}/spoji/", {"other": twin.pk, "keep": kid.pk, "go": "merge"})
        self.assertRedirects(r, f"/ljudi/o/{kid.pk}/", fetch_redirect_response=False)
        self.assertFalse(Person.objects.filter(pk=twin.pk).exists())
        kid.refresh_from_db()
        self.assertEqual((kid.phone, kid.email), ("+13145550188", "amar@example.com"))
        self.assertEqual(kid.donations.count(), 1)
        self.assertEqual(kid.events.count(), 1)
        self.assertEqual(kid.household, h)                      # stays with his parents
        self.assertTrue(kid.memberships.filter(household=h2, end_date__isnull=False).exists())   # old one is history
        self.assertEqual(Relationship.objects.filter(to_person=kid, kind="parent").count(), 1)


class ReactivateTests(TestCase):
    def test_recent_donors_become_active(self):
        from .services import people as ppl

        recent, _p = family("Emir Begic")
        old, _q = family("Stari Donator")
        merged, _r = family("Spojeni Begic")
        give(recent, "20", date=TODAY - dt.timedelta(days=400))
        give(old, "20", date=TODAY.replace(year=TODAY.year - 5))
        give(merged, "20", date=TODAY - dt.timedelta(days=10))
        for h in (recent, old, merged):
            h.is_active, h.closed_reason = False, "Neaktivan u QuickBooksu / inactive in QuickBooks"
            h.save()
        merged.merged_into = recent
        merged.save()
        self.assertEqual(ppl.reactivate_recent_donors(), 1)
        recent.refresh_from_db()
        old.refresh_from_db()
        merged.refresh_from_db()
        self.assertEqual((recent.is_active, recent.closed_reason, old.is_active, merged.is_active), (True, "", False, False))

    def test_new_donation_reopens_household(self):
        from .services import core

        h, _p = family("Emir Begic")
        h.is_active = False
        h.save()
        core.save_new(Donation(household=h, date=TODAY, method="Cash"), [{"fund": Fund.objects.get(name="Donacija / Donation"), "amount": Decimal("5")}])
        h.refresh_from_db()
        self.assertTrue(h.is_active)


class FamilyTieTests(TestCase):
    def test_child_changed_to_grandparent(self):
        from .models import Person, Relationship

        h, (sen, mir) = family("Senahid i Mirsada Selimovic")
        mun = Person.objects.create(first_name="Munira", last_name="Memic")
        m = HouseholdMember.objects.create(household=h, person=mun, role="child")
        from .services import people as ppl

        ppl.link_family(h, mun, "child")
        self.client.force_login(user("adm", "ppl_view", "ppl_private"))
        self.client.post(f"/ljudi/clan/{m.pk}/uloga/", {"role": "grandparent"})
        ties = set(Relationship.objects.filter(kind="parent").values_list("from_person__first_name", "to_person__first_name"))
        self.assertEqual(ties, {("Munira", "Senahid")})
        tree = self.client.get(f"/ljudi/o/{sen.pk}/").context["tree"]
        self.assertEqual([x.first_name for x in tree["parents"]], ["Munira"])
        self.assertEqual((tree["children"], tree["grandparents"], tree["grandchildren"]), ([], [], []))
        # Munira is Mirsada's mother, not Senahid's
        page = self.client.get(f"/ljudi/d/{h.pk}/")
        self.assertContains(page, 'name="parent_of"')
        self.assertEqual([x.role for x in page.context["current"]], ["grandparent", "head", "spouse"])
        self.client.post(f"/ljudi/clan/{m.pk}/uloga/", {"role": "grandparent", "parent_of": "spouse"})
        ties = set(Relationship.objects.filter(kind="parent").values_list("from_person__first_name", "to_person__first_name"))
        self.assertEqual(ties, {("Munira", "Mirsada")})
        self.assertEqual([x.first_name for x in self.client.get(f"/ljudi/o/{mir.pk}/").context["tree"]["parents"]], ["Munira"])

    def test_repair_migration(self):
        import importlib

        from django.apps import apps as real_apps

        from .models import Person, Relationship

        h, (sen, mir) = family("Senahid i Mirsada Selimovic")
        mun = Person.objects.create(first_name="Munira", last_name="Memic")
        HouseholdMember.objects.create(household=h, person=mun, role="grandparent")
        for a, b in ((sen, mun), (mir, mun), (mun, sen)):           # the broken state from the screenshot
            Relationship.objects.create(from_person=a, to_person=b, kind="parent")
        importlib.import_module("donacije.migrations.0012_repair_family_ties").repair(real_apps, None)
        ties = set(Relationship.objects.filter(kind="parent").values_list("from_person__first_name", "to_person__first_name"))
        self.assertEqual(ties, {("Munira", "Senahid")})


class ReceiptPdfTests(TestCase):
    def test_receipt_pdf_and_mail_button(self):
        h, (dad, _mom) = family("Abaz i Vezirka Beganovic")
        dad.email = "abaz@example.com"
        dad.save()
        d = give(h, "210")
        self.client.force_login(user("v", "don_view", "don_enter"))
        r = self.client.get(f"/donacije/{d.key}/uplatnica/?format=pdf&dl=1")
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn(f'attachment; filename="Uplatnica-{d.receipt_no}.pdf"', r["Content-Disposition"])
        page = self.client.get(f"/donacije/{d.key}/")
        self.assertContains(page, 'id="mailreceipt"')
        self.assertContains(page, "format=pdf&amp;dl=1")
        self.assertIn("prilogu", page.context["mailto"].replace("%20", " "))
        from .services import core, docs, pdf

        core.void(d, "test")
        d.refresh_from_db()
        self.assertTrue(pdf.receipt_pdf(docs.receipt(d)).startswith(b"%PDF"))


class ReceiptEmailTests(TestCase):
    """'Email receipt' sends the PDF from the site when email is set up; otherwise it opens Mail."""

    def setUp(self):
        self.h, (dad, _mom) = family("Abaz i Vezirka Beganovic")
        dad.email = "abaz@example.com"
        dad.save()
        s = DonSettings.get()
        s.org_email = "info@bicstl.com"
        s.save()
        self.d = give(self.h, "210")
        self.client.force_login(user("v", "don_view", "don_enter"))

    def test_sends_pdf_from_the_site(self):
        from django.core import mail
        from django.test import override_settings

        from .models import Activity

        url = f"/donacije/{self.d.key}/email/"
        with override_settings(EMAIL_READY=True):
            page = self.client.get(f"/donacije/{self.d.key}/")
            self.assertContains(page, f'action="{url}"')
            self.assertContains(page, 'id="sendreceipt"')
            self.assertNotContains(page, 'id="mailreceipt"')
            r = self.client.post(url, follow=True)
        self.assertRedirects(r, f"/donacije/{self.d.key}/")
        self.assertContains(r, "abaz@example.com")
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["abaz@example.com"])
        self.assertEqual(m.reply_to, ["info@bicstl.com"])
        self.assertIn(f"#{self.d.receipt_no}", m.subject)
        self.assertIn("$210.00", m.body)
        name, content, kind = m.attachments[0]
        self.assertEqual((name, kind), (f"Uplatnica-{self.d.receipt_no}.pdf", "application/pdf"))
        self.assertTrue(content.startswith(b"%PDF"))
        a = Activity.objects.get(action="receipt_email")
        self.assertEqual((a.ref, a.detail), (f"#{self.d.key}", "abaz@example.com"))
        self.assertTrue(r.context["history"])       # shows on the receipt page

    def test_without_email_setup_keeps_mail_program(self):
        from django.core import mail
        from django.test import override_settings

        with override_settings(EMAIL_READY=False):
            page = self.client.get(f"/donacije/{self.d.key}/")
            self.assertContains(page, 'id="mailreceipt"')
            self.assertNotContains(page, 'id="sendreceipt"')
            r = self.client.post(f"/donacije/{self.d.key}/email/")
        self.assertRedirects(r, f"/donacije/{self.d.key}/", fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.get(f"/donacije/{self.d.key}/email/").status_code, 405)

    def test_void_and_no_email_send_nothing(self):
        from django.core import mail
        from django.test import override_settings

        lone, _p = family("Hasan Hasic", phone="+13145550199")
        d2 = give(lone, "20")
        core.void(self.d, "test")
        with override_settings(EMAIL_READY=True):
            for d in (self.d, d2):
                page = self.client.get(f"/donacije/{d.key}/")
                self.assertNotContains(page, 'id="sendreceipt"')
                self.assertNotContains(page, 'id="mailreceipt"')
                self.client.post(f"/donacije/{d.key}/email/")
        self.assertEqual(len(mail.outbox), 0)

    def test_entry_only_user_cannot_email_other_old_receipts(self):
        from django.core import mail
        from django.test import override_settings

        Donation.objects.filter(pk=self.d.pk).update(created_at=self.d.created_at - dt.timedelta(days=3))
        self.client.force_login(user("e", "don_enter"))
        with override_settings(EMAIL_READY=True):
            self.assertEqual(self.client.post(f"/donacije/{self.d.key}/email/").status_code, 404)
        self.assertEqual(len(mail.outbox), 0)


class ReportPageTests(TestCase):
    def setUp(self):
        self.h, _p = family("Abaz i Vezirka Beganovic")
        self.client.force_login(user("v", "don_view"))

    def test_labels_follow_language(self):
        from django.utils import translation

        page = self.client.get("/donacije/izvjestaji/")
        self.assertContains(page, "Po fondu")
        self.assertNotContains(page, "kind=lapsed")
        with translation.override("en"):
            self.client.cookies.load({"django_language": "en"})
            page = self.client.get("/donacije/izvjestaji/", HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(page, "By fund")
        self.assertContains(page, "By payment method")

    def test_deposit_count_saved(self):
        from .models import DepositCount

        give(self.h, "100", date=TODAY, method="Cash")
        give(self.h, "50", date=TODAY, method="Check")
        give(self.h, "30", date=TODAY, method="Online")
        url = f"/donacije/izvjestaji/?kind=method&preset=custom&start={TODAY:%Y-%m-%d}&end={TODAY:%Y-%m-%d}"
        page = self.client.get(url)
        self.assertEqual((page.context["dep_cash"][0], page.context["dep_checks"][0]), (Decimal("100"), Decimal("50")))
        self.assertNotIn("months", page.context)          # no 12-month chart / renewals on this report
        r = self.client.post(url, {"cash": "100,00", "checks": "40", "counted_by": "Emir", "slip": "77"})
        self.assertEqual(r.status_code, 302)
        c = DepositCount.objects.get()
        self.assertEqual((c.cash_diff, c.checks_diff, c.slip, c.start, c.end), (Decimal("0"), Decimal("-10"), "77", TODAY, TODAY))
        self.assertContains(self.client.get(url), "Emir")


class ReportLinkTests(TestCase):
    def test_detail_receipts_are_links(self):
        h, _p = family("Abaz i Vezirka Beganovic")
        d = give(h, "25")
        self.client.force_login(user("v", "don_view"))
        page = self.client.get(f"/donacije/izvjestaji/?kind=detail&preset=custom&start={TODAY:%Y-%m-%d}&end={TODAY:%Y-%m-%d}")
        self.assertContains(page, f'<a href="/donacije/{d.key}/">#{d.receipt_no}</a>', html=True)
        xl = self.client.get(f"/donacije/izvjestaji/?kind=detail&preset=custom&start={TODAY:%Y-%m-%d}&end={TODAY:%Y-%m-%d}&format=xlsx")
        self.assertEqual(xl.status_code, 200)


class QaRoundTests(TestCase):
    """Fixes from the December 2026 QA round."""

    def test_entry_only_user_sees_only_receipts_they_can_open(self):
        h, _ = family()
        old = give(h, "40", date=TODAY - dt.timedelta(days=3))
        Donation.objects.filter(pk=old.pk).update(created_at=old.created_at - dt.timedelta(days=3))
        clerk = user("clerk", "don_enter")
        self.client.force_login(clerk)
        page = self.client.get(f"/donacije/dnevno/{(TODAY - dt.timedelta(days=3)).isoformat()}/")
        self.assertNotContains(page, f"/donacije/{old.number}/")
        mine = self.client.post("/donacije/nova/", {"donor_mode": "existing", "household": h.pk, "date": TODAY.isoformat(), "method": "Cash",
                                                     "fund": [Fund.objects.get(name__startswith="Sadaka").pk], "amount": ["25"],
                                                     "note": [""], "membership_year": [""]})
        self.assertIn(mine.status_code, (200, 302))
        new = Donation.objects.filter(created_by=clerk).get()
        self.assertContains(self.client.get("/donacije/dnevno/"), f"/donacije/{new.number}/")
        self.assertEqual(self.client.get(f"/donacije/{new.number}/").status_code, 200)

    def test_new_message_link_only_for_users_who_can_send(self):
        self.client.force_login(user("reader", "poruke_view"))
        self.assertNotContains(self.client.get("/"), 'href="/compose/"')
        self.client.force_login(user("boss", superuser=True))
        self.assertContains(self.client.get("/lists/"), 'href="/compose/"')

    def test_statement_pdf_streams_and_empty_year_is_404(self):
        self.client.force_login(user("acct", "don_enter", "don_view", "don_admin", "ppl_view"))
        h, _ = family()
        give(h, "100", date=dt.date(2025, 3, 1))
        r = self.client.get("/donacije/porezne/stampa/?year=2025&format=pdf")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"%PDF"))
        one = self.client.get(f"/donacije/porezne/{h.pk}/?year=2025&format=pdf")
        self.assertIn("Potvrda-2025-", one["Content-Disposition"])
        self.assertEqual(self.client.get(f"/donacije/porezne/{h.pk}/?year=2019&format=pdf").status_code, 404)


class ReceiptCounterTests(TestCase):
    def test_stray_huge_number_does_not_move_counter(self):
        from .services import core as c
        self.assertEqual(c.regular_top(list(range(1001, 1200)) + [99916013]), 1199)
        self.assertEqual(c.regular_top(list(range(1001, 1200)) + [99916013, 99916014]), 1199)
        self.assertEqual(c.regular_top(list(range(1001, 1200)) + list(range(30000, 30100))), 30099)   # a real jump in numbering stays
        self.assertEqual(c.regular_top([5]), 5)
        self.assertEqual(c.regular_top([]), 0)

    def test_settings_can_set_counter_back_but_not_onto_used_numbers(self):
        from .models import Activity, ReceiptCounter
        h, _ = family()
        for _i in range(3):
            give(h, "10")
        top = Donation.objects.order_by("-number").first().number
        odd = give(h, "10")
        Donation.objects.filter(pk=odd.pk).update(number=99916013)
        ReceiptCounter.objects.filter(pk=1).update(next_number=99916015)
        Activity.log(None, "donation_delete", f"#{top + 1}", "deleted")
        self.client.force_login(user("adm", superuser=True))
        page = self.client.get("/donacije/postavke/receipts/")
        form = page.context["form"]
        data = {k: (v if v is not None else "") for k, v in form.initial.items()}
        data.update({f: form[f].value() or "" for f in form.fields})
        data["portal_enabled"] = "on"
        data["next_number"] = top + 1
        err = self.client.post("/donacije/postavke/receipts/", data).context["form"].errors["next_number"][0]
        self.assertIn(str(top + 1), err)
        data["next_number"] = top
        self.assertIn(str(top), self.client.post("/donacije/postavke/receipts/", data).context["form"].errors["next_number"][0])
        data["next_number"] = top + 2      # below the stray 99916013: allowed, as long as it is free
        self.assertEqual(self.client.post("/donacije/postavke/receipts/", data).status_code, 302)
        self.assertEqual(give(h, "5").number, top + 2)
        self.assertEqual(give(h, "5").number, top + 3)


class DonationFormContactTests(TestCase):
    """Update contact from the new donation form, without leaving it."""

    def setUp(self):
        self.h, self.p = family(phone="+13145550101", phone2="+13145550102")
        self.url = f"/donacije/api/kontakt/{self.h.pk}/"

    def post(self, body):
        import json
        return self.client.post(self.url, json.dumps(body), content_type="application/json")

    def test_read_and_save_address_phone_email(self):
        from .models import Activity
        self.client.force_login(user("desk", "don_enter", "ppl_view"))
        got = self.client.get(self.url).json()
        self.assertEqual([x["id"] for x in got["people"]], [x.pk for x in self.p])
        r = self.post({"household": {"address1": "3131 Old Baumgartner Estates Ct", "city": "St Louis", "state": "MO", "zip": "63129"},
                       "people": [{"id": self.p[0].pk, "phone": "(636) 284-5208", "phone2": "", "email": "a@example.com", "email2": ""}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.h.refresh_from_db(); self.p[0].refresh_from_db(); self.p[1].refresh_from_db()
        self.assertEqual((self.h.address1, self.h.zip), ("3131 Old Baumgartner Estates Ct", "63129"))
        self.assertEqual((self.p[0].phone, self.p[0].email), ("+16362845208", "a@example.com"))
        self.assertEqual(self.p[1].phone, "+13145550102")            # not sent, not touched
        self.assertIn("3131 Old Baumgartner", r.json()["donor"]["address"])
        self.assertTrue(Activity.objects.filter(action="contact_edit", detail__contains="+16362845208").exists())
        self.assertEqual(Donation.objects.count(), 0)                 # no donation was saved

    def test_phone_shared_with_other_household_is_fine_and_bad_phone_is_refused(self):
        other, op = family("Emir Begic", phone="+13145550199")
        self.client.force_login(user("desk", "don_enter", "ppl_view"))
        r = self.post({"people": [{"id": self.p[0].pk, "phone": "314-555-0199", "phone2": "", "email": "", "email2": ""}]})
        self.assertEqual(r.status_code, 200)
        self.p[0].refresh_from_db()
        self.assertEqual(self.p[0].phone, "+13145550199")
        bad = self.post({"people": [{"id": self.p[0].pk, "phone": "12", "phone2": "", "email": "nope", "email2": ""}]})
        self.assertEqual(bad.status_code, 400)
        self.assertIn(f"p{self.p[0].pk}-phone", bad.json()["errors"])
        self.assertIn(f"p{self.p[0].pk}-email", bad.json()["errors"])
        self.p[0].refresh_from_db()
        self.assertEqual(self.p[0].phone, "+13145550199")             # nothing saved on error

    def test_only_people_editors_get_the_button_and_endpoint(self):
        self.client.force_login(user("clerk", "don_enter"))
        self.assertNotContains(self.client.get("/donacije/nova/"), 'id="c-contact"')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(user("desk", "don_enter", "ppl_view"))
        self.assertContains(self.client.get("/donacije/nova/"), 'id="c-contact"')

    def test_people_of_another_household_are_ignored(self):
        other, op = family("Emir Begic", phone="+13145550199")
        self.client.force_login(user("desk", "don_enter", "ppl_view"))
        self.post({"people": [{"id": op[0].pk, "phone": "314-555-0123", "phone2": "", "email": "", "email2": ""}]})
        op[0].refresh_from_db()
        self.assertEqual(op[0].phone, "+13145550199")


class MenuAndPagesTests(TestCase):
    """Donations first in the menu, Overview as the first page, Import under Donation settings."""

    def test_overview_is_the_first_page(self):
        boss = user("boss", superuser=True, staff=True)
        self.client.force_login(boss)
        self.assertRedirects(self.client.get("/"), "/donacije/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/lists/").status_code, 200)        # Poruke lists have their own address
        page = self.client.get("/donacije/").content.decode()
        self.assertLess(page.index('href="/donacije/nova/"'), page.index('href="/lists/"'))    # Donations above Messages
        self.assertIn("Postavke poruka", page)
        self.assertIn("Dnevne uplate", page)
        self.assertNotIn('href="/donacije/uvoz/" ', page)
        self.client.logout()
        r = self.client.post("/login/", {"username": "boss", "password": "x" * 12})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        # someone with Messages only still lands on the lists
        self.client.force_login(user("reader", "poruke_view"))
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_import_is_a_settings_tab(self):
        self.client.force_login(user("adm", "don_admin"))
        self.assertRedirects(self.client.get("/donacije/postavke/import/"), "/donacije/uvoz/", fetch_redirect_response=False)
        page = self.client.get("/donacije/uvoz/")
        self.assertContains(page, 'class="dn-tabs"')
        self.assertContains(page, 'class="on" href="/donacije/uvoz/"')
        self.assertContains(self.client.get("/donacije/postavke/"), 'href="/donacije/uvoz/"')

    def test_receipt_page_and_daily_page(self):
        h, _p = family()
        d = give(h, "100")
        self.client.force_login(user("v", "don_view", "don_enter"))
        self.assertNotContains(self.client.get(f"/donacije/{d.key}/"), "<dt>Porezno odbitno</dt>")
        daily = self.client.get("/donacije/dnevno/")
        self.assertContains(daily, "<h1>Dnevne uplate</h1>")
        self.assertNotContains(daily, 'name="cash"')

    def test_new_calendar_types(self):
        from kalendar.models import Event

        self.assertTrue({"wedding", "akika", "dova"} <= set(Event.Kind.values))
        self.client.force_login(user("cal", "cal_view", "cal_edit"))
        page = self.client.get("/kalendar/")
        for name in ("Vjenčanje", "Akika", "Dova"):
            self.assertContains(page, name)


class NewReportTests(TestCase):
    def setUp(self):
        from django.utils import translation

        translation.activate("en")
        self.addCleanup(translation.deactivate)
        self.sadaka = Fund.objects.get(name__startswith="Sadaka")
        self.vakuf = Fund.objects.get(name="Vakuf / Waqf")
        self.h1, (self.dad, self.mom) = family("Senad i Amra Hodzic")
        self.h2, (self.solo,) = family("Hasan Hasic", phone="+13145550199")
        Person = self.dad.__class__
        kid = Person.objects.create(first_name="Amar", last_name="Hodzic", birth_date=TODAY - dt.timedelta(days=365 * 8))
        HouseholdMember.objects.create(household=self.h1, person=kid, role="child")
        self.h1.address1, self.h1.city, self.h1.state, self.h1.zip = "1 Main St", "St. Louis", "MO", "63116"
        self.h1.save()
        self.dad.email = "senad@example.com"
        self.dad.save()
        y = TODAY.year
        give(self.h1, "100", self.sadaka, dt.date(y, 1, 5))
        give(self.h1, "50", self.vakuf, dt.date(y, 1, 20))
        give(self.h2, "30", self.sadaka, dt.date(y, 2, 3))
        give(self.h2, "400", Fund.objects.get(is_membership=True), dt.date(y - 1, 3, 1))

    def test_by_date_has_funds_in_rows(self):
        from .services import reports as rep

        y = TODAY.year
        r = rep.run("date", dt.date(y, 1, 1), dt.date(y, 2, 28), group="month")
        self.assertEqual(r["head"], ["Fund", f"01/{y}", f"02/{y}", "Total"])
        rows = {row[0]: row[1:] for row in r["rows"]}
        self.assertEqual(rows[self.sadaka.name], [Decimal("100"), Decimal("30"), Decimal("130")])
        self.assertEqual(rows[self.vakuf.name], [Decimal("50"), Decimal("0"), Decimal("50")])
        self.assertEqual(r["foot"], ["Total", Decimal("150"), Decimal("30"), Decimal("180")])

    def test_by_donor_grouped_by_fund(self):
        from .services import reports as rep

        y = TODAY.year
        r = rep.run("donor", dt.date(y, 1, 1), dt.date(y, 12, 31), by_fund=True)
        names = [row[0] for row in r["rows"]]
        i = names.index(self.sadaka.name)
        self.assertEqual(names[i + 1:i + 4], ["    Senad i Amra Hodzic", "    Hasan Hasic", f"{self.sadaka.name} — total"])
        self.assertEqual(r["rows"][i + 3][5], Decimal("130"))
        self.assertIn(i, r["bold"])
        self.assertEqual(r["foot"][5], Decimal("180"))
        self.assertEqual(r["foot"][0], "Total (2)")
        self.client.force_login(user("v", "don_view"))
        page = self.client.get(f"/donacije/izvjestaji/?kind=donor&preset=ytd&byfund=1")
        self.assertContains(page, 'name="byfund" value="1" checked')

    def test_detailed_list_grouped_by_fund(self):
        from .services import reports as rep

        y = TODAY.year
        r = rep.run("detail", dt.date(y, 1, 1), dt.date(y, 12, 31), by_fund=True)
        names = [str(row[0]) for row in r["rows"]]
        i = names.index(self.sadaka.name)
        self.assertIn(i, r["bold"])
        self.assertEqual(names[i + 3], f"{self.sadaka.name} — total")
        self.assertEqual(r["rows"][i + 3][6], Decimal("130"))
        self.assertEqual(r["rows"][names.index(f"{self.vakuf.name} — total")][6], Decimal("50"))
        self.assertEqual(r["foot"][6], Decimal("180"))
        self.client.force_login(user("v2", "don_view"))
        page = self.client.get("/donacije/izvjestaji/?kind=detail&preset=ytd&byfund=1")
        self.assertContains(page, 'name="byfund" value="1" checked')

    def test_contact_info_lists_adults(self):
        from .services import reports as rep

        both = rep.run("contacts", None, None, who="all")
        names = [row[0] for row in both["rows"]]
        self.assertEqual(sorted(names), ["Amra Hodzic", "Hasan Hasic", "Senad Hodzic"])      # the child is left out
        senad = next(row for row in both["rows"] if row[0] == "Senad Hodzic")
        self.assertEqual(senad[1], "1 Main St, St. Louis, MO 63116")
        self.assertEqual(senad[3], "senad@example.com")
        amra = next(row for row in both["rows"] if row[0] == "Amra Hodzic")
        self.assertEqual(amra[2:], ["", ""])          # listed even with no phone or email
        self.assertEqual([r[0] for r in rep.run("contacts", None, None, who="members_prev")["rows"]], ["Hasan Hasic"])
        self.assertEqual(rep.run("contacts", None, None, who="members")["rows"], [])
        self.assertEqual(len(rep.run("contacts", None, None, who="donors")["rows"]), 3)
        self.assertEqual([r[0] for r in rep.run("contacts", None, None, who="donors_prev")["rows"]], ["Hasan Hasic"])
        self.client.force_login(user("v", "don_view"))
        page = self.client.get("/donacije/izvjestaji/?kind=contacts&who=all")
        self.assertContains(page, "Senad Hodzic")
        x = self.client.get("/donacije/izvjestaji/?kind=contacts&who=all&format=xlsx")
        self.assertEqual(x["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class ReadOnlyRecordTests(TestCase):
    """A donor who passed away is kept (not hidden or emptied) and their records become read-only."""

    def setUp(self):
        from .models import Person

        self.Person = Person
        self.h, (self.p,) = family("Nesib Vereget", phone="+13145550177")
        self.d = give(self.h, "100")
        self.boss = user("boss", superuser=True)

    def death(self, person, who=None):
        return events.apply("death", person, dt.date(2026, 7, 20), {}, user=who or self.boss)

    def test_last_member_dies_household_kept_read_only(self):
        self.death(self.p)
        self.h.refresh_from_db()
        self.p.refresh_from_db()
        self.assertTrue(self.p.is_deceased and self.p.locked)
        self.assertTrue(self.h.locked)
        self.assertFalse(self.h.is_active)
        self.assertEqual(self.h.closed_reason, "Preminuo/la / deceased")
        self.assertEqual([m.person for m in self.h.current_members()], [self.p])      # still in the household
        self.assertEqual(self.h.donations.count(), 1)
        self.client.force_login(self.boss)
        found = self.client.get("/ljudi/?q=Vereget")
        self.assertContains(found, "Nesib Vereget")                                   # a search finds it
        page = self.client.get(f"/ljudi/d/{self.h.pk}/")
        self.assertContains(page, "Samo za čitanje")
        self.assertNotContains(page, f'href="/ljudi/d/{self.h.pk}/uredi/"')
        self.assertContains(self.client.get(f"/donacije/porezne/{self.h.pk}/?year={self.d.date.year}"), "Vereget")   # statements still work

    def test_one_of_two_dies(self):
        h, (dad, mom) = family("Senad i Amra Hodzic")
        self.death(dad)
        h.refresh_from_db()
        dad.refresh_from_db()
        self.assertTrue(dad.locked)
        self.assertFalse(h.locked)
        self.assertTrue(h.is_active)
        self.assertEqual([m.person for m in h.current_members()], [mom])

    def test_read_only_blocks_every_change(self):
        self.death(self.p)
        self.client.force_login(self.boss)
        hp, pp = f"/ljudi/d/{self.h.pk}/", f"/ljudi/o/{self.p.pk}/"
        self.assertRedirects(self.client.get(f"{hp}uredi/"), hp, fetch_redirect_response=False)
        self.client.post(f"{hp}uredi/", {"name": "Changed"})
        self.assertRedirects(self.client.post(f"{hp}clan/", {"first_name": "New", "role": "child"}), hp, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(f"{pp}uredi/"), pp, fetch_redirect_response=False)
        self.client.post(f"{pp}uredi/", {"first_name": "Changed", "last_name": "X"})
        self.assertRedirects(self.client.get(f"{pp}dogadjaj/?kind=milestone"), pp, fetch_redirect_response=False)
        r = self.client.post(f"/donacije/api/kontakt/{self.h.pk}/", data=json.dumps({"household": {"address1": "Somewhere 1"}}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        other, _p = family("Hasan Hasic", phone="+13145550199")
        self.client.post("/ljudi/spoji/", {"h": [other.pk], "target": self.h.code, "go": "merge"})
        self.h.refresh_from_db()
        self.p.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.h.name, self.h.address1, self.p.first_name), ("Nesib Vereget", "", "Nesib"))
        self.assertEqual(self.h.current_members().count(), 1)
        self.assertIsNone(other.merged_into_id)
        # donations still work
        self.assertEqual(self.client.get(f"/donacije/nova/?household={self.h.pk}").status_code, 200)

    def test_who_may_lock_and_unlock(self):
        from .models import Activity

        self.client.force_login(user("fam", "ppl_view", "ppl_private"))
        self.client.post(f"/ljudi/d/{self.h.pk}/zakljucaj/", {"action": "lock", "reason": "na zahtjev porodice"})
        self.h.refresh_from_db()
        self.assertTrue(self.h.locked)
        self.client.post(f"/ljudi/d/{self.h.pk}/zakljucaj/", {"action": "unlock", "reason": "x"})
        self.h.refresh_from_db()
        self.assertTrue(self.h.locked)                    # only an administrator unlocks
        self.client.force_login(self.boss)
        self.client.post(f"/ljudi/d/{self.h.pk}/zakljucaj/", {"action": "unlock", "reason": ""})
        self.h.refresh_from_db()
        self.assertTrue(self.h.locked)                    # a reason is required
        self.client.post(f"/ljudi/d/{self.h.pk}/zakljucaj/", {"action": "unlock", "reason": "ispravka adrese"})
        self.h.refresh_from_db()
        self.assertFalse(self.h.locked)
        self.assertEqual(list(Activity.objects.filter(ref=self.h.code, action__in=["household_lock", "household_unlock"])
                              .order_by("at").values_list("action", flat=True)), ["household_lock", "household_unlock"])
        self.client.force_login(user("viewer", "ppl_view"))
        self.client.post(f"/ljudi/d/{self.h.pk}/zakljucaj/", {"action": "lock"})
        self.h.refresh_from_db()
        self.assertFalse(self.h.locked)                   # lock needs family details or donation admin rights

    def test_restore_households_emptied_by_a_death(self):
        import importlib

        from django.apps import apps

        # the state before this fix: membership ended on the date of death, household closed as "no members"
        self.p.is_deceased, self.p.death_date = True, dt.date(2026, 7, 20)
        self.p.save()
        HouseholdMember.objects.filter(person=self.p).update(end_date=dt.date(2026, 7, 20))
        Household.objects.filter(pk=self.h.pk).update(is_active=False, closed_reason="no members")
        importlib.import_module("donacije.migrations.0019_read_only_records").restore_deceased_households(apps, None)
        self.h.refresh_from_db()
        self.p.refresh_from_db()
        self.assertTrue(self.h.locked and self.p.locked)
        self.assertEqual(self.h.closed_reason, "Preminuo/la / deceased")
        self.assertEqual([m.person for m in self.h.current_members()], [self.p])
