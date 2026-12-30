from datetime import timedelta

from django.contrib import admin, messages
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from accounts.moderation import suspend_account
from trust.models import FraudReport

from .models import SIGNED_UP, ManagementRequest, Profile, Review, Room, RoomImage, ScheduledJobRun
from .utils import clear_room_list_cache

_OPEN_REPORT_STATUSES = (FraudReport.STATUS_NEW, FraudReport.STATUS_INVESTIGATING)


@admin.action(description="Put back on Browse (marks the listing confirmed today)")
def relist_on_browse(modeladmin, request, queryset):
    """Shows the selected rooms on Browse again - e.g. ones paused for not
    being confirmed. Rooms of suspended/deactivated accounts are skipped."""
    relisted = skipped = held = 0
    for room in queryset.select_related("owner"):
        if room.held_for_review:
            held += 1
            continue
        if not room.owner.is_active:
            skipped += 1
            continue
        room.confirm_availability()
        relisted += 1
    if relisted:
        clear_room_list_cache()
        modeladmin.message_user(request, f"{relisted} listing(s) are back on Browse.", messages.SUCCESS)
    if skipped:
        modeladmin.message_user(
            request,
            f"{skipped} listing(s) skipped: the landlord's account is deactivated or suspended.",
            messages.WARNING,
        )
    if held:
        modeladmin.message_user(
            request,
            f'{held} listing(s) skipped: held for review. Use "Approve and publish" if they look fine.',
            messages.WARNING,
        )


def _release_hold(room, user) -> bool:
    """Approves a listing held for review: marks it reviewed (so the same
    warning signs don't hold it again), puts it on the site and emails the
    landlord. False, and nothing changed, if the account is suspended."""
    from django.utils import timezone

    from utils.email import send_template_email

    if not room.owner.is_active:
        return False
    room.held_for_review = False
    room.held_for_review_at = None
    room.is_available = True
    room.risk_reviewed_at = timezone.now()
    room.risk_reviewed_flags = [f["code"] for f in room.risk_flags or []]
    room.risk_reviewed_by = user
    room.save(update_fields=[
        "held_for_review", "held_for_review_at", "is_available",
        "risk_reviewed_at", "risk_reviewed_flags", "risk_reviewed_by",
    ])
    if room.owner.email:
        try:
            send_template_email(
                subject="Your room is now live on Rooms4You",
                to_email=room.owner.email,
                template="emails/room_live.html",
                context={"room": room},
            )
        except Exception:  # noqa: BLE001 - the listing is live either way
            import logging

            logging.getLogger(__name__).exception("Failed to send room-live email for room %s", room.pk)
    return True


@admin.action(description="Approve and publish: held listings go on the site and the landlord is emailed")
def approve_held(modeladmin, request, queryset):
    approved = skipped = 0
    for room in queryset.filter(held_for_review=True).select_related("owner"):
        if _release_hold(room, request.user):
            approved += 1
        else:
            skipped += 1
    if approved:
        clear_room_list_cache()
        modeladmin.message_user(request, f"{approved} listing(s) approved and published.", messages.SUCCESS)
    if skipped:
        modeladmin.message_user(
            request, f"{skipped} listing(s) left held: the landlord's account is suspended.", messages.WARNING,
        )
    if not approved and not skipped:
        modeladmin.message_user(request, "None of the selected listings are held for review.", messages.INFO)


@admin.action(description="Mark as reviewed: looks fine (stays out of the queue unless new warning signs appear)")
def mark_risk_reviewed(modeladmin, request, queryset):
    from django.utils import timezone

    count = released = 0
    for room in queryset.select_related("owner"):
        # "Looks fine" on a held listing means it can go live.
        if room.held_for_review and _release_hold(room, request.user):
            released += 1
            count += 1
            continue
        room.risk_reviewed_at = timezone.now()
        room.risk_reviewed_flags = [f["code"] for f in room.risk_flags or []]
        room.risk_reviewed_by = request.user
        room.save(update_fields=["risk_reviewed_at", "risk_reviewed_flags", "risk_reviewed_by"])
        count += 1
    if released:
        clear_room_list_cache()
    note = f" {released} held listing(s) are now on the site." if released else ""
    modeladmin.message_user(request, f"{count} listing(s) marked as reviewed.{note}", messages.SUCCESS)


