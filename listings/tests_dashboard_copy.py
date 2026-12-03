"""
Dashboard, plans and profile: the copy says what the code does.

- Nothing promises listing is free "forever".
- A bad cell number gets one clear message with an example in SA format.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from listings.forms import PROFILE_PHONE_INVALID_MESSAGE, ProfileUpdateForm
from listings.models import Profile

PASSWORD = "Blue7Taxi!Rain"


def make_landlord():
    landlord = User.objects.create_user("sipho@example.com", "sipho@example.com", PASSWORD, first_name="Sipho")
    Profile.objects.filter(user=landlord).update(
        role="landlord", phone_number="821234567", is_phone_verified=True, is_email_verified=True,
    )
    return landlord


class NoForeverTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(make_landlord())

    def test_dashboard_and_plans_page_do_not_say_forever(self):
        for name in ("dashboard", "membership"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200, name)
            self.assertNotIn("forever", resp.content.decode().lower(), name)

    def test_plans_page_reads_in_sentence_case(self):
        resp = self.client.get(reverse("membership"))

        self.assertContains(resp, "<title>Plans and billing | Rooms4You</title>", html=True)
        self.assertContains(resp, "Enquiry tracking to move-in")
        for emoji in ("⭐", "🏅"):
            self.assertNotContains(resp, emoji)


class TenantOnPlansPageTests(TestCase):
    def test_tenant_is_told_who_plans_are_for(self):
        tenant = User.objects.create_user("lerato@example.com", "lerato@example.com", PASSWORD)
        Profile.objects.filter(user=tenant).update(role="tenant")
        self.client.force_login(tenant)

        resp = self.client.get(reverse("membership"), follow=True)

        self.assertContains(resp, "Plans are for landlords and agents.")


class ProfilePhoneMessageTests(TestCase):
    def test_bad_whatsapp_number_gets_the_sa_example(self):
        profile = make_landlord().profile

        form = ProfileUpdateForm({"country_code": "+27", "whatsapp_number": "12345"}, instance=profile)

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["whatsapp_number"], [PROFILE_PHONE_INVALID_MESSAGE])
        self.assertIn("082 123 4567", PROFILE_PHONE_INVALID_MESSAGE)
