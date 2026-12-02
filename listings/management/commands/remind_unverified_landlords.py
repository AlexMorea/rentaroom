from django.core.management.base import BaseCommand
from django.db.models import Min
from django.utils import timezone

from accounts.push import notify_user
from listings.models import Profile
from listings.verification import MAX_REMINDERS, needed_items, reminder_gap, whatsapp_url
from utils.email import send_template_email


class Command(BaseCommand):
    """Reminds unverified landlords, agents and agencies with a live
    listing to send what we need for the Verified badge: a day after their
    first listing, then after 2, 4 and every 7 days, up to MAX_REMINDERS.
    Stops as soon as they're verified. Daily (listings/scheduler.py).
    Without --force it only reports."""

    help = "Remind unverified landlords with live listings to get verified."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Actually send the reminders.")

    def handle(self, *args, **options):
        force = options["force"]
        now = timezone.now()

        candidates = (
            Profile.objects.filter(
                role="landlord",
                is_verified_landlord=False,
                user__is_active=True,
                user__rooms__is_available=True,
                verification_reminders_sent__lt=MAX_REMINDERS,
            )
            .exclude(user__membership__status="suspended")
            .annotate(first_listing_at=Min("user__rooms__created_at"))
            .select_related("user")
            .distinct()
        )

        due = []
        for profile in candidates:
            sent = profile.verification_reminders_sent
            since = profile.last_verification_reminder_at if sent else profile.first_listing_at
            if since and now - since >= reminder_gap(sent):
                due.append(profile)

        self.stdout.write(f"{len(due)} landlord(s) due a verification reminder.")
        if not force:
            for profile in due:
                self.stdout.write(f"  [would remind] {profile.user.email} (reminder {profile.verification_reminders_sent + 1})")
            return

        for profile in due:
            self._send(profile)
            profile.verification_reminders_sent += 1
            profile.last_verification_reminder_at = now
            profile.save(update_fields=["verification_reminders_sent", "last_verification_reminder_at"])
        self.stdout.write(self.style.SUCCESS(f"Reminded {len(due)} landlord(s)."))

    def _send(self, profile):
        user = profile.user
        first = profile.verification_reminders_sent == 0
        listings = user.rooms.filter(is_available=True).count()
        if user.email:
            send_template_email(
                subject=(
                    "Get your Verified badge on Rooms4You"
                    if first else "Reminder: your listing isn't verified yet"
                ),
                to_email=user.email,
                template="emails/verify_reminder.html",
                context={
                    "user": user,
                    "profile": profile,
                    "first": first,
                    "listings": listings,
                    "needed": needed_items(profile),
                    "whatsapp_url": whatsapp_url(user),
                },
            )
        notify_user(
            user,
            title="Get your Verified badge",
            body="Tenants are told to look for verified listings. It takes about 5 minutes on WhatsApp.",
            url="/dashboard/",
        )
