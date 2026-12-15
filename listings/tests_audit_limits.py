"""
Limits added in the pre-launch audit:

- one account can't get in touch about more than NEW_ROOMS_PER_DAY new
  rooms a day (each Call/WhatsApp tap reveals a landlord's real number);
- the anonymous fraud-report form takes a few reports an hour per network;
- sign-up and new-device codes: at most CODES_MAX_PER_HOUR an hour;
- guest-house photos get the same checks and processing as room photos.
"""
import io
from datetime import timedelta
from unittest.mock import patch

from cloudinary import CloudinaryResource
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from listings.contact_limits import LIMIT_MESSAGE, NEW_ROOMS_PER_DAY
from listings.models import Contact, Message, Profile, Room
from listings.views.auth_views import CODES_LIMIT_MESSAGE, CODES_MAX_PER_HOUR
from stays.models import GuestHouseImage

from .tests_onboarding_fixes import STRONG_PASSWORD, make_landlord, make_room


def make_tenant(email="lerato@example.com"):
    tenant = User.objects.create_user(email, email, STRONG_PASSWORD)
    Profile.objects.filter(user=tenant).update(role="tenant", is_phone_verified=True, is_email_verified=True)
    return tenant


def message_texts(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


class DailyContactLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        landlord = make_landlord()
        self.rooms = [make_room(landlord, title=f"Room {i}") for i in range(NEW_ROOMS_PER_DAY + 1)]
        self.tenant = make_tenant()
        for room in self.rooms[:NEW_ROOMS_PER_DAY]:
            Contact.objects.create(room=room, user=self.tenant)
        self.new_room = self.rooms[-1]
        self.client.force_login(self.tenant)

    def test_a_new_room_is_refused_once_the_limit_is_reached(self):
        resp = self.client.get(reverse("track_contact", args=[self.new_room.id, "whatsapp"]))

        self.assertRedirects(resp, reverse("room_detail", args=[self.new_room.id]), fetch_redirect_response=False)
        self.assertIn(LIMIT_MESSAGE, message_texts(resp))
        self.assertFalse(Contact.objects.filter(room=self.new_room, user=self.tenant).exists())

    def test_a_room_already_contacted_still_works(self):
        resp = self.client.get(reverse("track_contact", args=[self.rooms[0].id, "whatsapp"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "wa.me/")

    def test_contacts_older_than_a_day_do_not_count(self):
        Contact.objects.filter(user=self.tenant).update(created_at=timezone.now() - timedelta(days=2))

        resp = self.client.get(reverse("track_contact", args=[self.new_room.id, "whatsapp"]))

        self.assertEqual(resp.status_code, 200)

    def test_starting_a_chat_about_a_new_room_is_refused_too(self):
        url = reverse("conversation_thread", args=[self.new_room.id, self.new_room.owner_id])

        self.client.post(url, {"body": "Hi, is this room still available?"})

        self.assertFalse(Message.objects.filter(room=self.new_room).exists())

    def test_chat_in_a_conversation_already_going_still_works(self):
        room = self.rooms[0]
        self.client.post(reverse("conversation_thread", args=[room.id, room.owner_id]), {"body": "Still keen."})

        self.assertTrue(Message.objects.filter(room=room, sender=self.tenant).exists())

    def test_staff_accounts_are_not_limited(self):
        User.objects.filter(pk=self.tenant.pk).update(is_staff=True)

        resp = self.client.get(reverse("track_contact", args=[self.new_room.id, "whatsapp"]))

        self.assertEqual(resp.status_code, 200)


class FraudReportLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_a_network_can_send_ten_reports_an_hour(self):
        url = reverse("trust:report_fraud")
        for _ in range(10):
            self.assertNotEqual(self.client.post(url, {}).status_code, 429)

        self.assertEqual(self.client.post(url, {}).status_code, 429)
        self.assertEqual(self.client.get(url).status_code, 200)


class HourlyCodeLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("new@example.com", "new@example.com", STRONG_PASSWORD)

    def ask_for_codes(self, url, session_key, cooldown_key, times):
        session = self.client.session
        session[session_key] = self.user.id
        session.save()
        responses = []
        for _ in range(times):
            cache.delete(cooldown_key)
            responses.append(self.client.post(url))
        return responses

    def test_sign_up_codes_stop_after_the_hourly_limit(self):
        responses = self.ask_for_codes(
            reverse("resend_account_otp"), "pending_user_id", f"otp_resend_{self.user.id}", CODES_MAX_PER_HOUR + 1,
        )

        self.assertTrue(all(r.status_code == 200 for r in responses[:-1]))
        self.assertEqual(responses[-1].status_code, 429)
        self.assertEqual(responses[-1].json()["message"], CODES_LIMIT_MESSAGE)
        self.assertEqual(len(mail.outbox), CODES_MAX_PER_HOUR)

    def test_new_device_codes_stop_after_the_hourly_limit(self):
        Profile.objects.filter(user=self.user).update(is_email_verified=True, is_phone_verified=True)
        responses = self.ask_for_codes(
            reverse("resend_device_otp"), "pending_device_user_id",
            f"device_otp_resend_{self.user.id}", CODES_MAX_PER_HOUR + 1,
        )

        self.assertEqual(responses[-1].status_code, 429)
        self.assertEqual(len(mail.outbox), CODES_MAX_PER_HOUR)

    def test_signing_up_again_says_so_when_the_limit_is_reached(self):
        from .tests_onboarding_fixes import signup_data

        for _ in range(CODES_MAX_PER_HOUR):
            cache.delete(f"otp_resend_{self.user.id}")
            self.client.post(reverse("register"), signup_data(email="new@example.com"))
        cache.delete(f"otp_resend_{self.user.id}")

        resp = self.client.post(reverse("register"), signup_data(email="new@example.com"), follow=True)

        self.assertTrue(any(CODES_LIMIT_MESSAGE in m for m in message_texts(resp)))
        self.assertEqual(len(mail.outbox), CODES_MAX_PER_HOUR)


def png(size=(400, 300)):
    buf = io.BytesIO()
    Image.new("RGB", size, (80, 80, 80)).save(buf, "PNG")
    return buf.getvalue()


class GuestHousePhotoTests(TestCase):
    def setUp(self):
        from stays.tests_copy import make_house, make_user

        cache.clear()
        self.host = make_user("host@example.com", role="landlord")
        self.house = make_house(self.host)
        self.client.force_login(self.host)

    @patch("cloudinary.uploader.upload_resource")
    def test_a_bad_file_is_skipped_and_a_good_one_watermarked(self, upload_resource):
        upload_resource.return_value = CloudinaryResource(
            "stays/new", format="jpg", type="upload", resource_type="image", version="1",
        )
        resp = self.client.post(reverse("stays:upload_guesthouse_images", args=[self.house.id]), {
            "images": [
                SimpleUploadedFile("notes.jpg", b"not an image", content_type="image/jpeg"),
                SimpleUploadedFile("room.png", png(), content_type="image/png"),
            ],
        })

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(GuestHouseImage.objects.filter(guesthouse=self.house).count(), 1)
        sent = upload_resource.call_args.args[0]
        self.assertEqual(sent.name, "room.jpg")
        self.assertEqual(Image.open(io.BytesIO(sent.read())).format, "JPEG")
        self.assertTrue(any("1 file couldn't be added" in m for m in message_texts(resp)))

    @patch("cloudinary.uploader.upload_resource", side_effect=OSError("Cloudinary timeout"))
    def test_a_storage_failure_does_not_crash_the_page(self, _upload):
        resp = self.client.post(reverse("stays:upload_guesthouse_images", args=[self.house.id]), {
            "images": [SimpleUploadedFile("room.png", png(), content_type="image/png")],
        })

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(GuestHouseImage.objects.count(), 0)


class RandAmountTests(TestCase):
    def test_room_emails_use_a_thousands_separator(self):
        from django.template.loader import render_to_string

        room = Room(title="Room", price=12500, location="Mamelodi")
        html = render_to_string("emails/room_live.html", {"room": room, "user": User(first_name="Sipho")})

        self.assertIn("R12,500", html)
