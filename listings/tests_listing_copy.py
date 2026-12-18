"""
Rooms: the copy says what the code does.

- Bakkie4You and Guardian4You stay off the public pages while they're on
  hold, and nothing promises listing is free "forever".
- Room types read in sentence case, but the values sent by the Browse
  filter and stored on rooms are unchanged, so search still works.
- Listing and photo messages name the problem and the next step.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from listings.forms import DUPLICATE_LISTING_MESSAGE
from listings.models import Profile, Room
from listings.views.room_image_views import photo_count

PASSWORD = "Blue7Taxi!Rain"


def make_landlord(email="nomsa@example.com"):
    landlord = User.objects.create_user(email, email, PASSWORD, first_name="Nomsa")
    Profile.objects.filter(user=landlord).update(
        role="landlord", phone_number="0821234567", is_phone_verified=True, is_email_verified=True,
    )
    return landlord


def make_room(owner, **extra):
    fields = {
        "title": "Neat room near the station", "description": "Clean room.", "price": 1600,
        "location": "Mabopane, Pretoria", "suburb": "Mabopane", "town": "Mabopane", "city": "Pretoria",
        "full_address": "12 Example Street", "postal_code": "0190", "room_type": "Single Room",
        "contact_phone": "+27821234567",
    }
    fields.update(extra)
    return Room.objects.create(owner=owner, **fields)


class PublicPagesTests(TestCase):
    def test_on_hold_products_are_not_on_services_or_about(self):
        for name in ("services", "about"):
            body = self.client.get(reverse(name)).content.decode()
            for text in ("Bakkie4You", "Guardian4You",
                         reverse("services:bakkie_home"), reverse("services:guardian_home")):
                self.assertNotIn(text, body, f"{name}: {text}")

    def test_no_page_promises_free_forever(self):
        for name in ("home", "services", "about", "for_agents"):
            body = self.client.get(reverse(name)).content.decode().lower()
            self.assertNotIn("free forever", body, name)

    def test_about_page_drops_the_slogan(self):
        resp = self.client.get(reverse("about"))
        self.assertContains(resp, 'id="mission"')  # the footer links here
        self.assertNotContains(resp, "Connecting Spaces To Faces")


class RoomTypeLabelTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = make_room(make_landlord(), room_type="Student Accommodation")

    def test_filter_shows_sentence_case_but_sends_the_old_value(self):
        resp = self.client.get(reverse("room_list"))
        self.assertContains(resp, 'value="Student Accommodation"')
        self.assertContains(resp, "Student accommodation")
        self.assertNotContains(resp, "Any Type")

    def test_filtering_by_type_still_finds_the_room(self):
        resp = self.client.get(reverse("room_list"), {"type": "Student Accommodation"})
        self.assertContains(resp, self.room.title)

    def test_room_page_shows_the_new_label(self):
        resp = self.client.get(reverse("room_detail", args=[self.room.id]))
        self.assertContains(resp, "Student accommodation")


class ListingFormCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_landlord()
        self.client.force_login(self.landlord)

    def data(self, **extra):
        data = {
            "title": "Neat room near the station", "description": "Clean room with its own entrance.",
            "price": "1600", "suburb": "Mabopane", "town": "Mabopane", "city": "Pretoria",
            "province": "Gauteng", "location": "Mabopane, Pretoria", "full_address": "12 Example Street",
            "postal_code": "0190", "room_type": "Single Room", "contact_phone": "0821234567",
            "contact_whatsapp": "", "total_units": "1", "available_units": "1",
            "availability_status": "now", "is_available": "on",
        }
        data.update(extra)
        return data

    def test_second_copy_of_a_listing_is_explained(self):
        self.client.post(reverse("create_room"), self.data())

        resp = self.client.post(reverse("create_room"), self.data())

        self.assertContains(resp, escape(DUPLICATE_LISTING_MESSAGE))
        self.assertEqual(Room.objects.filter(owner=self.landlord).count(), 1)

    def test_occupied_room_without_a_date_asks_for_one(self):
        resp = self.client.post(reverse("create_room"), self.data(availability_status="from"))

        self.assertContains(resp, "Please choose the date the room becomes available.")

    def test_create_page_uses_plain_labels(self):
        resp = self.client.get(reverse("create_room"))

        self.assertContains(resp, "<title>Advertise your room | Rooms4You</title>", html=True)
        self.assertContains(resp, "Monthly rent (R)")
        self.assertNotContains(resp, "(ZAR)")

    def test_edit_page_title_is_not_printed_in_the_page(self):
        room = make_room(self.landlord)

        body = self.client.get(reverse("edit_room", args=[room.id])).content.decode()

        self.assertEqual(body.count("Edit advert | Rooms4You"), 1)
        self.assertIn("<title>Edit advert | Rooms4You</title>", body)


class RoomPageCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = make_room(make_landlord())
        tenant = User.objects.create_user("lerato@example.com", "lerato@example.com", PASSWORD)
        Profile.objects.filter(user=tenant).update(role="tenant", is_phone_verified=True, is_email_verified=True)
        self.client.force_login(tenant)

    def test_contact_buttons_use_icons_not_emoji(self):
        resp = self.client.get(reverse("room_detail", args=[self.room.id]))

        self.assertContains(resp, "Call landlord")
        self.assertContains(resp, "Email landlord")
        for emoji in ("📞", "📧", "💬", "❤️", "🔗"):
            self.assertNotContains(resp, emoji)
        # (The site-wide safety panel keeps its own icons.)
        self.assertNotContains(resp, "🚩 Send report")

    def test_saving_a_room_confirms_plainly(self):
        resp = self.client.post(reverse("toggle_favorite", args=[self.room.id]), follow=True)

        self.assertContains(resp, "Room saved.")


class PhotoCountTests(TestCase):
    def test_singular_and_plural(self):
        self.assertEqual(photo_count(1), "1 photo")
        self.assertEqual(photo_count(0), "0 photos")
        self.assertEqual(photo_count(3), "3 photos")
