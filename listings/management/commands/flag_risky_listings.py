from django.conf import settings
from django.core.management.base import BaseCommand
from django.urls import reverse
from django.utils import timezone

from listings.models import Room
from listings.risk import FLAG_LABELS, LEVEL_HIGH, assess_rooms
from utils.email import send_template_email


class Command(BaseCommand):
    """Re-checks the scam warning signs on recent listings (hourly, see
    listings/scheduler.py) and emails the safety team once about each
    listing that newly reaches "high". Flags only - nothing is hidden.
    Without --force it only reports."""

    help = "Flag listings that show scam warning signs, and email the safety team about new high-risk ones."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Save the results and send the email.")

    def handle(self, *args, **options):
        force = options["force"]
        results = assess_rooms(save=force)
        high = [pk for pk, result in results.items() if result.level == LEVEL_HIGH]
        self.stdout.write(f"Checked {len(results)} listing(s): {len(high)} high risk.")

        if not force:
            return

        new_high = list(
            Room.objects.filter(pk__in=high, risk_alerted_at__isnull=True, risk_reviewed_at__isnull=True)
            .select_related("owner")
            .order_by("-risk_score", "-created_at")
        )
        if not new_high:
            return

        base = getattr(settings, "SITE_URL", "https://www.rooms4you.co.za").rstrip("/")
        rows = [
            {
                "room": room,
                "labels": [FLAG_LABELS.get(f["code"], f["code"]) for f in room.risk_flags],
                "admin_url": base + reverse("admin:listings_room_change", args=[room.pk]),
            }
            for room in new_high
        ]
        queue_url = base + reverse("admin:listings_room_changelist") + "?needs_review=yes"
        send_template_email(
            subject=f"{len(rows)} listing{'' if len(rows) == 1 else 's'} flagged for review",
            to_email=settings.SAFETY_TEAM_EMAIL,
            template="emails/staff_flagged_listings.html",
            context={"rows": rows, "queue_url": queue_url},
            essential=True,
        )
        Room.objects.filter(pk__in=[r.pk for r in new_high]).update(risk_alerted_at=timezone.now())
        self.stdout.write(f"Emailed the safety team about {len(rows)} new high-risk listing(s).")
