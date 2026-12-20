"""Crawlers we've chosen to block (settings.BLOCKED_BOT_AGENTS) are told
to stay out in robots.txt and refused by BlockedBotMiddleware, while
people and search engines are not affected."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from listings.models import Profile, Room

AMAROOMS = "AmaRoomsBot/1.0 (+https://amarooms.zareg.co.za/bot.html)"
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
PHONE = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"


def make_room():
    owner = User.objects.create_user("landlord@example.com", "landlord@example.com", "Blue7Taxi!Rain", first_name="Thandi")
    Profile.objects.filter(user=owner).update(role="landlord", phone_number="0821234567")
    return Room.objects.create(
        owner=owner, title="Neat room near the station", description="Clean room with its own entrance.",
        location="Mabopane, Pretoria", suburb="Mabopane", town="Mabopane", city="Pretoria",
        full_address="12 Example Street", postal_code="0190", room_type="Single Room",
        contact_phone="0821234567", price=1600, total_units=1, available_units=1,
    )


class BlockedBotTests(TestCase):
    def setUp(self):
        self.room = make_room()

    def test_robots_txt_tells_amaroomsbot_to_stay_out(self):
        body = self.client.get("/robots.txt").content.decode()
        self.assertIn("User-agent: AmaRoomsBot\nDisallow: /\n", body)
        # Everyone else keeps the usual rules.
        self.assertIn("User-agent: *\nAllow: /\n", body)

    def test_amaroomsbot_can_still_read_robots_txt(self):
        res = self.client.get("/robots.txt", HTTP_USER_AGENT=AMAROOMS)
        self.assertEqual(res.status_code, 200)
        self.assertIn("User-agent: AmaRoomsBot", res.content.decode())

    def test_amaroomsbot_is_refused_room_pages_and_the_sitemap(self):
        for url in (reverse("room_detail", args=[self.room.pk]), reverse("room_list"), "/sitemap.xml", "/"):
            res = self.client.get(url, HTTP_USER_AGENT=AMAROOMS)
            self.assertEqual(res.status_code, 403, url)
            self.assertNotIn(self.room.title, res.content.decode())

    def test_match_ignores_case(self):
        res = self.client.get(reverse("room_detail", args=[self.room.pk]), HTTP_USER_AGENT="amaroomsbot/2.0")
        self.assertEqual(res.status_code, 403)

    def test_people_and_search_engines_are_not_affected(self):
        url = reverse("room_detail", args=[self.room.pk])
        for agent in (PHONE, GOOGLEBOT, ""):
            self.assertEqual(self.client.get(url, HTTP_USER_AGENT=agent).status_code, 200, agent)

    def test_health_check_still_answers(self):
        self.assertEqual(self.client.get("/healthz", HTTP_USER_AGENT=AMAROOMS).status_code, 200)

    @override_settings(BLOCKED_BOT_AGENTS=[])
    def test_nothing_is_blocked_when_the_list_is_empty(self):
        url = reverse("room_detail", args=[self.room.pk])
        self.assertEqual(self.client.get(url, HTTP_USER_AGENT=AMAROOMS).status_code, 200)
        self.assertNotIn("AmaRoomsBot", self.client.get("/robots.txt").content.decode())
