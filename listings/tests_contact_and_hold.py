"""
Two scam defences:

1. No phone numbers, emails or WhatsApp links in a listing's own text:
   the forms refuse them, listings saved before show them hidden, and the
   risk review flags them. Contact goes through the listing's buttons.
2. A listing whose risk score reaches risk.HOLD_AT (85) is held: off the
   site until the safety team approves it, whatever the landlord taps.
"""
from typing import cast

from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core import mail
from django.core.cache import cache
from django.forms import ModelForm
from django.test import RequestFactory, TestCase
from django.urls import reverse

from listings.admin import ProfileAdmin, RoomAdmin, approve_held, relist_on_browse
from listings.contact_text import contact_details_in, hide_contact_details
from listings.models import Profile, Room
from listings.risk import HOLD_AT, assess_rooms
from stays.forms import GuestHouseForm

SCAM_TEXT = (
    "Lovely furnished room. I'm overseas at the moment so viewing not possible, "
    "but you can pay the deposit to secure the room and I will courier the keys to you."
)


def make_landlord(email="landlord@example.com", phone="0821234567"):
    user = User.objects.create_user(email, email, "Blue7Taxi!Rain", first_name="Thandi")
    Profile.objects.filter(user=user).update(role="landlord", phone_number=phone)
    return User.objects.get(pk=user.pk)


def make_room(owner, title="Neat room near the station", **extra):
    data = {
        "owner": owner, "title": title, "description": "Clean room with its own entrance.",
        "location": "Mabopane, Pretoria", "suburb": "Mabopane", "town": "Mabopane", "city": "Pretoria",
        "full_address": "12 Example Street", "postal_code": "0190", "room_type": "Single Room",
        "contact_phone": "0821234567", "price": 1600, "total_units": 1, "available_units": 1,
    }
    data.update(extra)
    return Room.objects.create(**data)


def room_form_data(**extra):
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


class ContactDetectionTests(TestCase):
    def test_finds_numbers_emails_and_links_however_typed(self):
        for text in ("Call 0721234567", "WhatsApp 072 123 4567", "072-123-4567", "(072) 123 4567",
                     "+27 72 123 4567", "27721234567", "O72 123 4567", "0 7 2 1 2 3 4 5 6 7",
                     "+263 77 123 4567", "mail lebo.m@gmail.com", "https://wa.me/27721234567"):
            with self.subTest(text=text):
                self.assertTrue(contact_details_in(text))

    def test_leaves_prices_codes_and_dates_alone(self):
        for text in ("Rent R3500, deposit R3 500", "Postal code 0122", "Available 01/02/2027",
                     "Viewing 08:00-17:00", "2 rooms, 0 deposit", "Block 1234, Ext 5", "R10 000 for 12 months"):
            with self.subTest(text=text):
                self.assertEqual(contact_details_in(text), [])

    def test_hides_each_detail(self):
        self.assertEqual(
            hide_contact_details("Call 072 123 4567 or me@example.co.za."),
            "Call [contact details hidden] or [contact details hidden].",
        )


class ListingFormRefusesContactDetailsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_landlord()
        self.client.force_login(self.landlord)

    def test_new_listing_with_a_number_in_the_description_is_refused(self):
        resp = self.client.post(reverse("create_room"), room_form_data(
            description="Clean room. WhatsApp me on 072 123 4567 to view."))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Please take out &quot;072 123 4567&quot;")
        self.assertFalse(Room.objects.exists())

    def test_email_in_the_title_is_refused(self):
        resp = self.client.post(reverse("create_room"), room_form_data(title="Room, email me at lebo@gmail.com"))
        self.assertContains(resp, "Please take out &quot;lebo@gmail.com&quot;")
        self.assertFalse(Room.objects.exists())

    def test_editing_an_old_listing_must_take_the_number_out(self):
        room = make_room(self.landlord, description="Call 0721234567 for a viewing.")
        resp = self.client.post(reverse("edit_room", args=[room.pk]), room_form_data(
            description="Call 0721234567 for a viewing."))
        self.assertContains(resp, "Please take out")
        self.client.post(reverse("edit_room", args=[room.pk]), room_form_data(description="Viewings on Saturdays."))
        room.refresh_from_db()
        self.assertEqual(room.description, "Viewings on Saturdays.")

    def test_guest_house_text_is_checked_too(self):
        form = GuestHouseForm(data={"name": "Jacaranda", "description": "Call 012 345 6789",
                                    "house_rules": "No smoking, wa.me/27721234567"})
        form.is_valid()
        self.assertIn("description", form.errors)
        self.assertIn("house_rules", form.errors)
        self.assertNotIn("name", form.errors)


class OldListingsWithNumbersTests(TestCase):
    def setUp(self):
        cache.clear()
        # The landlord's real contact number (082 123 4567) is on the page
        # on purpose; the one typed into the text is a different number.
        self.room = make_room(make_landlord(), title="Room to rent 0765550199",
                              description="Neat room. WhatsApp 076 555 0199 or mail me@example.co.za.")

    def test_the_room_page_and_card_hide_them(self):
        page = self.client.get(reverse("room_detail", args=[self.room.pk])).content.decode()
        self.assertNotIn("555 0199", page)
        self.assertNotIn("0765550199", page)
        self.assertNotIn("me@example.co.za", page)
        self.assertIn("[contact details hidden]", page)
        browse = self.client.get(reverse("room_list")).content.decode()
        self.assertNotIn("0765550199", browse)

    def test_the_risk_review_flags_them(self):
        assess_rooms([self.room])
        self.room.refresh_from_db()
        self.assertIn("contact_in_text", [f["code"] for f in self.room.risk_flags])


