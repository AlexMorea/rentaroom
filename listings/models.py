import logging
import re
from datetime import timedelta
from typing import ClassVar

from cloudinary.models import CloudinaryField
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Q
from django.db.models.functions import Lower
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from utils.cloudinary_files import delete_stored_image

from .risk import LEVEL_CHOICES as RISK_LEVEL_CHOICES

logger = logging.getLogger(__name__)


class Room(models.Model):
    class Meta:
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                Lower("title"),
                Lower("location"),
                "room_type",
                "price",
                "owner",
                name="uniq_room_owner_title_location_type_price",
            )
        ]

        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["is_available"]),
            models.Index(fields=["location"]),
            models.Index(fields=["price"]),
            models.Index(fields=["created_at"]),
            # Composite index to speed up queries that filter by availability
            # and order by materialized score + created_at (used for default ordering)
            models.Index(fields=["is_available", "score", "created_at"], name="room_avail_score_created_idx"),
            # Browse filters: type and budget always come with is_available.
            models.Index(fields=["is_available", "room_type"], name="room_avail_type_idx"),
            models.Index(fields=["is_available", "price"], name="room_avail_price_idx"),
            # A landlord's own rooms, newest first (dashboard, landlord pages).
            models.Index(fields=["owner", "created_at"], name="room_owner_created_idx"),
            # Text search (icontains on title/description/places) gets
            # trigram GIN indexes on Postgres - see migration 0031.
        ]
        
    ROOM_TYPES: ClassVar[list[tuple[str, str]]] = [
        # The values are search keys and stored data (see listings/search.py)
        # - change only the labels people see.
        ("Single Room", "Single room"),
        ("Shared Room", "Shared room"),
        ("Bachelor", "Bachelor"),
        ("Ensuite", "Ensuite"),
        ("Student Accommodation", "Student accommodation"),
        ("Backroom", "Backroom"),
        ("Cottage", "Cottage"),
        ("Apartment", "Flat / apartment"),
        ("House", "Full house"),
    ]

    AVAILABILITY_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("now", "Available now"),
        ("from", "Occupied (available from)"),
        ("mixed", "Some available now"),
    ]

    title = models.CharField(max_length=200)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="rooms")
    description = models.TextField()
    price = models.DecimalField(max_digits=8, decimal_places=2)

    # null/blank = no deposit required. A value = the deposit amount in
    # Rand. Deliberately a single nullable field rather than a separate
    # boolean + amount pair, so there's no way for the two to
    # contradict each other (e.g. "no deposit" flag set but an amount
    # still saved).
    deposit_amount = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Leave blank if no deposit is required."
    )


    location = models.CharField(max_length=200)
    suburb = models.CharField(max_length=120)
    town = models.CharField(max_length=120)
    city = models.CharField(max_length=120)
    province = models.CharField(
        max_length=120,
        default="Gauteng"
    )

    full_address = models.CharField(max_length=255)
    postal_code = models.CharField(max_length=10)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    room_type = models.CharField(max_length=30, choices=ROOM_TYPES)

    contact_phone = models.CharField(max_length=20)
    contact_whatsapp = models.CharField(max_length=20, blank=True, default="")
    contact_email = models.EmailField(blank=True, default="")

    total_units = models.PositiveIntegerField(default=1)
    available_units = models.PositiveIntegerField(default=1)
    availability_status = models.CharField(
        max_length=10, choices=AVAILABILITY_CHOICES, default="now"
    )
    available_from = models.DateField(null=True, blank=True)

    is_available = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Denormalized view counter, bumped on (de-duplicated) room views.
    # Deliberately NOT indexed: nothing filters or sorts on it alone, and
    # an index here turned every view-counter UPDATE into a full row
    # rewrite touching every index on the table (no HOT updates).
    hits = models.PositiveIntegerField(default=0)
    # materialized composite score (optional performance optimization)
    score = models.PositiveIntegerField(default=0, db_index=True)

    # ----------------- Scam warning signs (admin only) -----------------
    # Worked out by listings/risk.py (on save and hourly). The signs and
    # the score are never shown to tenants or landlords. Most only put a
    # listing in the review queue; a very high score also holds it (below).
    risk_score = models.PositiveSmallIntegerField(default=0, db_index=True)
    risk_level = models.CharField(max_length=10, choices=RISK_LEVEL_CHOICES, default="none", db_index=True)
    risk_flags = models.JSONField(default=list, blank=True)
    risk_checked_at = models.DateTimeField(null=True, blank=True)
    # An admin looked and it's fine. Comes back into the queue if a new
    # kind of warning sign appears (risk_reviewed_flags holds the kinds
    # that were reviewed).
    risk_reviewed_at = models.DateTimeField(null=True, blank=True)
    risk_reviewed_flags = models.JSONField(default=list, blank=True)
    risk_reviewed_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    # When the safety team was emailed about it reaching "high".
    risk_alerted_at = models.DateTimeField(null=True, blank=True)
    # Held for review: the risk score reached risk.HOLD_AT, so the listing
    # stays off the site until the safety team approves it (admin action
    # "Approve and publish"). While held it can't be shown, whatever the
    # landlord taps: see save().
    held_for_review = models.BooleanField(default=False, db_index=True)
    held_for_review_at = models.DateTimeField(null=True, blank=True)

    # ----------------- Property management -----------------
    # Set by staff only (admin), never on the landlord's advert form:
    # the property is managed by our team with our licensed partner.
    # Shows the "Managed" badge, but only once MANAGEMENT_ENABLED is on.
    is_managed = models.BooleanField(
        default=False,
        help_text="Managed by our team with our licensed partner. Shows the Managed "
                  "badge once property management is switched on.",
    )

    # ----------------- Freshness -----------------
    # When the landlord last actively confirmed this listing is accurate
    # (via the dashboard "Confirm" button, the vacancy toggle, or an
    # emailed one-click link). Defaults to "now" so a newly created room
    # starts its freshness clock at creation, not at some arbitrary
    # earlier date - see flag_stale_listings for what happens once this
    # goes quiet for too long.
    last_confirmed_at = models.DateTimeField(default=timezone.now, db_index=True)
    # When we last sent a "please confirm" nudge, so flag_stale_listings
    # doesn't re-nudge every single day once a room crosses the stale
    # threshold - only after another full LISTING_STALE_DAYS has passed.
    last_nudge_sent_at = models.DateTimeField(null=True, blank=True)

    def clean(self):
        if self.total_units < 1:
            raise ValidationError({"total_units": "Total units must be at least 1."})

        if self.available_units > self.total_units:
            raise ValidationError({
                "available_units": "Available units cannot exceed total units."
            })

        if self.availability_status == "from":
            if not self.available_from:
                raise ValidationError({
                    "available_from": "Please set the date it becomes available."
                })

            if self.available_units != 0:
                raise ValidationError({
                    "available_units": "Set available units to 0 for occupied rooms."
                })

        if (self.availability_status == "mixed" and
                (self.available_units == 0 or self.available_units == self.total_units)):
            raise ValidationError({
                "available_units": "Must be between 1 and total_units-1."
            })
        
    def save(self, *args, **kwargs):
        if self.availability_status == "from":
            self.available_units = 0
        else:
            self.available_from = None

        # A held listing stays hidden however it's saved: the edit form,
        # Confirm, the vacancy toggle or an emailed link. Only "Approve
        # and publish" in admin clears the hold first.
        if self.held_for_review:
            self.is_available = False

        self.full_clean()
        super().save(*args, **kwargs)

        
    @property
    def availability_badge_text(self):
        units = f"{self.available_units}/{self.total_units} units"

        if not self.is_available or self.available_units <= 0:
            # Was previously possible to show "0/1 units - Available now",
            # which flatly contradicts itself. Zero vacancy always wins,
            # regardless of what availability_status says.
            return f"{units} • Fully occupied"

        if self.availability_status == "now":
            return f"{units} • Available now"
        if self.availability_status == "from":
            if self.available_from:
                return f"{units} • Available from {self.available_from.strftime('%d %b %Y')}"
            return f"{units} • Available from (date not set)"
        return f"{units} • Some available now"

    @property
    def is_full(self):
        """No vacancy: hidden, or every unit taken. Full rooms can stay
        advertised so tenants can join the waitlist."""
        return not self.is_available or self.available_units <= 0

    @property
    def availability_state(self):
        """Used purely for CSS color-coding on room cards/landlord lists -
        keeps that styling logic out of templates."""
        if not self.is_available or self.available_units <= 0:
            return "occupied"
        if self.availability_status == "from":
            return "upcoming"
        return "available"

    def __str__(self):
        return f"{self.title} ({self.owner.username})"

    @property
    def avg_rating(self):
        """Return average rating for this room or None if no reviews."""
        agg = self.reviews.aggregate(avg=Avg("rating"))
        val = agg.get("avg")
        return float(val) if val is not None else None

    @property
    def review_count(self):
        return self.reviews.count()

    NEW_LISTING_DAYS: ClassVar[int] = 3

    @property
    def is_new(self) -> bool:
        """Surfaces a "New" badge on room cards for freshly posted
        listings - the first few days are when a listing most needs an
        extra nudge to stand out, before it's built up views/ratings of
        its own. Pure datetime comparison (no query), safe to read on
        every card in a list without an N+1."""
        return (timezone.now() - self.created_at).days < self.NEW_LISTING_DAYS

    CONFIRMED_SHOWN_DAYS: ClassVar[int] = 30

    @property
    def confirmed_recently(self) -> bool:
        """The landlord confirmed availability after posting, within the
        last 30 days. Room cards then say "Confirmed 3 days ago" rather
        than "Posted 2 months ago", which put tenants off rooms that were
        in fact current. (last_confirmed_at starts equal to created_at.)
        No query: needs last_confirmed_at in the card's .only() fields."""
        confirmed, posted = self.last_confirmed_at, self.created_at
        if not confirmed or not posted:
            return False
        return (
            confirmed - posted > timedelta(hours=1)
            and timezone.now() - confirmed <= timedelta(days=self.CONFIRMED_SHOWN_DAYS)
        )

    @property
    def contact_count(self):
        # lightweight contact count (RoomStat preferred for analytics)
        return RoomStat.objects.filter(room=self, stat_type__startswith="contact").count()

    # ----------------- Freshness -----------------
    @property
    def days_since_confirmed(self) -> int:
        return max((timezone.now() - self.last_confirmed_at).days, 0)

    @property
    def is_stale(self) -> bool:
        """A listing claiming to be available that nobody has confirmed
        in a while - the exact "looks available, isn't really" problem
        this whole feature exists to catch. A room already marked
        unavailable isn't "stale", it's just correctly occupied."""
        return self.is_available and self.days_since_confirmed >= settings.LISTING_STALE_DAYS

    @property
    def freshness_label(self) -> str:
        """Human-readable freshness signal, shown to tenants (builds
        trust that "available" is current) and landlords (tells them
        exactly what a tenant sees, and whether it's time to confirm)."""
        days = self.days_since_confirmed
        if days == 0:
            return "Confirmed available today"
        if days == 1:
            return "Confirmed available yesterday"
        if days < settings.LISTING_STALE_DAYS:
            return f"Confirmed available {days} days ago"
        return f"Not confirmed in {days} days"

    def confirm_availability(self):
        """Landlord actively vouching this listing is still accurate -
        resets both the staleness clock and the nudge cooldown, so a
        confirmed room won't get nudged again until it's genuinely gone
        quiet for another full LISTING_STALE_DAYS."""
        self.last_confirmed_at = timezone.now()
        self.last_nudge_sent_at = None
        fields = ["last_confirmed_at", "last_nudge_sent_at"]
        # Confirming a room the stale check paused puts it back in search
        # (never for a suspended account, whose rooms stay hidden, or a
        # listing held for review).
        if not self.is_available and self.owner.is_active and not self.held_for_review:
            self.is_available = True
            fields.append("is_available")
        self.save(update_fields=fields)

    # ----------------- Completeness -----------------
    # Deliberately computed rather than stored - it only ever needs to be
    # read by the landlord viewing their own dashboard, so there's no
    # ranking/query reason to materialize it like `score`.
    # Only things a landlord can do from the listing form. (No map pin:
    # the form has no map. No WhatsApp number: it's optional, and the
    # WhatsApp button falls back to the call number.)
    _COMPLETENESS_CHECKS: ClassVar[list[tuple[str, str]]] = [
        ("has_photos", "Add at least 3 photos"),
        ("has_description", "Write a fuller description (30+ words)"),
        ("has_precise_address", "Add the full street address"),
    ]

    @property
    def has_photos(self) -> bool:
        return self.images.count() >= 3

    @property
    def has_description(self) -> bool:
        return len((self.description or "").split()) >= 30

    @property
    def has_map_pin(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def has_whatsapp(self) -> bool:
        return bool(self.contact_whatsapp.strip())

    @property
    def has_precise_address(self) -> bool:
        return len((self.full_address or "").strip()) >= 8

    @property
    def completeness_percent(self) -> int:
        checks = self._COMPLETENESS_CHECKS
        passed = sum(1 for attr, _label in checks if getattr(self, attr))
        return round((passed / len(checks)) * 100)

    @property
    def completeness_missing(self) -> list[str]:
        return [label for attr, label in self._COMPLETENESS_CHECKS if not getattr(self, attr)]


class Review(models.Model):

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["room", "user"],
                name="uniq_review_room_user"
            ),
        )

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.rating}⭐ for {self.room.title}"


