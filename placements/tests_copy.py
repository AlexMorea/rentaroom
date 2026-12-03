"""
Enquiries: the copy says what the code does, in words people use.

- Landlords and tenants see "enquiries", not the internal word "placement".
- The tenant's progress list shows status labels ("Viewing scheduled"),
  not stored codes run through |title ("Viewing_Scheduled").
- Nothing promises listing is free "forever".
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from listings.models import Profile, Room
from placements.models import Placement, PlacementStatusHistory

PASSWORD = "Blue7Taxi!Rain"


def make_user(email, role):
    user = User.objects.create_user(email, email, PASSWORD, first_name="Thandi")
    Profile.objects.filter(user=user).update(role=role, is_phone_verified=True, is_email_verified=True)
    return user


class EnquiryCopyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_user("landlord@example.com", "landlord")
        self.tenant = make_user("tenant@example.com", "tenant")
        room = Room.objects.create(
            owner=self.landlord, title="Room near the taxi rank", description="Clean room.", price=1500,
            location="Atteridgeville, Pretoria", suburb="Atteridgeville", town="Atteridgeville",
            city="Pretoria", full_address="3 Example Street", postal_code="0008", room_type="Single Room",
            contact_phone="0821234567",
        )
        self.placement = Placement.objects.create(tenant=self.tenant, landlord=self.landlord, room=room)
        self.placement.status = Placement.STATUS_VIEWING_SCHEDULED
        self.placement.save()

    def test_landlord_page_talks_about_enquiries(self):
        self.client.force_login(self.landlord)

        resp = self.client.get(reverse("placements:landlord_dashboard"))

        self.assertContains(resp, "<title>Tenant enquiries | Rooms4You</title>", html=True)
        self.assertContains(resp, "Update enquiry")
        self.assertNotContains(resp, "Placement")
        self.assertNotContains(resp, "forever")

    def test_tenant_progress_shows_labels_not_codes(self):
        self.client.force_login(self.tenant)

        resp = self.client.get(reverse("placements:tenant_dashboard"))

        self.assertContains(resp, "<title>My enquiries | Rooms4You</title>", html=True)
        self.assertContains(resp, '<p class="pl-timeline-title">Viewing scheduled</p>', html=True)
        self.assertNotContains(resp, "Viewing_Scheduled")
        self.assertNotContains(resp, "Placement")

    def test_unknown_status_code_falls_back_to_the_code(self):
        entry = PlacementStatusHistory(placement=self.placement, to_status="legacy_status")

        self.assertEqual(entry.to_status_label, "legacy_status")

    def test_update_message_says_enquiry(self):
        self.client.force_login(self.landlord)

        resp = self.client.post(
            reverse("placements:update_placement", args=[self.placement.id]),
            {"status": Placement.STATUS_VIEWING_COMPLETED},
            follow=True,
        )

        self.assertContains(resp, "Enquiry updated.")
