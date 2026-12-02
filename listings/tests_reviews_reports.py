"""
Ratings and reviews (posting, showing, reaching them from a card),
reporting a listing, the verification-code page, and the WhatsApp
support link.
"""
import os
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from listings.models import Contact, PhoneOTP, Profile, Review
from listings.tests_onboarding_fixes import STRONG_PASSWORD, make_landlord, make_room, signup_data
from trust.models import FraudReport
from utils.email import send_template_email


def make_tenant(email="tenant@example.com", first="Thandi"):
    user = User.objects.create_user(email, email, STRONG_PASSWORD, first_name=first)
    Profile.objects.filter(user=user).update(role="tenant", is_email_verified=True, is_phone_verified=True)
    return User.objects.get(pk=user.pk)


class ReviewDisplayTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = make_room(make_landlord())

    def add_reviews(self, ratings):
        for i, rating in enumerate(ratings):
            Review.objects.create(room=self.room, user=make_tenant(f"t{i}@example.com", f"Tenant{i}"),
                                  rating=rating, comment=f"Comment {i}")

    def test_summary_breakdown_and_every_review(self):
        self.add_reviews([5, 5, 4, 3, 5, 1])

        resp = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertContains(resp, 'id="reviews"')
        self.assertContains(resp, '<span class="rv-avg">3.8</span>', html=True)
        self.assertContains(resp, "6 reviews")
        self.assertContains(resp, 'class="rv-bar-row"', count=5)
        for i in range(6):
            self.assertContains(resp, f"Comment {i}")
        self.assertContains(resp, "Show all 6 reviews")

    def test_rating_under_the_title_links_to_the_reviews(self):
        self.add_reviews([4])

        resp = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertContains(resp, 'class="rd-rating-link" href="#reviews"')

    def test_no_reviews_yet(self):
        resp = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertContains(resp, "No reviews yet.")
        self.assertNotContains(resp, 'class="rd-rating-link"')

    def test_card_rating_opens_the_reviews(self):
        self.add_reviews([5, 4])

        resp = self.client.get(reverse("room_list"))

        self.assertContains(resp, f'data-href="{reverse("room_detail", args=[self.room.pk])}#reviews"')


class PostingReviewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = make_room(make_landlord())
        self.tenant = make_tenant()
        self.client.force_login(self.tenant)

    def post(self, rating, comment="Nice and clean."):
        return self.client.post(reverse("add_review", args=[self.room.pk]), {"rating": rating, "comment": comment})

    def test_tenant_who_contacted_can_review_then_update(self):
        Contact.objects.create(room=self.room, user=self.tenant)

        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, "Leave a review")

        resp = self.post(4)
        self.assertRedirects(resp, reverse("room_detail", args=[self.room.pk]) + "#reviews", fetch_redirect_response=False)
        self.post(5, "Even better after a month.")

        review = Review.objects.get(room=self.room, user=self.tenant)
        self.assertEqual((review.rating, review.comment), (5, "Even better after a month."))
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, "Update review")

    def test_tenant_who_never_contacted_cannot(self):
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, "You can review this room after you've contacted the landlord")

        self.post(5)

        self.assertFalse(Review.objects.exists())

    def test_rating_must_be_one_to_five(self):
        Contact.objects.create(room=self.room, user=self.tenant)

        self.post(9)

        self.assertFalse(Review.objects.exists())

    def test_landlords_dont_see_the_form(self):
        self.client.force_login(self.room.owner)

        page = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertNotContains(page, "Leave a review")
        self.assertNotContains(page, 'id="report"')


class ReportListingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.room = make_room(make_landlord())
        self.tenant = make_tenant()

    def test_report_is_saved_and_the_team_is_emailed(self):
        self.client.force_login(self.tenant)

        resp = self.client.post(reverse("report_room", args=[self.room.pk]),
                                {"reason": "deposit_scam", "detail": "Asked for R1,000 before viewing."})

        self.assertRedirects(resp, reverse("room_detail", args=[self.room.pk]) + "#report", fetch_redirect_response=False)
        report = FraudReport.objects.get()
        self.assertEqual((report.category, report.room_id, report.reported_user_id), ("deposit_scam", self.room.pk, self.room.owner_id))
        self.assertIn("R1,000", report.detail)
        self.assertTrue(any(settings.SAFETY_TEAM_EMAIL in m.to for m in mail.outbox))

    def test_reporting_twice_files_once(self):
        self.client.force_login(self.tenant)
        self.client.post(reverse("report_room", args=[self.room.pk]), {"reason": "scam"})
        self.client.post(reverse("report_room", args=[self.room.pk]), {"reason": "scam"})

        self.assertEqual(FraudReport.objects.count(), 1)
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))
        self.assertContains(page, "You reported this listing")

    def test_something_else_needs_details(self):
        self.client.force_login(self.tenant)

        self.client.post(reverse("report_room", args=[self.room.pk]), {"reason": "other"})

        self.assertFalse(FraudReport.objects.exists())

    def test_visitors_are_sent_to_log_in_or_the_public_form(self):
        page = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertContains(page, "Log in to report this listing")
        self.assertContains(page, reverse("trust:report_fraud"))
        self.assertNotContains(page, reverse("report_room", args=[self.room.pk]))

    def test_owner_cannot_report_their_own_listing(self):
        self.client.force_login(self.room.owner)

        self.client.post(reverse("report_room", args=[self.room.pk]), {"reason": "scam"})

        self.assertFalse(FraudReport.objects.exists())


class VerifyCodePageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.post(reverse("register"), signup_data(email="thandi.mokoena@gmail.com"))
        self.user = User.objects.get(email="thandi.mokoena@gmail.com")
        mail.outbox.clear()

    def test_page_says_where_the_code_went_and_how_to_get_help(self):
        resp = self.client.get(reverse("verify_account"))

        self.assertContains(resp, "th")
        self.assertContains(resp, "@gmail.com")
        self.assertNotContains(resp, "thandi.mokoena@gmail.com</strong>")
        self.assertContains(resp, "Promotions")
        self.assertContains(resp, "Wrong email address? Change it")
        self.assertContains(resp, f'href="https://wa.me/{settings.SUPPORT_WHATSAPP_NUMBER}"')

    def test_fixing_a_typo_sends_a_new_code_to_the_right_address(self):
        resp = self.client.post(reverse("change_pending_email"), {"email": "thandi.m@gmail.com"})

        self.assertRedirects(resp, reverse("verify_account"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "thandi.m@gmail.com")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["thandi.m@gmail.com"])
        self.assertTrue(PhoneOTP.objects.filter(user=self.user).exists())

    def test_cannot_switch_to_someone_elses_email(self):
        User.objects.create_user("taken@example.com", "taken@example.com", STRONG_PASSWORD)

        self.client.post(reverse("change_pending_email"), {"email": "taken@example.com"})

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "thandi.mokoena@gmail.com")

    def test_change_needs_a_pending_signup(self):
        other = self.client_class()

        resp = other.post(reverse("change_pending_email"), {"email": "x@example.com"})

        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)


class CodeEmailSendsNowTests(TestCase):
    """Codes are handed to Brevo inside the request, so a refused send is
    reported to the person instead of silently never arriving."""

    @override_settings(BACKGROUND_TASKS_ENABLED=True, EMAIL_BACKEND="listings.email_backend.BrevoEmailBackend")
    def test_refused_code_email_raises(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": "test", "DEFAULT_FROM_EMAIL": "Rooms4You <no-reply@rooms4you.co.za>"}), \
                patch("listings.email_backend._post_to_brevo", return_value=False), \
                patch("listings.email_backend.background.submit") as queued:
            with self.assertRaises(RuntimeError):
                send_template_email("Code", "a@example.com", "emails/otp.html", {"otp": "123456"},
                                    essential=True, send_now=True)
            queued.assert_not_called()

    @override_settings(BACKGROUND_TASKS_ENABLED=True, EMAIL_BACKEND="listings.email_backend.BrevoEmailBackend")
    def test_other_emails_still_go_in_the_background(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": "test", "DEFAULT_FROM_EMAIL": "Rooms4You <no-reply@rooms4you.co.za>"}), \
                patch("listings.email_backend.background.submit") as queued:
            send_template_email("Hello", "a@example.com", "emails/otp.html", {"otp": "123456"}, essential=True)
            queued.assert_called_once()


class ManualVerifyAdminTests(TestCase):
    def test_support_can_verify_a_stuck_signup(self):
        admin = User.objects.create_superuser("admin@example.com", "admin@example.com", STRONG_PASSWORD)
        stuck = User.objects.create_user("stuck@example.com", "stuck@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)

        self.client.post(reverse("admin:listings_profile_changelist"), {
            "action": "verify_signup_manually", "_selected_action": [stuck.profile.pk],
        })

        profile = Profile.objects.get(user=stuck)
        self.assertTrue(profile.is_email_verified and profile.is_phone_verified)
