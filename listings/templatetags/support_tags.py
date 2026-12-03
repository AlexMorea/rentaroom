"""
The WhatsApp support link: opens a chat with our support number and
nothing typed in - people write their own message.

(It used to start the message with a tag like "[Rooms4You app · Browse
rooms]"; that's gone at the owner's request. support_source_label is kept
for anything that still wants to name the page someone was on.)
"""
from django import template
from django.conf import settings

register = template.Library()

# Friendly names for the pages people most often ask for help from.
# Anything not listed falls back to the page's address.
PAGE_LABELS = {
    "home": "Home page",
    "room_list": "Browse rooms",
    "room_detail": "Room page",
    "register": "Sign up",
    "login": "Log in",
    "verify_account": "Verification code",
    "verify_device": "Device code",
    "google_complete_profile": "Google sign-up",
    "password_reset": "Forgot password",
    "become_landlord": "Become a landlord",
    "create_room": "Post a room",
    "edit_room": "Edit room",
    "upload_room_images": "Add photos",
    "edit_room_images": "Manage photos",
    "dashboard": "Landlord dashboard",
    "landlord_rooms": "My rooms",
    "inbox": "Messages",
    "conversation_thread": "Chat",
    "profile": "Profile",
    "edit_profile": "Edit profile",
    "account_settings": "Settings",
    "support": "Help page",
    "contact": "Contact page",
}

MAX_TITLE_CHARS = 60


def support_source_label(request, room=None) -> str:
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", "") or ""
    label = PAGE_LABELS.get(name) or getattr(request, "path", "") or "app"

    room_id = getattr(room, "pk", None)
    if room_id:
        if name == "room_detail":
            title = (getattr(room, "title", "") or "").strip()
            if len(title) > MAX_TITLE_CHARS:
                title = title[: MAX_TITLE_CHARS - 1].rstrip() + "…"
            label = f"Room #{room_id}: {title}" if title else f"Room #{room_id}"
        else:
            label = f"{label} · Room #{room_id}"
    return label


def support_whatsapp_link() -> str:
    return f"https://wa.me/{settings.SUPPORT_WHATSAPP_NUMBER}"


@register.simple_tag(takes_context=True)
def support_whatsapp_url(context):
    return support_whatsapp_link()


def format_sa_number(number: str) -> str:
    """27717243852 -> "071 724 3852". Anything that isn't a South African
    mobile in that form comes back as +<digits>, unformatted."""
    digits = "".join(ch for ch in (number or "") if ch.isdigit())
    if digits.startswith("27") and len(digits) == 11:
        local = "0" + digits[2:]
        return f"{local[:3]} {local[3:6]} {local[6:]}"
    return f"+{digits}" if digits else ""


@register.simple_tag
def support_whatsapp_display():
    """The support number as people read it, from the same setting as the link."""
    return format_sa_number(settings.SUPPORT_WHATSAPP_NUMBER)