# Who the home page counts under "People signed up" (and, with
# role="landlord", "Landlords and agents"): finished sign-up (email code,
# Google, or "Verify sign-up manually" in the admin), account open (not
# closed or suspended), and not staff. The Profiles admin has a "Home page
# numbers" filter that shows who is and isn't counted, and why.
SIGNED_UP = Q(is_email_verified=True, user__is_active=True, user__is_staff=False)


class Profile(models.Model):
    # "driver" is set by the Bakkie4You driver signup (services app). It
    # used to be missing here, so saving a driver's profile in admin
    # failed with "not a valid choice". Agents and agencies are landlords
    # (see lister_type), not roles of their own.
    ROLE_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("tenant", "Tenant"),
        ("landlord", "Landlord"),
        ("driver", "Driver partner"),
    ]
    VALID_ROLES: ClassVar[tuple[str, ...]] = ("tenant", "landlord", "driver")
    VALID_LISTER_TYPES: ClassVar[tuple[str, ...]] = ("private", "agent", "agency")

    PERSONA_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("student", "Student"),
        ("worker", "Worker"),
        ("family", "Family"),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE)

    # Indexed: landlords are a small slice of all profiles and are looked
    # up on their own (counts, digests, response-time stats).
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="tenant", db_index=True)

    pending_email = models.EmailField(blank=True, null=True)
    email_change_token = models.UUIDField(null=True, blank=True)
    # NOTE: despite the name, this is set from the same email-delivered
    # OTP as is_email_verified (see listings/views/auth_views.py -
    # verify_account/confirm_phone_change) - there is no SMS channel, and
    # WhatsApp only ever repeats the emailed code. Functionally it's real: it
    # means "completed onboarding's OTP step" and correctly gates
    # get_user_state()/evaluate_user_state(). Just don't surface it to
    # users as a distinct "phone verified" trust signal anywhere - it
    # isn't one yet. trust:verification.html already lists real phone
    # verification as "Coming Soon" for exactly this reason.
    is_phone_verified = models.BooleanField(default=False)
    is_email_verified = models.BooleanField(default=False)

    # Set once flag_landlords_without_listing has emailed this landlord to
    # nudge them to post their first room. One-time (not re-sent on a
    # timer) - see that command for why.
    no_listing_nudge_sent_at = models.DateTimeField(null=True, blank=True)

    # "Get your Verified badge" reminders for unverified landlords with a
    # listing (see remind_unverified_landlords): how many, and the last.
    verification_reminders_sent = models.PositiveSmallIntegerField(default=0)

    # "Finish creating your account" emails to people who signed up but
    # never entered their code (see remind_unfinished_signups).
    signup_reminders_sent = models.PositiveSmallIntegerField(default=0)
    last_signup_reminder_at = models.DateTimeField(null=True, blank=True)
    # Set by the admin action "Verify sign-up manually": the next login
    # within 24 hours skips the new-device code once (staff have just
    # confirmed who this is, and the code may be what never arrived).
    device_check_waived_until = models.DateTimeField(null=True, blank=True)
    last_verification_reminder_at = models.DateTimeField(null=True, blank=True)

    # keep old for compatibility
    is_verified = models.BooleanField(default=False)
    is_verified_landlord = models.BooleanField(
    default=False,
    help_text="Admin verified landlord badge"
)

    # ----------------- Who lists: private landlord, agent or agency -----------------
    # Agents and agencies use a landlord account (role "landlord"), so
    # posting, enquiries, plans and the Founding Landlord programme all
    # work for them unchanged. lister_type only changes how the account is
    # labelled ("Contact agent", "Listed by an agency") and what admin
    # checks before ticking is_verified_landlord: for agents and agencies,
    # the PPRA / Fidelity Fund Certificate number on the public PPRA
    # register as well.
    LISTER_PRIVATE: ClassVar[str] = "private"
    LISTER_AGENT: ClassVar[str] = "agent"
    LISTER_AGENCY: ClassVar[str] = "agency"
    LISTER_TYPE_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("private", "Private landlord"),
        ("agent", "Agent"),
        ("agency", "Agency"),
    ]
    lister_type = models.CharField(
        "account type",
        max_length=10,
        choices=LISTER_TYPE_CHOICES,
        default="private",
        help_text="For landlord accounts: a private landlord, an individual agent or an agency.",
    )
    business_name = models.CharField(
        "agency or trading name",
        max_length=120,
        blank=True,
        default="",
        help_text="Shown on listings by agents and agencies.",
    )
    ppra_number = models.CharField(
        "PPRA / FFC number",
        max_length=40,
        blank=True,
        default="",
        help_text=(
            "PPRA registration or Fidelity Fund Certificate number. Check it on the "
            "PPRA's public register (theppra.org.za) before ticking Verified landlord. "
            "Shown on listings only once verified."
        ),
    )

    # tenant persona
    persona = models.CharField(
        max_length=20,
        choices=PERSONA_CHOICES,
        blank=True,
        default="worker",
    )

    country_code = models.CharField(max_length=5, default="+27")
    verification_otp = models.CharField(max_length=6, blank=True, null=True)
    otp_created_at = models.DateTimeField(null=True, blank=True)

    phone_number = models.CharField(max_length=20, blank=True, default="")
    cell_no = models.CharField(max_length=15, null=True, blank=True)
    alt_no = models.CharField(max_length=20, blank=True, default="")

    # Distinct from phone_number - not everyone's WhatsApp is registered
    # on the same number as their primary phone (same reasoning as
    # Room.contact_whatsapp being kept separate from Room.contact_phone).
    # Optional; whatsapp_full_number() falls back to phone_number when
    # this is blank, so most users never need to fill it in separately.
    whatsapp_number = models.CharField(max_length=20, blank=True, default="")

    # address
    home_address = models.CharField(max_length=255, blank=True, default="")
    postal_code = models.CharField(max_length=10, blank=True, default="")

  
    terms_accepted = models.BooleanField(default=False)
    # POPIA COMPLIANCE TRACKING (IMPORTANT)

    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    privacy_accepted_at = models.DateTimeField(null=True, blank=True)

    gps_latitude = models.FloatField(null=True, blank=True)
    gps_longitude = models.FloatField(null=True, blank=True)
    gps_accuracy = models.FloatField(null=True, blank=True)  # meters
    gps_captured_at = models.DateTimeField(null=True, blank=True)
    gps_source = models.CharField(
        max_length=20,
        choices=[
            ("self", "Self reported"),
            ("browser", "Browser GPS"),
            ("admin", "Admin verified"),
        ],
        default="self"
    )

    # ----------------- Response time (landlords) -----------------
    # Materialized by compute_response_stats, same pattern as Room.score -
    # computed from real Message threads (median time from a tenant's
    # first message to the landlord's first reply), not self-reported.
    # Null/0 means "not enough measured threads yet", handled by
    # response_time_label below rather than showing a misleading claim
    # off one data point.
    avg_response_minutes = models.PositiveIntegerField(null=True, blank=True)
    response_rate_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    responses_measured = models.PositiveIntegerField(default=0)

    # Below this many measured threads, there isn't enough signal to
    # claim a response-time pattern - one lucky (or unlucky) reply
    # shouldn't earn or cost a landlord a public label.
    MIN_THREADS_FOR_RESPONSE_LABEL: ClassVar[int] = 3

    @property
    def response_time_label(self) -> str | None:
        if self.responses_measured < self.MIN_THREADS_FOR_RESPONSE_LABEL or self.avg_response_minutes is None:
            return None

        minutes = self.avg_response_minutes
        if minutes <= 60:
            return "Usually responds within an hour"
        if minutes <= 60 * 4:
            return "Usually responds within a few hours"
        if minutes <= 60 * 24:
            return "Usually responds within a day"
        if minutes <= 60 * 24 * 3:
            return "Usually responds within a few days"
        return "Response time varies"

    @property
    def is_fast_responder(self) -> bool:
        return (
            self.responses_measured >= self.MIN_THREADS_FOR_RESPONSE_LABEL
            and self.avg_response_minutes is not None
            and self.avg_response_minutes <= 240
            and (self.response_rate_percent or 0) >= 70
        )

    def _format_number(self, raw: str) -> str:
        phone = (raw or "").strip()

        if not phone:
            return ""

        # remove all junk
        phone = re.sub(r"[^\d]", "", phone)

        # remove country if duplicated
        phone = phone.removeprefix("27")

        # remove leading zero
        phone = phone.removeprefix("0")

        return f"{self.country_code.strip()}{phone}"

    def full_phone(self):
        return self._format_number(self.phone_number)

    def whatsapp_full_number(self):
        """
        Same formatting as full_phone(), but preferring whatsapp_number
        when the user has given a separate one - see that field's
        comment. Falls back to phone_number when blank.
        """
        return self._format_number(self.whatsapp_number or self.phone_number)

    @property
    def is_agent_or_agency(self) -> bool:
        return self.role == "landlord" and self.lister_type in (self.LISTER_AGENT, self.LISTER_AGENCY)

    @property
    def is_agency(self) -> bool:
        return self.role == "landlord" and self.lister_type == self.LISTER_AGENCY

    @property
    def lister_word(self) -> str:
        """How copy refers to whoever listed a room: "landlord", "agent"
        or "agency" (lower case; use |capfirst in templates)."""
        if self.is_agent_or_agency:
            return self.lister_type
        return "landlord"

    @property
    def account_type_label(self) -> str:
        """"Private landlord", "Agent" or "Agency" for landlord accounts."""
        return self.get_lister_type_display() if self.role == "landlord" else self.get_role_display()

    @property
    def lister_display_name(self) -> str:
        """The name tenants see on a listing: an agency's name, an agent's
        own name (with their agency when they gave one), else the person's
        name."""
        person = f"{self.user.first_name} {self.user.last_name}".strip()
        business = (self.business_name or "").strip()
        if self.is_agency and business:
            return business
        if self.is_agent_or_agency and business and person:
            return f"{person} · {business}"
        return person or business

    class Meta:
        # The database itself refuses a role or account type the app
        # doesn't know, so nothing (a script, a bad admin edit, a bug) can
        # leave an account in a state no page handles.
        constraints = (
            models.CheckConstraint(
                condition=models.Q(role__in=("tenant", "landlord", "driver")),
                name="profile_role_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(lister_type__in=("private", "agent", "agency")),
                name="profile_lister_type_valid",
            ),
        )

    def clean(self):
        """Admin's (and any ModelForm's) checks before saving."""
        super().clean()
        errors = {}
        if self.role != "landlord" and self.lister_type != self.LISTER_PRIVATE:
            errors["lister_type"] = (
                "Only landlord accounts can be agents or agencies. "
                "Set the account type to Private landlord, or the role to Landlord."
            )
        if self.role == "landlord" and self.lister_type == self.LISTER_AGENCY and not (self.business_name or "").strip():
            errors["business_name"] = "An agency account needs the agency's name."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        display_name = (self.user.first_name or "").strip() or (self.user.email or "").strip()
        return f"{display_name} ({self.role})"
    
    
