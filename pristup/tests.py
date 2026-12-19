from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.utils import timezone


def make(name, *perms, superuser=False):
    u = User.objects.create_user(name, password="a-long-password-1", is_superuser=superuser)
    if perms:
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="pristup", codename__in=perms))
    return u


class DeleteUserTests(TestCase):
    def setUp(self):
        self.boss = make("boss", superuser=True)
        self.client.force_login(self.boss)

    def test_receipts_stay_when_their_user_is_deleted(self):
        from donacije.models import Donation, Fund
        from donacije.services import core, people

        clerk = make("clerk", "don_enter")
        h, _p = people.household_from_name("Senad i Amra Hodzic")
        d = core.save_new(Donation(date=timezone.localdate(), household=h, method="Cash", created_by=clerk),
                          [{"fund": Fund.objects.first(), "amount": Decimal("50"), "note": "", "membership_year": None}])
        page = self.client.get(f"/korisnici/{clerk.pk}/")
        self.assertContains(page, "/korisnici/%d/obrisi/" % clerk.pk)
        self.assertContains(page, 'class="admin-only" disabled')
        self.client.post(f"/korisnici/{clerk.pk}/obrisi/", {"confirm": "Clerk"})              # not typed exactly
        self.assertTrue(User.objects.filter(pk=clerk.pk).exists())
        r = self.client.post(f"/korisnici/{clerk.pk}/obrisi/", {"confirm": "clerk"})
        self.assertRedirects(r, "/korisnici/", fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(pk=clerk.pk).exists())
        d.refresh_from_db()
        self.assertIsNone(d.created_by_id)
        self.assertEqual(d.total, Decimal("50"))
        from sigurnost.models import SecurityEvent

        self.assertTrue(SecurityEvent.objects.filter(kind="user_deleted").exists())

    def test_cant_delete_yourself_or_the_last_administrator(self):
        self.client.post(f"/korisnici/{self.boss.pk}/obrisi/", {"confirm": "boss"})
        self.assertTrue(User.objects.filter(pk=self.boss.pk).exists())
        self.assertNotContains(self.client.get(f"/korisnici/{self.boss.pk}/"), "/obrisi/")
        other = make("other", superuser=True)
        other.is_active = False
        other.save()
        self.client.force_login(other)                  # an inactive admin can't act anyway; check the rule itself
        from pristup.views import _delete_block

        self.assertIsNotNone(_delete_block(other, self.boss))      # boss is the only active administrator

    def test_only_administrators(self):
        victim = make("victim")
        self.client.force_login(make("acct", "don_admin", "don_view", "don_enter", "ppl_view", "ppl_private"))
        self.assertEqual(self.client.post(f"/korisnici/{victim.pk}/obrisi/", {"confirm": "victim"}).status_code, 403)
        self.assertTrue(User.objects.filter(pk=victim.pk).exists())
