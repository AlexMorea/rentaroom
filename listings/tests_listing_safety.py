"""
Scam warning signs on listings (flag only), the admin review queue,
reminders for unverified landlords, and the tenant-facing trust notes.
"""
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import TrustedDevice
from listings.models import Profile, Room
from listings.risk import assess_rooms
from listings.tests_onboarding_fixes import STRONG_PASSWORD, make_room

PLACES = [
    ("Pimville Zone 2", "Soweto", "Gauteng"),
    ("Gugulethu", "Cape Town", "Western Cape"),
    ("Germiston", "Germiston", "Gauteng"),
    ("Randburg", "Randburg", "Gauteng"),
    ("Randfontein", "Randfontein", "Gauteng"),
]


def make_owner(email="owner@example.com", verified=False, phone="+27821234567", **extra):
    user = User.objects.create_user(email, email, STRONG_PASSWORD, first_name="Sipho", last_name="Nkosi")
    Profile.objects.filter(user=user).update(
        role="landlord", phone_number=phone, is_verified_landlord=verified,
        is_email_verified=True, is_phone_verified=True, **extra,
    )
    return User.objects.get(pk=user.pk)


def cottage_batch(owner, minutes_apart=10):
    """The pattern from the live site: one title template, one price,
    five cities, minutes apart."""
    rooms = []
    start = timezone.now() - timedelta(hours=1)
    for i, (suburb, city, province) in enumerate(PLACES):
        room = make_room(
            owner, title=f"{suburb} Cottage For Rent Close To Taxi Rank", price=1800,
            suburb=suburb, town=city, city=city, province=province, location=f"{suburb}, {city}",
            description=f"Cottage in {suburb} close to the taxi rank and shops. Water and lights included. Call now.",
        )
        Room.objects.filter(pk=room.pk).update(created_at=start + timedelta(minutes=i * minutes_apart))
        rooms.append(Room.objects.get(pk=room.pk))
    return rooms


def codes(room):
    room.refresh_from_db()
    return {f["code"] for f in room.risk_flags}