@admin.action(description="Re-check warning signs now")
def recheck_risk(modeladmin, request, queryset):
    from .risk import assess_rooms

    results = assess_rooms(list(queryset))
    flagged = sum(1 for r in results.values() if r.flags)
    modeladmin.message_user(request, f"Re-checked {len(results)} listing(s): {flagged} with warning signs.")


@admin.action(description="Mark as managed by us (Managed badge, once management is on)")
def mark_managed(modeladmin, request, queryset):
    changed = queryset.filter(is_managed=False).update(is_managed=True)
    clear_room_list_cache()
    modeladmin.message_user(request, f"{changed} advert(s) marked as managed.", messages.SUCCESS)


@admin.action(description="Mark as not managed by us")
def unmark_managed(modeladmin, request, queryset):
    changed = queryset.filter(is_managed=True).update(is_managed=False)
    clear_room_list_cache()
    modeladmin.message_user(request, f"{changed} advert(s) no longer marked as managed.", messages.SUCCESS)


@admin.action(description="Hide from Browse (marks the listing unavailable)")
def hide_from_browse(modeladmin, request, queryset):
    hidden = queryset.filter(is_available=True).update(is_available=False)
    clear_room_list_cache()
    modeladmin.message_user(request, f"{hidden} listing(s) hidden from Browse.", messages.SUCCESS)


