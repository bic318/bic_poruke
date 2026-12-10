import datetime as dt
import io
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .models import AppSettings, AuditLog, Contact, ContactList, ImportJob, Inbound, Membership, Message, Recipient
from .services import importer, links, sender  # noqa: F401
from .services.backends import SendResult
from .services.inbound import handle_inbound, handle_status
from .services.phones import PhoneError, normalize
from .services.text import count_segments, estimate, strip_stop_line, transliterate, with_footer

FOOTER = "Reply STOP to opt out."
EN = override_settings(LANGUAGE_CODE="en")  # assertions below use the English texts


@EN
class TextTests(TestCase):
    def test_footer_added_once(self):
        self.assertEqual(with_footer("Hello", FOOTER), "Hello\nReply STOP to opt out.")
        self.assertEqual(with_footer("Hello\nReply STOP to opt out.", FOOTER), "Hello\nReply STOP to opt out.")
        self.assertEqual(with_footer("Hello. stop to opt out", FOOTER), "Hello.\nReply STOP to opt out.")
        self.assertEqual(with_footer("Hello Odgovorite STOP za odjavu.", FOOTER), "Hello\nReply STOP to opt out.")

    def test_strip_reports_duplicate(self):
        self.assertEqual(strip_stop_line("Hi Reply STOP to opt out"), ("Hi", True))
        self.assertEqual(strip_stop_line("Please STOP by the office"), ("Please STOP by the office", False))

    def test_segments(self):
        self.assertEqual(count_segments("a" * 160).segments, 1)
        self.assertEqual(count_segments("a" * 161).segments, 2)
        self.assertEqual(count_segments("a" * 306).segments, 2)
        self.assertEqual(count_segments("a" * 307).segments, 3)
        self.assertEqual(count_segments("{" * 80).units, 160)
        emoji = count_segments("Hi 🙂")
        self.assertFalse(emoji.gsm)
        self.assertEqual(emoji.single_limit, 70)

    def test_transliteration_keeps_gsm(self):
        self.assertTrue(count_segments(transliterate("Hodžić đak’s “test”")).gsm)
        self.assertFalse(count_segments("Hodžić").gsm)

    def test_estimate_counts_footer_and_name(self):
        e = estimate("Selam {ime}!", FOOTER)
        self.assertEqual(e.units, len("Selam XXXXXXXXXX!\nReply STOP to opt out."))


@EN
class LinkTests(TestCase):
    def test_blocks_short_links(self):
        blocked = AppSettings.get().blocked_domains
        self.assertEqual(links.blocked_hosts("Sign up https://forms.gle/abc", blocked), ["forms.gle"])
        self.assertEqual(links.blocked_hosts("see bit.ly/xyz now", blocked), ["bit.ly"])
        self.assertEqual(links.blocked_hosts("https://docs.google.com/forms/d/e/1/viewform", blocked), [])
        self.assertEqual(links.blocked_hosts("https://www.stlic.org/events", blocked), [])


@EN
class PhoneTests(TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("(314) 555-0142"), "+13145550142")
        self.assertEqual(normalize("314.555.0142"), "+13145550142")
        self.assertEqual(normalize("+1 314 555 0142"), "+13145550142")
        for bad in ["314-555-01", "+44 20 7946 0000", "", "(314) 555-0199 / (314) 555-0188"]:
            with self.assertRaises(PhoneError):
                normalize(bad)


def make_contact(phone, first="Amina", last="Hodžić", status="active", lists=()):
    c = Contact.objects.create(phone=phone, first_name=first, last_name=last, status=status, opt_in_source="Test")
    for lst in lists:
        Membership.objects.create(contact=c, contact_list=lst)
    return c


@EN
class SendingTests(TestCase):
    def setUp(self):
        self.vol = ContactList.objects.create(name="Volunteers", keyword="VOLONTER")
        self.ann = ContactList.objects.create(name="Announcements")
        self.board = ContactList.objects.create(name="Board")
        self.a = make_contact("+13145550142", lists=[self.vol, self.ann])
        self.b = make_contact("+13145557720", "Emir", "Begić", lists=[self.vol])
        self.c = make_contact("+13145556634", "Merima", "T", status="opted_out", lists=[self.ann])
        self.d = make_contact("+13145553017", "Jasmina", "S", lists=[self.ann, self.board])
        self.e = Contact.objects.create(phone="+13145558841", opt_in_source="")
        Membership.objects.create(contact=self.e, contact_list=self.ann)

    def _msg(self, body="Selam {ime}! Iftar Saturday."):
        m = Message.objects.create(body=body)
        m.include_lists.set([self.vol, self.ann])
        m.exclude_lists.set([self.board])
        return m

    def test_audience_dedupes_and_filters(self):
        p = sender.preview(self._msg())
        aud = p["audience"]
        self.assertEqual(aud.on_lists, 6)
        self.assertEqual(aud.duplicates, 1)
        self.assertEqual(aud.left_out, 1)
        self.assertEqual(aud.opted_out, 1)
        self.assertEqual(aud.missing_consent, 1)
        self.assertEqual(sorted(c.phone for c in aud.contacts), ["+13145550142", "+13145557720"])

    @override_settings(SMS_BACKEND="console")
    def test_queue_and_send(self):
        m = self._msg()
        self.assertEqual(sender.queue_message(m), 2)
        with mock.patch("poruke.services.limits.in_quiet_hours", return_value=False):
            self.assertEqual(sender.process_queue(), 2)
        m.refresh_from_db()
        self.assertEqual(m.status, Message.Status.SENT)
        r = m.recipients.get(phone="+13145557720")
        self.assertEqual(r.body, "Selam Emir! Iftar Saturday.\nReply STOP to opt out.")
        self.assertEqual(r.status, "delivered")

    @override_settings(SMS_BACKEND="console")
    def test_quiet_hours_hold_non_urgent(self):
        m = self._msg()
        sender.queue_message(m)
        with mock.patch("poruke.services.limits.in_quiet_hours", return_value=True):
            self.assertEqual(sender.process_queue(), 0)

    @override_settings(SMS_BACKEND="console")
    def test_daily_limit_respected(self):
        s = AppSettings.get()
        s.daily_limit, s.mekteb_reserve = 301, 300
        s.save()
        sender.queue_message(self._msg())
        with mock.patch("poruke.services.limits.in_quiet_hours", return_value=False):
            self.assertEqual(sender.process_queue(), 1)


