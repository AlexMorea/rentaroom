"""
The home page hero: the festive decorations switch themselves on in
December and off on 1 January (SAST), the wording never changes with the
season, and the hero keeps its three buttons without the old trust list.
"""
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .seasonal import FESTIVE, hero_season


class HeroSeasonTests(TestCase):
    def test_festive_all_december_and_normal_from_january(self):
        self.assertEqual(hero_season(date(2026, 12, 1)), FESTIVE)
        self.assertEqual(hero_season(date(2026, 12, 31)), FESTIVE)
        self.assertEqual(hero_season(date(2027, 1, 1)), "")
        self.assertEqual(hero_season(date(2026, 11, 30)), "")

    @override_settings(SEASONAL_THEME="festive")
    def test_can_be_forced_on(self):
        self.assertEqual(hero_season(date(2027, 7, 1)), FESTIVE)

    @override_settings(SEASONAL_THEME="off")
    def test_can_be_switched_off(self):
        self.assertEqual(hero_season(date(2026, 12, 20)), "")

    @override_settings(SEASONAL_THEME="something-else")
    def test_unknown_value_follows_the_calendar(self):
        self.assertEqual(hero_season(date(2026, 12, 20)), FESTIVE)
        self.assertEqual(hero_season(date(2027, 2, 1)), "")


@override_settings(SEASONAL_THEME="auto")
class HomeHeroTests(TestCase):
    def _home(self, today):
        with mock.patch("listings.seasonal.timezone.localdate", return_value=today):
            return self.client.get(reverse("home"))

    def test_december_shows_decorations_hidden_from_screen_readers(self):
        resp = self._home(date(2026, 12, 15))
        self.assertContains(resp, "hero--festive")
        self.assertContains(resp, '<div class="hero-fx" aria-hidden="true">')
        self.assertContains(resp, "fx-garland")

    def test_january_is_back_to_normal(self):
        resp = self._home(date(2027, 1, 1))
        self.assertNotContains(resp, "hero--festive")
        self.assertNotContains(resp, "fx-garland")
        self.assertContains(resp, "hero-orb")

    def test_wording_is_the_same_in_every_season(self):
        festive = self._home(date(2026, 12, 15)).content.decode()
        normal = self._home(date(2027, 3, 1)).content.decode()
        for text in (
            "Safe, affordable",
            "room rentals",
            "Find a room to rent and contact the landlord or agent directly. Free for tenants, free to advertise.",
            "Now live in Pretoria",
        ):
            self.assertIn(text, festive)
            self.assertIn(text, normal)

    def test_hero_keeps_its_buttons_without_the_old_trust_list(self):
        resp = self._home(date(2027, 3, 1))
        self.assertContains(resp, f'href="{reverse("room_list")}" class="hero-cta hero-cta--blue"')
        self.assertContains(resp, f'href="{reverse("stays:guesthouse_list")}" class="hero-cta hero-cta--orange"')
        self.assertContains(resp, f'href="{reverse("register")}?role=landlord" class="hero-cta hero-cta--green"')
        self.assertContains(resp, reverse("for_agents"))
        # Said once in the subtitle already; the three-line list made the
        # hero overflow a phone screen.
        self.assertNotContains(resp, "Checked landlords get a Verified badge")


@override_settings(SEASONAL_THEME="auto")
class BrowseFestiveTests(TestCase):
    """The Browse page gets the lighter version: fairy lights over the
    photo in December, nothing near the search or the room cards."""

    def _browse(self, today):
        with mock.patch("listings.seasonal.timezone.localdate", return_value=today):
            return self.client.get(reverse("room_list"))

    def test_december_hangs_lights_over_the_photo(self):
        resp = self._browse(date(2026, 12, 15))
        self.assertContains(resp, '<section class="rl-hero rl-hero--festive">')
        self.assertContains(resp, '<div class="hero-fx rl-fx" aria-hidden="true">')
        self.assertContains(resp, "fx-garland")
        self.assertContains(resp, "css/festive")
        # The light version: no baubles or holly on the search page.
        self.assertNotContains(resp, "fx-bauble")
        self.assertNotContains(resp, "fx-holly")

    def test_january_is_back_to_normal_and_skips_the_stylesheet(self):
        resp = self._browse(date(2027, 1, 1))
        self.assertContains(resp, '<section class="rl-hero">')
        self.assertNotContains(resp, "fx-garland")
        self.assertNotContains(resp, 'href="/static/css/festive')

    def test_search_and_photo_credit_are_untouched(self):
        for today in (date(2026, 12, 15), date(2027, 3, 1)):
            resp = self._browse(today)
            self.assertContains(resp, f'action="{reverse("room_list")}"')
            self.assertContains(resp, "Photo: NJR ZA, CC BY-SA 3.0")
            self.assertContains(resp, "Find a room that feels like home")