class NeedsReviewFilter(admin.SimpleListFilter):
    """The review queue: medium or high warning signs nobody has looked
    at yet (or new ones since the last look)."""

    title = "needs safety review"
    parameter_name = "needs_review"

    def lookups(self, request, model_admin):
        return (("yes", "Yes, check these"), ("reviewed", "Reviewed"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(risk_level__in=("medium", "high"), risk_reviewed_at__isnull=True)
        if self.value() == "reviewed":
            return queryset.filter(risk_reviewed_at__isnull=False)
        return queryset


class RiskFlagFilter(admin.SimpleListFilter):
    title = "warning sign"
    parameter_name = "risk_flag"

    def lookups(self, request, model_admin):
        from .risk import FLAG_LABELS

        return tuple(FLAG_LABELS.items())

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        # JSON "contains" isn't available on SQLite; the list is small.
        ids = [
            pk for pk, flags in queryset.exclude(risk_flags=[]).values_list("pk", "risk_flags")
            if any(f.get("code") == self.value() for f in flags or [])
        ]
        return queryset.filter(pk__in=ids)


class RoomImageInline(admin.TabularInline):
    model = RoomImage
    extra = 1


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    inlines = (RoomImageInline,)

    list_display = (
        "title",
        "owner",
        "location",
        "price",
        "risk_badge",
        "owner_verified",
        "is_available",
        "created_at",
        "open_reports_count",
    )

    actions = (approve_held, mark_risk_reviewed, recheck_risk, hide_from_browse, relist_on_browse,
               mark_managed, unmark_managed)

    list_filter = (
        NeedsReviewFilter,
        "held_for_review",
        "risk_level",
        RiskFlagFilter,
        "room_type",
        "is_available",
        "is_managed",
        "city",
        "province",
    )

    readonly_fields = ("risk_summary", "risk_score", "risk_level", "risk_checked_at",
                       "risk_reviewed_at", "risk_reviewed_by", "held_for_review", "held_for_review_at")
    exclude = ("risk_flags", "risk_reviewed_flags", "risk_alerted_at")

    search_fields = (
        "title",
        "location",
        "owner__username",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("owner__profile").annotate(
            _open_reports=Count(
                "fraud_reports",
                filter=Q(fraud_reports__status__in=_OPEN_REPORT_STATUSES),
                distinct=True,
            )
        )

    @admin.display(description="Open reports", ordering="_open_reports")
    def open_reports_count(self, obj):
        return obj._open_reports

    @admin.display(description="Last confirmed", ordering="last_confirmed_at")
    def last_confirmed(self, obj):
        # Same wording tenants see on the room page.
        return obj.freshness_label

    @admin.display(description="Risk", ordering="-risk_score")
    def risk_badge(self, obj):
        colours = {"high": "#dc2626", "medium": "#d97706", "low": "#64748b"}
        if obj.risk_level == "none":
            return "-"
        reviewed = " ✓ reviewed" if obj.risk_reviewed_at else ""
        held = " · held for review" if obj.held_for_review else ""
        return format_html(
            '<strong style="color:{}">{} ({})</strong>{}{}',
            colours.get(obj.risk_level, "#64748b"), obj.get_risk_level_display(), obj.risk_score, reviewed, held,
        )

    @admin.display(description="Verified", boolean=True, ordering="owner__profile__is_verified_landlord")
    def owner_verified(self, obj):
        profile = getattr(obj.owner, "profile", None)
        return bool(profile and profile.is_verified_landlord)

    @admin.display(description="Scam warning signs")
    def risk_summary(self, obj):
        from .risk import FLAG_LABELS

        if not obj.risk_flags:
            return "None found." if obj.risk_checked_at else "Not checked yet."
        rows = []
        for flag in obj.risk_flags:
            links = format_html_join(", ", '<a href="{}">{}</a>', ((url, label) for label, url in flag.get("links", [])))
            rows.append(format_html(
                "<li><strong>{}</strong>: {}{}</li>",
                FLAG_LABELS.get(flag.get("code"), flag.get("code")),
                flag.get("detail", ""),
                format_html(" ({})", links) if flag.get("links") else "",
            ))
        return format_html(
            '<ul style="margin:0;padding-left:18px">{}</ul><p style="margin:8px 0 0;color:#64748b">'
            "Warning signs only: nothing has been hidden. Check the listing and the account, then hide it, "
            "suspend the account, or use “Mark as reviewed” if it looks fine.</p>",
            format_html_join("", "{}", ((r,) for r in rows)),
        )


@admin.action(description="Verify sign-up manually (support: only after confirming who they are)")
def verify_signup_manually(modeladmin, request, queryset):
    """For someone whose code never arrived: support confirms who they
    are (e.g. on WhatsApp from the number on the account) and lets them
    in. Marks the email as verified and activates the account."""
    from .models import PhoneOTP

    count = skipped = 0
    for profile in queryset.select_related("user"):
        membership = getattr(profile.user, "membership", None)
        if membership is not None and membership.status == "suspended":
            skipped += 1  # never undo a suspension from here
            continue
        profile.is_email_verified = True
        profile.is_phone_verified = True
        # Their next login skips the emailed new-device code once, so this
        # actually gets them in even while emails aren't arriving.
        profile.device_check_waived_until = timezone.now() + timedelta(hours=24)
        profile.save(update_fields=["is_email_verified", "is_phone_verified", "device_check_waived_until"])
        if not profile.user.is_active:
            profile.user.is_active = True
            profile.user.save(update_fields=["is_active"])
        PhoneOTP.objects.filter(user=profile.user).delete()
        count += 1
    modeladmin.message_user(
        request,
        f"{count} account(s) verified. They can log in with their email and password now; "
        "for the next 24 hours their first login skips the emailed new-device code.",
        messages.SUCCESS,
    )
    if skipped:
        modeladmin.message_user(request, f"{skipped} suspended account(s) skipped.", messages.WARNING)


@admin.action(description="Email a 'finish creating your account' link now (unverified sign-ups)")
def email_finish_signup_link(modeladmin, request, queryset):
    from .management.commands.remind_unfinished_signups import send_finish_signup_email

    sent = skipped = 0
    for profile in queryset.select_related("user"):
        if profile.is_email_verified or not profile.user.email:
            skipped += 1
            continue
        if send_finish_signup_email(profile):
            sent += 1
        else:
            skipped += 1
    modeladmin.message_user(request, f"Sent {sent} finish-signup link(s).", messages.SUCCESS)
    if skipped:
        modeladmin.message_user(request, f"{skipped} skipped (already verified, suspended or no email).", messages.WARNING)


@admin.action(description="Suspend account (deactivate + hide all listings + pause billing)")
def suspend_selected_accounts(modeladmin, request, queryset):
    deactivated = 0
    hidden_total = 0
    for profile in queryset.select_related("user"):
        result = suspend_account(profile.user)
        deactivated += int(result["deactivated"])
        hidden_total += result["hidden_rooms"]

    modeladmin.message_user(
        request,
        f"Suspended {deactivated} account(s); hid {hidden_total} listing(s)."
    )


def _accounts_on_same_phone():
    """How many profiles share this profile's phone number (0 when it has
    none). One person signing up under several names with one number is a
    known fake-landlord pattern, so staff should see it at a glance."""
    shared = (
        Profile.objects.filter(phone_number=OuterRef("phone_number"))
        .exclude(phone_number="")
        .values("phone_number")
        .annotate(n=Count("pk"))
        .values("n")[:1]
    )
    return Coalesce(Subquery(shared, output_field=IntegerField()), 0)


def _users_sharing_a_device():
    """User ids whose browser (our login cookie, accounts.devices) was
    also used by another account. Families share phones, so it's a hint
    to look closer, not proof."""
    from collections import defaultdict

    from accounts.models import TrustedDevice

    users_by_device = defaultdict(set)
    for token_hash, user_id in TrustedDevice.objects.values_list("token_hash", "user_id"):
        users_by_device[token_hash].add(user_id)
    shared = set()
    for users in users_by_device.values():
        if len(users) > 1:
            shared |= users
    return shared


class HomePageCountFilter(admin.SimpleListFilter):
    """Who the home page's "People signed up" counts, and why everyone
    else isn't counted. Each option shows how many accounts it covers, so
    the home page number can be checked against it (the home page
    refreshes its numbers every 5 minutes)."""

    title = "home page numbers"
    parameter_name = "home_count"

    GROUPS = {
        "counted": ("Counted as signed up", SIGNED_UP),
        "staff": ("Not counted: staff", Q(user__is_staff=True)),
        "unfinished": ("Not counted: sign-up not finished", Q(user__is_staff=False, is_email_verified=False)),
        "closed": (
            "Not counted: closed or suspended",
            Q(user__is_staff=False, is_email_verified=True, user__is_active=False),
        ),
    }

    def lookups(self, request, model_admin):
        counts = Profile.objects.aggregate(
            **{key: Count("pk", filter=condition) for key, (_label, condition) in self.GROUPS.items()}
        )
        return [(key, f"{label} ({counts[key]})") for key, (label, _condition) in self.GROUPS.items()]

    def queryset(self, request, queryset):
        group = self.GROUPS.get(self.value() or "")
        return queryset.filter(group[1]) if group else queryset


class SharedDeviceFilter(admin.SimpleListFilter):
    title = "browser shared with other accounts"
    parameter_name = "shared_device"

    def lookups(self, request, model_admin):
        return (("yes", "Yes"),)

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(user_id__in=_users_sharing_a_device())
        return queryset


class SharedPhoneFilter(admin.SimpleListFilter):
    title = "phone shared with other accounts"
    parameter_name = "shared_phone"

    def lookups(self, request, model_admin):
        return (("yes", "Yes"), ("no", "No"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(_phone_accounts__gt=1)
        if self.value() == "no":
            return queryset.filter(_phone_accounts__lte=1)
        return queryset


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "role",
        "account_type",
        "ppra_number",
        "is_verified_landlord",
        "is_phone_verified",
        "is_email_verified",
        "open_reports_count",
        "phone_accounts",
        "device_accounts",
    )

    list_filter = (
        HomePageCountFilter,
        SharedPhoneFilter,
        SharedDeviceFilter,
        "role",
        "lister_type",
        "is_verified_landlord",
        "is_phone_verified",
        "is_email_verified",
    )

    list_editable = (
        "is_verified_landlord",
    )

    search_fields = (
        "user__username",
        "user__email",
        "phone_number",
        "business_name",
        "ppra_number",
    )

    actions = (email_finish_signup_link, verify_signup_manually, suspend_selected_accounts)

    readonly_fields = (
        "other_accounts_on_phone", "other_accounts_on_device", "ppra_check",
        "verification_reminders_sent", "last_verification_reminder_at",
        "signup_reminders_sent", "last_signup_reminder_at",
    )

    def save_model(self, request, obj, form, change):
        """Ticking "Verified landlord" (on this form or in the list) also
        approves any of their listings held for review: the verification
        check is the review. Same as "Approve and publish" on each."""
        super().save_model(request, obj, form, change)
        if not (change and obj.is_verified_landlord and "is_verified_landlord" in (form.changed_data or [])):
            return
        held = Room.objects.filter(owner_id=obj.user_id, held_for_review=True).select_related("owner")
        released = sum(1 for room in held if _release_hold(room, request.user))
        if released:
            clear_room_list_cache()
            self.message_user(
                request,
                f"{released} held listing(s) from {obj.user.email or obj.user.username} are now live, "
                "and the landlord has been emailed.",
                messages.SUCCESS,
            )

    def _device_mates(self, obj):
        from accounts.models import TrustedDevice

        hashes = TrustedDevice.objects.filter(user_id=obj.user_id).values("token_hash")
        return (
            Profile.objects.filter(user__trusted_devices__token_hash__in=hashes)
            .exclude(pk=obj.pk)
            .select_related("user")
            .distinct()
        )

    @admin.display(description="Same browser")
    def device_accounts(self, obj):
        mates = self._device_mates(obj).count()
        if not mates:
            return "-"
        url = reverse("admin:listings_profile_changelist") + "?shared_device=yes"
        return format_html('<a href="{}">⚠️ {} other account(s)</a>', url, mates)

    @admin.display(description="Other accounts on this browser")
    def other_accounts_on_device(self, obj):
        if not obj.pk:
            return "-"
        mates = self._device_mates(obj)
        if not mates:
            return "None"
        return format_html_join(
            ", ",
            '<a href="{}">{} ({})</a>',
            (
                (reverse("admin:listings_profile_change", args=[p.pk]), p.user.get_full_name() or p.user.username, p.user.email)
                for p in mates
            ),
        )

    @admin.display(description="Account type", ordering="lister_type")
    def account_type(self, obj):
        if obj.role != "landlord":
            return "-"
        if obj.is_agent_or_agency and obj.business_name:
            return f"{obj.get_lister_type_display()}: {obj.business_name}"
        return obj.get_lister_type_display()

    @admin.display(description="Before verifying an agent or agency")
    def ppra_check(self, obj):
        if not obj.pk or not obj.is_agent_or_agency:
            return "Not an agent or agency account."
        if not obj.ppra_number:
            return "No PPRA / FFC number given yet. Ask for it before ticking Verified landlord."
        return format_html(
            'Look up <strong>{}</strong> on the PPRA\'s public register at '
            '<a href="https://theppra.org.za" target="_blank" rel="noopener">theppra.org.za</a> '
            "and check the name matches before ticking Verified landlord.",
            obj.ppra_number,
        )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _open_reports=Count(
                "user__fraud_reports_against",
                filter=Q(user__fraud_reports_against__status__in=_OPEN_REPORT_STATUSES),
                distinct=True,
            ),
            _phone_accounts=_accounts_on_same_phone(),
        )

    @admin.display(description="Same phone", ordering="_phone_accounts")
    def phone_accounts(self, obj):
        if obj._phone_accounts <= 1:
            return "-"
        url = reverse("admin:listings_profile_changelist") + f"?q={obj.phone_number}"
        return format_html('<a href="{}">⚠️ {} accounts</a>', url, obj._phone_accounts)

    @admin.display(description="Other accounts on this phone number")
    def other_accounts_on_phone(self, obj):
        if not obj.pk or not obj.phone_number:
            return "-"
        others = (
            Profile.objects.filter(phone_number=obj.phone_number)
            .exclude(pk=obj.pk)
            .select_related("user")
        )
        if not others:
            return "None"
        return format_html_join(
            ", ",
            '<a href="{}">{} ({})</a>',
            (
                (reverse("admin:listings_profile_change", args=[p.pk]), p.user.get_full_name() or p.user.username, p.user.email)
                for p in others
            ),
        )

    @admin.display(description="Open reports", ordering="_open_reports")
    def open_reports_count(self, obj):
        return obj._open_reports


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = (
        "room",
        "user",
        "rating",
        "created_at",
    )
    

@admin.register(ScheduledJobRun)
class ScheduledJobRunAdmin(admin.ModelAdmin):
    """Read-only view of when each scheduled job last ran."""

    list_display = ("name", "last_started_at", "last_finished_at", "took", "last_ok")
    readonly_fields = ("name", "last_started_at", "last_finished_at", "took", "last_ok", "last_error")

    @admin.display(description="Took")
    def took(self, obj):
        """How long the last run took. These jobs run inside the web
        server, so one that starts taking minutes is the sign to move the
        jobs to their own server (docs/scaling_runbook.md)."""
        start, end = obj.last_started_at, obj.last_finished_at
        if not start:
            return "-"
        if not end or end < start:
            return "Running"
        seconds = (end - start).total_seconds()
        if seconds < 10:
            return f"{seconds:.1f} s"
        if seconds < 60:
            return f"{seconds:.0f} s"
        return f"{int(seconds // 60)} min {int(seconds % 60)} s"

    def has_add_permission(self, request):
        return False


@admin.register(ManagementRequest)
class ManagementRequestAdmin(admin.ModelAdmin):
    """Landlords asking us to manage their property. Whoever calls them
    changes the status straight from the list; "last called" fills itself
    in when the status moves on from "New"."""

    list_display = ("name", "call_links", "area", "properties", "rooms", "rent_collection",
                    "status", "created_at", "last_called_at")
    list_display_links = ("name",)
    list_editable = ("status",)
    list_filter = ("status", "rent_collection", "created_at")
    search_fields = ("name", "phone", "email", "area")
    readonly_fields = ("user", "consent", "created_at", "updated_at", "last_called_at")
    fieldsets = (
        ("The landlord", {"fields": ("name", "phone", "email", "best_time", "user", "consent")}),
        ("The property", {"fields": ("area", "properties", "rooms", "rent_collection", "message")}),
        ("Follow-up", {"fields": ("status", "staff_notes", "last_called_at", "created_at", "updated_at")}),
    )

    @admin.display(description="Call")
    def call_links(self, obj):
        digits = "".join(ch for ch in obj.phone if ch.isdigit())
        return format_html(
            '<a href="tel:{}">{}</a> · <a href="https://wa.me/{}" target="_blank" rel="noopener">WhatsApp</a>',
            obj.phone, obj.phone, digits,
        )

    def save_model(self, request, obj, form, change):
        if change and "status" in form.changed_data and obj.status != "new":
            obj.last_called_at = timezone.now()
        super().save_model(request, obj, form, change)
