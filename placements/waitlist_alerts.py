"""
Telling landlords about tenants waiting for their full rooms.

- When a tenant joins a waitlist, the landlord gets an email and a push
  notification saying who joined and how many are now waiting: at most
  one a day per landlord, so a popular room never floods their inbox.
  Later joins that day show on the dashboard and in the weekly email.
- The landlord dashboard (where landlords land after signing in) and the
  weekly email show how many are waiting for each full room.
"""
import logging
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from accounts.push import notify_user
from utils.email import send_template_email

from .models import Waitlist

logger = logging.getLogger(__name__)

ALERT_EVERY_SECONDS = 24 * 60 * 60


def waiting_by_room(landlord) -> list[dict]:
    """Each of the landlord's rooms with tenants waiting, most waiting
    first: room id and title, how many are waiting, and how many of them
    joined in the last 7 days."""
    week_ago = timezone.now() - timedelta(days=7)
    rows = (
        Waitlist.objects.filter(room__owner=landlord, status=Waitlist.STATUS_WAITING)
        .values("room_id", "room__title")
        .annotate(waiting=Count("pk"), new_this_week=Count("pk", filter=Q(created_at__gte=week_ago)))
        .order_by("-waiting", "room__title")
    )
    return [
        {
            "room_id": row["room_id"],
            "title": row["room__title"],
            "waiting": row["waiting"],
            "new_this_week": row["new_this_week"],
            "url": reverse("placements:room_waitlist", args=[row["room_id"]]),
        }
        for row in rows
    ]


def waiting_summary(landlord) -> dict:
    rooms = waiting_by_room(landlord)
    return {
        "rooms": rooms,
        "total": sum(r["waiting"] for r in rooms),
        "new_this_week": sum(r["new_this_week"] for r in rooms),
    }


def _first_alert_today(landlord_id: int) -> bool:
    try:
        return cache.add(f"waitlist-alert:v1:{landlord_id}", True, ALERT_EVERY_SECONDS)
    except Exception:  # noqa: BLE001 - if the cache is down, alerting is the safer side
        logger.warning("Could not check the waitlist alert limit", exc_info=True)
        return True


def alert_landlord_of_join(entry: Waitlist) -> None:
    """A tenant has just joined (or rejoined) the waitlist for a room.
    At most one alert per landlord a day (see ALERT_EVERY_SECONDS)."""
    room = entry.room
    landlord = room.owner
    if not _first_alert_today(landlord.pk):
        return
    waiting = Waitlist.objects.filter(room=room, status=Waitlist.STATUS_WAITING).count()
    name = entry.tenant.first_name or "A tenant"
    others = waiting - 1

    if landlord.email:
        try:
            send_template_email(
                subject=f'{name} joined the waitlist for "{room.title}"',
                to_email=landlord.email,
                template="emails/waitlist_new_join.html",
                context={
                    "landlord": landlord,
                    "room": room,
                    "name": name,
                    "waiting": waiting,
                    "others": others,
                    "waitlist_path": reverse("placements:room_waitlist", args=[room.id]),
                    "year": timezone.now().year,
                },
            )
        except Exception:  # noqa: BLE001 - the tenant has still joined; push below still goes out
            logger.warning("Failed to email landlord about waitlist entry %s", entry.pk, exc_info=True)

    notify_user(
        landlord,
        title="New on your waitlist",
        body=f'{name} joined the waitlist for "{room.title}". '
             f"{waiting} {'person is' if waiting == 1 else 'people are'} waiting now.",
        url=reverse("placements:room_waitlist", args=[room.id]),
    )
