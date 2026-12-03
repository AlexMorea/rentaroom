"""The automatic sign-out after inactivity says why and offers the way back."""
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class IdleLogoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain")
        self.client.force_login(self.user)

    def test_idle_sign_out_goes_to_login_with_reason_and_way_back(self):
        resp = self.client.post(reverse("logout"), {"reason": "idle", "next": "/rooms/?q=mamelodi"}, follow=True)
        self.assertEqual(resp.redirect_chain[0][0], reverse("login") + "?next=/rooms/%3Fq%3Dmamelodi")
        self.assertContains(resp, "logged you out after 15 minutes without activity")
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_offsite_next_is_dropped(self):
        resp = self.client.post(reverse("logout"), {"reason": "idle", "next": "https://evil.example.com/"})
        self.assertEqual(resp["Location"], reverse("login"))

    def test_ordinary_sign_out_unchanged(self):
        resp = self.client.post(reverse("logout"))
        self.assertRedirects(resp, reverse("room_list"), fetch_redirect_response=False)

    def test_warning_is_on_signed_in_pages(self):
        html = self.client.get(reverse("room_list")).content.decode()
        self.assertIn('id="idleModal"', html)
        self.assertIn('name="reason" value="idle"', html)
