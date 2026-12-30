"""
What the site tells people about money must match how it works: no
placement or booking fees, and the only income is optional Boosts and Pro.
"""
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from listings.models import Profile
from stays.availability import confirm_booking
from stays.models import Booking, BookingInvoice, GuestHouse

PAGES = ("home", "about", "services", "pricing_refunds", "for_agents", "terms")


class NoFeeWordingTests(TestCase):
    def test_public_pages_never_mention_success_or_placement_fees(self):
        for name in PAGES:
            resp = self.client.get(reverse(name))
            body = resp.content.decode().lower()
            self.assertNotIn("success fee", body, name)
            self.assertNotIn("placement fee", body, name)

    def test_pricing_explains_how_we_make_money(self):
        resp = self.client.get(reverse("pricing_refunds"))

        self.assertContains(resp, "How Rooms4You makes money")
        self.assertContains(resp, "Tenants never pay, and advertising is free.")

    @override_settings(BOOSTS_ENABLED=False)
    def test_boosts_are_described_as_not_on_sale_yet(self):
        resp = self.client.get(reverse("services"))

        self.assertContains(resp, "On sale from 30 January 2027")


class GuestHouseFeeTests(TestCase):
    def setUp(self):
        host = User.objects.create_user("h@example.com", "h@example.com", "Blue7Taxi!Rain")
        guest = User.objects.create_user("g@example.com", "g@example.com", "Blue7Taxi!Rain")
        Profile.objects.filter(user=host).update(role="landlord")
        self.house = GuestHouse.objects.create(
            host=host, name="Sunrise BnB", description="Nice", price_per_night=500, max_guests=2,
            min_nights=1, suburb="Hatfield", town="Pretoria", city="Pretoria", province="Gauteng",
            location="Hatfield, Pretoria", full_address="1 Main Road", postal_code="0083",
            check_in_time="14:00", check_out_time="10:00", contact_phone="+27821234567",
        )
        start = timezone.localdate() + timedelta(days=5)
        self.booking = Booking.objects.create(
            guesthouse=self.house, guest=guest, check_in=start, check_out=start + timedelta(days=2), num_guests=1,
        )

    @override_settings(STAY_BOOKING_FEE_ENABLED=False)
    def test_confirming_a_booking_raises_no_fee(self):
        ok, _ = confirm_booking(self.booking)

        self.assertTrue(ok)
        self.assertFalse(BookingInvoice.objects.exists())
