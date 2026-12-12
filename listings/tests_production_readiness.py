"""
Regression tests for the production-readiness pass: request-path query
counts, caching, rate limiting / client IP, async I/O, race conditions
and input hardening. Each test names the failure it guards against.
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from utils import background, ratelimit
from utils.email import html_to_text, send_template_email
from utils.net import client_ip

from .analytics import record_room_view
from .models import Message, PhoneOTP, Profile, Review, Room, RoomImage, RoomStat

BROWSER_UA = "Mozilla/5.0 (Linux; Android 14) Chrome/130.0 Mobile Safari/537.36"


def make_user(name, role="tenant"):
    user = User.objects.create_user(f"{name}@example.com", f"{name}@example.com", "Blue7Taxi!Rain")
    Profile.objects.filter(user=user).update(role=role, is_phone_verified=True, is_email_verified=True)
    user.refresh_from_db()
    return user


def make_room(owner, title="Room", **extra):
    fields = dict(
        owner=owner, title=title, description="Clean room close to the taxi rank.", price=2000,
        location="Mamelodi East, Pretoria", suburb="Mamelodi East", town="Mamelodi", city="Pretoria",
        full_address="12 Example Street", postal_code="0122", room_type="Single Room",
        contact_phone="+27821234567", contact_email="landlord@example.com",
    )
    fields.update(extra)
    return Room.objects.create(**fields)


class ClientIpTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()

    def test_spoofed_forwarded_for_is_ignored_when_edge_header_present(self):
        request = self.rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 41.13.0.9", HTTP_CF_CONNECTING_IP="41.13.0.9")
        self.assertEqual(client_ip(request), "41.13.0.9")

    @override_settings(CLIENT_IP_HEADERS=[], TRUSTED_PROXY_COUNT=1)
    def test_trusted_proxy_count_reads_from_the_right(self):
        request = self.rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 41.13.0.9")
        self.assertEqual(client_ip(request), "41.13.0.9")

    @override_settings(CLIENT_IP_HEADERS=[], TRUSTED_PROXY_COUNT=0)
    def test_legacy_fallback_and_garbage(self):
        self.assertEqual(client_ip(self.rf.get("/", HTTP_X_FORWARDED_FOR="41.13.0.9, 10.0.0.1")), "41.13.0.9")
        self.assertEqual(client_ip(self.rf.get("/", HTTP_X_FORWARDED_FOR="not-an-ip", REMOTE_ADDR="10.1.1.1")), "10.1.1.1")

    def test_rotating_forwarded_for_cannot_dodge_the_signup_limit(self):
        cache.clear()
        with mock.patch("listings.views.auth_views.SIGNUP_MAX_ATTEMPTS", 3):
            statuses = [
                self.client.post(
                    reverse("register"), {"email": "x"},
                    HTTP_X_FORWARDED_FOR=f"6.6.6.{i}", HTTP_CF_CONNECTING_IP="41.13.0.9",
                ).status_code
                for i in range(5)
            ]
        self.assertEqual(statuses[-1], 429)


class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_counts_are_atomic_and_windowed(self):
        self.assertFalse(ratelimit.hit("rl:test", 2, 60))
        self.assertFalse(ratelimit.hit("rl:test", 2, 60))
        self.assertTrue(ratelimit.hit("rl:test", 2, 60))
        self.assertEqual(ratelimit.count("rl:test"), 3)

    def test_admin_login_is_throttled(self):
        url = reverse("admin:login")
        codes = [self.client.post(url, {"username": "a", "password": "b"}).status_code for _ in range(11)]
        self.assertEqual(codes[:10].count(429), 0)
        self.assertEqual(codes[10], 429)


class RoomListQueryTests(TestCase):
    """The room list must cost a fixed number of queries no matter how
    many rooms there are, and cache hits must not rebuild a giant query."""

    def setUp(self):
        cache.clear()
        self.landlord = make_user("landlord", "landlord")
        self.tenant = make_user("tenant")

    def _seed(self, count, start=0):
        for i in range(start, start + count):
            room = make_room(self.landlord, title=f"Room {i}", deposit_amount=1000 if i % 2 else None)
            for k in range(3):
                RoomImage.objects.create(room=room, image=f"image/upload/v1/rooms/r{i}_{k}.jpg")
            if i % 2:
                Review.objects.create(room=room, user=self.tenant, rating=4)

    def _queries(self, path):
        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return len(ctx)

    def test_query_count_does_not_grow_with_rooms_on_the_page(self):
        self._seed(1)
        one = self._queries(reverse("room_list"))
        self._seed(15, start=1)
        many = self._queries(reverse("room_list"))
        # Was ~4 extra queries per card (deferred fields, rating fallback).
        self.assertEqual(one, many)
        self.assertLessEqual(many, 6)

    def test_cache_hit_reads_only_the_page(self):
        self._seed(20)
        self.client.get(reverse("room_list"))
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(reverse("room_list") + "?page=2")
        sql = " ".join(q["sql"] for q in ctx.captured_queries)
        # The old fast path rebuilt a CASE WHEN over every matching id.
        self.assertNotIn("CASE WHEN", sql.upper())
        self.assertLessEqual(len(ctx), 4)

    @mock.patch("listings.views.room_views.ROOM_LIST_MAX_CACHED_IDS", 10)
    def test_pages_past_the_cached_ids_are_served_live(self):
        self._seed(20)
        pages = []
        from listings.views.room_views import ROOM_LIST_PAGE_SIZE
        for page in range(1, -(-20 // ROOM_LIST_PAGE_SIZE) + 1):
            html = self.client.get(reverse("room_list"), {"page": page, "sort": "oldest"}).content.decode()
            pages.append([f"Room {i}" for i in range(20) if f">Room {i}<" in html])
        flat = [title for page in pages for title in page]
        self.assertEqual(len(flat), 20)
        self.assertEqual(len(set(flat)), 20)  # no room repeated or skipped across the boundary


class LandlordPagesQueryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_user("landlord", "landlord")

    def _count(self, client, url):
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(client.get(url).status_code, 200)
        return len(ctx)

    def test_public_landlord_profile_is_constant_queries(self):
        url = reverse("landlord_profile", args=[self.landlord.id])
        make_room(self.landlord, title="A")
        one = self._count(self.client, url)
        for i in range(8):
            make_room(self.landlord, title=f"More {i}")
        self.assertEqual(self._count(self.client, url), one)

    def test_dashboard_photo_check_is_not_per_room(self):
        self.client.force_login(self.landlord)
        make_room(self.landlord, title="A")
        self.client.get(reverse("dashboard"))  # first visit creates the Membership row
        one = self._count(self.client, reverse("dashboard"))
        for i in range(6):
            make_room(self.landlord, title=f"More {i}")
        self.assertEqual(self._count(self.client, reverse("dashboard")), one)


class RoomViewTrackingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_user("landlord", "landlord")
        self.room = make_room(self.landlord)

    def test_repeat_views_count_once_and_bots_not_at_all(self):
        url = reverse("room_detail", args=[self.room.id])
        for _ in range(3):
            self.client.get(url, HTTP_USER_AGENT=BROWSER_UA)
        self.client.get(url, HTTP_USER_AGENT="Googlebot/2.1 (+http://www.google.com/bot.html)")
        self.client.get(url, HTTP_USER_AGENT="WhatsApp/2.23.20.0")
        self.room.refresh_from_db()
        self.assertEqual(self.room.hits, 1)
        self.assertEqual(RoomStat.objects.filter(room=self.room, stat_type="view").count(), 1)

    def test_signed_in_visitors_are_counted_separately(self):
        rf = RequestFactory()
        for name in ("a", "b"):
            request = rf.get("/", HTTP_USER_AGENT=BROWSER_UA)
            request.user = make_user(name)
            self.assertTrue(record_room_view(request, self.room.id))
        self.room.refresh_from_db()
        self.assertEqual(self.room.hits, 2)


class ContactTrackingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_user("landlord", "landlord")
        self.tenant = make_user("tenant")
        self.room = make_room(self.landlord)
        self.client.force_login(self.tenant)

    def test_inquiry_email_is_sent_once_per_tenant_even_after_the_cooldown(self):
        url = reverse("track_contact", args=[self.room.id, "email"])
        self.client.get(url)
        cache.clear()  # the 5-minute de-dup window passes
        self.client.get(url)
        inquiries = [m for m in mail.outbox if "interested" in m.subject]
        self.assertEqual(len(inquiries), 1)

    def test_duplicate_stat_rows_no_longer_crash_the_button(self):
        for _ in range(2):  # what a double-tap race used to leave behind
            RoomStat.objects.create(room=self.room, user=self.tenant, stat_type="contact_whatsapp")
        response = self.client.get(reverse("track_contact", args=[self.room.id, "whatsapp"]))
        self.assertEqual(response.status_code, 200)

    def test_mark_success_requires_post(self):
        self.assertEqual(self.client.get(reverse("mark_success", args=[self.room.id])).status_code, 405)


class AccountCodeAbuseTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("owner")
        self.client.force_login(self.user)

    def test_change_email_codes_have_a_cooldown(self):
        for i in range(3):
            self.client.post(reverse("change_email"), {"email": f"new{i}@example.com"})
        self.assertEqual(len(mail.outbox), 1)

    def test_change_email_rejects_invalid_addresses(self):
        self.client.post(reverse("change_email"), {"email": "not an email"})
        self.assertEqual(len(mail.outbox), 0)

    def test_email_change_code_cannot_be_brute_forced(self):
        PhoneOTP.objects.create(user=self.user, phone_number="email_change", otp="123456")
        session = self.client.session
        session["pending_email"] = "new@example.com"
        session.save()
        for _ in range(5):
            self.client.post(reverse("confirm_email_change"), {"otp": "000000"})
        response = self.client.post(reverse("confirm_email_change"), {"otp": "123456"})
        self.assertEqual(response.status_code, 429)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "owner@example.com")


class InboxTests(TestCase):
    def test_inbox_groups_conversations_in_the_database(self):
        landlord = make_user("landlord", "landlord")
        room = make_room(landlord)
        tenants = [make_user(f"t{i}") for i in range(3)]
        for tenant in tenants:
            Message.objects.create(room=room, sender=tenant, recipient=landlord, body="Hi")
            Message.objects.create(room=room, sender=tenant, recipient=landlord, body="Still available?")
        Message.objects.create(room=room, sender=landlord, recipient=tenants[0], body="Yes")

        self.client.force_login(landlord)
        response = self.client.get(reverse("inbox"))
        conversations = response.context["conversations"]
        self.assertEqual(len(conversations), 3)
        self.assertEqual(conversations[0]["other_user"], tenants[0])
        self.assertEqual(conversations[0]["last_message"].body, "Yes")
        self.assertEqual(sorted(c["unread_count"] for c in conversations), [2, 2, 2])


class BackgroundWorkTests(TestCase):
    def test_email_text_part_carries_the_content(self):
        text = html_to_text("<html><head><style>p{}</style></head><body><p>Your code</p><p><b>482913</b> &amp; more</p></body></html>")
        self.assertEqual(text, "Your code\n482913 & more")

    @override_settings(BACKGROUND_TASKS_ENABLED=True)
    def test_background_work_runs_after_commit_off_the_request_thread(self):
        import threading

        seen = {}
        done = threading.Event()

        def job():
            seen["thread"] = threading.current_thread().name
            done.set()

        with self.captureOnCommitCallbacks(execute=True):
            background.submit(job)
            self.assertFalse(done.is_set())  # nothing runs before commit
        self.assertTrue(done.wait(5))
        self.assertTrue(seen["thread"].startswith("r4y-bg"))

    @override_settings(BACKGROUND_TASKS_ENABLED=True, EMAIL_BACKEND="listings.email_backend.BrevoEmailBackend")
    def test_brevo_send_does_not_block_the_caller(self):
        import threading

        started = threading.Event()
        release = threading.Event()

        def slow_post(*args, **kwargs):
            started.set()
            release.wait(5)
            return True

        with mock.patch.dict("os.environ", {"BREVO_API_KEY": "test-key"}), \
                mock.patch("listings.email_backend._post_to_brevo", side_effect=slow_post):
            with self.captureOnCommitCallbacks(execute=True):
                send_template_email("Code", "a@example.com", "emails/otp.html", {"otp": "123456"})
            # Returned while Brevo is still "in flight".
            self.assertTrue(started.wait(5))
            release.set()


class SafetyEndpointTests(TestCase):
    def setUp(self):
        from services.models import GuardianSession

        self.user = make_user("walker")
        self.client.force_login(self.user)
        self.session = GuardianSession.objects.create(
            user=self.user, is_active=True, destination="Home",
            emergency_contact_name="Mom", emergency_contact_phone="0821234567",
        )

    def test_panic_alert_is_saved_even_with_broken_gps_payload(self):
        from services.models import PanicAlert

        response = self.client.post(
            reverse("services:trigger_panic_alert", args=[self.session.id]),
            data="not json", content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PanicAlert.objects.filter(session=self.session).count(), 1)

    def test_bad_location_ping_is_a_400_not_a_500(self):
        response = self.client.post(
            reverse("services:save_location_ping", args=[self.session.id]),
            data='{"latitude": "abc", "longitude": 1}', content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)


class MiscHardeningTests(TestCase):
    def test_home_search_redirect_encodes_input(self):
        response = self.client.get(reverse("home"), {"go": "1", "q": "rooms & more\nX"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/rooms/?q=rooms+%26+more%0AX")

    def test_health_check_ignores_host_and_checks_db_on_request(self):
        self.assertEqual(self.client.get("/healthz", HTTP_HOST="10.0.0.5:10000").content, b"ok")
        self.assertEqual(self.client.get("/healthz?db=1").status_code, 200)


class PlacementRaceTests(TestCase):
    def test_simultaneous_move_in_answers_are_both_kept(self):
        from placements.models import Placement

        landlord, tenant = make_user("landlord", "landlord"), make_user("tenant")
        room = make_room(landlord)
        placement = Placement.objects.create(
            tenant=tenant, landlord=landlord, room=room, status=Placement.STATUS_INTERESTED,
            move_in_date=timezone.localdate() - timedelta(days=1),
        )
        # Both requests loaded the placement before either answered.
        as_tenant = Placement.objects.get(pk=placement.pk)
        as_landlord = Placement.objects.get(pk=placement.pk)

        as_tenant.confirm_move_in(as_tenant=True, confirmed=True)
        as_landlord.confirm_move_in(as_tenant=False, confirmed=True)

        placement.refresh_from_db()
        self.assertTrue(placement.tenant_confirmed_move_in)
        self.assertTrue(placement.landlord_confirmed_move_in)
        self.assertEqual(placement.status, Placement.STATUS_MOVED_IN)


class BookingRaceTests(TestCase):
    def test_a_stale_request_cannot_be_confirmed_after_it_was_declined(self):
        from stays.availability import confirm_booking
        from stays.models import Booking, GuestHouse

        host, guest = make_user("host", "landlord"), make_user("guest")
        house = GuestHouse.objects.create(
            host=host, name="Stay", description="Nice", location="Hatfield", suburb="Hatfield",
            town="Pretoria", city="Pretoria", full_address="1 Road", postal_code="0083",
            price_per_night=500, contact_phone="0821234567",
        )
        start = timezone.localdate() + timedelta(days=10)
        booking = Booking.objects.create(guesthouse=house, guest=guest, check_in=start, check_out=start + timedelta(days=2))
        stale = Booking.objects.get(pk=booking.pk)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.STATUS_DECLINED)

        ok, error = confirm_booking(stale)
        self.assertFalse(ok)
        self.assertIn("already", error or "")
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.STATUS_DECLINED)


class CloudinaryUrlTests(TestCase):
    def test_transformations_go_in_the_path_not_the_query_string(self):
        import cloudinary
        from cloudinary import CloudinaryResource

        from .templatetags.image_tags import cl_srcset, cl_url

        with mock.patch.object(cloudinary.config(), "cloud_name", "demo"):
            image = CloudinaryResource("rooms/abc", format="jpg", version="1", type="upload", resource_type="image")
            url = cl_url(image, "card")
            self.assertTrue(url.startswith("https://res.cloudinary.com/demo/image/upload/"))
            self.assertIn("f_auto", url)
            self.assertIn("w_600", url)
            self.assertNotIn("?", url)
            self.assertEqual(cl_srcset(image, "card").count("w,"), 2)
        self.assertEqual(cl_url("https://example.com/x.jpg", "card"), "https://example.com/x.jpg")
        self.assertEqual(cl_url(None, "card"), "")