@EN
@override_settings(SMS_BACKEND="console")
class InboundTests(TestCase):
    def setUp(self):
        self.vol = ContactList.objects.create(name="Volunteers", keyword="VOLONTER", welcome_text="Welcome!")
        self.a = make_contact("+13145550142", lists=[self.vol])

    def test_stop_opts_out(self):
        handle_inbound({"From": "+13145550142", "Body": "Stop", "MessageSid": "SM1", "OptOutType": "STOP"})
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, "opted_out")

    def test_start_opts_back_in(self):
        self.a.opt_out("x")
        handle_inbound({"From": "+13145550142", "Body": "START", "MessageSid": "SM2"})
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, "active")

    def test_keyword_join_new_number(self):
        ib = handle_inbound({"From": "+16365552290", "Body": " volonter ", "MessageSid": "SM3"})
        c = Contact.objects.get(phone="+16365552290")
        self.assertTrue(c.memberships.filter(contact_list=self.vol).exists())
        self.assertIn("Keyword VOLONTER", c.opt_in_source)
        self.assertEqual(ib.keyword_list, self.vol)
        self.assertTrue(Recipient.objects.filter(phone="+16365552290", body__startswith="Welcome!").exists())

    def test_reply_saved_unread(self):
        ib = handle_inbound({"From": "+13145550142", "Body": "Count me in", "MessageSid": "SM4"})
        self.assertIsNone(ib.read_at)
        self.assertIsNone(handle_inbound({"From": "+13145550142", "Body": "Count me in", "MessageSid": "SM4"}))

    def test_status_callback_and_errors(self):
        m = Message.objects.create(body="x")
        r = Recipient.objects.create(message=m, contact=self.a, phone=self.a.phone, body="x", twilio_sid="SMx",
                                     status="sent")
        handle_status({"MessageSid": "SMx", "MessageStatus": "undelivered", "ErrorCode": "21610"})
        r.refresh_from_db()
        self.a.refresh_from_db()
        self.assertEqual(r.status, "undelivered")
        self.assertEqual(self.a.status, "opted_out")


@EN
class ImportTests(TestCase):
    CSV = (
        "Phone Number,First Name,Last Name,Groups,Status,Created At\n"
        "(314) 555-0142,Amina,Hodžić,\"Volunteers, Announcements\",Subscribed,2024-03-10\n"
        "314-555-01,Dino,K,Announcements,Subscribed,\n"
        "+1 314 555 0142,Amina,Hodžić,Sisters,Subscribed,\n"
        "6185552266,Mirza,H,Announcements,Unsubscribed,\n"
    ).encode()

    def test_import(self):
        ContactList.objects.create(name="Announcements")
        job = ImportJob.objects.create(file_name="textedly.csv", data=self.CSV, options={"default_source": "Textedly"})
        headers, _ = importer.read_table(job.data, job.file_name)
        job.mapping = importer.guess_mapping(headers)
        self.assertEqual(job.mapping["Groups"], "lists")
        res = importer.analyze(job)
        st = res["stats"]
        self.assertEqual((st["new"], st["duplicates"], st["invalid"], st["opted_out"]), (2, 1, 1, 1))
        self.assertEqual(res["new_lists"], ["Sisters", "Volunteers"])
        importer.analyze(job, commit=True)
        a = Contact.objects.get(phone="+13145550142")
        self.assertEqual(sorted(m.contact_list.name for m in a.memberships.all()), ["Announcements", "Sisters", "Volunteers"])
        self.assertEqual(Contact.objects.get(phone="+16185552266").status, "opted_out")

    def test_existing_opt_out_not_reactivated(self):
        c = make_contact("+13145550142")
        c.opt_out("STOP")
        job = ImportJob.objects.create(file_name="x.csv", data=self.CSV, options={"default_source": "T"})
        job.mapping = importer.guess_mapping(importer.read_table(job.data, job.file_name)[0])
        importer.analyze(job, commit=True)
        c.refresh_from_db()
        self.assertEqual(c.status, "opted_out")


