"""
Emails: the copy says what the code does, in one voice.

- Every email greets with "Hi" and signs off "Kind regards".
- The tenant welcome makes no "free forever" or "no middleman" claims
  (agents list on Rooms4You too).
- The waitlist email doesn't claim people are told in the order they
  joined: everyone is emailed at the same moment.
- Enquiries are "enquiries", and the footer links only the social
  accounts the Official communication page lists.
"""
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from listings.management.commands.send_landlord_digest import _count
from listings.models import Profile, Room
from utils.email import render_email

PASSWORD = "Blue7Taxi!Rain"


def make_user(email, role):
    user = User.objects.create_user(email, email, PASSWORD, first_name="Zanele")
    Profile.objects.filter(user=user).update(role=role)
    return User.objects.get(pk=user.pk)


class EmailCopyTests(TestCase):
    def setUp(self):
        self.tenant = make_user("tenant@example.com", "tenant")
        landlord = make_user("landlord@example.com", "landlord")
        self.room = Room.objects.create(
            owner=landlord, title="Room near Bloed Street Mall", description="Clean room.", price=1800,
            location="Pretoria Central", suburb="Pretoria Central", town="Pretoria", city="Pretoria",
            full_address="5 Example Street", postal_code="0002", room_type="Single Room",
            contact_phone="0821234567",
        )

    def test_no_email_greets_with_hello(self):
        paths = list((Path(settings.BASE_DIR) / "listings/templates/emails").glob("*.html"))
        paths.append(Path(settings.BASE_DIR) / "templates/registration/password_reset_email.html")
        for path in paths:
            self.assertNotIn("<p>Hello {{", path.read_text(encoding="utf-8"), path.name)

    def test_shared_layout_signs_off_kindly_and_links_only_listed_accounts(self):
        html = render_email("emails/otp.html", {"user": self.tenant, "otp": "123456"})

        self.assertIn("Kind regards,", html)
        self.assertNotIn("Warm regards", html)
        self.assertNotIn("x.com/", html)
        self.assertIn(">Stay safe</a>", html)

    def test_tenant_welcome_makes_no_forever_or_middleman_claims(self):
        html = render_email("emails/welcome.html", {"user": self.tenant})

        self.assertIn("Contact landlords and agents directly", html)
        self.assertNotIn("always will be", html)
        self.assertNotIn("middleman", html)

    def test_waitlist_email_does_not_claim_an_order(self):
        html = render_email("emails/waitlist_room_available.html", {"tenant": self.tenant, "room": self.room})

        self.assertIn("at the same time", html)
        self.assertNotIn("in the order they joined", html)

    def test_new_enquiry_email_says_dashboard_not_placements(self):
        html = render_email("emails/new_inquiry.html", {"room": self.room, "user": self.tenant})

        self.assertIn("added this enquiry to your dashboard", html)
        self.assertNotIn("your placements", html)  # (the button URL still has /placements/)


class DigestPushTests(TestCase):
    def test_counts_read_like_a_sentence(self):
        self.assertEqual(_count(1, "view"), "1 view")
        self.assertEqual(_count(0, "contact"), "0 contacts")
        self.assertEqual(_count(3, "listing"), "3 listings")


class HelpCentreTests(TestCase):
    def test_help_centre_has_its_own_title(self):
        resp = self.client.get(reverse("support"))

        self.assertContains(resp, "<title>Help Centre | Rooms4You</title>", html=True)
        self.assertContains(resp, "Help Centre</h1>")
        self.assertNotContains(resp, "Support Centre")
