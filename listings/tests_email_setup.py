"""
Email set-up: replies reach a person, and the Trust pages list only the
addresses Rooms4You actually uses.
"""
import json
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMessage
from django.test import TestCase, override_settings
from django.urls import reverse

from listings.email_backend import BrevoEmailBackend


def sent_payload(message):
    response = MagicMock(status=201)
    response.read.return_value = b"{}"
    response.__enter__.return_value = response
    with patch.dict("os.environ", {"BREVO_API_KEY": "test-key"}), \
            patch("listings.email_backend.urllib.request.urlopen", return_value=response) as urlopen:
        BrevoEmailBackend().send_messages([message])
    return json.loads(urlopen.call_args.args[0].data)


@override_settings(DEFAULT_FROM_EMAIL="Rooms4You <no-reply@rooms4you.co.za>", DEFAULT_REPLY_TO_EMAIL="support@rooms4you.co.za")
class BrevoReplyToTests(TestCase):
    def test_contact_form_reply_goes_to_the_visitor(self):
        # Brevo used to drop this, so staff replies went to the site's own address.
        message = EmailMessage("Hi", "Question", to=["hello@rooms4you.co.za"], reply_to=["Thandi <thandi@example.com>"])
        self.assertEqual(sent_payload(message)["replyTo"], {"email": "thandi@example.com", "name": "Thandi"})

    def test_automatic_emails_reply_to_support(self):
        message = EmailMessage("Your code", "123456", to=["tenant@example.com"])
        payload = sent_payload(message)
        self.assertEqual(payload["replyTo"], {"email": "support@rooms4you.co.za"})
        self.assertEqual(payload["sender"]["email"], "no-reply@rooms4you.co.za")


class OfficialAddressesTests(TestCase):
    def test_only_addresses_in_use_are_listed_with_their_job(self):
        resp = self.client.get(reverse("trust:official_communication"))
        self.assertNotContains(resp, "info@rooms4you.co.za")
        self.assertContains(resp, "support@rooms4you.co.za</strong>: help with your account")
        self.assertContains(resp, "safety@rooms4you.co.za</strong>: report a scam")
        self.assertContains(resp, "privacy@rooms4you.co.za</strong>: your personal information")

    def test_trust_centre_summary_matches(self):
        resp = self.client.get(reverse("trust:home"))
        self.assertNotContains(resp, "info@rooms4you.co.za")
        self.assertContains(resp, "safety@rooms4you.co.za (report a scam)")
