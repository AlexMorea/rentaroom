"""
Contacting the landlord about a full room.

- The waitlist is the main step; "I'm interested" (which asked "Is it
  still available?") isn't offered, and Call / WhatsApp / Email stay as
  smaller buttons under a short note.
- WhatsApp and email start with a message saying the tenant knows the
  room is full. Rooms with space are unchanged: WhatsApp starts empty and
  email says "I'm interested".
- The page that opens WhatsApp or email passed "&" to the browser as
  "&amp;", so email apps dropped the message body.
"""
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, unquote, urlparse

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .tests_contact_pwa import make_contact_room


class FullRoomContactTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="full_owner", password="p", email="owner@example.com")
        self.tenant = User.objects.create_user(username="full_tenant", password="p")
        self.tenant.profile.role = "tenant"
        self.tenant.profile.save()
        self.full = make_contact_room(
            self.owner, title="Backroom in Mamelodi East", total_units=1, available_units=0,
            availability_status="from", available_from=date.today() + timedelta(days=30),
        )
        self.open = make_contact_room(self.owner, title="Garden cottage", total_units=1, available_units=1)
        self.client.force_login(self.tenant)

    def page(self, room):
        return self.client.get(reverse("room_detail", args=[room.id])).content.decode()

    def opened_link(self, room, method):
        response = self.client.get(reverse("track_contact", args=[room.id, method]))
        return response.context["link"]

    # --- the room page ---

    def test_full_room_leads_with_the_waitlist_not_im_interested(self):
        html = self.page(self.full)

        self.assertIn("Join the waitlist", html)
        self.assertNotIn("rd-interest-form", html)
        self.assertIn("You can still contact the", html)
        self.assertIn("rd-contact-actions-quiet", html)
        self.assertIn("Room full · join the waitlist", html)
        # All three ways to reach the landlord are still there.
        for method in ("phone", "whatsapp", "email"):
            self.assertIn(reverse("track_contact", args=[self.full.id, method]), html)

    def test_jump_buttons_show_the_waitlist_place_once_joined(self):
        self.client.post(reverse("placements:join_waitlist", args=[self.full.id]))

        html = self.page(self.full)

        self.assertIn("Room full · on the waitlist (#1)", html)

    def test_room_with_space_is_unchanged(self):
        html = self.page(self.open)

        self.assertIn("rd-interest-form", html)
        self.assertNotIn("rd-contact-actions-quiet", html)
        self.assertNotIn("You can still contact the", html)
        self.assertNotIn("Room full", html)
        self.assertIn("WhatsApp landlord", html)

    # --- what WhatsApp and email start with ---

    def test_whatsapp_on_a_full_room_says_the_tenant_knows_its_full(self):
        link = self.opened_link(self.full, "whatsapp")

        url = urlparse(link)
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", "https://wa.me/27821234567")
        text = parse_qs(url.query)["text"][0]
        self.assertEqual(
            text,
            'Hi, I saw your room "Backroom in Mamelodi East" on Rooms4You is full. '
            "Please let me know when a spot opens, or if you have another room available.",
        )

    def test_whatsapp_on_a_room_with_space_starts_empty(self):
        self.assertEqual(self.opened_link(self.open, "whatsapp"), "https://wa.me/27821234567")

    def test_email_on_a_full_room_uses_the_same_message(self):
        link = self.opened_link(self.full, "email")

        body = unquote(link.split("&body=", 1)[1])
        self.assertIn('"Backroom in Mamelodi East" on Rooms4You is full', body)

    def test_email_on_a_room_with_space_is_unchanged(self):
        link = self.opened_link(self.open, "email")

        body = unquote(link.split("&body=", 1)[1])
        self.assertTrue(body.startswith("Hi, I'm interested in your room advert (Garden cottage)"))

    def test_message_hides_phone_numbers_in_old_titles_and_stays_short(self):
        self.full.title = "Big sunny backroom near the taxi rank and the shops call 0821234567 now"
        self.full.save()

        text = parse_qs(urlparse(self.opened_link(self.full, "whatsapp")).query)["text"][0]

        self.assertNotIn("0821234567", text)
        title = re.search(r'"(.*)"', text)
        assert title is not None
        self.assertLessEqual(len(title.group(1)), 60)

    def test_auto_open_keeps_the_email_message(self):
        response = self.client.get(reverse("track_contact", args=[self.full.id, "email"]))
        script = re.search(r"window\.location\.href = \"([^\"]*)\"", response.content.decode())
        assert script is not None

        self.assertNotIn("&amp;", script.group(1))
        self.assertIn("\\u0026body\\u003D", script.group(1))
