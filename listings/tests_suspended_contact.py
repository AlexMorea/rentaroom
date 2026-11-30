"""
Suspended or deactivated accounts get no emails, push or WhatsApp from the
site. Only security emails needed to sign in still go out.
"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.contactability import email_is_suspended, is_suspended
from accounts.models import Membership
from accounts.moderation import suspend_account
from accounts.push import notify_user
from listings.models import Profile, Room
from listings.utils import send_otp_email
from utils.email import send_template_email


def make_landlord(email):
    user = User.objects.create_user(email, email, "Blue7Taxi!Rain", first_name="Sipho")
    Profile.objects.filter(user=user).update(role="landlord", is_phone_verified=True, is_email_verified=True)
    return User.objects.get(pk=user.pk)


def make_room(owner, **extra):
    data = {
        "title": "Neat room", "owner": owner, "description": "Clean room.", "price": 1500,
        "location": "Mamelodi East, Pretoria", "suburb": "Mamelodi East", "town": "Mamelodi",
        "city": "Pretoria", "full_address": "12 Example Street", "postal_code": "0122",
        "room_type": "Single Room", "contact_phone": "+27821234567",
    }
    data.update(extra)
    return Room.objects.create(**data)


def suspend_membership_only(user):
    Membership.objects.get_or_create(user=user)
    Membership.objects.filter(user=user).update(status="suspended")


class SuspensionCheckTests(TestCase):
    def test_who_counts_as_suspended(self):
        active = make_landlord("active@example.com")
        banned = make_landlord("banned@example.com")
        suspend_account(banned)
        fee = make_landlord("fee@example.com")
        suspend_membership_only(fee)

        self.assertFalse(is_suspended(active))
        self.assertTrue(is_suspended(User.objects.get(pk=banned.pk)))
        self.assertTrue(is_suspended(fee))
        self.assertFalse(email_is_suspended("safety@rooms4you.co.za"))  # not an account

    def test_email_is_skipped_for_a_suspended_account(self):
        user = make_landlord("banned@example.com")
        suspend_account(user)
        sent = send_template_email("Hi", "banned@example.com", "emails/welcome.html", {"user": user})
        self.assertFalse(sent)
        self.assertEqual(len(mail.outbox), 0)

    def test_sign_in_codes_still_reach_a_fee_suspended_landlord(self):
        user = make_landlord("fee@example.com")
        suspend_membership_only(user)
        send_otp_email(user, "123456")
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(VAPID_PRIVATE_KEY_PEM="x", VAPID_PUBLIC_KEY="y")
    def test_no_push_for_suspended_accounts(self):
        user = make_landlord("banned@example.com")
        suspend_account(user)
        with patch("accounts.push.send_web_push") as push:
            self.assertEqual(notify_user(user, title="t", body="b"), 0)
        push.assert_not_called()


class LandlordJobsSkipSuspendedTests(TestCase):
    def test_weekly_digest_skips_suspended_landlords(self):
        make_room(make_landlord("active@example.com"))
        banned = make_landlord("banned@example.com")
        make_room(banned)
        suspend_account(banned)
        fee = make_landlord("fee@example.com")
        make_room(fee)
        suspend_membership_only(fee)

        call_command("send_landlord_digest", "--force", stdout=open("/dev/null", "w"))

        self.assertEqual([m.to for m in mail.outbox], [["active@example.com"]])

    @override_settings(LISTING_STALE_DAYS=14)
    def test_confirm_nudges_skip_suspended_and_deleted_accounts(self):
        old = timezone.now() - timedelta(days=30)
        for email in ("active@example.com", "fee@example.com", "gone@example.com"):
            room = make_room(make_landlord(email))
            Room.objects.filter(pk=room.pk).update(last_confirmed_at=old)
        suspend_membership_only(User.objects.get(email="fee@example.com"))
        User.objects.filter(email="gone@example.com").update(is_active=False)

        call_command("flag_stale_listings", "--force", stdout=open("/dev/null", "w"))

        self.assertEqual([m.to for m in mail.outbox], [["active@example.com"]])

    def test_add_your_first_room_nudge_skips_fee_suspended(self):
        for email in ("active@example.com", "fee@example.com"):
            make_landlord(email)
        User.objects.update(date_joined=timezone.now() - timedelta(days=10))
        suspend_membership_only(User.objects.get(email="fee@example.com"))

        call_command("flag_landlords_without_listing", "--force", stdout=open("/dev/null", "w"))

        self.assertEqual([m.to for m in mail.outbox], [["active@example.com"]])


class MessagesToSuspendedTests(TestCase):
    def test_tenant_message_does_not_email_a_suspended_landlord(self):
        cache.clear()
        landlord = make_landlord("fee@example.com")
        room = make_room(landlord)
        suspend_membership_only(landlord)
        tenant = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain")
        Profile.objects.filter(user=tenant).update(role="tenant", is_phone_verified=True, is_email_verified=True)
        self.client.force_login(tenant)

        self.client.post(reverse("conversation_thread", args=[room.id, landlord.id]), {"body": "Is it available?"})

        self.assertEqual(len(mail.outbox), 0)


class DeletedAccountRoomsTests(TestCase):
    def test_deleting_an_account_takes_its_rooms_off_browse(self):
        cache.clear()
        landlord = make_landlord("leaving@example.com")
        room = make_room(landlord)
        self.client.force_login(landlord)

        self.client.post(reverse("delete_account"))

        room.refresh_from_db()
        self.assertFalse(room.is_available)
