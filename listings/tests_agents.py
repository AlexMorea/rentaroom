"""
Agents and agencies: they sign up (or switch) to a landlord account with
Profile.lister_type set, list rooms like any landlord, and are labelled as
an agent or agency wherever tenants see them.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts.models import Membership
from listings.forms import GoogleCompleteProfileForm
from listings.models import Profile
from listings.tests_onboarding_fixes import STRONG_PASSWORD, make_room, signup_data


def lister_signup(role, **extra):
    data = signup_data(
        role=role, persona="", email=f"{role}@example.com",
        home_address="Office 4, 12 Church Street, Pretoria", postal_code="0002",
    )
    data.update(extra)
    return data


def make_lister(lister_type="agency", email="agency@example.com", **profile):
    user = User.objects.create_user(email, email, STRONG_PASSWORD, first_name="Lerato", last_name="Dube")
    Profile.objects.filter(user=user).update(
        role="landlord", lister_type=lister_type, phone_number="+27821234567",
        is_email_verified=True, is_phone_verified=True, **profile,
    )
    return User.objects.get(pk=user.pk)


class AgentSignupTests(TestCase):
    def setUp(self):
        cache.clear()  # signups are rate-limited per network

    def test_agency_signs_up_for_a_landlord_account(self):
        resp = self.client.post(reverse("register"), lister_signup(
            "agency", business_name="  Sunrise   Rentals ", ppra_number=" ffc 2024 123456 ",
        ))

        self.assertRedirects(resp, reverse("verify_account"), fetch_redirect_response=False)
        profile = Profile.objects.get(user__email="agency@example.com")
        self.assertEqual(profile.role, "landlord")
        self.assertEqual(profile.lister_type, "agency")
        self.assertEqual(profile.business_name, "Sunrise Rentals")
        self.assertEqual(profile.ppra_number, "FFC 2024 123456")
        self.assertTrue(Membership.objects.filter(user=profile.user).exists())

    def test_agency_needs_a_name(self):
        resp = self.client.post(reverse("register"), lister_signup("agency"))

        self.assertContains(resp, "Please enter your agency&#x27;s name.")
        self.assertFalse(User.objects.filter(email="agency@example.com").exists())

    def test_agent_name_and_ppra_are_optional(self):
        self.client.post(reverse("register"), lister_signup("agent"))

        profile = Profile.objects.get(user__email="agent@example.com")
        self.assertEqual((profile.role, profile.lister_type), ("landlord", "agent"))
        self.assertEqual(profile.ppra_number, "")

    def test_mistyped_ppra_number_is_rejected(self):
        resp = self.client.post(reverse("register"), lister_signup("agent", ppra_number="call me!"))

        self.assertContains(resp, "doesn&#x27;t look like a PPRA or FFC number")
        self.assertFalse(User.objects.filter(email="agent@example.com").exists())

    def test_agent_still_needs_an_address_to_verify(self):
        resp = self.client.post(reverse("register"), lister_signup("agent", home_address=""))

        self.assertContains(resp, "Please enter your business address.")

    def test_private_landlord_keeps_no_agency_details(self):
        self.client.post(reverse("register"), lister_signup(
            "landlord", business_name="Should not stick", ppra_number="123456",
        ))

        profile = Profile.objects.get(user__email="landlord@example.com")
        self.assertEqual((profile.role, profile.lister_type), ("landlord", "private"))
        self.assertEqual((profile.business_name, profile.ppra_number), ("", ""))

    def test_agency_link_preselects_the_role(self):
        resp = self.client.get(reverse("register") + "?role=agency")

        self.assertContains(resp, '<option value="agency" selected>Agency</option>', html=True)
        self.assertEqual(self.client.session["signup_role_hint"], "agency")
        self.assertContains(resp, 'data-role="agency"')

    def test_google_signup_can_be_an_agent(self):
        user = User.objects.create_user("g@example.com", "g@example.com")
        form = GoogleCompleteProfileForm(data={
            "role": "agent", "country_code": "+27", "phone_number": "082 123 4567",
            "home_address": "Office 4, 12 Church Street, Pretoria", "postal_code": "0002",
            "business_name": "Sunrise Rentals", "terms_accepted": "on",
        })

        self.assertTrue(form.is_valid(), form.errors)
        form.apply_to(user)

        profile = Profile.objects.get(user=user)
        self.assertEqual((profile.role, profile.lister_type, profile.business_name), ("landlord", "agent", "Sunrise Rentals"))


class BecomeAgentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)
        Profile.objects.filter(user=self.user).update(role="tenant", is_email_verified=True, is_phone_verified=True)
        self.client.force_login(self.user)

    def test_tenant_can_switch_to_an_agency(self):
        resp = self.client.post(reverse("become_landlord"), {
            "account_type": "agency", "business_name": "Sunrise Rentals",
            "home_address": "Office 4, 12 Church Street, Pretoria", "postal_code": "0002",
            "terms_accepted": "on",
        })

        self.assertRedirects(resp, reverse("create_room"), fetch_redirect_response=False)
        profile = Profile.objects.get(user=self.user)
        self.assertEqual((profile.role, profile.lister_type, profile.business_name), ("landlord", "agency", "Sunrise Rentals"))

    def test_link_from_agents_page_preselects_the_type(self):
        resp = self.client.get(reverse("become_landlord") + "?as=agent")

        self.assertContains(resp, 'value="agent" id="id_account_type_1" checked')


class AgentProfileEditTests(TestCase):
    def setUp(self):
        self.user = make_lister("private", email="l@example.com", is_verified_landlord=True)
        self.client.force_login(self.user)

    def post(self, **extra):
        data = {
            "first_name": "Lerato", "last_name": "Dube", "country_code": "+27",
            "alt_no": "", "home_address": "12 Church Street, Pretoria", "postal_code": "0002",
            "lister_type": "private", "business_name": "", "ppra_number": "",
        }
        data.update(extra)
        return self.client.post(reverse("edit_profile"), data, follow=True)

    def test_turning_into_an_agency_pauses_the_verified_badge(self):
        resp = self.post(lister_type="agency", business_name="Sunrise Rentals", ppra_number="FFC123")

        profile = Profile.objects.get(user=self.user)
        self.assertEqual((profile.lister_type, profile.business_name), ("agency", "Sunrise Rentals"))
        self.assertFalse(profile.is_verified_landlord)
        self.assertContains(resp, "your Verified badge is paused")

    def test_other_edits_keep_the_badge(self):
        self.post(postal_code="0001")

        self.assertTrue(Profile.objects.get(user=self.user).is_verified_landlord)


class AgentListingDisplayTests(TestCase):
    def setUp(self):
        # Who listed the room shows to signed-in visitors (the contact gate
        # covers it for everyone else).
        tenant = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)
        self.client.force_login(tenant)

    def test_room_page_names_the_agency(self):
        owner = make_lister("agency", business_name="Sunrise Rentals", ppra_number="FFC123")
        room = make_room(owner)

        resp = self.client.get(reverse("room_detail", args=[room.id]))

        self.assertContains(resp, "Contact agency")
        self.assertContains(resp, "WhatsApp agency")
        self.assertContains(resp, "Sunrise Rentals")
        self.assertContains(resp, "Letting agency")
        # This page's own buttons name the agency (the site-wide Help tip
        # still says "Contact landlord" in general terms).
        self.assertNotContains(resp, "WhatsApp landlord")
        self.assertNotContains(resp, "Call landlord")
        # Not verified yet: the number isn't vouched for.
        self.assertNotContains(resp, "PPRA no. FFC123")

    def test_verified_agency_shows_its_ppra_number(self):
        owner = make_lister("agency", business_name="Sunrise Rentals", ppra_number="FFC123", is_verified_landlord=True)
        room = make_room(owner)

        resp = self.client.get(reverse("room_detail", args=[room.id]))

        self.assertContains(resp, "Verified agency")
        self.assertContains(resp, "PPRA no. FFC123")

    def test_agent_shows_name_and_agency(self):
        owner = make_lister("agent", email="agent@example.com", business_name="Sunrise Rentals")
        room = make_room(owner)

        resp = self.client.get(reverse("room_detail", args=[room.id]))

        self.assertContains(resp, "Lerato Dube · Sunrise Rentals")
        self.assertContains(resp, "Contact agent")

    def test_private_landlord_page_is_unchanged(self):
        owner = make_lister("private", email="l@example.com")
        room = make_room(owner)

        resp = self.client.get(reverse("room_detail", args=[room.id]))

        self.assertContains(resp, "Contact landlord")
        self.assertNotContains(resp, "Letting agency")

    def test_room_card_says_listed_by_an_agency(self):
        owner = make_lister("agency", business_name="Sunrise Rentals")
        make_room(owner)

        resp = self.client.get(reverse("room_list"))

        self.assertContains(resp, "Advertised by an agency")
        self.assertContains(resp, "View room &amp; contact agency")

    def test_public_profile_shows_agency(self):
        owner = make_lister("agency", business_name="Sunrise Rentals")

        resp = self.client.get(reverse("landlord_profile", args=[owner.id]))

        self.assertContains(resp, "Sunrise Rentals")
        self.assertContains(resp, "Agency ·")


class ForAgentsPageTests(TestCase):
    def test_visitors_are_sent_to_agent_and_agency_signup(self):
        resp = self.client.get(reverse("for_agents"))

        self.assertContains(resp, reverse("register") + "?role=agency")
        self.assertContains(resp, reverse("register") + "?role=agent")
        self.assertContains(resp, "Advertising is free")
        self.assertNotContains(resp, "forever")
        self.assertContains(resp, "No commission and no move-in fee")
        self.assertContains(resp, "Tenants never pay")

    def test_tenants_are_offered_the_switch(self):
        user = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)
        self.client.force_login(user)

        resp = self.client.get(reverse("for_agents"))

        self.assertContains(resp, reverse("become_landlord") + "?as=agency")

    def test_listers_are_sent_to_post_a_room(self):
        self.client.force_login(make_lister("agent", email="agent@example.com"))

        resp = self.client.get(reverse("for_agents"))

        self.assertContains(resp, reverse("create_room"))

    def test_footer_links_to_the_page(self):
        resp = self.client.get(reverse("about"))

        self.assertContains(resp, f'href="{reverse("for_agents")}"')


class AgentAdminTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser("admin@example.com", "admin@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)

    def test_changelist_filters_by_account_type(self):
        make_lister("agency", business_name="Sunrise Rentals", ppra_number="FFC123")

        resp = self.client.get(reverse("admin:listings_profile_changelist") + "?lister_type__exact=agency")

        self.assertContains(resp, "Agency: Sunrise Rentals")

    def test_change_page_says_how_to_check_the_ppra_number(self):
        owner = make_lister("agency", business_name="Sunrise Rentals", ppra_number="FFC123")

        resp = self.client.get(reverse("admin:listings_profile_change", args=[owner.profile.pk]))

        self.assertContains(resp, "<strong>FFC123</strong>")
        self.assertContains(resp, "theppra.org.za")
