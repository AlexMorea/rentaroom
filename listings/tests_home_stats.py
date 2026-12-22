"""
Home page stats: honest numbers, shown only once there's something to show.

- "Rooms advertised" counts the rooms Browse shows, not held or hidden ones.
- People count once they've finished sign-up (confirmed their email code).
  Staff and switched-off accounts aren't counted.
- "People signed up" replaced "Reviews", which read 0 at launch.
- The block stays hidden until there are 20 live rooms.
"""
import re

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from listings.models import Profile
from listings.tests_onboarding_fixes import make_landlord, make_room

PASSWORD = "Correct-Horse-42!"


def make_user(username, *, role="tenant", verified=True, staff=False, active=True):
    user = User.objects.create_user(username, f"{username}@example.com", PASSWORD,
                                    is_staff=staff, is_active=active)
    Profile.objects.filter(user=user).update(role=role, is_email_verified=verified)
    return user


class HomeStatsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = make_landlord()

    def stat(self, html, label):
        match = re.search(r'<h2 class="m-0">(\d+)</h2>\s*<p class="text-muted">' + label + "</p>", html)
        return int(match.group(1)) if match else None

    def home(self):
        return self.client.get(reverse("home")).content.decode()

    def test_counts_only_live_rooms_and_finished_sign_ups(self):
        for i in range(20):
            make_room(self.owner, title=f"Room {i}")
        make_room(self.owner, title="Held room", is_available=False, held_for_review=True)
        make_room(self.owner, title="Hidden room", is_available=False)
        make_user("second_landlord", role="landlord")
        make_user("unfinished_landlord", role="landlord", verified=False)
        make_user("staff_member", role="landlord", staff=True)
        make_user("closed_account", role="landlord", active=False)
        make_user("tenant_one")
        make_user("tenant_two")

        html = self.home()

        self.assertEqual(self.stat(html, "Rooms advertised"), 20)
        self.assertEqual(self.stat(html, "Landlords and agents"), 2)
        # Two landlords and two tenants; the unfinished, staff and closed accounts are left out.
        self.assertEqual(self.stat(html, "People signed up"), 4)
        self.assertIsNone(self.stat(html, "Reviews"))

    def test_hidden_until_twenty_rooms_are_live(self):
        for i in range(19):
            make_room(self.owner, title=f"Room {i}")
        for i in range(3):
            make_room(self.owner, title=f"Held {i}", is_available=False, held_for_review=True)

        html = self.home()

        self.assertNotIn("home-stats", html)
        self.assertIsNone(self.stat(html, "Rooms advertised"))
