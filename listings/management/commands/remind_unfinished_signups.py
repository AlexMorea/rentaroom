from django.core.management.base import BaseCommand
from django.utils import timezone

from listings.models import Profile
from listings.signup_resume import GIVE_UP_AFTER, LINK_DAYS, REMINDER_AFTER, resume_url
from utils.email import send_template_email


def send_finish_signup_email(profile) -> bool:
    """Emails the one-tap "finish creating your account" link. Used by
    the hourly job and by the admin action."""
    user = profile.user
    if not user.email:
        return False
    return send_template_email(
        subject="Finish creating your Rooms4You account",
        to_email=user.email,
        template="emails/finish_signup.html",
        context={"user": user, "resume_url": resume_url(user), "link_days": LINK_DAYS},
    )


class Command(BaseCommand):
    """People who signed up but never entered their code get up to four
    "finish creating your account" emails (2 hours, 1, 3 and 7 days after
    signing up), each with a one-tap link that verifies them and signs
    them in. Hourly (listings/scheduler.py). Without --force it only
    reports."""

    help = "Email people who started signing up but never verified, with a one-tap link to finish."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Actually send the emails.")

    def handle(self, *args, **options):
        force = options["force"]
        now = timezone.now()
        candidates = (
            Profile.objects.filter(
                is_email_verified=False,
                user__is_active=True,
                user__is_staff=False,
                user__date_joined__gte=now - GIVE_UP_AFTER,
                signup_reminders_sent__lt=len(REMINDER_AFTER),
            )
            .exclude(user__email="")
            .exclude(user__membership__status="suspended")
            .select_related("user")
        )

        due = [
            p for p in candidates
            if now - p.user.date_joined >= REMINDER_AFTER[p.signup_reminders_sent]
            and (p.last_signup_reminder_at is None or now - p.last_signup_reminder_at >= REMINDER_AFTER[0])
        ]
        self.stdout.write(f"{len(due)} unfinished sign-up(s) due a reminder.")
        if not force:
            return

        sent = 0
        for profile in due:
            if send_finish_signup_email(profile):
                sent += 1
            profile.signup_reminders_sent += 1
            profile.last_signup_reminder_at = now
            profile.save(update_fields=["signup_reminders_sent", "last_signup_reminder_at"])
        self.stdout.write(self.style.SUCCESS(f"Sent {sent} finish-signup email(s)."))
