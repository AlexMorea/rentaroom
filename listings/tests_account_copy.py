"""
Accounts and sign-in: the copy says what the code does, and the two
small fixes that came with the copy review stay fixed:

- tenants who sign up with Google accept the terms, like everyone else;
- nobody is quietly saved as a "student" because the persona list
  preselected it.
"""
from html.parser import HTMLParser

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from listings.forms import PERSONA_REQUIRED_MESSAGE, TERMS_REQUIRED_MESSAGE
from listings.models import Profile

PASSWORD = "Blue7Taxi!Rain"


class _InsideId(HTMLParser):
    """Records whether an element with a given name attribute sits inside
    the element with a given id."""

    VOID = {"input", "img", "br", "hr", "meta", "link", "source", "area", "base", "col", "embed", "wbr"}

    def __init__(self, container_id, field_name):
        super().__init__()
        self.container_id, self.field_name = container_id, field_name
        self.stack, self.found_inside, self.found = [], False, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("name") == self.field_name:
            self.found = True
            self.found_inside = self.found_inside or self.container_id in self.stack
        if tag not in self.VOID:
            self.stack.append(attrs.get("id") or tag)

    def handle_endtag(self, tag):
        if tag not in self.VOID and self.stack:
            self.stack.pop()


class GoogleSignupConsentTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("lerato@example.com", "lerato@example.com", first_name="Lerato")
        self.user.set_unusable_password()
        self.user.save()
        session = self.client.session
        session["google_pending_user_id"] = self.user.id
        session.save()
        self.tenant = {"role": "tenant", "persona": "worker", "country_code": "+27", "phone_number": "0821234567"}

    def test_consent_box_is_not_hidden_in_the_landlord_fields(self):
        html = self.client.get(reverse("google_complete_profile")).content.decode()

        parser = _InsideId("landlordFields", "terms_accepted")
        parser.feed(html)
        self.assertTrue(parser.found)
        self.assertFalse(parser.found_inside)

    def test_tenant_who_skips_the_terms_is_asked_to_accept_them(self):
        resp = self.client.post(reverse("google_complete_profile"), self.tenant)

        self.assertContains(resp, escape(TERMS_REQUIRED_MESSAGE))
        self.assertIn("google_pending_user_id", self.client.session)

    def test_tenant_who_accepts_the_terms_is_let_in(self):
        resp = self.client.post(reverse("google_complete_profile"), {**self.tenant, "terms_accepted": "on"})

        self.assertEqual(resp.status_code, 302)
        self.assertNotIn("google_pending_user_id", self.client.session)
        self.assertEqual(Profile.objects.get(user=self.user).persona, "worker")


class PersonaChoiceTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_persona_is_not_preselected(self):
        html = self.client.get(reverse("register")).content.decode()

        select = html[html.index('name="persona"'):]
        select = select[:select.index("</select>")]
        self.assertIn('<option value="" selected>Choose one</option>', select)
        self.assertIn("Which best describes you?", html)

    def test_tenant_who_skips_it_is_asked(self):
        resp = self.client.post(reverse("register"), {
            "role": "tenant", "persona": "", "first_name": "Thandi", "last_name": "M",
            "email": "thandi@example.com", "country_code": "+27", "phone_number": "0821234567",
            "terms_accepted": "on", "password1": PASSWORD, "password2": PASSWORD,
        })

        self.assertContains(resp, escape(PERSONA_REQUIRED_MESSAGE))
        self.assertFalse(User.objects.filter(email="thandi@example.com").exists())


class SignupErrorMessageTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_errors_name_the_field_and_the_next_step(self):
        taken = User.objects.create_user("taken@example.com", "taken@example.com", PASSWORD)
        # A finished account: an unfinished one is picked back up instead
        # (see tests_unfinished_signup).
        Profile.objects.filter(user=taken).update(is_email_verified=True, is_phone_verified=True)

        resp = self.client.post(reverse("register"), {
            "role": "tenant", "persona": "worker", "first_name": "", "last_name": "M",
            "email": "taken@example.com", "country_code": "+27", "phone_number": "0821234567",
            "terms_accepted": "on", "password1": PASSWORD, "password2": PASSWORD,
        })

        self.assertContains(resp, "Please enter your first name.")
        self.assertContains(resp, escape("There's already an account with this email. Log in or reset your password."))
        self.assertNotContains(resp, "This field is required.")


class CloseAccountCopyTests(TestCase):
    """Closing an account switches it off and hides its rooms; it doesn't
    erase anything, so the page mustn't promise that it does."""

    def setUp(self):
        self.user = User.objects.create_user("sipho@example.com", "sipho@example.com", PASSWORD, first_name="Sipho")
        Profile.objects.filter(user=self.user).update(is_email_verified=True, is_phone_verified=True)
        self.client.force_login(self.user)

    def test_page_says_what_happens_and_how_to_be_erased(self):
        resp = self.client.get(reverse("delete_account"))

        self.assertContains(resp, "<title>Close your account | Rooms4You</title>", html=True)
        self.assertContains(resp, "your listings will be taken down")
        self.assertContains(resp, "mailto:privacy@rooms4you.co.za")
        self.assertNotContains(resp, "permanent")

    def test_closing_confirms_what_happened(self):
        resp = self.client.post(reverse("delete_account"), follow=True)

        self.assertContains(resp, "Your account is closed and your listings have been taken down.")
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)


class PasswordResetPageTests(TestCase):
    def test_every_page_has_its_own_title(self):
        pages = {
            reverse("password_reset"): "Reset your password",
            reverse("password_reset_done"): "Check your email",
            reverse("password_reset_confirm", args=["bad", "link"]): "Choose a new password",
            reverse("password_reset_complete"): "Password changed",
        }
        for url, title in pages.items():
            self.assertContains(self.client.get(url), f"<title>{title} | Rooms4You</title>", html=True)

    def test_expired_link_offers_a_new_one(self):
        resp = self.client.get(reverse("password_reset_confirm", args=["bad", "link"]))

        self.assertContains(resp, "This link has expired or has already been used.")
        self.assertContains(resp, f'href="{reverse("password_reset")}"')

    def test_email_box_has_a_label(self):
        resp = self.client.get(reverse("password_reset"))

        self.assertContains(resp, '<label class="auth-label" for="id_email">')
