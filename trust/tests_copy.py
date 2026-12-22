"""
Trust Centre and legal pages: the copy says what the code does.

- No promises of features that don't exist ("coming soon", Protected
  Payments, a Trust Score), no slogans, and no on-hold products.
- The official website is the www address the site redirects to.
- The fake-website warning describes patterns instead of naming domains
  that may belong to real businesses.
- The Verification page describes the real process (WhatsApp, photo and
  location pin), and the report form shows "(optional)" once per field.
"""
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from trust.models import FraudReport

PAGES = (
    "trust:home", "trust:official_communication", "trust:stay_safe", "trust:renting_safely",
    "trust:verification", "trust:fraud_alerts", "trust:report_fraud",
    "terms", "privacy", "pricing_refunds", "safety",
)


class TrustAndLegalCopyTests(TestCase):
    def test_pages_make_no_promises_or_slogans(self):
        for name in PAGES:
            body = self.client.get(reverse(name)).content.decode()
            lower = body.lower()
            for text in ("coming soon", "protected payments", "trust score", "free forever",
                         "connecting spaces to faces", "your trust is our infrastructure",
                         "still on the roadmap"):
                self.assertNotIn(text, lower, f"{name}: {text}")
            for text in ("Trust Center", "Bakkie4You", "Guardian4You", "Guardian safety"):
                self.assertNotIn(text, body, f"{name}: {text}")

    def test_official_website_is_the_www_address(self):
        resp = self.client.get(reverse("trust:official_communication"))

        self.assertContains(resp, "https://www.rooms4you.co.za")
        self.assertContains(resp, "<title>Official communication | Rooms4You</title>", html=True)
        for domain in ("roomsforyou.co.za", "rooms4you-sa.com", "rooms4you-app.co.za", "rooms4you-support.com"):
            self.assertNotContains(resp, domain)

    def test_social_accounts_link_to_the_real_profiles(self):
        tiktok = 'href="https://www.tiktok.com/@rooms4youza"'
        official = self.client.get(reverse("trust:official_communication"))
        self.assertContains(official, tiktok)
        self.assertContains(official, 'href="https://instagram.com/rooms4youza"')
        self.assertContains(official, 'href="https://facebook.com/rooms4youza"')
        # The footer is on every page, so check it on the home page.
        # It links only accounts the Official communication page lists.
        home = self.client.get(reverse("trust:home"))
        self.assertContains(home, tiktok)
        self.assertNotContains(home, "x.com/rooms4youza")

    def test_verification_page_describes_the_whatsapp_process(self):
        resp = self.client.get(reverse("trust:verification"))

        self.assertContains(resp, "location pin sent from the property")
        self.assertContains(resp, "071 724 3852")
        self.assertNotContains(resp, "Submit the requested verification information")

    def test_report_form_says_optional_once(self):
        resp = self.client.get(reverse("trust:report_fraud"))

        self.assertContains(resp, "Your email or phone, so we can follow up")
        self.assertContains(resp, "Advert link or address")
        self.assertNotContains(resp, "(optional, so we can follow up)")
        self.assertNotContains(resp, "(if any)")

    def test_privacy_policy_lists_whatsapp_and_names_the_officer_plainly(self):
        resp = self.client.get(reverse("privacy"))

        self.assertContains(resp, "Meta (WhatsApp)")
        self.assertContains(resp, "Alex Morea")
        self.assertNotContains(resp, "MathMetiX")

    def test_tenant_unreachable_category_reads_plainly(self):
        report = FraudReport(category=FraudReport.CATEGORY_TENANT_UNREACHABLE)

        self.assertEqual(report.get_category_display(), "Tenant can't be reached")


class ErrorPageTitleTests(TestCase):
    def test_error_pages_use_the_site_title_format(self):
        for code, title in (("400", "Bad request"), ("403", "No access"),
                            ("404", "Page not found"), ("500", "Something went wrong")):
            html = render_to_string(f"{code}.html")
            self.assertIn(f"<title>{title} | Rooms4You</title>", html, code)