class RiskSignalTests(TestCase):
    def test_the_cottage_batch_is_flagged_high(self):
        rooms = cottage_batch(make_owner())

        assess_rooms()

        for room in rooms:
            self.assertTrue({"burst", "many_cities", "template_titles"} <= codes(room), codes(room))
            self.assertEqual(room.risk_level, "high")

    def test_verified_owner_skips_volume_checks(self):
        rooms = cottage_batch(make_owner(verified=True))

        assess_rooms()

        for room in rooms:
            self.assertFalse(codes(room) & {"burst", "many_cities", "template_titles"})

    def test_same_template_from_several_accounts_is_caught(self):
        for i, (suburb, city, province) in enumerate(PLACES[:3]):
            owner = make_owner(f"o{i}@example.com", phone=f"+2782123456{i}")
            make_room(owner, title=f"{suburb} Cottage For Rent Close To Taxi Rank", price=1800,
                      suburb=suburb, town=city, city=city, province=province, location=suburb,
                      contact_phone=f"+2782123456{i}")

        assess_rooms()

        for room in Room.objects.all():
            self.assertIn("template_titles", codes(room))

    def test_shared_browser_with_another_listing_account(self):
        a = make_owner("a@example.com", phone="+27821111111")
        b = make_owner("b@example.com", phone="+27822222222")
        TrustedDevice.objects.create(user=a, token_hash="same-browser")
        TrustedDevice.objects.create(user=b, token_hash="same-browser")
        room = make_room(a, contact_phone="+27821111111")
        make_room(b, contact_phone="+27822222222")

        assess_rooms()

        self.assertIn("shared_device", codes(room))

    def test_contact_number_used_by_another_account(self):
        make_owner("a@example.com", phone="+27821111111")
        b = make_owner("b@example.com", phone="+27822222222")
        room = make_room(b, contact_phone="082 111 1111")

        assess_rooms()

        self.assertIn("shared_phone", codes(room))

    def test_scam_phrases(self):
        room = make_room(make_owner(), description="Lovely room. Pay deposit to secure, I'm overseas so keys will be couriered.")

        assess_rooms()

        self.assertIn("scam_words", codes(room))

    def test_copied_wording_from_another_account(self):
        text = "Spacious bachelor flat with its own bathroom, kitchenette and secure parking, close to the mall and taxi rank."
        make_room(make_owner("a@example.com", phone="+27821111111"), description=text, contact_phone="+27821111111")
        room = make_room(make_owner("b@example.com", phone="+27822222222"), description=text + " Call today.",
                         contact_phone="+27822222222")

        assess_rooms()

        self.assertIn("copied_listing", codes(room))

    def test_price_far_below_the_area(self):
        owner = make_owner()
        for i in range(5):
            make_room(owner, price=3000, title=f"Room {i}")
        cheap = make_room(owner, price=1000, title="Cheap room")

        assess_rooms()

        self.assertIn("low_price", codes(cheap))

    def test_ordinary_listing_is_clean(self):
        room = make_room(make_owner())
        room.images.create(image="sample")

        assess_rooms()

        room.refresh_from_db()
        self.assertEqual(room.risk_level, "none")

    def test_reviewed_listing_comes_back_only_with_new_signs(self):
        room = make_room(make_owner(), description="Pay deposit to secure the room today please, it is a good room.")
        assess_rooms()
        room.refresh_from_db()
        Room.objects.filter(pk=room.pk).update(risk_reviewed_at=timezone.now(), risk_reviewed_flags=list(codes(room)))

        assess_rooms()
        room.refresh_from_db()
        self.assertIsNotNone(room.risk_reviewed_at)

        Room.objects.filter(pk=room.pk).update(contact_phone="+27829999999")
        make_owner("other@example.com", phone="+27829999999")
        assess_rooms()
        room.refresh_from_db()
        self.assertIsNone(room.risk_reviewed_at)


