"""
Room view tracking (Room.hits + a RoomStat "view" row).

Before: every room page view started a new thread that opened its own
Postgres connection to write one RoomStat row - under a traffic spike,
a new database connection per page view (Render's Postgres caps the
whole database at ~100), plus an UPDATE of the room's hit counter on
every refresh.

Now: two small writes on the request's own (already open) connection,
in one transaction, at most once per visitor per room per
VIEW_DEDUPE_SECONDS. Refreshing, going back and forth, or a bot
hammering one listing no longer inflates its ranking, and crawlers /
link-preview fetchers (Googlebot, WhatsApp, TikTok, Facebook) aren't
counted as views at all.
"""
import hashlib
import logging
import re

from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.db.models import F

from utils.net import client_ip

logger = logging.getLogger(__name__)

VIEW_DEDUPE_SECONDS = 30 * 60

_BOT_UA = re.compile(
    r"bot|crawl|spider|slurp|preview|facebookexternalhit|whatsapp|telegram|"
    r"bytespider|tiktok|headless|lighthouse|python-requests|curl|wget|httpclient",
    re.I,
)


def is_bot(request) -> bool:
    ua = request.META.get("HTTP_USER_AGENT", "")
    return not ua or bool(_BOT_UA.search(ua))


def _visitor_key(request) -> str:
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return f"u{user.pk}"
    session = getattr(request, "session", None)
    session_key = getattr(session, "session_key", None)
    if session_key:
        return f"s{session_key}"
    raw = f"{client_ip(request)}|{request.META.get('HTTP_USER_AGENT', '')[:200]}"
    return "a" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_room_view(request, room_id) -> bool:
    """Counts one view of `room_id` for this visitor. Returns True if it
    was counted (False for a repeat within the window, or a bot). Never
    raises - analytics must not break the page."""
    from .models import Room, RoomStat

    if is_bot(request):
        return False

    if not cache.add(f"roomview:{room_id}:{_visitor_key(request)}", 1, timeout=VIEW_DEDUPE_SECONDS):
        return False

    user = getattr(request, "user", None)
    user_id = user.pk if user is not None and user.is_authenticated else None
    try:
        with transaction.atomic():
            Room.objects.filter(pk=room_id).update(hits=F("hits") + 1)
            RoomStat.objects.create(room_id=room_id, user_id=user_id, stat_type="view")
    except DatabaseError:
        logger.warning("Failed to record a view for room %s", room_id, exc_info=True)
        return False
    return True


def record_once(room, user, stat_type) -> bool:
    """A one-per-user RoomStat (contact taps, "success"). Returns True if
    this call created it.

    Used to be RoomStat.objects.get_or_create(). RoomStat has no unique
    constraint (views repeat by design), so two simultaneous taps could
    both create a row - and from then on get_or_create raised
    MultipleObjectsReturned, a permanent 500 for that tenant on that
    button. This never raises on duplicates."""
    from .models import RoomStat

    if RoomStat.objects.filter(room=room, user=user, stat_type=stat_type).exists():
        return False
    RoomStat.objects.create(room=room, user=user, stat_type=stat_type)
    return True
