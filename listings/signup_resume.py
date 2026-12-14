"""
Picking a sign-up back up from an email.

People who sign up but never enter their 6-digit code get a "finish
creating your account" email (remind_unfinished_signups). Its button holds
a signed link: tapping it and confirming proves they own the inbox - the
same thing the code proves - so the account is verified and they're
signed in, on whatever device they opened the email on.

The link carries the account's email address, so it stops working if the
address changes, and it expires after LINK_DAYS.
"""
from __future__ import annotations

from datetime import timedelta

from django.core import signing
from django.urls import reverse

SALT = "rooms4you.finish-signup"
LINK_DAYS = 7
SITE = "https://www.rooms4you.co.za"

# When each reminder goes out, counted from sign-up.
REMINDER_AFTER = (timedelta(hours=2), timedelta(days=1), timedelta(days=3), timedelta(days=7))
# Nobody who signed up longer ago than this gets one.
GIVE_UP_AFTER = timedelta(days=30)


def make_token(user) -> str:
    return signing.dumps({"u": user.pk, "e": (user.email or "").lower()}, salt=SALT)


def read_token(token: str):
    """The account the link is for, or None if it's broken, expired or
    no longer matches the account's email."""
    from django.contrib.auth.models import User

    try:
        data = signing.loads(token, salt=SALT, max_age=LINK_DAYS * 24 * 3600)
    except signing.BadSignature:
        return None
    user = User.objects.filter(pk=data.get("u")).select_related("profile").first()
    if user is None or (user.email or "").lower() != data.get("e"):
        return None
    return user


def resume_url(user) -> str:
    return SITE + reverse("finish_signup", args=[make_token(user)])


def unfinished_state(user) -> str | None:
    """Whether this account is a sign-up that was never finished, and how
    to pick it back up:

    "code"   - signed up with email and password but never entered the
               6-digit code (so the email was never confirmed);
    "google" - started with Google but stopped before the profile step;
    None     - a finished account, or one that's been switched off.
    """
    if not user.is_active:
        return None
    membership = getattr(user, "membership", None)
    if membership is not None and membership.status == "suspended":
        return None
    profile = getattr(user, "profile", None)
    if profile is not None and profile.is_phone_verified:
        return None
    if profile is not None and profile.is_email_verified and not user.has_usable_password():
        return "google"
    return "code"