class FlagCommandTests(TestCase):
    def test_emails_the_safety_team_once(self):
        cottage_batch(make_owner())

        call_command("flag_risky_listings", "--force", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("flagged for review", mail.outbox[0].subject)
        self.assertEqual(Room.objects.filter(risk_alerted_at__isnull=False).count(), 5)

        call_command("flag_risky_listings", "--force", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    def test_only_very_high_scores_are_held(self):
        # Burst + many cities + same title pattern + no photos = 90 each.
        cottage_batch(make_owner())
        # A scam phrase and no photos = 40: flagged for review, still live.
        quiet = make_room(
            make_owner("quiet@example.com", phone="+27820000001"),
            title="Backroom in Mamelodi East", description="Neat backroom. Pay the deposit to secure it.",
        )

        call_command("flag_risky_listings", "--force", stdout=StringIO())

        self.assertEqual(Room.objects.filter(held_for_review=True, is_available=False).count(), 5)
        quiet.refresh_from_db()
        self.assertFalse(quiet.held_for_review)
        self.assertTrue(quiet.is_available)
        email = mail.outbox[0]
        html = email.alternatives[0][0] if getattr(email, "alternatives", None) else email.body
        self.assertIn("off the site until you approve it", html)


class AdminQueueTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser("admin@example.com", "admin@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)
        self.rooms = cottage_batch(make_owner())
        assess_rooms()

    def test_queue_lists_flagged_listings(self):
        resp = self.client.get(reverse("admin:listings_room_changelist") + "?needs_review=yes")

        self.assertContains(resp, "High (")
        self.assertContains(resp, "Gugulethu Cottage For Rent")

    def test_change_page_explains_why(self):
        resp = self.client.get(reverse("admin:listings_room_change", args=[self.rooms[0].pk]))

        self.assertContains(resp, "Listings in many cities")
        self.assertContains(resp, "Same title pattern and price")

    def test_mark_reviewed_takes_it_out_of_the_queue(self):
        self.client.post(reverse("admin:listings_room_changelist"), {
            "action": "mark_risk_reviewed", "_selected_action": [r.pk for r in self.rooms],
        })

        resp = self.client.get(reverse("admin:listings_room_changelist") + "?needs_review=yes")
        self.assertNotContains(resp, "Gugulethu Cottage For Rent")

    def test_shared_browser_shows_on_profiles(self):
        a, b = make_owner("a@example.com", phone="+27821111111"), make_owner("b@example.com", phone="+27822222222")
        TrustedDevice.objects.create(user=a, token_hash="same")
        TrustedDevice.objects.create(user=b, token_hash="same")

        resp = self.client.get(reverse("admin:listings_profile_changelist") + "?shared_device=yes")

        self.assertContains(resp, "a@example.com")
        self.assertContains(resp, "1 other account(s)")


class VerificationReminderTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = make_owner()
        room = make_room(self.owner)
        Room.objects.filter(pk=room.pk).update(created_at=timezone.now() - timedelta(days=2))

    def run_command(self):
        call_command("remind_unverified_landlords", "--force", stdout=StringIO())

    def test_unverified_landlord_gets_a_reminder_with_whatsapp_link(self):
        self.run_command()

        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].alternatives[0][0] if mail.outbox[0].alternatives else mail.outbox[0].body
        self.assertIn("wa.me/", body)
        self.assertIn("boost in search", body)
        self.assertEqual(Profile.objects.get(user=self.owner).verification_reminders_sent, 1)

    def test_not_again_the_same_day(self):
        self.run_command()
        self.run_command()

        self.assertEqual(len(mail.outbox), 1)

    def test_next_reminder_after_the_gap(self):
        self.run_command()
        Profile.objects.filter(user=self.owner).update(last_verification_reminder_at=timezone.now() - timedelta(days=3))

        self.run_command()

        self.assertEqual(len(mail.outbox), 2)

    def test_verified_landlord_is_left_alone(self):
        Profile.objects.filter(user=self.owner).update(is_verified_landlord=True)

        self.run_command()

        self.assertEqual(len(mail.outbox), 0)


class VerifiedRankingTests(TestCase):
    def test_verified_listing_scores_higher_than_an_equal_unverified_one(self):
        verified = make_room(make_owner("v@example.com", verified=True, phone="+27821111111"))
        plain = make_room(make_owner("p@example.com", phone="+27822222222"))

        call_command("compute_scores", "--force", stdout=StringIO())

        verified.refresh_from_db()
        plain.refresh_from_db()
        self.assertGreater(verified.score, plain.score)


class TenantTrustNoteTests(TestCase):
    def test_unverified_listing_shows_a_gentle_caution(self):
        room = make_room(make_owner())

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, "Not verified yet.")
        self.assertContains(resp, "never pay a deposit or any fee")

    def test_verified_listing_shows_reassurance(self):
        room = make_room(make_owner(verified=True))

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, "Verified landlord.")
        self.assertNotContains(resp, "Not verified yet.")

    def test_browse_can_show_verified_only(self):
        cache.clear()
        make_room(make_owner("v@example.com", verified=True, phone="+27821111111"), title="Checked room")
        make_room(make_owner("p@example.com", phone="+27822222222"), title="Unchecked room")

        resp = self.client.get(reverse("room_list") + "?verified=1")

        self.assertContains(resp, "Checked room")
        self.assertNotContains(resp, "Unchecked room")
        self.assertContains(resp, "landlords, and never pay a deposit before")

    def test_dashboard_asks_unverified_landlords_to_get_verified(self):
        owner = make_owner()
        make_room(owner)
        self.client.force_login(owner)

        resp = self.client.get(reverse("dashboard"))

        self.assertContains(resp, "verified yet")
        self.assertContains(resp, "Send my details on WhatsApp")
