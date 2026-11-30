"""
Every email uses the shared professional layout, with its styles copied
onto the elements (so mail apps that strip <style> still show the design)
and a clean plain-text part.
"""
import pathlib

from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.template.loader import get_template
from django.test import TestCase
from django.urls import reverse

from utils.email import html_to_text, render_email, send_template_email

EMAIL_DIR = pathlib.Path(settings.BASE_DIR) / "listings" / "templates" / "emails"


class EmailTemplateTests(TestCase):
    def test_every_email_template_compiles_and_has_a_label(self):
        for path in sorted(EMAIL_DIR.glob("*.html")):
            get_template(f"emails/{path.name}")
            if path.name != "base_email.html":
                self.assertIn("{% block eyebrow %}", path.read_text(), path.name)

    def test_styles_are_inlined_and_company_footer_is_filled(self):
        user = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain", first_name="Lerato")
        html = render_email("emails/otp.html", {"user": user, "otp": "483920"})
        self.assertIn('class="otp-box"', html)
        self.assertRegex(html, r'class="otp-box"[^>]*style="[^"]*letter-spacing: 8px')
        self.assertIn("4You (Pty) Ltd", html)
        self.assertIn("never ask for your password", html)

    def test_plain_text_has_no_markup_or_hidden_preview_spacers(self):
        user = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain", first_name="Lerato")
        text = html_to_text(render_email("emails/otp.html", {"user": user, "otp": "483920"}))
        self.assertIn("483920", text)
        self.assertNotIn("<", text)
        self.assertNotIn("͏", text)
        self.assertTrue(text.startswith("Account security"))

    def test_sent_email_has_both_parts(self):
        User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain")
        send_template_email("Your code", "t@example.com", "emails/otp.html", {"otp": "123456"})
        message = mail.outbox[0]
        self.assertIn("123456", message.body)
        self.assertIn("text/html", message.alternatives[0][1])


class PasswordResetEmailTests(TestCase):
    def test_reset_email_uses_the_layout_and_a_clean_text_part(self):
        cache.clear()
        User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain", first_name="Lerato")

        self.client.post(reverse("password_reset"), {"email": "t@example.com"})

        message = mail.outbox[0]
        self.assertEqual(message.subject, "Reset your Rooms4You password")
        html = message.alternatives[0][0]
        self.assertIn("Choose a new password", html)
        self.assertRegex(html, r'class="btn"[^>]*style="[^"]*background-color: #0B6FBF')
        self.assertNotIn("<", message.body)  # used to be the raw HTML template
        self.assertIn("/reset/", message.body)


class NoReplyWordingTests(TestCase):
    def test_emails_never_ask_people_to_reply(self):
        user = User.objects.create_user("t@example.com", "t@example.com", "Blue7Taxi!Rain", first_name="Lerato")
        for template, context in (
            ("emails/otp.html", {"user": user, "otp": "123456"}),
            ("emails/complete_listing_nudge.html", {"user": user, "app_url": "/"}),
            ("emails/confirm_email_change.html", {"user": user, "new_email": "n@example.com"}),
        ):
            html = render_email(template, context).lower()
            self.assertNotIn("reply to this email", html, template)
            self.assertNotIn("just reply", html, template)
            self.assertIn("support@rooms4you.co.za", html, template)
        self.assertIn("replies aren't monitored", render_email("emails/otp.html", {"user": user, "otp": "1"}))
