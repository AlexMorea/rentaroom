"""Property management (with our licensed partner): hidden until
MANAGEMENT_ENABLED is on, then a page, a request form, a "Managed" badge
and wording that no longer says we never collect rent or deposits."""
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from listings.models import ManagementRequest
from listings.tests_onboarding_fixes import make_landlord, make_room

PAGE = "property_management"
PARTNER = "Kyalami Property Group"


def form_data(**extra):
    data = {
        "name": "Thandi Mokoena",
        "phone": "082 123 4567",
        "email": "thandi@example.com",
        "area": "Mamelodi East",
        "properties": "1",
        "rooms": "6",
        "rent_collection": "cash",
        "best_time": "Weekdays after 5pm",
        "message": "Two tenants are behind on rent.",
        "consent": "on",
        "website": "",
    }
    data.update(extra)
    return data


def make_staff():
    return User.objects.create_user("staff@example.com", "staff@example.com", "Blue7Taxi!Rain", is_staff=True)


@override_settings(MANAGEMENT_ENABLED=False, MANAGEMENT_PARTNER_NAME=PARTNER)
class ManagementSwitchedOffTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_page_and_form_are_hidden_from_the_public(self):
        self.assertEqual(self.client.get(reverse(PAGE)).status_code, 404)
        self.assertEqual(self.client.post(reverse(PAGE), form_data()).status_code, 404)
        self.assertEqual(ManagementRequest.objects.count(), 0)

    def test_hidden_from_signed_in_landlords_too(self):
        self.client.force_login(make_landlord())
        self.assertEqual(self.client.get(reverse(PAGE)).status_code, 404)

    def test_staff_can_preview_it(self):
        self.client.force_login(make_staff())
        resp = self.client.get(reverse(PAGE))

        self.assertContains(resp, "Preview: only staff can see this page.")
        self.assertContains(resp, PARTNER)

    def test_no_links_badge_or_sitemap_entry(self):
        room = make_room(make_landlord(), is_managed=True)

        self.assertNotContains(self.client.get(reverse("home")), reverse(PAGE))
        self.assertNotContains(self.client.get(reverse("sitemap")), reverse(PAGE))
        detail = self.client.get(reverse("room_detail", args=[room.pk]))
        self.assertNotContains(detail, "Managed by Rooms4You")
        self.assertNotContains(self.client.get(reverse("room_list")), "vbadge--managed")

    def test_site_still_says_we_never_collect_rent_or_deposits(self):
        self.assertContains(self.client.get(reverse("pricing_refunds")), "we never collect rent or deposits")
        self.assertContains(self.client.get(reverse("services")), "never collect deposits")
        self.assertContains(self.client.get(reverse("trust:home")), "Rooms4You never collects deposits.")
        self.assertNotContains(self.client.get(reverse("about")), "property management")


