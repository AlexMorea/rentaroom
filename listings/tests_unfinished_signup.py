"""
Someone starts signing up, never enters their code (the inbox wasn't to
hand), and comes back days later. Signing up again with the same email
used to stop at "There's already an account with this email" - an account
they couldn't log in to, with a password they may not remember. Now it
picks that sign-up back up: a new code, a clear message, and what they
typed this time is saved once the code is entered.
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import dateformat, timezone
from django.utils.html import escape

from accounts.models import Membership
from listings.models import PhoneOTP, Profile
from listings.signup_resume import make_token, unfinished_state

from .tests_onboarding_fixes import STRONG_PASSWORD, signup_data

NEW_PASSWORD = "Green4Bus!Sunny"


def started_phrase(user):
    joined = timezone.localdate(user.date_joined)
    fmt = "j F" if joined.year == timezone.localdate().year else "j F Y"
    return "on " + dateformat.format(joined, fmt)


def messages_of(resp):
    return [str(m) for m in resp.context["messages"]] if resp.context else []


class UnfinishedSignupTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            "thandi@example.com", "thandi@example.com", STRONG_PASSWORD,
            first_name="Thandi", last_name="Old",
        )
        User.objects.filter(pk=self.user.pk).update(date_joined=timezone.now() - timedelta(days=2))
        self.user.refresh_from_db()
        Profile.objects.filter(user=self.user).update(role="tenant", phone_number="+27821234567")
        old = PhoneOTP.objects.create(user=self.user, phone_number="+27821234567", otp="111111")
        PhoneOTP.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))

    def sign_up_again(self, **extra):
        data = signup_data(
            first_name="Thandiwe", last_name="Mokoena", phone_number="083 555 1234",
            password1=NEW_PASSWORD, password2=NEW_PASSWORD,
        )
        data.update(extra)
        return self.client.post(reverse("register"), data, follow=True)

    def enter_newest_code(self):
        code = PhoneOTP.objects.filter(user=self.user).latest("created_at").otp
        return self.client.post(reverse("verify_account"), {"otp": code})


class SigningUpAgainTests(UnfinishedSignupTestCase):
    def test_it_carries_on_with_the_unfinished_sign_up(self):
        resp = self.sign_up_again()

        self.assertRedirects(resp, reverse("verify_account"))
        self.assertEqual(User.objects.filter(email__iexact="thandi@example.com").count(), 1)
        self.assertEqual(self.client.session["pending_user_id"], self.user.pk)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["thandi@example.com"])
        self.assertIn(
            f"You started signing up with this email {started_phrase(self.user)}, but never entered your code. "
            "We've emailed you a new 6-digit code. Enter it below to finish signing up.",
            messages_of(resp),
        )
        self.assertNotContains(resp, escape("There's already an account with this email"))

    def test_the_email_check_is_not_case_sensitive(self):
        resp = self.sign_up_again(email="Thandi@Example.com")

        self.assertRedirects(resp, reverse("verify_account"))
        self.assertEqual(User.objects.count(), 1)

    def test_nothing_changes_until_the_code_is_entered(self):
        self.sign_up_again()

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG_PASSWORD))
        self.assertEqual(self.user.first_name, "Thandi")
        self.assertEqual(self.user.profile.phone_number, "+27821234567")
        self.assertFalse(self.user.profile.is_phone_verified)

    def test_entering_the_code_saves_the_new_details_and_signs_in(self):
        self.sign_up_again()

        resp = self.enter_newest_code()

        self.assertEqual(resp.status_code, 302)
        self.user.refresh_from_db()
        profile = Profile.objects.get(user=self.user)
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.check_password(STRONG_PASSWORD))
        self.assertEqual((self.user.first_name, self.user.last_name), ("Thandiwe", "Mokoena"))
        self.assertEqual(profile.phone_number, "+27835551234")
        self.assertTrue(profile.is_email_verified and profile.is_phone_verified)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.assertNotIn("pending_signup_update", self.client.session)

        # And the new password is the one that works from now on.
        self.client.logout()
        self.assertTrue(self.client.login(username=self.user.username, password=NEW_PASSWORD))

    def test_a_new_role_is_saved_too(self):
        self.sign_up_again(
            role="landlord", persona="", home_address="12 Example Street, Mamelodi East",
            postal_code="0122",
        )
        self.enter_newest_code()

        profile = Profile.objects.get(user=self.user)
        self.assertEqual(profile.role, "landlord")
        self.assertEqual(profile.home_address, "12 Example Street, Mamelodi East")
        self.assertTrue(Membership.objects.filter(user=self.user).exists())

    def test_a_wrong_code_saves_nothing(self):
        self.sign_up_again()

        self.client.post(reverse("verify_account"), {"otp": "000000"})

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG_PASSWORD))
        self.assertIn("pending_signup_update", self.client.session)

    def test_kept_details_expire_after_a_day(self):
        self.sign_up_again()
        session = self.client.session
        session["pending_signup_update"]["at"] = (timezone.now() - timedelta(days=2)).isoformat()
        session.save()

        self.enter_newest_code()

        self.user.refresh_from_db()
        self.assertTrue(Profile.objects.get(user=self.user).is_phone_verified)
        self.assertTrue(self.user.check_password(STRONG_PASSWORD))

    def test_the_finish_signup_email_link_saves_them_too(self):
        self.sign_up_again()

        self.client.post(reverse("finish_signup", args=[make_token(self.user)]))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(Profile.objects.get(user=self.user).is_phone_verified)

    def test_signing_up_again_straight_away_does_not_send_a_second_email(self):
        self.sign_up_again()
        resp = self.sign_up_again()

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            f"You started signing up with this email {started_phrase(self.user)}, but never entered your code. "
            "We emailed you a code a moment ago. Enter it below to finish signing up.",
            messages_of(resp),
        )

    def test_the_form_still_has_to_be_filled_in_properly(self):
        resp = self.sign_up_again(password2="Different9!Pass")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Passwords do not match.")
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotIn("pending_user_id", self.client.session)

    def test_a_sign_up_started_today_says_earlier_today(self):
        User.objects.filter(pk=self.user.pk).update(date_joined=timezone.now())

        resp = self.sign_up_again()

        self.assertTrue(any("You started signing up with this email earlier today" in m for m in messages_of(resp)))


class FinishedAccountsAreNotResumedTests(UnfinishedSignupTestCase):
    def test_a_verified_account_still_says_log_in(self):
        Profile.objects.filter(user=self.user).update(is_email_verified=True, is_phone_verified=True)

        resp = self.sign_up_again()

        self.assertContains(resp, escape("There's already an account with this email. Log in or reset your password."))
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotIn("pending_user_id", self.client.session)

    def test_a_switched_off_account_is_not_resumed(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        resp = self.sign_up_again()

        self.assertContains(resp, escape("There's already an account with this email."))
        self.assertEqual(len(mail.outbox), 0)

    def test_a_google_sign_up_that_stopped_early_points_back_to_google(self):
        self.user.set_unusable_password()
        self.user.save()
        Profile.objects.filter(user=self.user).update(is_email_verified=True)

        resp = self.sign_up_again()

        self.assertContains(resp, escape("You started signing up with Google using this email."))
        self.assertEqual(len(mail.outbox), 0)

    def test_unfinished_state(self):
        self.assertEqual(unfinished_state(self.user), "code")
        Profile.objects.filter(user=self.user).update(is_phone_verified=True)
        self.user.refresh_from_db()
        self.assertIsNone(unfinished_state(self.user))


class ComingBackByLoggingInTests(UnfinishedSignupTestCase):
    def test_login_says_when_they_started_and_sends_a_new_code(self):
        resp = self.client.post(
            reverse("login"), {"email": "thandi@example.com", "password": STRONG_PASSWORD}, follow=True,
        )

        self.assertRedirects(resp, reverse("verify_account"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            f"You started signing up {started_phrase(self.user)}, but haven't confirmed your email yet. "
            "We've emailed you a new 6-digit code. Enter it below to finish.",
            messages_of(resp),
        )

    def test_the_code_page_without_a_sign_up_in_progress_explains_what_to_do(self):
        resp = self.client.get(reverse("verify_account"), follow=True)

        self.assertRedirects(resp, reverse("login"))
        self.assertIn(
            "To finish signing up, log in with the email and password you signed up with, "
            "and we'll send you a new code.",
            messages_of(resp),
        )

    def test_the_code_page_sends_a_signed_in_person_home(self):
        Profile.objects.filter(user=self.user).update(is_email_verified=True, is_phone_verified=True)
        self.client.force_login(self.user)

        resp = self.client.get(reverse("verify_account"))

        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp["Location"], reverse("login"))
