"""
Work that used to grow with the square of the number of adverts, or with
the number of landlords, and the caching that keeps busy pages cheap.
"""
from io import StringIO
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from listings import risk
from listings.admin import ScheduledJobRunAdmin
from listings.models import Message, Profile, Room, ScheduledJobRun
from listings.risk import assess_owner, assess_rooms
from listings.tests_listing_safety import make_owner
from listings.tests_onboarding_fixes import make_room

ADVERT = (
    "Spacious bachelor flat with its own bathroom, kitchenette and secure parking, "
    "close to the mall and taxi rank. Prepaid electricity and free wifi."
)


def flag_codes(room):
    room.refresh_from_db()
    return {f["code"] for f in room.risk_flags}


class CopyCheckTests(TestCase):
    def test_a_copy_with_a_few_words_changed_is_still_caught(self):
        make_room(make_owner("a@example.com", phone="+27821111111"), description=ADVERT,
                  contact_phone="+27821111111", price=2500)
        changed = ADVERT.replace("Spacious", "Big").replace("mall", "shops").replace("free", "fast")
        room = make_room(make_owner("b@example.com", phone="+27822222222"), description=changed,
                         contact_phone="+27822222222", price=3100)

        assess_rooms()

        self.assertIn("copied_listing", flag_codes(room))

    def test_unrelated_adverts_skip_the_slow_comparison(self):
        make_room(make_owner("a@example.com", phone="+27821111111"), description=ADVERT,
                  contact_phone="+27821111111", price=2500)
        make_room(make_owner("b@example.com", phone="+27822222222"),
                  description="Garden cottage for a quiet working couple. Two bedrooms, big yard, "
                              "no pets. Water included, near the train station in Pretoria North.",
                  contact_phone="+27822222222", price=4100)

        with patch("listings.risk._similar", wraps=lambda a, b: 0.0) as slow:
            assess_rooms()

        slow.assert_not_called()


class RememberedCopyCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        make_room(make_owner("a@example.com", phone="+27821111111"), description=ADVERT,
                  contact_phone="+27821111111", price=2500)
        self.copy = make_room(make_owner("b@example.com", phone="+27822222222"),
                              description=ADVERT + " Call today.", contact_phone="+27822222222", price=3100)

    def test_each_pair_is_compared_once_until_the_wording_changes(self):
        with patch("listings.risk._similar", wraps=risk._similar) as slow:
            assess_rooms()
            first_run = slow.call_count
            assess_rooms()
            self.assertEqual(slow.call_count, first_run)

            Room.objects.filter(pk=self.copy.pk).update(description=ADVERT + " Viewing on Saturday only.")
            assess_rooms()
            self.assertGreater(slow.call_count, first_run)

        self.assertIn("copied_listing", flag_codes(self.copy))

    def test_the_remembered_answer_gives_the_same_flags(self):
        assess_rooms()
        before = flag_codes(self.copy)
        assess_rooms()
        self.assertEqual(flag_codes(self.copy), before)
        self.assertIn("copied_listing", before)

    def test_a_broken_cache_never_stops_the_check(self):
        with patch("listings.risk.cache.get_many", side_effect=RuntimeError("cache down")), \
             patch("listings.risk.cache.set_many", side_effect=RuntimeError("cache down")):
            assess_rooms()

        self.assertIn("copied_listing", flag_codes(self.copy))


class RecheckAfterSaveTests(TestCase):
    def test_only_the_landlords_own_adverts_are_rechecked(self):
        mine = make_room(make_owner("a@example.com", phone="+27821111111"), contact_phone="+27821111111")
        theirs = make_room(make_owner("b@example.com", phone="+27822222222"), contact_phone="+27822222222")
        Room.objects.update(risk_checked_at=None)

        assess_owner(mine.owner_id)

        mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertIsNotNone(mine.risk_checked_at)
        self.assertIsNone(theirs.risk_checked_at)

    def test_the_hourly_run_still_rechecks_everyone(self):
        make_room(make_owner("a@example.com", phone="+27821111111"), contact_phone="+27821111111")
        make_room(make_owner("b@example.com", phone="+27822222222"), contact_phone="+27822222222")
        Room.objects.update(risk_checked_at=None)

        call_command("flag_risky_listings", "--force", stdout=StringIO())

        self.assertFalse(Room.objects.filter(risk_checked_at__isnull=True).exists())


class SitemapCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        make_room(make_owner())

    def test_the_sitemap_is_built_once_and_then_served_from_the_cache(self):
        first = self.client.get("/sitemap.xml")
        with self.assertNumQueries(0):
            second = self.client.get("/sitemap.xml")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.content, first.content)


class ResponseStatsQueryTests(TestCase):
    def test_the_number_of_queries_does_not_grow_with_landlords(self):
        tenant = User.objects.create_user(username="tenant", password="p")
        for i in range(6):
            landlord = User.objects.create_user(username=f"landlord{i}", password="p")
            Profile.objects.filter(user=landlord).update(role="landlord")
            room = make_room(landlord)
            Message.objects.create(room=room, sender=tenant, recipient=landlord, body="Is it available?")

        # One query for the landlords, one for the messages.
        with self.assertNumQueries(2):
            call_command("compute_response_stats", stdout=StringIO())


class JobDurationTests(TestCase):
    def took(self, seconds=None, started=True):
        now = timezone.now()
        run = ScheduledJobRun(
            name="compute_scores",
            last_started_at=now if started else None,
            last_finished_at=None if seconds is None else now + timezone.timedelta(seconds=seconds),
        )
        return ScheduledJobRunAdmin(ScheduledJobRun, admin.site).took(run)

    def test_the_admin_shows_how_long_each_job_took(self):
        self.assertEqual(self.took(0.64), "0.6 s")
        self.assertEqual(self.took(27.4), "27 s")
        self.assertEqual(self.took(125), "2 min 5 s")
        self.assertEqual(self.took(None), "Running")
        self.assertEqual(self.took(started=False), "-")


class PhotoLinkCacheTests(TestCase):
    def setUp(self):
        from listings.templatetags import image_tags

        image_tags._URL_CACHE.clear()

    def photo(self, version="1"):
        from cloudinary import CloudinaryResource

        return CloudinaryResource("rooms/abc", format="jpg", version=version, type="upload", resource_type="image")

    def test_each_link_is_built_once(self):
        from cloudinary import CloudinaryResource

        from listings.templatetags.image_tags import cl_srcset, cl_url

        with patch.object(CloudinaryResource, "build_url", autospec=True,
                          side_effect=lambda self, **o: f"https://res.cloudinary.com/demo/w_{o['width']}/{self.public_id}") as build:
            first = (cl_url(self.photo(), "card"), cl_srcset(self.photo(), "card"))
            calls = build.call_count
            second = (cl_url(self.photo(), "card"), cl_srcset(self.photo(), "card"))

        self.assertEqual(first, second)
        self.assertEqual(build.call_count, calls)

    def test_a_new_upload_gets_a_new_link(self):
        import cloudinary

        from listings.templatetags.image_tags import cl_url

        with patch.object(cloudinary.config(), "cloud_name", "demo"):
            old, new = cl_url(self.photo("1"), "card"), cl_url(self.photo("2"), "card")

        self.assertIn("/v1/", old)
        self.assertIn("/v2/", new)

    def test_the_cache_stays_within_its_cap(self):
        from listings.templatetags import image_tags

        with patch.object(image_tags, "_URL_CACHE_MAX", 50):
            for i in range(200):
                image_tags._remember(("k", i), "url")

        self.assertLessEqual(len(image_tags._URL_CACHE), 50)