@receiver(post_save, sender=User)
def create_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)

class Contact(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="contacts")
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["room", "user"],
                name="uniq_contact_room_user"
            ),
        )

    def __str__(self):
        return f"{self.user} → {self.room.title}"
    
class Message(models.Model):

    class Meta:
        ordering = ("-created_at",)
        indexes = (
            models.Index(fields=["recipient"]),
            models.Index(fields=["sender"]),
            # The unread badge/poll on every signed-in page.
            models.Index(fields=["recipient", "is_read"], name="msg_recipient_unread_idx"),
        )

    room = models.ForeignKey(
        Room,
        on_delete=models.CASCADE,
        related_name="messages"
    )

    sender = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="sent_messages"
    )

    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="received_messages"
    )

    body = models.TextField(max_length=1000)

    is_read = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.sender} -> {self.recipient}"    

class RoomStat(models.Model):

    class Meta:
        indexes: ClassVar[list[models.Index]] = [
            # NOTE: no separate index on "room" alone - Django already
            # creates one automatically for every ForeignKey field.
            models.Index(fields=["stat_type"]),  # used standalone for
                # sitewide totals (e.g. total contacts across all rooms)
            models.Index(fields=["room", "stat_type"], name="roomstat_room_type_idx"),
                # the dominant real pattern - virtually every per-room
                # analytics query filters on both together
        ]

    room = models.ForeignKey(Room, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    stat_type = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    gps_latitude = models.FloatField(null=True, blank=True)
    gps_longitude = models.FloatField(null=True, blank=True)
    address_confidence_score = models.FloatField(default=0.0)
    is_suspicious = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.stat_type} — {self.room.title}"


