"""Crawlers that copy pages to use elsewhere (settings.BLOCKED_BOT_AGENTS)
are told to stay out in robots.txt and refused by BlockedBotMiddleware.
Scraping tools (settings.SCRAPER_TOOL_AGENTS) are refused on GET/HEAD.
People, search engines, link previews and payment callbacks are not
affected."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from listings.models import Profile, Room

AMAROOMS = "AmaRoomsBot/1.0 (+https://amarooms.zareg.co.za/bot.html)"
PHONE = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"

# Copy pages to use elsewhere: refused.
BLOCKED = {
    "GPTBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.2; +https://openai.com/gptbot",
    "ClaudeBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0)",
    "CCBot": "CCBot/2.0 (https://commoncrawl.org/faq/)",
    "Bytespider": "Mozilla/5.0 (Linux; Android 5.0) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; Bytespider)",
    "meta-externalagent": "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
}
# Scripts and scraping tools: refused on GET/HEAD.
TOOLS = {
    "python-requests": "python-requests/2.32.3",
    "curl": "curl/8.5.0",
    "Scrapy": "Scrapy/2.11.2 (+https://scrapy.org)",
    "headless Chrome": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.0.0 Safari/537.36",
    "Go": "Go-http-client/2.0",
}
# Must keep working.
ALLOWED = {
    "phone": PHONE,
    "Googlebot": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "bingbot": "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
    "Applebot": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/13.1.1 Safari/605.1.15 (Applebot/0.1; +http://www.apple.com/go/applebot)",
    "PetalBot": "Mozilla/5.0 (Linux; Android 7.0;) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; PetalBot;+https://webmaster.petalsearch.com/site/petalbot)",
    "WhatsApp preview": "WhatsApp/2.23.20.0",
    "Facebook preview": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Telegram preview": "TelegramBot (like TwitterBot)",
    "ChatGPT search": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot",
    "no user agent": "",
}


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
        self.url = reverse("room_detail", args=[self.room.pk])

    def get(self, agent, url=None):
        return self.client.get(url or self.url, HTTP_USER_AGENT=agent)

    def test_robots_txt_tells_copying_crawlers_to_stay_out(self):
        body = self.client.get("/robots.txt").content.decode()
        for name in ("AmaRoomsBot", "GPTBot", "ClaudeBot", "CCBot", "Google-Extended", "Bytespider"):
            self.assertIn(f"User-agent: {name}\nDisallow: /\n", body)
        # Everyone else keeps the usual rules, and search engines aren't named.
        self.assertIn("User-agent: *\nAllow: /\n", body)
        for name in ("Googlebot", "bingbot", "OAI-SearchBot", "facebookexternalhit"):
            self.assertNotIn(name, body)

    def test_blocked_crawlers_can_still_read_robots_txt(self):
        res = self.client.get("/robots.txt", HTTP_USER_AGENT=AMAROOMS)
        self.assertEqual(res.status_code, 200)
        self.assertIn("User-agent: AmaRoomsBot", res.content.decode())

    def test_amaroomsbot_is_refused_room_pages_and_the_sitemap(self):
        for url in (self.url, reverse("room_list"), "/sitemap.xml", "/"):
            res = self.get(AMAROOMS, url)
            self.assertEqual(res.status_code, 403, url)
            self.assertNotIn(self.room.title, res.content.decode())

    def test_ai_training_crawlers_are_refused(self):
        for name, agent in BLOCKED.items():
            self.assertEqual(self.get(agent).status_code, 403, name)

    def test_scraping_tools_are_refused_pages(self):
        for name, agent in TOOLS.items():
            self.assertEqual(self.get(agent).status_code, 403, name)
            self.assertEqual(self.get(agent, "/sitemap.xml").status_code, 403, name)

    def test_match_ignores_case(self):
        self.assertEqual(self.get("amaroomsbot/2.0").status_code, 403)
        self.assertEqual(self.get("PYTHON-REQUESTS/2.0").status_code, 403)

    def test_people_search_engines_and_link_previews_are_not_affected(self):
        for name, agent in ALLOWED.items():
            self.assertEqual(self.get(agent).status_code, 200, name)

    def test_payment_callbacks_from_scripts_still_arrive(self):
        # PayFast posts its payment notification from a server; the block
        # only covers GET/HEAD, so the view decides (here: a bad signature).
        res = self.client.post(
            reverse("billing:payfast_notify"),
            data="payment_status=COMPLETE",
            content_type="application/x-www-form-urlencoded",
            HTTP_USER_AGENT="python-requests/2.31.0",
        )
        self.assertNotIn("This crawler is not allowed", res.content.decode())
        self.assertNotEqual(res.status_code, 403)

    def test_health_check_still_answers(self):
        self.assertEqual(self.get(AMAROOMS, "/healthz").status_code, 200)
        self.assertEqual(self.get("curl/8.5.0", "/healthz").status_code, 200)

    @override_settings(DEBUG=True)
    def test_tools_work_locally_when_debug_is_on(self):
        self.assertEqual(self.get("curl/8.5.0").status_code, 200)
        self.assertEqual(self.get(AMAROOMS).status_code, 403)

    @override_settings(BLOCKED_BOT_AGENTS=[], SCRAPER_TOOL_AGENTS=[])
    def test_nothing_is_blocked_when_the_lists_are_empty(self):
        self.assertEqual(self.get(AMAROOMS).status_code, 200)
        self.assertEqual(self.get("curl/8.5.0").status_code, 200)
        self.assertNotIn("AmaRoomsBot", self.client.get("/robots.txt").content.decode())
