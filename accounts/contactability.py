"""
Who Rooms4You may contact.

A suspended or deactivated account gets no emails, push notifications or
WhatsApp messages from the site: no listing nudges, digests, enquiry or
message alerts, waitlist news. Only "essential" security emails still go
out (sign-in codes, password reset, email-change alerts), since a landlord
suspended over an unpaid fee may still need to sign in to sort it out; and
the suspension notice itself, which is sent separately.

The check runs inside the senders (utils/email.py, accounts/push.py,
utils/whatsapp.py), so a new email added later can't forget it.
"""
import logging

logger = logging.getLogger(__name__)


def is_suspended(user) -> bool:
    """True for a deactivated login (Trust & Safety suspension or a
    deleted account) or a suspended membership."""
    if user is None:
        return False
    if not getattr(user, "is_active", True):
        return True

    from .models import Membership

    membership = Membership.objects.filter(user_id=user.pk).only("status", "is_active").first()
    return bool(membership and (membership.status == "suspended" or not membership.is_active))


def email_is_suspended(email: str) -> bool:
    """True when every account using `email` is suspended. Addresses that
    aren't an account (the safety inbox, a new address being confirmed)
    are never blocked."""
    from django.contrib.auth.models import User

    users = list(User.objects.filter(email__iexact=(email or "").strip()))
    return bool(users) and all(is_suspended(user) for user in users)
