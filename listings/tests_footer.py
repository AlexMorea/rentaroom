"""The redesigned footer keeps every destination the old one had."""
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from listings.templatetags.support_tags import format_sa_number


class FooterTests(TestCase):
    def test_footer_links_and_details(self):
        html = self.client.get(reverse("about")).content.decode()
        footer = html[html.index('<footer class="ft"'):html.index("</footer>")]
        for url in (
            reverse("room_list"), reverse("stays:guesthouse_list"), reverse("register") + "?role=landlord",
            reverse("about"), reverse("about") + "#mission", reverse("contact"), reverse("support"),
            reverse("trust:stay_safe"), reverse("trust:home"), reverse("trust:report_fraud"),
            reverse("terms"), reverse("privacy"), reverse("pricing_refunds"), reverse("privacy") + "#cookies",
        ):
            self.assertIn(f'href="{url}"', footer, url)
        self.assertIn(f'href="{reverse("room_list")}?q=Mamelodi"', footer)
        self.assertIn("mailto:support@rooms4you.co.za", footer)
        self.assertIn("4You (Pty) Ltd", footer)
        self.assertNotIn("info@rooms4you.co.za", footer)

    @override_settings(SUPPORT_WHATSAPP_NUMBER="27717243852")
    def test_footer_shows_the_support_number_people_can_read(self):
        html = self.client.get(reverse("about")).content.decode()
        footer = html[html.index('<footer class="ft"'):html.index("</footer>")]
        self.assertIn('href="https://wa.me/27717243852"', footer)
        self.assertIn("WhatsApp 071 724 3852", footer)

    def test_footer_hides_unreleased_products_and_placeholders(self):
        html = self.client.get(reverse("about")).content.decode()
        footer = html[html.index('<footer class="ft"'):html.index("</footer>")]
        for text in ("Bakkie4You", "Guardian4You", "Android app", "iPhone app", "Careers",
                     "Connecting spaces to faces", "v1.0"):
            self.assertNotIn(text, footer, text)
        self.assertIn("Proudly South African", footer)


class FormatSANumberTests(SimpleTestCase):
    def test_international_mobile_becomes_local_groups(self):
        self.assertEqual(format_sa_number("27717243852"), "071 724 3852")
        self.assertEqual(format_sa_number("+27 71 724 3852"), "071 724 3852")

    def test_anything_else_is_left_readable(self):
        self.assertEqual(format_sa_number("447700900123"), "+447700900123")
        self.assertEqual(format_sa_number(""), "")
