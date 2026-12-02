"""
Helping unverified landlords get the Verified badge.

Verification happens on WhatsApp with our support team (no ID documents
yet): a photo of the room taken that day, a location pin sent from the
property, and for agents and agencies their PPRA / FFC number. Name and
home address already come from signup.
"""
from __future__ import annotations

from datetime import timedelta

from django.conf import settings

# Days between reminders: the first a day after their first listing,
# then 2, 4 and every 7 days after that, up to MAX_REMINDERS.
REMINDER_GAPS_DAYS = (1, 2, 4)
REMINDER_GAP_AFTER_DAYS = 7
MAX_REMINDERS = 10


def reminder_gap(sent: int) -> timedelta:
    days = REMINDER_GAPS_DAYS[sent] if sent < len(REMINDER_GAPS_DAYS) else REMINDER_GAP_AFTER_DAYS
    return timedelta(days=days)


def needed_items(profile) -> list[str]:
    items = [
        "a photo of your room, taken today",
        "your location pin, sent from the property (WhatsApp: attach, then Location)",
        "the property's street address, if it isn't on your listing",
    ]
    if profile.is_agent_or_agency:
        items.append("your PPRA registration or Fidelity Fund Certificate number")
    return items


def whatsapp_url(user) -> str:
    """Opens a WhatsApp chat with support - nothing typed in; the
    landlord writes their own message and sends the photo and pin."""
    return f"https://wa.me/{settings.SUPPORT_WHATSAPP_NUMBER}"
