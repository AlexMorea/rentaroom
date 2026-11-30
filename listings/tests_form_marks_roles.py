"""
Required / optional markers on forms, and the checks that keep roles and
account types consistent (forms, admin and the database itself).
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse

from listings.forms import UserRegisterForm
from listings.models import Profile
from listings.tests_onboarding_fixes import STRONG_PASSWORD, signup_data

REQUIRED = '<span class="f-req" aria-hidden="true">*</span>'
OPTIONAL = '<span class="f-opt">(optional)</span>'


class MarkTagTests(TestCase):
    def render(self, source, **ctx):
        return Template(source).render(Context(ctx))

    def test_marks_follow_the_form_field(self):
        form = UserRegisterForm()

        self.assertIn(REQUIRED, self.render("{% mark form.email %}", form=form))
        self.assertIn(OPTIONAL, self.render("{% mark form.whatsapp_number %}", form=form))

    def test_template_can_say_a_conditional_field_is_required(self):
        self.assertIn(REQUIRED, self.render("{% mark required=True %}"))

    def test_screen_readers_hear_required(self):
        self.assertIn("(required)", self.render("{% mark required=True %}"))


class FormPagesShowMarksTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_signup_marks_required_and_optional_fields(self):
        resp = self.client.get(reverse("register"))

        self.assertContains(resp, 'class="f-legend"')
        self.assertContains(resp, "First name " + REQUIRED, html=False)
        self.assertContains(resp, "WhatsApp number " + OPTIONAL, html=False)
        self.assertContains(resp, "Password " + REQUIRED, html=False)

    def test_agency_name_marker_changes_with_the_type(self):
        resp = self.client.get(reverse("register"))

        self.assertContains(resp, 'data-show-for="agency"')
        self.assertContains(resp, 'data-show-for="agent" hidden')

    def test_room_form_marks_title_and_optional_deposit(self):
        user = User.objects.create_user("l@example.com", "l@example.com", STRONG_PASSWORD)
        Profile.objects.filter(user=user).update(
            role="landlord", phone_number="+27821234567", is_email_verified=True, is_phone_verified=True,
        )
        self.client.force_login(user)

        resp = self.client.get(reverse("create_room"))

        self.assertContains(resp, "Title " + REQUIRED, html=False)
        self.assertContains(resp, "Deposit (ZAR) " + OPTIONAL, html=False)

    def test_contact_form_is_marked(self):
        resp = self.client.get(reverse("contact"))

        self.assertContains(resp, "Message " + REQUIRED, html=False)


class RoleIntegrityTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_signup_cannot_pick_an_unknown_role(self):
        for role in ("driver", "admin", "staff"):
            resp = self.client.post(reverse("register"), signup_data(role=role, email=f"{role}@example.com"))
            self.assertEqual(resp.status_code, 200)
            self.assertFalse(User.objects.filter(email=f"{role}@example.com").exists())

    def test_tenant_signup_is_a_private_tenant(self):
        self.client.post(reverse("register"), signup_data(business_name="X Rentals", ppra_number="123456"))

        profile = Profile.objects.get(user__email="thandi@example.com")
        self.assertEqual((profile.role, profile.lister_type), ("tenant", "private"))
        self.assertEqual((profile.business_name, profile.ppra_number), ("", ""))

    def test_switch_page_rejects_an_unknown_type(self):
        user = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)
        self.client.force_login(user)

        self.client.post(reverse("become_landlord"), {
            "account_type": "admin", "home_address": "12 Church Street, Pretoria",
            "postal_code": "0002", "terms_accepted": "on",
        })

        self.assertEqual(Profile.objects.get(user=user).role, "tenant")

    def test_database_refuses_an_unknown_role(self):
        user = User.objects.create_user("x@example.com", "x@example.com", STRONG_PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Profile.objects.filter(user=user).update(role="admin")

    def test_database_refuses_an_unknown_account_type(self):
        user = User.objects.create_user("x@example.com", "x@example.com", STRONG_PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Profile.objects.filter(user=user).update(lister_type="broker")

    def test_tenant_cannot_be_marked_as_an_agency(self):
        user = User.objects.create_user("x@example.com", "x@example.com", STRONG_PASSWORD)
        profile = user.profile
        profile.lister_type = "agency"
        profile.business_name = "Sunrise Rentals"

        with self.assertRaises(ValidationError) as caught:
            profile.full_clean()
        self.assertIn("lister_type", caught.exception.message_dict)

    def test_agency_needs_a_name(self):
        user = User.objects.create_user("x@example.com", "x@example.com", STRONG_PASSWORD)
        profile = user.profile
        profile.role, profile.lister_type = "landlord", "agency"

        with self.assertRaises(ValidationError) as caught:
            profile.full_clean()
        self.assertIn("business_name", caught.exception.message_dict)


class AdminRoleTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin@example.com", "admin@example.com", STRONG_PASSWORD)
        self.client.force_login(self.admin)

    def change(self, profile, **fields):
        data = {
            "user": profile.user_id, "role": profile.role, "lister_type": profile.lister_type,
            "business_name": profile.business_name, "ppra_number": profile.ppra_number,
            "persona": profile.persona or "worker", "country_code": "+27", "phone_number": "+27821234567",
            "gps_source": "self", "responses_measured": 0,
        }
        data.update(fields)
        return self.client.post(reverse("admin:listings_profile_change", args=[profile.pk]), data)

    def test_driver_profile_can_be_saved_in_admin(self):
        user = User.objects.create_user("d@example.com", "d@example.com", STRONG_PASSWORD)
        Profile.objects.filter(user=user).update(role="driver")

        resp = self.change(Profile.objects.get(user=user))

        self.assertEqual(resp.status_code, 302, resp.content[:2000])

    def test_admin_cannot_make_a_tenant_an_agency(self):
        user = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)

        resp = self.change(user.profile, lister_type="agency", business_name="Sunrise Rentals")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Only landlord accounts can be agents or agencies.")
        self.assertEqual(Profile.objects.get(user=user).lister_type, "private")


class EditProfileRequiredTests(TestCase):
    def test_landlord_cannot_clear_their_address(self):
        user = User.objects.create_user("l@example.com", "l@example.com", STRONG_PASSWORD, first_name="Sipho", last_name="N")
        Profile.objects.filter(user=user).update(
            role="landlord", phone_number="+27821234567", home_address="12 Church Street, Pretoria",
            postal_code="0002", is_email_verified=True, is_phone_verified=True,
        )
        self.client.force_login(user)

        self.client.post(reverse("edit_profile"), {
            "first_name": "Sipho", "last_name": "N", "country_code": "+27",
            "home_address": "", "postal_code": "0002", "lister_type": "private",
        })

        self.assertEqual(Profile.objects.get(user=user).home_address, "12 Church Street, Pretoria")

    def test_names_cannot_be_blanked(self):
        user = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD, first_name="Thandi", last_name="M")
        self.client.force_login(user)

        self.client.post(reverse("edit_profile"), {
            "first_name": " ", "last_name": "M", "country_code": "+27", "persona": "worker",
        })

        self.assertEqual(User.objects.get(pk=user.pk).first_name, "Thandi")
