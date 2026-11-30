"""
Bakkie4You and Guardian4You are on hold (settings.BAKKIE4YOU_OPEN /
GUARDIAN4YOU_OPEN): their pages explain them to anyone, but nobody can
sign up as a driver, book a move or start a Guardian session.
"""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from services.models import BakkieDriver, GuardianSession


@override_settings(BAKKIE4YOU_OPEN=False, GUARDIAN4YOU_OPEN=False)
class ServicesOnHoldTests(TestCase):
    def test_bakkie_page_is_readable_without_an_account(self):
        resp = self.client.get(reverse("services:bakkie_home"))

        self.assertContains(resp, "On hold")
        self.assertContains(resp, "not taking driver sign-ups")
        self.assertNotContains(resp, reverse("services:register_bakkie_driver"))

    def test_driver_signup_is_closed(self):
        resp = self.client.post(reverse("services:register_bakkie_driver"), {
            "full_name": "Musa K", "email": "musa@example.com", "phone_number": "0821234567",
        })

        self.assertRedirects(resp, reverse("services:bakkie_home"), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(email="musa@example.com").exists())
        self.assertEqual(BakkieDriver.objects.count(), 0)

    def test_guardian_page_is_readable_and_honest(self):
        resp = self.client.get(reverse("services:guardian_home"))

        self.assertContains(resp, "On hold")
        self.assertContains(resp, "10111")
        self.assertNotContains(resp, reverse("services:start_guardian_session"))

    def test_guardian_session_cannot_start(self):
        user = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain")
        self.client.force_login(user)

        resp = self.client.post(reverse("services:start_guardian_session"), {
            "destination": "12 Church Street", "emergency_contact_name": "Mom",
            "emergency_contact_phone": "0821234567",
        })

        self.assertRedirects(resp, reverse("services:guardian_home"), fetch_redirect_response=False)
        self.assertEqual(GuardianSession.objects.count(), 0)

    def test_signup_page_no_longer_offers_driver_signup(self):
        resp = self.client.get(reverse("register"))

        self.assertNotContains(resp, reverse("services:register_bakkie_driver"))

    def test_home_shows_both_as_on_hold(self):
        resp = self.client.get(reverse("home"))

        self.assertNotContains(resp, reverse("services:register_bakkie_driver"))
        self.assertContains(resp, '<span class="home-svc-hold">On hold</span>', count=2)


@override_settings(BAKKIE4YOU_OPEN=True)
class BakkieOpenTests(TestCase):
    def test_signup_page_offers_driver_signup_when_open(self):
        resp = self.client.get(reverse("register"))

        self.assertContains(resp, reverse("services:register_bakkie_driver"))
