"""Continue with Google: checking Google's answer, coping with network
trouble, and answering the page's script in JSON so it can say what's
happening instead of looking frozen."""

import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.devices import DEVICE_COOKIE_NAME
from listings.models import Profile
from listings.views import auth_views
from listings.views.auth_views import GoogleUnavailable, _verify_google_credential

CLIENT_ID = "test-client.apps.googleusercontent.com"
GOOGLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JSON_HEADERS = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest", "HTTP_ACCEPT": "application/json"}


def google_token(key=GOOGLE_KEY, **overrides):
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1234567890",
        "email": "thandi@example.com",
        "email_verified": True,
        "given_name": "Thandi",
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def keys_found():
    """Google's key set, as if fetched and cached."""
    client = Mock()
    client.get_signing_key_from_jwt.return_value = SimpleNamespace(key=GOOGLE_KEY.public_key())
    return patch.object(auth_views, "_google_key_client", return_value=client)


def keys_unreachable():
    client = Mock()
    client.get_signing_key_from_jwt.side_effect = jwt.PyJWKClientConnectionError("timed out")
    return patch.object(auth_views, "_google_key_client", return_value=client)


def tokeninfo_reply(status=200, body=None):
    resp = Mock(status_code=status)
    resp.json.return_value = body or {}
    return resp


@override_settings(GOOGLE_OAUTH_CLIENT_ID=CLIENT_ID)
class CheckingGoogleAnswerTests(TestCase):
    def setUp(self):
        sleep = patch.object(auth_views.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_valid_sign_in_is_checked_without_calling_google(self):
        with keys_found(), patch.object(auth_views.requests, "get", side_effect=AssertionError("no network")):
            data = _verify_google_credential(google_token())
        assert data is not None
        self.assertEqual(data["email"], "thandi@example.com")

    def test_rejects_bad_sign_ins(self):
        an_hour_ago = int(time.time()) - 3600
        cases = {
            "another site's token": google_token(aud="someone-else"),
            "not from Google": google_token(iss="https://evil.example"),
            "expired": google_token(iat=an_hour_ago - 60, exp=an_hour_ago),
            "unverified email": google_token(email_verified=False),
            "forged signature": google_token(key=OTHER_KEY),
            "no expiry": google_token(exp=None),
            "not a token": "x",
        }
        with keys_found():
            for name, token in cases.items():
                with self.subTest(name):
                    self.assertIsNone(_verify_google_credential(token))

    def test_slightly_wrong_phone_clock_is_fine(self):
        future = int(time.time()) + 60
        with keys_found():
            self.assertIsNotNone(_verify_google_credential(google_token(iat=future, exp=future + 3600)))

    def test_keys_unreachable_falls_back_to_tokeninfo(self):
        body = {"aud": CLIENT_ID, "iss": "accounts.google.com", "email_verified": "true", "email": "t@example.com"}
        with keys_unreachable(), patch.object(auth_views.requests, "get", return_value=tokeninfo_reply(200, body)):
            data = _verify_google_credential(google_token())
        assert data is not None
        self.assertEqual(data["email"], "t@example.com")

    def test_tokeninfo_fallback_still_checks_the_audience(self):
        body = {"aud": "someone-else", "iss": "accounts.google.com", "email_verified": "true", "email": "t@example.com"}
        with keys_unreachable(), patch.object(auth_views.requests, "get", return_value=tokeninfo_reply(200, body)):
            self.assertIsNone(_verify_google_credential(google_token()))

    def test_tokeninfo_retries_once_after_a_network_error(self):
        body = {"aud": CLIENT_ID, "iss": "accounts.google.com", "email_verified": "true", "email": "t@example.com"}
        replies = [requests.ConnectionError("reset"), tokeninfo_reply(200, body)]
        with keys_unreachable(), patch.object(auth_views.requests, "get", side_effect=replies) as get:
            self.assertIsNotNone(_verify_google_credential(google_token()))
        self.assertEqual(get.call_count, 2)

    def test_google_down_is_reported_as_unavailable_not_as_a_bad_sign_in(self):
        with keys_unreachable(), patch.object(auth_views.requests, "get", return_value=tokeninfo_reply(503)):
            with self.assertRaises(GoogleUnavailable):
                _verify_google_credential(google_token())

    def test_tokeninfo_saying_no_is_final(self):
        with keys_unreachable(), patch.object(auth_views.requests, "get", return_value=tokeninfo_reply(400)) as get:
            self.assertIsNone(_verify_google_credential(google_token()))
        self.assertEqual(get.call_count, 1)


@override_settings(GOOGLE_OAUTH_CLIENT_ID=CLIENT_ID)
class GoogleSignInPageAnswersTests(TestCase):
    """The page's script posts with fetch and gets JSON back."""

    def post(self, data=None, **headers):
        return self.client.post(reverse("google_auth"), {"credential": "token"}, **headers)

    def claims(self, email="thandi@example.com"):
        return patch.object(auth_views, "_verify_google_credential", return_value={"email": email, "given_name": "Thandi"})

    def test_new_person_gets_the_next_page_as_json(self):
        with self.claims():
            resp = self.post(**JSON_HEADERS)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"redirect": reverse("google_complete_profile")})
        self.assertIn("google_pending_user_id", self.client.session)

    def test_returning_person_is_signed_in_and_the_device_cookie_is_kept(self):
        user = User.objects.create_user("thandi@example.com", "thandi@example.com", "pw-unused-123!")
        Profile.objects.filter(user=user).update(
            role="tenant", is_email_verified=True, is_phone_verified=True,
            device_check_waived_until=timezone.now() + timedelta(hours=1),
        )
        with self.claims():
            resp = self.post(**JSON_HEADERS)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("redirect", resp.json())
        self.assertIn(DEVICE_COOKIE_NAME, resp.cookies)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_bad_sign_in_is_an_inline_error_not_a_reload(self):
        with patch.object(auth_views, "_verify_google_credential", return_value=None):
            resp = self.post(**JSON_HEADERS)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "Google sign-in didn't work. Please try again.")

    def test_google_down_says_try_again(self):
        with patch.object(auth_views, "_verify_google_credential", side_effect=GoogleUnavailable()):
            resp = self.post(**JSON_HEADERS)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Google didn't answer in time", resp.json()["error"])

    def test_plain_form_post_still_redirects(self):
        with patch.object(auth_views, "_verify_google_credential", side_effect=GoogleUnavailable()):
            resp = self.post()
        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)

    def test_login_and_signup_pages_load_the_new_button_script(self):
        for name in ("login", "register"):
            with self.subTest(name):
                page = self.client.get(reverse(name)).content.decode()
                self.assertIn("data-google-signin", page)
                self.assertIn("js/google-signin", page)
                self.assertIn(f'data-client-id="{CLIENT_ID}"', page)
                self.assertNotIn("gsi/client\" async", page)


class LoginPageWhenSignedInTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("lerato@example.com", "lerato@example.com", "pw-unused-123!")
        Profile.objects.filter(user=self.user).update(role="tenant", is_email_verified=True, is_phone_verified=True)
        self.client.force_login(self.user)

    def test_back_to_the_login_page_after_signing_in_goes_home(self):
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp["Location"], reverse("login"))

    def test_login_with_next_still_shows_the_form(self):
        # A page that refused this account sends people here to switch
        # accounts; redirecting back there would loop.
        resp = self.client.get(reverse("login") + "?next=/dashboard/")
        self.assertEqual(resp.status_code, 200)
