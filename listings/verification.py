"""
Helping unverified landlords get the Verified badge.

Verification happens on WhatsApp with our support team (no ID documents
yet): a photo of the room taken that day, a location pin sent from the
property, and for agents and agencies their PPRA / FFC number. Name and
home address already come from signup.
"""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.urls import reverse

SITE = "https://www.rooms4you.co.za"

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
    """Opens a WhatsApp chat with support, with the message started."""
    profile = getattr(user, "profile", None)
    room = user.rooms.order_by("created_at").first() if hasattr(user, "rooms") else None
    name = f"{user.first_name} {user.last_name}".strip() or user.email
    lines = [
        "[Rooms4You app · Get verified]",
        "Hi Rooms4You, I'd like to get my Verified badge.",
        f"Name: {name}",
        f"Email: {user.email}",
    ]
    if room is not None:
        lines.append(f"My listing: {SITE}{reverse('room_detail', args=[room.pk])}")
    if profile is not None and profile.is_agent_or_agency:
        lines.append(f"PPRA / FFC number: {profile.ppra_number or '(adding it here)'}")
    lines.append("I'll send a photo of the room taken today and my location pin from the property.")
    return f"https://wa.me/{settings.SUPPORT_WHATSAPP_NUMBER}?text={quote(chr(10).join(lines))}"
