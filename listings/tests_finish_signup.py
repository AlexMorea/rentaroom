"""Emails to people who signed up but never verified, and the one-tap
link that picks their sign-up back up."""
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core import mail, signing
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from listings.models import Profile
from listings.signup_resume import SALT, make_token
from listings.tests_onboarding_fixes import STRONG_PASSWORD


def unverified(email="new@example.com", hours_ago=3):
    user = User.objects.create_user(email, email, STRONG_PASSWORD, first_name="Thandi")
    User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(hours=hours_ago))
    return User.objects.get(pk=user.pk)


def run():
    call_command("remind_unfinished_signups", "--force", stdout=StringIO())


class ReminderScheduleTests(TestCase):
    def test_first_email_after_two_hours_with_a_resume_link(self):
        user = unverified()

        run()

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Finish creating your Rooms4You account", mail.outbox[0].subject)
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("/finish-signup/", html)
        self.assertEqual(Profile.objects.get(user=user).signup_reminders_sent, 1)

    def test_not_too_soon_and_not_twice(self):
        unverified("fresh@example.com", hours_ago=1)
        unverified("due@example.com", hours_ago=3)

        run()
        run()

        self.assertEqual([m.to for m in mail.outbox], [["due@example.com"]])

    def test_next_reminder_a_day_after_signing_up(self):
        user = unverified(hours_ago=26)
        Profile.objects.filter(user=user).update(signup_reminders_sent=1, last_signup_reminder_at=timezone.now() - timedelta(hours=23))

        run()

        self.assertEqual(len(mail.outbox), 1)

    def test_verified_old_and_finished_people_are_left_alone(self):
        verified = unverified("done@example.com")
        Profile.objects.filter(user=verified).update(is_email_verified=True)
        unverified("old@example.com", hours_ago=24 * 40)
        maxed = unverified("maxed@example.com", hours_ago=24 * 10)
        Profile.objects.filter(user=maxed).update(signup_reminders_sent=4)

        run()

        self.assertEqual(len(mail.outbox), 0)


class FinishSignupLinkTests(TestCase):
    def setUp(self):
        self.user = unverified()
        self.url = reverse("finish_signup", args=[make_token(self.user)])

    def test_opening_the_link_only_shows_a_button(self):
        resp = self.client.get(self.url)

        self.assertContains(resp, "Verify and continue")
        self.assertFalse(Profile.objects.get(user=self.user).is_email_verified)

    def test_confirming_verifies_and_signs_them_in(self):
        resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Profile.objects.get(user=self.user).is_email_verified)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_broken_or_expired_link(self):
        resp = self.client.get(reverse("finish_signup", args=["not-a-real-token"]))
        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)

        expired = signing.dumps({"u": self.user.pk, "e": self.user.email}, salt=SALT)
        with self.settings():
            from unittest.mock import patch
            with patch("listings.signup_resume.LINK_DAYS", 0):
                import time
                time.sleep(1.1)
                resp = self.client.get(reverse("finish_signup", args=[expired]))
        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)

    def test_link_stops_working_if_the_email_changes(self):
        self.user.email = "other@example.com"
        self.user.save()

        resp = self.client.post(self.url)

        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)
        self.assertFalse(Profile.objects.get(user=self.user).is_email_verified)

    def test_already_verified(self):
        Profile.objects.filter(user=self.user).update(is_email_verified=True)

        resp = self.client.get(self.url)

        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)


class AdminSendNowTests(TestCase):
    def test_support_can_send_the_link_now(self):
        admin = User.objects.create_superuser("admin@example.com", "admin@example.com", STRONG_PASSWORD)
        user = unverified(hours_ago=0)
        self.client.force_login(admin)

        self.client.post(reverse("admin:listings_profile_changelist"), {
            "action": "email_finish_signup_link", "_selected_action": [user.profile.pk],
        })

        self.assertEqual([m.to for m in mail.outbox], [["new@example.com"]])
