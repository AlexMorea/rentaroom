"""A landlord can advertise a whole house ("Full house", stored as
room_type "House"), and tenants can find it with the Browse filter or
by searching for it."""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from listings.models import Profile, Room
from listings.search import parse_query


def make_landlord():
    user = User.objects.create_user("landlord@example.com", "landlord@example.com", "Blue7Taxi!Rain", first_name="Bernice")
    Profile.objects.filter(user=user).update(role="landlord", phone_number="0821234567")
    return User.objects.get(pk=user.pk)


def advert_form_data(**extra):
    data = {
        "title": "2-bedroom house in Diamond City", "description": "Two bedrooms, kitchen, lounge and a yard.",
        "price": "4500", "suburb": "Mamelodi East", "town": "Mamelodi", "city": "Pretoria",
        "province": "Gauteng", "location": "Mamelodi East, Pretoria", "full_address": "12 Example Street",
        "postal_code": "0122", "room_type": "House", "contact_phone": "0821234567",
        "contact_whatsapp": "", "total_units": "1", "available_units": "1",
        "availability_status": "now", "is_available": "on",
    }
    data.update(extra)
    return data


def make_room(owner, title, room_type):
    return Room.objects.create(
        owner=owner, title=title, description="Clean and safe.", location="Mamelodi East, Pretoria",
        suburb="Mamelodi East", town="Mamelodi", city="Pretoria", full_address="12 Example Street",
        postal_code="0122", room_type=room_type, contact_phone="0821234567", price=1800,
        total_units=1, available_units=1,
    )


class FullHouseAdvertTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_landlord()

    def test_full_house_is_offered_on_the_advert_form(self):
        self.client.force_login(self.landlord)
        body = self.client.get(reverse("create_room")).content.decode()
        self.assertIn('<option value="House">Full house</option>', body)

    def test_landlord_can_advertise_a_full_house(self):
        self.client.force_login(self.landlord)
        resp = self.client.post(reverse("create_room"), advert_form_data())
        self.assertEqual(resp.status_code, 302)
        house = Room.objects.get()
        self.assertEqual(house.room_type, "House")
        self.assertEqual(house.get_room_type_display(), "Full house")

        detail = self.client.get(reverse("room_detail", args=[house.pk]))
        self.assertContains(detail, "Full house")

    def test_card_says_full_house(self):
        make_room(self.landlord, "2-bedroom house in Diamond City", "House")
        body = self.client.get(reverse("room_list")).content.decode()
        self.assertIn('<span class="rc-type">Full house</span>', body)

    def test_browse_filter_finds_houses_only(self):
        make_room(self.landlord, "2-bedroom house in Diamond City", "House")
        make_room(self.landlord, "Single room near the station", "Single Room")
        resp = self.client.get(reverse("room_list"), {"type": "House"})
        self.assertContains(resp, "2-bedroom house in Diamond City")
        self.assertNotContains(resp, "Single room near the station")
        # The filter dropdown keeps "Full house" chosen.
        self.assertContains(resp, '<option value="House" selected>')

    def test_searching_for_a_house_finds_it(self):
        make_room(self.landlord, "Spacious home in Diamond City", "House")
        make_room(self.landlord, "Single room near the station", "Single Room")
        for q in ("full house", "2 bedroom house", "house"):
            with self.subTest(q=q):
                cache.clear()
                resp = self.client.get(reverse("room_list"), {"q": q})
                self.assertContains(resp, "Spacious home in Diamond City")
                self.assertNotContains(resp, "Single room near the station")

    def test_house_phrases_set_the_type(self):
        for q in ("full house mamelodi", "2 bedroom house", "3 bedroomed house", "whole house to rent"):
            with self.subTest(q=q):
                self.assertEqual(parse_query(q).room_type, "House")

    def test_rooms_in_a_house_are_not_treated_as_full_houses(self):
        for q in ("guest house", "room in a house", "commune house mamelodi"):
            with self.subTest(q=q):
                self.assertEqual(parse_query(q).room_type, "")