class RoomImage(models.Model):
    room = models.ForeignKey(
        "Room",
        related_name="images",
        on_delete=models.CASCADE,
        db_index=True
    )

    # Incoming transformation: Cloudinary stores at most 1600px on the
    # long side (the largest size the site ever shows), so a 4000px phone
    # original from a browser without the client-side resize
    # (static/js/image-compress.js) doesn't sit in storage at full size.
    # timeout: the upload is an HTTPS call made inside the request; without
    # one, a hung connection to Cloudinary held a server thread forever
    # (gunicorn's own timeout doesn't cut off a single request in a
    # threaded worker).
    image = CloudinaryField(
        "image",
        transformation=[{"width": 1600, "height": 1600, "crop": "limit", "quality": "auto:good"}],
        timeout=45,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    order = models.PositiveIntegerField(default=0)

    # Stored with the "Rooms4You.co.za" mark (see photo_watermark). Photos
    # from before the mark, or that couldn't be processed on upload, are
    # marked later by the hourly watermark_room_photos job.
    watermarked = models.BooleanField(default=False)

    class Meta:
        ordering = ("order", "created_at")

    def clean(self):

        # HARD LIMIT. Only once the room is saved: adding a room with photos
        # in the admin checks each photo before the room exists, and asking
        # an unsaved room for its photos crashed the Save (a 500).
        if self.room_id is None:
            return
        if RoomImage.objects.filter(room_id=self.room_id).exclude(pk=self.pk).count() >= 10:
            raise ValidationError("Maximum 10 images allowed per room.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
    

    def __str__(self):
        return f"Room {self.room_id} image"
    

@receiver(post_save, sender=Room)
def recheck_risk_after_save(sender, instance, created, update_fields=None, **kwargs):
    """Re-checks the scam warning signs after a landlord posts or edits a
    listing - in the background, after the save commits, so posting is
    never slowed or broken by it. Saves that only touch counters or the
    risk fields themselves are skipped."""
    from django.db import transaction

    from utils import background

    from .risk import assess_owner

    if update_fields and set(update_fields) <= _RISK_IRRELEVANT_FIELDS:
        return
    owner_id = instance.owner_id

    def run():
        try:
            assess_owner(owner_id)
        except Exception:
            logger.exception("Risk check failed for owner %s", owner_id)

    transaction.on_commit(lambda: background.submit(run))


_RISK_IRRELEVANT_FIELDS = {
    "hits", "score", "last_confirmed_at", "risk_score", "risk_level", "risk_flags",
    "risk_checked_at", "risk_reviewed_at", "risk_reviewed_flags", "risk_reviewed_by",
    "risk_alerted_at", "held_for_review", "held_for_review_at",
}


@receiver(post_save, sender=RoomImage)
@receiver(post_delete, sender=RoomImage)
def refresh_room_list_on_photo_change(sender, instance, **kwargs):
    """Browse ranks rooms without photos last and shows each card's cover
    photo, so a cached results page is stale once a room gains or loses a
    photo. (A reorder changes the cover too, so any save counts.)"""
    from django.db import transaction

    from .utils import clear_room_list_cache

    transaction.on_commit(clear_room_list_cache)


@receiver(post_delete, sender=RoomImage)
def delete_room_image(sender, instance, **kwargs):
    """Removes the photo's file from Cloudinary, best-effort (see
    utils/cloudinary_files.py)."""
    delete_stored_image(instance)

class Favorite(models.Model):
    # tenant saves (favoured) rooms
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="favorites")
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="favorited_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["user", "room"],
                name="uniq_favorite_user_room"
            )
        ]

        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["user"]),
            models.Index(fields=["room"]),
        ]

    def __str__(self):
        return f"{self.user.username} ♥ {self.room.title}"

