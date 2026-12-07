"""
Payments stay closed until ONLINE_PAYMENTS_ENABLED is on (PayFast refused
every checkout while the merchant account wasn't active), and landlords
the Founding programme missed are enrolled by migration 0008.
"""
import importlib
from datetime import timedelta

from django.apps import apps
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import founding
from accounts.models import Membership
from billing.models import Payment
from listings.models import Profile

backfill = importlib.import_module("accounts.migrations.0008_enrol_missed_founding_landlords")

CREDENTIALS = {"PAYFAST_MERCHANT_ID": "10000100", "PAYFAST_MERCHANT_KEY": "k", "PAYFAST_PASSPHRASE": "p"}


def make_user(email, role="landlord", verified=True, active=True):
    user = User.objects.create_user(email, email, "Blue7Taxi!Rain", is_active=active)
    Profile.objects.filter(user=user).update(role=role, is_verified_landlord=verified)
    return User.objects.get(pk=user.pk)


def missed_membership(user, **fields):
    """A membership from before the programme: Free, trial long gone."""
    membership, _ = Membership.objects.get_or_create(user=user)
    defaults = {"is_founding": False, "founding_since": None, "founding_discount_percent": 0,
                "tier": "free", "is_trial": False, "trial_end": timezone.now() - timedelta(days=60)}
    defaults.update(fields)
    Membership.objects.filter(pk=membership.pk).update(**defaults)
    return Membership.objects.get(pk=membership.pk)


class FoundingBackfillTests(TestCase):
    def test_landlord_whose_trial_ran_out_before_the_programme_is_enrolled(self):
        membership = missed_membership(make_user("old@example.com"))
        backfill.enrol_missed_landlords(apps, None)
        membership.refresh_from_db()
        self.assertTrue(membership.is_founding)
        self.assertTrue(membership.on_pro_trial)
        self.assertEqual(membership.trial_end, founding.free_until())
        self.assertEqual(membership.founding_discount_percent, 50)

    def test_tenants_and_suspended_accounts_are_left_alone(self):
        tenant = missed_membership(make_user("tenant@example.com", role="tenant"))
        suspended = missed_membership(make_user("banned@example.com", active=False))
        backfill.enrol_missed_landlords(apps, None)
        tenant.refresh_from_db()
        suspended.refresh_from_db()
        self.assertFalse(tenant.is_founding)
        self.assertFalse(suspended.is_founding)

    def test_a_landlord_already_paying_keeps_their_paid_period(self):
        paid_until = timezone.now() + timedelta(days=20)
        membership = missed_membership(make_user("paid@example.com"), tier="pro", paid_until=paid_until)
        backfill.enrol_missed_landlords(apps, None)
        membership.refresh_from_db()
        self.assertTrue(membership.is_founding)
        self.assertFalse(membership.is_trial)
        self.assertEqual(membership.paid_until, paid_until)

    def test_the_plans_page_then_shows_pro_as_free(self):
        user = make_user("friend@example.com")
        missed_membership(user)
        backfill.enrol_missed_landlords(apps, None)
        self.client.force_login(user)
        resp = self.client.get(reverse("membership"))
        self.assertContains(resp, "Pro is free for you until")
        self.assertNotContains(resp, reverse("billing:pro_checkout"))


@override_settings(**CREDENTIALS, ONLINE_PAYMENTS_ENABLED=False)
class PaymentsClosedTests(TestCase):
    """PayFast credentials are set on the live site, but the merchant
    account isn't active yet: nothing may send people to its checkout."""

    def setUp(self):
        self.user = make_user("landlord@example.com")
        missed_membership(self.user)  # not on Pro: would have seen "Go Pro"
        self.client.force_login(self.user)

    def test_plans_page_has_no_buy_buttons(self):
        resp = self.client.get(reverse("membership"))
        self.assertContains(resp, "Online payments open soon")
        self.assertNotContains(resp, reverse("billing:pro_checkout"))

    def test_checkout_refuses(self):
        resp = self.client.post(reverse("billing:pro_checkout"), {"cycle": "monthly"})
        self.assertRedirects(resp, reverse("membership"), fetch_redirect_response=False)
        self.assertFalse(Payment.objects.exists())

    @override_settings(ONLINE_PAYMENTS_ENABLED=True)
    def test_switching_on_shows_checkout_again(self):
        resp = self.client.get(reverse("membership"))
        self.assertContains(resp, reverse("billing:pro_checkout"))
