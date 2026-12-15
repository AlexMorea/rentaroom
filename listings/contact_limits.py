"""
How many new rooms one account can get in touch about in a day.

Tapping Call or WhatsApp reveals the landlord's real number, and "I'm
interested" or a chat message lands in their inbox. A genuine tenant
contacts a handful of rooms a day; a scraper or spammer with one account
could otherwise collect every landlord's number, or message all of them,
in an evening. Rooms they've already been in touch with are never
blocked, so ongoing conversations and repeat calls keep working.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from .models import Contact

logger = logging.getLogger(__name__)

NEW_ROOMS_PER_DAY = 30

LIMIT_MESSAGE = (
    f"You've contacted {NEW_ROOMS_PER_DAY} rooms today, the most we allow in a day "
    "to keep landlords safe from spam. You can contact more rooms tomorrow, and you can "
    "still reply to landlords you're already talking to."
)


def new_contact_blocked(user, room) -> bool:
    """True if this account has reached today's limit and `room` would be
    a new one. Staff accounts aren't limited."""
    if user.is_staff:
        return False
    if Contact.objects.filter(user=user, room=room).exists():
        return False
    since = timezone.now() - timedelta(days=1)
    recent = Contact.objects.filter(user=user, created_at__gte=since).count()
    if recent < NEW_ROOMS_PER_DAY:
        return False
    logger.warning("Daily contact limit reached: user %s, room %s", user.pk, room.pk)
    return True