class ScamScenario:
    """A scam pattern that scores 100: scam phrases (35), wording copied
    from another account (35), a contact number another account uses (30)
    and no photos (5)."""

    def setUp(self):
        cache.clear()
        self.other = make_landlord("first@example.com", phone="0731112222")
        make_room(self.other, title="Furnished room in Pretoria", description=SCAM_TEXT, contact_phone="0731112222")
        self.landlord = make_landlord("second@example.com", phone="0731112222")
        self.client.force_login(self.landlord)
        mail.outbox.clear()

    def post_scam_listing(self):
        # Run the after-commit work (the "room is live" email) too.
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("create_room"), room_form_data(
                title="Furnished room in Soshanguve", description=SCAM_TEXT, contact_phone="0731112222"), follow=True)


class HoldForReviewTests(ScamScenario, TestCase):

    def test_a_very_high_risk_listing_is_held_instead_of_going_live(self):
        resp = self.post_scam_listing()
        room = Room.objects.get(owner=self.landlord)
        self.assertGreaterEqual(room.risk_score, HOLD_AT)
        self.assertTrue(room.held_for_review)
        self.assertFalse(room.is_available)
        self.assertContains(resp, "we&#x27;re checking yours now")
        self.assertNotContains(resp, "Your room is live")
        self.assertNotIn("Your room is now live on Rooms4You", [m.subject for m in mail.outbox])

        cache.clear()
        self.assertNotIn(room.pk, [r.pk for r in self.client.get(reverse("room_list")).context["rooms"]])
        self.assertEqual(self.client.get(reverse("room_detail", args=[room.pk])).status_code, 404)

    def test_landlord_sees_it_waiting_and_cannot_publish_it_themselves(self):
        self.post_scam_listing()
        room = Room.objects.get(owner=self.landlord)

        page = self.client.get(reverse("landlord_rooms"))
        self.assertContains(page, "Waiting for our review")
        self.assertNotContains(page, reverse("toggle_room_vacancy", args=[room.pk]))

        self.client.post(reverse("toggle_room_vacancy", args=[room.pk]))
        self.client.post(reverse("confirm_room_availability", args=[room.pk]))
        room.refresh_from_db()
        room.confirm_availability()
        room.is_available = True  # what the edit form's checkbox does
        room.save()
        room.refresh_from_db()
        self.assertTrue(room.held_for_review)
        self.assertFalse(room.is_available)

    def test_relist_skips_held_and_approve_publishes_and_emails(self):
        self.post_scam_listing()
        room = Room.objects.get(owner=self.landlord)
        staff = User.objects.create_superuser("staff@example.com", "staff@example.com", "x")
        request = RequestFactory().post("/")
        request.user = staff
        request.session = {}
        request._messages = FallbackStorage(request)
        admin = RoomAdmin(Room, AdminSite())

        relist_on_browse(admin, request, Room.objects.filter(pk=room.pk))
        room.refresh_from_db()
        self.assertTrue(room.held_for_review)

        mail.outbox.clear()  # the fraud-report email the scam text triggered
        approve_held(admin, request, Room.objects.filter(pk=room.pk))
        room.refresh_from_db()
        self.assertFalse(room.held_for_review)
        self.assertTrue(room.is_available)
        self.assertIsNotNone(room.risk_reviewed_at)
        self.assertEqual([m.subject for m in mail.outbox], ["Your room is now live on Rooms4You"])

        # The same warning signs don't hold it again.
        assess_rooms([room])
        room.refresh_from_db()
        self.assertFalse(room.held_for_review)
        self.assertTrue(room.is_available)

    def test_an_ordinary_listing_goes_live(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("create_room"), room_form_data(contact_phone="0829998888"))
        room = Room.objects.get(owner=self.landlord)
        self.assertFalse(room.held_for_review)
        self.assertTrue(room.is_available)
        self.assertEqual([m.subject for m in mail.outbox], ["Your room is now live on Rooms4You"])


class VerifyingReleasesHeldListingsTests(ScamScenario, TestCase):
    """Marking a landlord Verified in admin approves their held listings:
    the verification check is the review."""

    def admin_save(self, profile, changed):
        staff = User.objects.create_superuser("staff2@example.com", "staff2@example.com", "x")
        request = RequestFactory().post("/")
        request.user = staff
        request.session = {}
        request._messages = FallbackStorage(request)
        # save_model only reads form.changed_data.
        form = cast(ModelForm, type("Form", (), {"changed_data": changed})())
        ProfileAdmin(Profile, AdminSite()).save_model(request, profile, form, change=True)

    def test_ticking_verified_publishes_held_listings_and_emails(self):
        self.post_scam_listing()
        room = Room.objects.get(owner=self.landlord)
        self.assertTrue(room.held_for_review)
        mail.outbox.clear()

        profile = Profile.objects.get(user=self.landlord)
        profile.is_verified_landlord = True
        self.admin_save(profile, ["is_verified_landlord"])

        room.refresh_from_db()
        self.assertFalse(room.held_for_review)
        self.assertTrue(room.is_available)
        self.assertIsNotNone(room.risk_reviewed_at)
        self.assertEqual([m.subject for m in mail.outbox], ["Your room is now live on Rooms4You"])

    def test_other_profile_edits_leave_held_listings_alone(self):
        self.post_scam_listing()
        profile = Profile.objects.get(user=self.landlord)
        profile.is_verified_landlord = True  # already ticked before; this save changes something else
        self.admin_save(profile, ["phone_number"])
        self.assertTrue(Room.objects.get(owner=self.landlord).held_for_review)