class PhoneOTP(models.Model):
    class Meta:
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["user"]),
            models.Index(fields=["phone_number"]),
        ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    phone_number = models.CharField(max_length=20)

    otp = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now_add=True)
    is_verified = models.BooleanField(default=False)

    def is_expired(self):
        return timezone.now() > self.created_at + timedelta(minutes=15)
    
    def save(self, *args, **kwargs):
    # Ensure ONLY one active OTP per user
        PhoneOTP.objects.filter(
            user=self.user,
            is_verified=False
        ).exclude(pk=self.pk).delete()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.phone_number} (verified={self.is_verified})"

class ScheduledJobRun(models.Model):
    """
    One row per scheduled job (see listings/scheduler.py): when it last
    started and how it ended. Living in the database - not the cache -
    means a restart or redeploy can never make a job (like the weekly
    digest email) run twice for the same slot, and staff can see in the
    admin when each job last ran.
    """

    name = models.CharField(max_length=60, unique=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_finished_at = models.DateTimeField(null=True, blank=True)
    last_ok = models.BooleanField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["name"]

    def __str__(self):
        return self.name


class BlockedUser(models.Model):
    """One person blocking another from messaging them. Checked in both
    directions when a message is sent, so a blocked person can't keep
    writing and the blocker isn't left with a one-sided thread."""

    blocker = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocks_made")
    blocked = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocked_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["blocker", "blocked"], name="uniq_block_pair"),
        ]

    def __str__(self):
        return f"{self.blocker} blocked {self.blocked}"

    @classmethod
    def between(cls, a, b) -> bool:
        return cls.objects.filter(
            models.Q(blocker=a, blocked=b) | models.Q(blocker=b, blocked=a)
        ).exists()