@override_settings(
    MANAGEMENT_ENABLED=True,
    MANAGEMENT_PARTNER_NAME=PARTNER,
    MANAGEMENT_PARTNER_PPRA_NUMBER="",
    MANAGEMENT_PARTNER_FFC_NUMBER="",
    MANAGEMENT_MONTHLY_FEE="",
    MANAGEMENT_LEADS_EMAIL="leads@example.com",
)
class ManagementSwitchedOnTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_page_is_public_without_the_preview_note(self):
        resp = self.client.get(reverse(PAGE))

        self.assertContains(resp, "We manage your rooms")
        self.assertContains(resp, f"{PARTNER}'s trust account")
        self.assertContains(resp, "We give you the price on the call")
        self.assertNotContains(resp, "Preview: only staff")
        self.assertNotContains(resp, "Still to add before it goes live")

    def test_staff_see_what_is_still_missing(self):
        self.client.force_login(make_staff())
        resp = self.client.get(reverse(PAGE))

        self.assertContains(resp, "Still to add before it goes live")
        self.assertContains(resp, "MANAGEMENT_PARTNER_PPRA_NUMBER")

    @override_settings(MANAGEMENT_MONTHLY_FEE="250", MANAGEMENT_PARTNER_PPRA_NUMBER="202312345",
                       MANAGEMENT_PARTNER_FFC_NUMBER="202312345678")
    def test_fee_and_registration_numbers_show_once_filled_in(self):
        resp = self.client.get(reverse(PAGE))

        self.assertContains(resp, "<strong>R250</strong> a month for each property", html=False)
        self.assertContains(resp, "PPRA registration: 202312345")
        self.assertContains(resp, "Fidelity Fund certificate: 202312345678")

    def test_request_is_saved_and_the_team_is_emailed(self):
        resp = self.client.post(reverse(PAGE), form_data(), follow=True)

        self.assertContains(resp, "we&#x27;ll call you")
        req = ManagementRequest.objects.get()
        self.assertEqual(req.phone, "+27821234567")
        self.assertEqual((req.rooms, req.rent_collection, req.status), (6, "cash", "new"))
        self.assertTrue(req.consent)
        self.assertIsNone(req.user)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["leads@example.com"])
        self.assertIn("Thandi Mokoena, Mamelodi East (6 rooms)", mail.outbox[0].subject)
        self.assertIn("Tenants pay now: Tenants pay me in cash", mail.outbox[0].body)

    def test_consent_and_a_valid_number_are_required(self):
        resp = self.client.post(reverse(PAGE), form_data(consent="", phone="123"))

        self.assertContains(resp, "Please tick this so we can call you about it.")
        self.assertContains(resp, "Please check the highlighted fields.")
        self.assertEqual(ManagementRequest.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_honeypot_saves_nothing(self):
        self.client.post(reverse(PAGE), form_data(website="http://spam.example"))

        self.assertEqual(ManagementRequest.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_asking_again_updates_the_open_request(self):
        self.client.post(reverse(PAGE), form_data())
        self.client.post(reverse(PAGE), form_data(phone="+27821234567", rooms="8"))

        req = ManagementRequest.objects.get()
        self.assertEqual(req.rooms, 8)
        self.assertIn("updated", mail.outbox[1].subject)

    def test_a_called_request_is_not_merged(self):
        self.client.post(reverse(PAGE), form_data())
        ManagementRequest.objects.update(status="talking")
        self.client.post(reverse(PAGE), form_data())

        self.assertEqual(ManagementRequest.objects.count(), 2)

    def test_signed_in_landlord_is_prefilled_and_linked(self):
        landlord = make_landlord()
        self.client.force_login(landlord)

        resp = self.client.get(reverse(PAGE))
        self.assertContains(resp, 'value="+27821234567"')
        self.assertContains(resp, 'value="landlord@example.com"')

        self.client.post(reverse(PAGE), form_data())
        self.assertEqual(ManagementRequest.objects.get().user, landlord)

    def test_too_many_requests_from_one_network(self):
        for i in range(5):
            self.client.post(reverse(PAGE), form_data(phone=f"08212345{60 + i}"))
        resp = self.client.post(reverse(PAGE), form_data(phone="0821234599"))

        self.assertContains(resp, "Too many requests from this network.")
        self.assertEqual(ManagementRequest.objects.count(), 5)

    def test_managed_badge_on_card_and_room_page(self):
        landlord = make_landlord()
        managed = make_room(landlord, is_managed=True)
        make_room(landlord, title="Other room", price=1600)

        detail = self.client.get(reverse("room_detail", args=[managed.pk]))
        self.assertContains(detail, "Managed by Rooms4You.")
        self.assertContains(detail, f"Pay rent and deposits only into {PARTNER}")
        browse = self.client.get(reverse("room_list"))
        self.assertContains(browse, "vbadge--managed", count=1)

    def test_links_and_sitemap(self):
        self.assertContains(self.client.get(reverse("home")), reverse(PAGE))
        self.assertContains(self.client.get(reverse("services")), "Property management for landlords")
        self.assertContains(self.client.get(reverse("sitemap")), reverse(PAGE))

        self.client.force_login(make_landlord())
        self.assertContains(self.client.get(reverse("dashboard")), "Want us to manage your rooms?")

    def test_wording_no_longer_says_we_never_collect_rent(self):
        pricing = self.client.get(reverse("pricing_refunds"))
        self.assertNotContains(pricing, "we never collect rent or deposits")
        self.assertContains(pricing, f"{PARTNER}'s trust account")

        services = self.client.get(reverse("services"))
        self.assertNotContains(services, "never collect deposits")
        self.assertNotContains(services, "not an agency")

        safety = self.client.get(reverse("trust:home"))
        self.assertNotContains(safety, "Rooms4You never collects deposits.")
        self.assertContains(safety, "Never pay into a personal account.")

        about = self.client.get(reverse("about"))
        self.assertNotContains(about, "collect rent or hold deposits")
        self.assertContains(about, "property management")


class ManagementAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss@example.com", "boss@example.com", "Blue7Taxi!Rain")
        self.client.force_login(self.admin)
        self.req = ManagementRequest.objects.create(
            name="Thandi", phone="+27821234567", area="Mamelodi", rooms=4, rent_collection="cash", consent=True,
        )

    def test_list_shows_call_and_whatsapp_links(self):
        resp = self.client.get(reverse("admin:listings_managementrequest_changelist"))

        self.assertContains(resp, 'href="tel:+27821234567"')
        self.assertContains(resp, 'href="https://wa.me/27821234567"')

    def test_moving_on_from_new_records_the_call(self):
        url = reverse("admin:listings_managementrequest_change", args=[self.req.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        self.client.post(url, {
            "name": "Thandi", "phone": "+27821234567", "email": "", "best_time": "",
            "area": "Mamelodi", "properties": "1", "rooms": "4", "rent_collection": "cash", "message": "",
            "status": "talking", "staff_notes": "Wants a visit next week.",
        })
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "talking")
        self.assertIsNotNone(self.req.last_called_at)

    def test_mark_adverts_as_managed(self):
        room = make_room(make_landlord())
        self.client.post(reverse("admin:listings_room_changelist"), {
            "action": "mark_managed", "_selected_action": [room.pk],
        })
        room.refresh_from_db()
        self.assertTrue(room.is_managed)


class ManagementFooterTests(TestCase):
    """The footer is on every page, so its deposit promise must follow the switch."""

    @override_settings(MANAGEMENT_ENABLED=False)
    def test_off_keeps_we_never_take_deposits(self):
        resp = self.client.get(reverse("about"))
        self.assertContains(resp, "We never take deposits.")
        self.assertNotContains(resp, reverse(PAGE))

    @override_settings(MANAGEMENT_ENABLED=True, MANAGEMENT_PARTNER_NAME=PARTNER)
    def test_on_points_to_the_trust_account(self):
        resp = self.client.get(reverse("about"))
        self.assertNotContains(resp, "We never take deposits.")
        self.assertContains(resp, "Never pay into a personal account.")
        self.assertContains(resp, reverse(PAGE))
