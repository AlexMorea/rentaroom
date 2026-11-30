"""The redesigned footer keeps every destination the old one had."""
from django.test import TestCase
from django.urls import reverse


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