class ManagementRequest(models.Model):
    """A landlord asking us to manage their property (with our licensed
    partner). Made from the property management page; staff call them
    back. Nothing is signed or paid on the site."""

    STATUS_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("new", "New: not called yet"),
        ("no_answer", "Called: no answer yet"),
        ("talking", "Talking: thinking about it"),
        ("visit", "Visit or meeting booked"),
        ("signed", "Signed up for management"),
        ("not_now", "Not interested / not now"),
    ]
    RENT_COLLECTION_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("cash", "Tenants pay me in cash"),
        ("bank", "Tenants pay into my bank account"),
        ("someone", "An agent or someone else collects it"),
        ("empty", "The rooms are empty at the moment"),
        ("other", "Something else"),
    ]

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True, default="")
    area = models.CharField(max_length=120, help_text="Township or suburb of the property.")
    properties = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(500)],
    )
    rooms = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(2000)],
        help_text="Rooms or units to rent out, across all the properties.",
    )
    rent_collection = models.CharField(max_length=10, choices=RENT_COLLECTION_CHOICES)
    message = models.TextField(blank=True, default="", max_length=1000)
    best_time = models.CharField(max_length=60, blank=True, default="")
    # Ticked on the form: agreeing to be called about management, and to
    # the request being shared with our partner (POPIA).
    consent = models.BooleanField(default=False)
    user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="management_requests",
    )

    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="new", db_index=True)
    staff_notes = models.TextField(blank=True, default="")
    last_called_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at"]
        verbose_name = "property management request"

    def __str__(self):
        return f"{self.name} ({self.area}, {self.rooms} rooms)"
