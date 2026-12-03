"""
Guest houses: the copy says what the code does.

- The booking form names the field that needs fixing, and dates the
  wrong way round get one clear error (not a second, bogus minimum-stay
  one).
- Nothing promises a notification we don't send.
- A host who saves a hidden listing isn't told it's live.
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from listings.models import Profile
from stays.forms import BookingForm
from stays.models import Booking, GuestHouse
from stays.views import _photos

PASSWORD = "Blue7Taxi!Rain"

HOUSE = {
    "name": "Sunrise B&B", "description": "Two clean rooms.", "price_per_night": 500, "max_guests": 2,
    "min_nights": 2, "suburb": "Block H", "town": "Soshanguve", "city": "Pretoria", "province": "Gauteng",
    "location": "Soshanguve, Pretoria", "full_address": "1 Main Road", "postal_code": "0152",
    "check_in_time": "14:00", "check_out_time": "10:00", "contact_phone": "0712345678",
}


def make_user(email, role="tenant"):
    user = User.objects.create_user(email, email, PASSWORD, first_name="Lerato")
    Profile.objects.filter(user=user).update(role=role, is_phone_verified=True, is_email_verified=True)
    return user


def make_house(host, **extra):
    return GuestHouse.objects.create(host=host, **{**HOUSE, **extra})


class BrowseAndDetailTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_list_reads_in_sentence_case(self):
        resp = self.client.get(reverse("stays:guesthouse_list"))

        self.assertContains(resp, "<title>Guest houses and B&amp;Bs | Rooms4You</title>", html=True)
        self.assertContains(resp, "No guest houses here yet.")
        self.assertNotContains(resp, "BnB")

    def test_visitor_can_log_in_or_sign_up_to_request_dates(self):
        house = make_house(make_user("host@example.com", "landlord"), has_wifi=True)

        resp = self.client.get(reverse("stays:guesthouse_detail", args=[house.id]))

        self.assertContains(resp, "Log in or create a free account to request dates.")
        self.assertContains(resp, f'href="{reverse("register")}?next=')
        self.assertContains(resp, "Wi-Fi")
        self.assertNotContains(resp, "📶")


class BookingFormTests(TestCase):
    def setUp(self):
        self.house = make_house(make_user("host@example.com", "landlord"))
        self.day = timezone.localdate() + timedelta(days=5)

    def errors(self, data):
        form = BookingForm(data, guesthouse=self.house)
        form.is_valid()
        return [e for errors in form.errors.values() for e in errors]

    def test_missing_dates_name_the_field(self):
        errors = self.errors({"num_guests": 1})

        self.assertIn("Please choose a check-in date.", errors)
        self.assertIn("Please choose a check-out date.", errors)
        self.assertNotIn("This field is required.", errors)

    def test_dates_the_wrong_way_round_get_one_error(self):
        errors = self.errors({"check_in": self.day, "check_out": self.day - timedelta(days=1), "num_guests": 1})

        self.assertEqual(errors, ["Check-out must be after check-in."])

    def test_short_stay_states_the_minimum(self):
        errors = self.errors({"check_in": self.day, "check_out": self.day + timedelta(days=1), "num_guests": 1})

        self.assertEqual(errors, ["This place has a minimum stay of 2 nights."])


class BookingFlowCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.house = make_house(make_user("host@example.com", "landlord"))
        self.guest = make_user("guest@example.com")
        self.client.force_login(self.guest)

    def test_request_sent_promises_no_notification(self):
        day = timezone.localdate() + timedelta(days=5)

        resp = self.client.post(
            reverse("stays:request_booking", args=[self.house.id]),
            {"check_in": day, "check_out": day + timedelta(days=2), "num_guests": 1},
            follow=True,
        )

        self.assertContains(resp, "Request sent.")
        self.assertNotContains(resp, "notified")
        self.assertContains(resp, "Waiting for the host's reply")

    def test_booking_dates_read_day_month_year(self):
        day = timezone.localdate() + timedelta(days=5)
        Booking.objects.create(guesthouse=self.house, guest=self.guest, check_in=day,
                               check_out=day + timedelta(days=2), num_guests=1)

        resp = self.client.get(reverse("stays:my_bookings"))

        self.assertContains(resp, f'{day.day} {day.strftime("%b")} – ')


class CreateListingCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(make_user("host@example.com", "landlord"))

    def test_visible_listing_is_live(self):
        resp = self.client.post(reverse("stays:create_guesthouse"), {**HOUSE, "is_active": "on"}, follow=True)

        self.assertContains(resp, "Your listing is live.")

    def test_hidden_listing_is_not_called_live(self):
        resp = self.client.post(reverse("stays:create_guesthouse"), HOUSE, follow=True)

        self.assertContains(resp, "Listing saved but hidden.")
        self.assertNotContains(resp, "Your listing is live.")


class PhotoCountTests(TestCase):
    def test_singular_and_plural(self):
        self.assertEqual(_photos(1), "1 photo")
        self.assertEqual(_photos(4), "4 photos")