@EN
@override_settings(SMS_BACKEND="console")
class ScreenTests(TestCase):
    """Every screen loads, and the main flow works through the web pages."""

    def setUp(self):
        self.user = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client = Client()
        self.client.force_login(self.user)
        self.vol = ContactList.objects.create(name="Volunteers", keyword="VOLONTER")
        self.a = make_contact("+13145550142", lists=[self.vol])
        Inbound.objects.create(phone=self.a.phone, contact=self.a, body="Hi")

    def test_pages_load(self):
        for url in ["/", "/contacts/", f"/contacts/?c={self.a.pk}&q=hodzic", "/contacts/?sort=phone&dir=desc",
                    "/compose/", "/messages/", "/replies/13145550142/", "/import/", "/settings/",
                    f"/lists/{self.vol.pk}/", "/lists/new/", "/contacts/new/", f"/contacts/{self.a.pk}/edit/",
                    "/join/", "/privacy/", "/terms/", "/healthz"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_search_last_name_without_diacritics_and_phone(self):
        b = make_contact("+16365559902", "Nermin", "Čaušević")
        r = self.client.get("/contacts/?q=causevic")
        self.assertContains(r, "Čaušević")
        self.assertNotContains(r, "Hodžić, Amina")
        r = self.client.get("/contacts/?q=555-99")
        self.assertContains(r, "Čaušević")
        self.assertTrue(b.pk)

    def test_compose_preview_send(self):
        r = self.client.post("/compose/", {"include_lists": [self.vol.pk], "body": "Sign up https://bit.ly/x",
                                           "when": "now"})
        self.assertContains(r, "short link")
        r = self.client.post("/compose/", {"include_lists": [self.vol.pk],
                                           "body": "Selam {ime}! Iftar Sat. Reply STOP to opt out", "when": "now"})
        self.assertEqual(r.status_code, 302)
        msg = Message.objects.get(kind="broadcast")
        self.assertEqual(msg.body, "Selam {ime}! Iftar Sat.")
        r = self.client.get(f"/messages/{msg.pk}/preview/")
        self.assertContains(r, "Send 1 SMS · 1 people")
        self.client.post(f"/messages/{msg.pk}/send/")
        self.assertEqual(msg.recipients.count(), 1)
        self.assertEqual(msg.recipients.get().body, "Selam Amina! Iftar Sat.\nReply STOP to opt out.")
        self.assertContains(self.client.get(f"/messages/{msg.pk}/"), "Iftar Sat.")

    def test_picture_upload_and_public_url(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (2400, 1800), (11, 61, 42)).save(buf, "PNG")
        buf.seek(0)
        buf.name = "flyer.png"
        r = self.client.post("/compose/", {"include_lists": [self.vol.pk], "body": "Flyer", "when": "now",
                                           "pictures": buf})
        self.assertEqual(r.status_code, 302)
        msg = Message.objects.get(kind="broadcast")
        self.assertTrue(msg.is_mms)
        pic = msg.pictures()[0]
        self.assertLessEqual(pic.size, 600 * 1024)
        resp = Client().get(pic.path)
        self.assertEqual(resp["Content-Type"], "image/jpeg")

    @override_settings(SMS_BACKEND="twilio", TWILIO_AUTH_TOKEN="secret", TWILIO_SKIP_SIGNATURE=False)
    def test_webhook_rejects_bad_signature(self):
        r = Client().post("/twilio/odgovor/", {"From": "+13145550142", "Body": "hi"})
        self.assertEqual(r.status_code, 403)

    def test_webhook_inbound(self):
        r = Client().post("/twilio/odgovor/", {"From": "+13145550142", "Body": "STOP", "MessageSid": "SMz"})
        self.assertEqual(r.status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, "opted_out")

    def test_reply(self):
        r = self.client.post("/replies/13145550142/send/", {"body": "Jazakallah khair!"})
        self.assertEqual(r.status_code, 302)
        rec = Recipient.objects.get(message__kind="reply")
        self.assertEqual(rec.body, "Jazakallah khair!\nReply STOP to opt out.")

    def test_join_page(self):
        self.vol.public_join = True
        self.vol.save()
        r = Client().post("/join/", {"first_name": "Tarik", "last_name": "V", "phone": "(636) 555-2290",
                                    "lists": [self.vol.pk], "consent": "on"})
        self.assertContains(r, "Thank you")
        c = Contact.objects.get(phone="+16365552290")
        self.assertIn("Web sign-up form", c.opt_in_source)


@override_settings(SMS_BACKEND="console")
class LanguageTests(TestCase):
    def test_home_is_bosnian_by_default_with_switch(self):
        r = Client().get("/")
        self.assertContains(r, "Prijava")
        self.assertContains(r, "Korisničko ime")
        self.assertContains(r, 'value="en"')
        self.assertContains(r, "poruke/logo.png")

    def test_switch_to_english_and_back(self):
        c = Client()
        c.post("/i18n/setlang/", {"language": "en", "next": "/"})
        self.assertContains(c.get("/"), "Username")
        c.post("/i18n/setlang/", {"language": "bs", "next": "/"})
        self.assertContains(c.get("/"), "Korisničko ime")

    def test_app_screens_in_bosnian(self):
        user = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        c = Client()
        c.force_login(user)
        ContactList.objects.create(name="Volunteers")
        self.assertContains(c.get("/"), "Nova poruka")
        self.assertContains(c.get("/compose/"), "Pregled primalaca")
        self.assertContains(c.get("/contacts/"), "Traži ime ili broj, npr. Emir Begić")
        self.assertContains(c.get("/join/"), "Prijava za SMS obavještenja")


@EN
@override_settings(SMS_BACKEND="console")
class DeleteContactTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.vol = ContactList.objects.create(name="Volunteers")
        self.c = make_contact("+13145550142", lists=[self.vol])
        m = Message.objects.create(body="Hi")
        Recipient.objects.create(message=m, contact=self.c, phone=self.c.phone, body="Hi", status="delivered")
        Inbound.objects.create(phone=self.c.phone, contact=self.c, body="Thanks")

    def test_admin_deletes_everything(self):
        cl = Client()
        cl.force_login(self.admin)
        r = cl.get(f"/contacts/{self.c.pk}/delete/")
        self.assertContains(r, "Delete permanently")
        r = cl.post(f"/contacts/{self.c.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Contact.objects.filter(phone="+13145550142").exists())
        self.assertFalse(Membership.objects.exists())
        self.assertFalse(Recipient.objects.filter(phone="+13145550142").exists())
        self.assertFalse(Inbound.objects.filter(phone="+13145550142").exists())
        self.assertTrue(ContactList.objects.filter(name="Volunteers").exists())

    def test_non_admin_cannot_delete(self):
        user = User.objects.create_user("manager", password="pw-for-tests-123")
        cl = Client()
        cl.force_login(user)
        self.assertEqual(cl.post(f"/contacts/{self.c.pk}/delete/").status_code, 403)
        self.assertTrue(Contact.objects.filter(pk=self.c.pk).exists())


def _png(name, color=(11, 61, 42), size=(2400, 1800)):
    from PIL import Image

    buf = io.BytesIO()
    Image.effect_noise(size, 60).convert("RGB").save(buf, "PNG") if color is None else Image.new("RGB", size, color).save(buf, "PNG")
    buf.seek(0)
    buf.name = name
    return buf


@EN
@override_settings(SMS_BACKEND="console")
class PictureTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client = Client()
        self.client.force_login(self.user)
        self.vol = ContactList.objects.create(name="Volunteers")
        make_contact("+13145550142", lists=[self.vol])

    def _post(self, url, pictures, extra=None):
        data = {"include_lists": [self.vol.pk], "body": "Flyers", "when": "now", "pictures": pictures}
        data.update(extra or {})
        return self.client.post(url, data)

    def test_three_pictures_stay_small(self):
        r = self._post("/compose/", [_png("a.png", None), _png("b.png", None), _png("c.png", None)])
        self.assertEqual(r.status_code, 302)
        msg = Message.objects.get(kind="broadcast")
        pics = msg.pictures()
        self.assertEqual((msg.picture_count, len(pics)), (3, 3))
        self.assertLessEqual(sum(p.size for p in pics), 1500 * 1024)

    def test_remove_one_picture_when_editing(self):
        self._post("/compose/", [_png("a.png"), _png("b.png")])
        msg = Message.objects.get(kind="broadcast")
        first, second = msg.pictures()
        self.assertContains(self.client.get(f"/compose/{msg.pk}/"), "Remove picture")
        r = self._post(f"/compose/{msg.pk}/", [], {"remove_picture": [first.pk]})
        self.assertEqual(r.status_code, 302)
        msg.refresh_from_db()
        self.assertEqual([p.pk for p in msg.pictures()], [second.pk])
        self._post(f"/compose/{msg.pk}/", [], {"remove_picture": [second.pk]})
        msg.refresh_from_db()
        self.assertFalse(msg.is_mms)

    def test_more_than_five_rejected(self):
        r = self._post("/compose/", [_png(f"{i}.png", size=(200, 200)) for i in range(6)])
        self.assertContains(r, "up to 5 pictures")
        self.assertFalse(Message.objects.filter(kind="broadcast").exists())

    def test_all_pictures_go_in_one_mms(self):
        self._post("/compose/", [_png("a.png", size=(300, 300)), _png("b.png", size=(300, 300))])
        msg = Message.objects.get(kind="broadcast")
        sender.queue_message(msg)
        with mock.patch("poruke.services.limits.in_quiet_hours", return_value=False), \
                mock.patch("poruke.services.backends.ConsoleBackend.send", autospec=True) as send:
            from poruke.services.backends import SendResult
            send.return_value = SendResult(ok=True, sid="SIMx", status="delivered")
            sender.process_queue()
        args = send.call_args[0]
        self.assertEqual(len(args[3]), 2)
        self.assertTrue(all(u.startswith("http") for u in args[3]))
        from poruke.services.limits import used_today
        self.assertEqual(used_today(), 1)  # one MMS counts once toward the daily limit


@EN
@override_settings(SMS_BACKEND="console")
class DefaultListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.cl = Client()
        self.cl.force_login(self.admin)
        self.stlic = ContactList.objects.create(name="STLIC")
        self.eng = ContactList.objects.create(name="Engleski")
        s = AppSettings.get()
        s.default_list = self.stlic
        s.save()

    def test_removing_last_list_puts_contact_on_stlic(self):
        c = make_contact("+13145550142", lists=[self.eng])
        self.cl.post(f"/contacts/{c.pk}/lists/{self.eng.pk}/", {"action": "remove"})
        self.assertEqual([m.contact_list.name for m in c.memberships.all()], ["STLIC"])

    def test_cannot_remove_stlic_when_it_is_the_only_list(self):
        c = make_contact("+13145550142", lists=[self.stlic])
        self.assertContains(self.cl.get(f"/contacts/?c={c.pk}"), "default list")
        self.cl.post(f"/contacts/{c.pk}/lists/{self.stlic.pk}/", {"action": "remove"})
        self.assertTrue(c.memberships.filter(contact_list=self.stlic).exists())

    def test_can_remove_stlic_when_on_another_list(self):
        c = make_contact("+13145550142", lists=[self.stlic, self.eng])
        self.cl.post(f"/contacts/{c.pk}/lists/{self.stlic.pk}/", {"action": "remove"})
        self.assertEqual([m.contact_list.name for m in c.memberships.all()], ["Engleski"])

    def test_new_contact_and_import_without_list_go_to_stlic(self):
        self.cl.post("/contacts/new/", {"first_name": "A", "last_name": "B", "phone": "(314) 555-0199",
                                        "opt_in_source": "Paper form"})
        self.assertTrue(Contact.objects.get(phone="+13145550199").memberships.filter(contact_list=self.stlic).exists())
        job = ImportJob.objects.create(file_name="x.csv", data=b"Phone\n(314) 555-0177\n",
                                       options={"default_source": "T"}, mapping={"Phone": "phone"})
        res = importer.analyze(job, commit=True)
        self.assertEqual(res["stats"]["to_default"], 1)
        self.assertTrue(Contact.objects.get(phone="+13145550177").memberships.filter(contact_list=self.stlic).exists())

    def test_stop_from_unknown_number(self):
        handle_inbound({"From": "+13145550166", "Body": "STOP", "MessageSid": "SMd"})
        c = Contact.objects.get(phone="+13145550166")
        self.assertEqual(c.status, "opted_out")
        self.assertTrue(c.memberships.filter(contact_list=self.stlic).exists())

    def test_settings_choose_default_list(self):
        r = self.cl.get("/settings/")
        self.assertContains(r, "Default list")

    def test_no_default_list_means_no_change(self):
        s = AppSettings.get()
        s.default_list = None
        s.save()
        c = make_contact("+13145550142", lists=[self.eng])
        self.cl.post(f"/contacts/{c.pk}/lists/{self.eng.pk}/", {"action": "remove"})
        self.assertFalse(c.memberships.exists())


@EN
@override_settings(SMS_BACKEND="console", SEND_RATE_PER_SECOND=1000)
class BackgroundSendingTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.cl = Client()
        self.cl.force_login(self.admin)
        self.lst = ContactList.objects.create(name="STLIC")
        for i in range(12):
            make_contact(f"+1314555{1000 + i}", first=f"P{i}", lists=[self.lst])
        self.quiet = mock.patch("poruke.services.limits.in_quiet_hours", return_value=False)
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def _msg(self, people=None):
        m = Message.objects.create(body="Selam!", created_by=self.admin)
        m.include_lists.set([self.lst])
        if people is not None:
            Contact.objects.exclude(pk__in=Contact.objects.order_by("id")[:people].values("pk")).update(status="invalid")
        return m

    def test_big_send_returns_straight_away_and_shows_progress(self):
        m = self._msg()
        with mock.patch("poruke.services.sender.send_in_background") as bg:
            r = self.cl.post(f"/messages/{m.pk}/send/")
        self.assertRedirects(r, f"/messages/{m.pk}/", fetch_redirect_response=False)
        bg.assert_called_once_with(m.pk)
        self.assertEqual(Recipient.objects.filter(message=m, status="queued").count(), 12)
        with mock.patch("poruke.services.sender.send_in_background"):
            page = self.cl.get(f"/messages/{m.pk}/")
        self.assertContains(page, "Sending: 0 of 12")
        self.assertContains(page, "location.reload")
        self.assertContains(self.cl.get("/messages/"), "sending 0/12")
        sender.process_queue(message_id=m.pk)
        m.refresh_from_db()
        self.assertEqual(m.status, "sent")
        self.assertEqual(Recipient.objects.filter(message=m, status="delivered").count(), 12)
        self.assertNotContains(self.cl.get(f"/messages/{m.pk}/"), "location.reload")

    def test_small_send_goes_out_during_the_request(self):
        m = self._msg(people=3)
        with mock.patch("poruke.services.sender.send_in_background") as bg:
            self.cl.post(f"/messages/{m.pk}/send/")
        bg.assert_not_called()
        m.refresh_from_db()
        self.assertEqual(m.status, "sent")
        self.assertEqual(m.recipients.filter(status="delivered").count(), 3)

    def test_claimed_text_is_never_sent_twice(self):
        m = self._msg()
        sender.queue_message(m)
        first = m.recipients.order_by("id").first()
        Recipient.objects.filter(pk=first.pk).update(status="sending", claimed_at=timezone.now())
        with mock.patch("poruke.services.backends.ConsoleBackend.send", autospec=True,
                        side_effect=lambda self_, to, body, urls=None: SendResult(ok=True, sid="SIM" + to, status="sent")) as send:
            sender.process_queue()
        phones = [c[0][1] for c in send.call_args_list]
        self.assertEqual(len(phones), 11)
        self.assertNotIn(first.phone, phones)

    def test_restart_mid_send_marks_unknown_not_resent(self):
        m = self._msg()
        sender.queue_message(m)
        first = m.recipients.order_by("id").first()
        Recipient.objects.filter(pk=first.pk).update(status="sending",
                                                     claimed_at=timezone.now() - dt.timedelta(minutes=10))
        sender.process_queue()
        first.refresh_from_db()
        self.assertEqual(first.status, "unknown")
        self.assertIn("Not resent", first.error_message)
        m.refresh_from_db()
        self.assertEqual(m.status, "sent")
        self.assertContains(self.cl.get(f"/messages/{m.pk}/"), "Unknown if sent")

    def test_network_error_only_fails_that_person(self):
        import requests

        m = self._msg(people=4)
        sender.queue_message(m)
        bad = m.recipients.order_by("id")[1].phone
        timeout = m.recipients.order_by("id")[2].phone

        def fake_create(**kw):
            if kw["to"] == bad:
                raise requests.exceptions.ConnectionError("boom")
            if kw["to"] == timeout:
                raise requests.exceptions.ReadTimeout("slow")
            return mock.Mock(sid="SM" + kw["to"])

        with override_settings(SMS_BACKEND="twilio", TWILIO_ACCOUNT_SID="AC1", TWILIO_AUTH_TOKEN="t",
                               TWILIO_MESSAGING_SERVICE_SID="MG1", PUBLIC_BASE_URL="https://x.org"), \
                mock.patch("twilio.rest.Client") as client:
            client.return_value.messages.create.side_effect = fake_create
            sender.process_queue()
        st = dict(m.recipients.values_list("phone", "status"))
        self.assertEqual(st[bad], "failed")
        self.assertEqual(st[timeout], "unknown")
        self.assertEqual(sorted(st.values()).count("sent"), 2)
        self.assertIn("Network error", m.recipients.get(phone=bad).error_message)

    def test_other_sender_holding_the_lease_is_left_alone(self):
        m = self._msg()
        sender.queue_message(m)
        Message.objects.filter(pk=m.pk).update(lease_owner="other", lease_until=timezone.now() + dt.timedelta(seconds=60))
        self.assertEqual(sender.process_queue(), 0)
        Message.objects.filter(pk=m.pk).update(lease_until=timezone.now() - dt.timedelta(seconds=1))
        self.assertEqual(sender.process_queue(), 12)

    def test_opening_a_stalled_message_resumes_it(self):
        m = self._msg()
        sender.queue_message(m)
        with mock.patch("poruke.services.sender.send_in_background", return_value=True) as bg:
            self.cl.get(f"/messages/{m.pk}/")
        bg.assert_called_once_with(m.pk)
        Message.objects.filter(pk=m.pk).update(lease_owner="x", lease_until=timezone.now() + dt.timedelta(seconds=60))
        with mock.patch("poruke.services.sender.send_in_background") as bg:
            self.cl.get(f"/messages/{m.pk}/")
        bg.assert_not_called()

    def test_quiet_hours_show_paused(self):
        m = self._msg()
        sender.queue_message(m)
        with mock.patch("poruke.services.limits.in_quiet_hours", return_value=True), \
                mock.patch("poruke.services.sender.send_in_background") as bg:
            page = self.cl.get(f"/messages/{m.pk}/")
        bg.assert_not_called()
        self.assertContains(page, "Paused: 0 of 12 sent")
        self.assertContains(page, "Quiet hours")


@EN
@override_settings(SMS_BACKEND="console", SEND_RATE_PER_SECOND=1000)
class PendingAtLimitTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.cl = Client()
        self.cl.force_login(self.admin)
        self.lst = ContactList.objects.create(name="STLIC")
        for i in range(12):
            make_contact(f"+1314555{4000 + i}", first=f"P{i}", lists=[self.lst])
        s = AppSettings.get()
        s.daily_limit, s.mekteb_reserve = 305, 300  # room for 5 texts today
        s.save()
        self.quiet = mock.patch("poruke.services.limits.in_quiet_hours", return_value=False)
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def test_no_tmobile_count_anywhere(self):
        for url in ("/", "/messages/", "/contacts/"):
            self.assertNotContains(self.cl.get(url), "T-Mobile")
        m = Message.objects.create(body="Selam!", created_by=self.admin)
        m.include_lists.set([self.lst])
        self.assertNotContains(self.cl.get(f"/messages/{m.pk}/preview/"), "T-Mobile")

    def test_held_message_is_pending_and_finishes_after_reset(self):
        m = Message.objects.create(body="Selam!", created_by=self.admin)
        m.include_lists.set([self.lst])
        self.cl.post(f"/messages/{m.pk}/send/")  # SEND_INLINE in tests: sends what fits today
        self.assertEqual(m.recipients.filter(status="delivered").count(), 5)
        m.refresh_from_db()
        self.assertEqual(m.status, "queued")  # held, not lost
        page = self.cl.get(f"/messages/{m.pk}/")
        self.assertContains(page, "Pending")
        self.assertContains(page, "5 of 12 sent")
        self.assertContains(page, "7 people are waiting")
        self.assertNotContains(page, "T-Mobile")
        self.assertContains(self.cl.get("/messages/"), "pending 5/12")
        # the limit resets after midnight Pacific
        with mock.patch("poruke.services.limits.used_today", return_value=0):
            sender.process_queue()
        m.refresh_from_db()
        self.assertEqual(m.status, "sent")
        self.assertEqual(m.recipients.filter(status="delivered").count(), 12)
        self.assertNotContains(self.cl.get("/messages/"), "pending")


class CarrierPagesTests(TestCase):
    """What A2P reviewers check on the public pages."""

    def test_english_links_for_reviewers(self):
        cl = Client()
        r = cl.get("/privacy/?lang=en")
        self.assertContains(r, "<h1>Privacy Policy</h1>", html=False)
        self.assertContains(r, "We do not sell or share your SMS opt-in data or personal information with third parties for marketing purposes.")
        self.assertContains(r, "St. Louis Islamic Center")
        r = cl.get("/terms/")  # remembered from ?lang=en
        self.assertContains(r, "<h1>Terms & Conditions</h1>", html=False)
        self.assertContains(r, "Carriers are not liable")

    def test_bosnian_stays_default(self):
        r = Client().get("/privacy/")
        self.assertContains(r, "Politika privatnosti")


@EN
@override_settings(SMS_BACKEND="console")
class ReplyListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.amina = make_contact("+13145550142", first="Amina", last="Hodzic")
        make_contact("+13145550199", first="Tarik", last="Begic")
        handle_inbound({"From": "+13145550142", "Body": "Count me in", "MessageSid": "SM1"})
        handle_inbound({"From": "+13145550142", "Body": "Bringing dessert", "MessageSid": "SM2"})
        handle_inbound({"From": "+13145550199", "Body": "Hvala", "MessageSid": "SM3"})
        Inbound.objects.filter(phone="+13145550199").update(read_at=timezone.now())
        self.client.post("/replies/13145550199/send/", {"body": "Molim"})

    def test_condensed_list(self):
        page = self.client.get("/replies/?view=people")
        self.assertEqual(page.status_code, 200)  # no jump into the first conversation
        html = page.content.decode()
        self.assertEqual(html.count('class="conv-row"'), 2)
        self.assertIn("2 new", html)
        self.assertIn("Open conversation (2)", html)
        self.assertIn('id="d13145550142" hidden', html)  # expanded only when selected
        self.assertIn("Bringing dessert", html)
        self.assertLess(html.index("Amina"), html.index("Tarik"))  # unread on top
        self.assertContains(self.client.get("/replies/?view=people&show=unread"), 'class="conv-row"', count=1)
        self.assertContains(self.client.get("/replies/?view=people&q=begic"), 'class="conv-row"', count=1)
        self.assertContains(self.client.get("/replies/?view=people&q=0199"), "Tarik")

    def test_open_marks_read_and_shows_days(self):
        page = self.client.get("/replies/13145550142/")
        self.assertContains(page, "Count me in")
        self.assertContains(page, 'class="m-day"')
        self.assertFalse(Inbound.objects.filter(read_at__isnull=True).exists())

    def test_mark_read(self):
        self.client.post("/replies/mark-read/", {"phone": "13145550142"})
        self.assertFalse(Inbound.objects.filter(phone="+13145550142", read_at__isnull=True).exists())
        handle_inbound({"From": "+13145550199", "Body": "Opet", "MessageSid": "SM9"})
        self.client.post("/replies/mark-read/", {"all": "1"})
        self.assertFalse(Inbound.objects.filter(read_at__isnull=True).exists())


@EN
@override_settings(SMS_BACKEND="console", SEND_RATE_PER_SECOND=1000)
class OnePersonTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.lst = ContactList.objects.create(name="STLIC")
        self.amina = make_contact("+13145550142", first="Amina", last="Hodzic", lists=[self.lst])
        make_contact("+13145550199", first="Tarik", last="Begic", lists=[self.lst])
        self.quiet = mock.patch("poruke.services.limits.in_quiet_hours", return_value=False)
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def test_from_contact_page(self):
        page = self.client.get(f"/contacts/?c={self.amina.pk}")
        self.assertContains(page, f'/compose/?to={self.amina.pk}')
        form = self.client.get(f"/compose/?to={self.amina.pk}")
        self.assertContains(form, 'value="one" id="id_audience_1" checked')
        self.assertContains(form, "Hodzic, Amina · (314) 555-0142")

    def test_send_to_one_person_only(self):
        r = self.client.post("/compose/", {"audience": "one", "to_contact": self.amina.pk,
                                           "include_lists": [self.lst.pk], "body": "Selam {ime}!", "when": "now"})
        msg = Message.objects.get(kind="broadcast")
        self.assertRedirects(r, f"/messages/{msg.pk}/preview/", fetch_redirect_response=False)
        self.assertEqual(msg.to_contact, self.amina)
        self.assertFalse(msg.include_lists.exists())  # lists ignored in one-person mode
        self.assertContains(self.client.get(f"/messages/{msg.pk}/preview/"), "Amina Hodzic")
        self.client.post(f"/messages/{msg.pk}/send/")
        recs = list(msg.recipients.values_list("phone", "body"))
        self.assertEqual(recs, [("+13145550142", "Selam Amina!\nReply STOP to opt out.")])
        self.assertContains(self.client.get("/messages/"), "Amina Hodzic")
        self.assertContains(self.client.get("/replies/13145550142/"), "Selam Amina!")

    def test_person_required_and_opted_out_not_texted(self):
        r = self.client.post("/compose/", {"audience": "one", "body": "Hi", "when": "now"})
        self.assertContains(r, "Pick the person")
        self.amina.opt_out()
        r = self.client.post("/compose/", {"audience": "one", "to_contact": self.amina.pk, "body": "Hi", "when": "now"})
        msg = Message.objects.get(kind="broadcast")
        self.client.post(f"/messages/{msg.pk}/send/")
        self.assertFalse(msg.recipients.exists())

    def test_list_manager_only_their_people(self):
        other = make_contact("+13145550777", first="Other", last="Person")
        mgr = User.objects.create_user("mgr", password="pw-for-tests-123")
        self.lst.managers.add(mgr)
        self.client.force_login(mgr)
        r = self.client.post("/compose/", {"audience": "one", "to_contact": other.pk, "body": "Hi", "when": "now"})
        self.assertEqual(r.status_code, 200)  # not a choice for them
        self.assertFalse(Message.objects.exists())
        r = self.client.post("/compose/", {"audience": "one", "to_contact": self.amina.pk, "body": "Hi", "when": "now"})
        self.assertEqual(r.status_code, 302)


@EN
@override_settings(SMS_BACKEND="console")
class NoReplyNeededTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.lst = ContactList.objects.create(name="STLIC", keyword="STLIC")
        make_contact("+13145550142", first="Amina", last="Hodzic", lists=[self.lst])
        make_contact("+13145550199", first="Tarik", last="Begic", lists=[self.lst])

    def test_reactions_keywords_and_stop_never_wait(self):
        handle_inbound({"From": "+13145550142", "Body": "👍 to “Selam, Ovo je novi broj za poruke”", "MessageSid": "R1"})
        handle_inbound({"From": "+13145550142", "Body": "Liked “Selam”", "MessageSid": "R2"})
        handle_inbound({"From": "+13145550142", "Body": "🙏", "MessageSid": "R3"})
        handle_inbound({"From": "+13145550199", "Body": "STOP", "MessageSid": "R4"})
        handle_inbound({"From": "+13145550777", "Body": "STLIC", "MessageSid": "R5"})
        self.assertFalse(Inbound.objects.filter(no_reply_needed=False).exists())
        page = self.client.get("/replies/?view=people")
        self.assertNotContains(page, "waiting for an answer ✕")
        self.assertContains(page, "Reaction · no answer needed")

    def test_mark_undo_and_reply(self):
        handle_inbound({"From": "+13145550142", "Body": "Kad je iftar?", "MessageSid": "Q1"})
        handle_inbound({"From": "+13145550199", "Body": "Hvala", "MessageSid": "Q2"})
        page = self.client.get("/replies/?view=people")
        self.assertContains(page, "waiting for an answer ✕", count=2)
        self.assertContains(page, "Waiting for an answer (2)")
        # mark Tarik's "Hvala"
        self.client.post("/replies/no-reply/", {"phone": "13145550199"})
        self.assertContains(self.client.get("/replies/?view=people&show=waiting"), 'class="conv-row"', count=1)
        conv = self.client.get("/replies/13145550199/")
        self.assertContains(conv, "No answer needed · marked by admin")
        # undo
        self.client.post("/replies/no-reply/", {"phone": "13145550199", "undo": "1"})
        self.assertContains(self.client.get("/replies/?view=people&show=waiting"), 'class="conv-row"', count=2)
        # answering clears the wait too
        self.client.post("/replies/13145550142/send/", {"body": "U subotu u 17:30."})
        self.assertContains(self.client.get("/replies/?view=people&show=waiting"), 'class="conv-row"', count=1)
        # a new question makes it wait again
        handle_inbound({"From": "+13145550142", "Body": "Mogu li dovesti goste?", "MessageSid": "Q3"})
        self.assertContains(self.client.get("/replies/?view=people&show=waiting"), 'class="conv-row"', count=2)
        self.assertContains(self.client.get("/replies/13145550142/"), "Waiting for an answer")



@EN
@override_settings(SMS_BACKEND="console", SEND_RATE_PER_SECOND=1000)
class RepliesByMessageTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.lst = ContactList.objects.create(name="STLIC")
        make_contact("+13145550142", first="Amina", last="Hodzic", lists=[self.lst])
        make_contact("+13145550199", first="Tarik", last="Begic", lists=[self.lst])
        self.quiet = mock.patch("poruke.services.limits.in_quiet_hours", return_value=False)
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def _send(self, body):
        m = Message.objects.create(body=body, created_by=self.admin)
        m.include_lists.set([self.lst])
        sender.queue_message(m)
        sender.process_queue(message_id=m.pk)
        return m

    def test_answers_nested_under_the_message(self):
        handle_inbound({"From": "+13145558888", "Body": "Ko je ovo?", "MessageSid": "N0"})
        first = self._send("Selam, ovo je novi broj za poruke dzemata.")
        handle_inbound({"From": "+13145550142", "Body": "Hvala!", "MessageSid": "N1"})
        handle_inbound({"From": "+13145550199", "Body": "👍 to “Selam, ovo je novi broj”", "MessageSid": "N2"})
        self.client.post("/replies/13145550142/send/", {"body": "Nema na čemu."})
        handle_inbound({"From": "+13145550142", "Body": "Vidimo se u petak", "MessageSid": "N3"})
        second = self._send("Iftar je u subotu u 17:30.")
        handle_inbound({"From": "+13145550199", "Body": "Dolazim", "MessageSid": "N4"})
        self.assertEqual(set(Inbound.objects.filter(in_reply_to=first).values_list("sid" if False else "twilio_sid", flat=True)),
                         {"N1", "N2", "N3"})  # the staff reply in between doesn't start a new group
        self.assertEqual(Inbound.objects.get(twilio_sid="N4").in_reply_to, second)
        self.assertIsNone(Inbound.objects.get(twilio_sid="N0").in_reply_to)
        html = self.client.get("/replies/").content.decode()
        self.assertEqual(html.count('class="card grp'), 3)
        self.assertLess(html.index("Iftar je u subotu"), html.index("Selam, ovo je novi broj"))  # newest first
        self.assertIn("Replied: 2", html)
        self.assertIn("Not a reply to a sent message", html)
        self.assertIn('id="gd%s" hidden' % first.pk, html)  # only the newest group starts open
        # just one message's replies
        one = self.client.get(f"/replies/?m={first.pk}").content.decode()
        self.assertEqual(one.count('class="card grp'), 1)
        self.assertIn("Vidimo se u petak", one)
        self.client.post("/replies/mark-read/", {"message": str(first.pk)})
        self.assertFalse(Inbound.objects.filter(in_reply_to=first, read_at__isnull=True).exists())
        self.assertTrue(Inbound.objects.filter(in_reply_to=second, read_at__isnull=True).exists())
        # the sent list links to the replies
        self.assertContains(self.client.get("/messages/"), f"/replies/?m={first.pk}")


@EN
class ContactFilterTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.stlic = ContactList.objects.create(name="STLIC")
        self.vol = ContactList.objects.create(name="Volonteri")
        self.sis = ContactList.objects.create(name="Sestre")
        self.amina = make_contact("+13145550101", first="Amina", last="Hodžić", lists=[self.stlic, self.sis])
        self.emir = make_contact("+13145550102", first="Emir", last="Begić", lists=[self.vol])
        self.dz = make_contact("+13145550103", first="Dženana", last="Mujić", lists=[self.stlic])
        self.none = make_contact("+13145550104", first="Tarik", last="Avdić")
        self.none.memberships.all().delete()
        self.dz.opt_out("STOP")
        Contact.objects.filter(pk=self.emir.pk).update(opt_in_source="")

    def names(self, url):
        r = self.client.get(url)
        return {c.first_name for c in r.context["page"]}

    def test_search_by_name(self):
        self.assertEqual(self.names("/contacts/?q=emir"), {"Emir"})
        self.assertEqual(self.names("/contacts/?q=emir begic"), {"Emir"})
        self.assertEqual(self.names("/contacts/?q=Begić Emir"), {"Emir"})
        self.assertEqual(self.names("/contacts/?q=hodzic"), {"Amina"})
        self.assertEqual(self.names("/contacts/?q=Dženana"), {"Dženana"})
        self.assertEqual(self.names("/contacts/?q=555-0102"), {"Emir"})

    def test_several_lists_and_statuses(self):
        self.assertEqual(self.names(f"/contacts/?list={self.vol.pk}&list={self.sis.pk}"), {"Emir", "Amina"})
        self.assertEqual(self.names("/contacts/?list=none"), {"Tarik"})
        self.assertEqual(self.names(f"/contacts/?list={self.stlic.pk}&status=opted_out"), {"Dženana"})
        self.assertEqual(self.names("/contacts/?status=no_consent&status=opted_out"), {"Emir", "Dženana"})
        self.assertEqual(self.names("/contacts/?status=active"), {"Amina", "Tarik"})
        page = self.client.get(f"/contacts/?list={self.stlic.pk}&status=active&q=amina").content.decode()
        self.assertIn("Showing 1", page)
        self.assertIn(f"list={self.stlic.pk}", page)  # sorting and rows keep the filters
        self.assertIn("status=active", page)


@EN
@override_settings(SMS_BACKEND="console", SEND_RATE_PER_SECOND=1000)
class DeleteListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", "pw-for-tests-123")
        self.client.force_login(self.admin)
        self.stlic = ContactList.objects.create(name="STLIC")
        self.vol = ContactList.objects.create(name="Volonteri", keyword="VOLONTER")
        s = AppSettings.get()
        s.default_list = self.stlic
        s.save()
        self.both = make_contact("+13145550101", first="Amina", last="Hodzic", lists=[self.stlic, self.vol])
        self.only = make_contact("+13145550102", first="Emir", last="Begic", lists=[self.vol])

    def test_delete_keeps_contacts_and_moves_lonely_ones(self):
        m = Message.objects.create(body="Hi", created_by=self.admin)
        m.include_lists.set([self.vol])
        page = self.client.get(f"/lists/{self.vol.pk}/delete/")
        self.assertContains(page, "1 of them are on no other list")
        self.assertContains(page, "VOLONTER")
        r = self.client.post(f"/lists/{self.vol.pk}/delete/")
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        self.assertFalse(ContactList.objects.filter(name="Volonteri").exists())
        self.assertEqual(Contact.objects.count(), 2)
        self.assertEqual(list(self.only.memberships.values_list("contact_list__name", flat=True)), ["STLIC"])
        m.refresh_from_db()
        self.assertEqual(m.audience_label(), "Volonteri (deleted)")
        self.assertTrue(AuditLog.objects.filter(action="list_delete").exists())

    def test_default_list_and_non_admins_cannot_delete(self):
        r = self.client.post(f"/lists/{self.stlic.pk}/delete/")
        self.assertTrue(ContactList.objects.filter(pk=self.stlic.pk).exists())
        self.assertContains(self.client.get(r.url), "default list")
        mgr = User.objects.create_user("mgr", password="pw-for-tests-123")
        self.vol.managers.add(mgr)
        self.client.force_login(mgr)
        self.client.post(f"/lists/{self.vol.pk}/delete/")
        self.assertTrue(ContactList.objects.filter(pk=self.vol.pk).exists())
