import logging

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.devices import DEVICE_COOKIE_NAME, forget_devices, hash_token
from accounts.models import TrustedDevice

from ..forms import ProfileUpdateForm, UserUpdateForm
from ..models import Favorite, Room, RoomImage, RoomStat

logger = logging.getLogger(__name__)

# Most recently viewed rooms shown on a tenant's profile.
VIEWED_ROOMS_SHOWN = 24


@login_required
def profile(request):
    user = request.user
    p = user.profile

    def dash(value):
        value = (value or "").strip() if isinstance(value, str) else value
        return value if value else "Not added"

    # ---------------- TENANT DATA ----------------
    # Room ids first, then one shared card loader (photos, owner profile
    # and ratings in 3 queries). This used to load EVERY view this tenant
    # ever made (unbounded) and then ran per-card queries for photos and
    # ratings.
    from django.db.models import Max

    from .room_views import _room_cards

    saved_ids = list(
        Favorite.objects.filter(user=user).order_by("-created_at").values_list("room_id", flat=True)
    )
    saved_rooms = _room_cards(saved_ids)

    viewed = RoomStat.objects.filter(user=user, stat_type="view", room__isnull=False)
    viewed_ids = [
        row["room_id"]
        for row in viewed.values("room_id").annotate(last_view=Max("created_at")).order_by("-last_view")[:VIEWED_ROOMS_SHOWN]
    ]
    viewed_rooms = _room_cards(viewed_ids)
    viewed_total = viewed.values("room_id").distinct().count() if len(viewed_ids) >= VIEWED_ROOMS_SHOWN else len(viewed_ids)

    # ---------------- LANDLORD STATS ----------------
    rooms_count = 0
    image_count = 0
    contact_count = 0

    if p.role == "landlord":
        rooms = Room.objects.filter(owner=user)

        rooms_count = rooms.count()
        image_count = RoomImage.objects.filter(
            room__owner=user
        ).count()

        contact_count = RoomStat.objects.filter(
            room__owner=user,
            stat_type__startswith="contact"
        ).count()

    # ---------------- HEADER ----------------
    persona_text = (
        p.get_persona_display()
        if p.persona
        else "Not set"
    )

    if p.role == "tenant":
        badge_text = persona_text
    elif p.role == "landlord":
        badge_text = p.account_type_label if p.is_agent_or_agency else "Landlord"
    elif p.role == "driver":
        badge_text = "Driver"
    else:
        badge_text = p.role.capitalize()

    verified_badge = (
        "Verified"
        if (
            p.role == "landlord"
            and getattr(p, "is_verified_landlord", False)
        )
        else ""
    )

    # ---------------- STATS ----------------
    stat_cards = []
    stat_links = []

    if p.role == "tenant":
        stat_cards = [
            {
                "number": len(saved_rooms),
                "label": "Saved rooms"
            },
            {
                "number": viewed_total,
                "label": "Viewed rooms"
            },
        ]
    elif p.role == "landlord":
        stat_links = [
            {
                "href": reverse("landlord_rooms"),
                "number": rooms_count,
                "label": "Rooms"
            },
            {
                "href": reverse("landlord_images_hub"),
                "number": image_count,
                "label": "Images"
            },
            {
                "href": reverse("contacts_analytics"),
                "number": contact_count,
                "label": "Contacts"
            },
        ]

    # ---------------- DETAILS ----------------
    detail_rows = [
        {
            "label": "Name",
            "value": f"{dash(user.first_name)} {dash(user.last_name)}"
        },
        {
            "label": "Email",
            "value": dash(user.email)
        },
        {
            "label": "Cell",
            "value": dash(p.full_phone())   # <-- now works for BOTH
        },
    ]

    if p.role == "tenant":
        detail_rows.append({
            "label": "Persona",
            "value": persona_text
        })

    elif p.role == "landlord":
        detail_rows.extend([
            {
                "label": "Alt",
                "value": dash(p.alt_no)
            },
            {
                "label": "Address",
                "value": dash(p.home_address)
            },
            {
                "label": "Postal",
                "value": dash(p.postal_code)
            },
        ])

    # ---------------- TENANT SECTIONS ----------------
    tenant_sections = []

    if p.role == "tenant":
        tenant_sections = [
            {
                "title": "Saved rooms",
                "rooms": saved_rooms
            },
            {
                "title": "Viewed rooms",
                "rooms": viewed_rooms
            },
        ]

    return render(
        request,
        "listings/profile.html",
        {
            "p": p,
            "badge_text": badge_text,
            "verified_badge": verified_badge,
            "stat_cards": stat_cards,
            "stat_links": stat_links,
            "detail_rows": detail_rows,
            "tenant_sections": tenant_sections,
        },
    )


@login_required
def edit_profile(request):
    user = request.user
    profile = user.profile

    u_form = UserUpdateForm(
        request.POST or None,
        instance=user
    )

    p_form = ProfileUpdateForm(
        request.POST or None,
        instance=profile
    )

    landlord_only = ["alt_no", "home_address", "postal_code", "lister_type", "business_name", "ppra_number"]

    # hide landlord-only fields for tenants
    if profile.role == "tenant":
        for field in landlord_only:
            p_form.fields.pop(field, None)
        p_form.fields["persona"].required = True

    # hide tenant-only field for landlords
    elif profile.role == "landlord":
        p_form.fields.pop("persona", None)
        # Signup requires these to verify landlords; they can't be
        # cleared afterwards.
        p_form.fields["home_address"].required = True
        p_form.fields["postal_code"].required = True

    # neither tenant nor landlord role-specific fields apply (e.g. driver)
    else:
        for field in ["persona", *landlord_only]:
            p_form.fields.pop(field, None)

    # What the Verified badge was given for. is_valid() writes the posted
    # values onto `profile`, so this is read first.
    verified_details = (profile.lister_type, profile.business_name, profile.ppra_number)

    if request.method == "POST":

        u_valid = u_form.is_valid()
        p_valid = p_form.is_valid()

        if u_valid and p_valid:

            user_obj = u_form.save(commit=False)
            profile_obj = p_form.save(commit=False)

            # preserve country code
            profile_obj.country_code = p_form.cleaned_data.get(
                "country_code",
                profile.country_code
            )

            # preserve phone
            phone = p_form.cleaned_data.get("phone_number")
            if phone:
                profile_obj.phone_number = phone

            # Admin checked the account type, agency name and PPRA number
            # before verifying. Changing any of them pauses the badge until
            # they're checked again, so a verified private landlord can't
            # turn into a "verified agency" unchecked.
            badge_paused = profile_obj.is_verified_landlord and (
                (profile_obj.lister_type, profile_obj.business_name, profile_obj.ppra_number)
                != verified_details
            )
            if badge_paused:
                profile_obj.is_verified_landlord = False

            with transaction.atomic():
                user_obj.save()
                profile_obj.save()

            if badge_paused:
                messages.warning(
                    request,
                    "Profile updated. You changed your account type, agency name or PPRA number, "
                    "so your Verified badge is paused until we check the new details. "
                    "Message our support team on WhatsApp to get it back.",
                )
            else:
                messages.success(
                    request,
                    "Profile updated successfully."
                )
            return redirect("profile")

        else:
            logger.error(u_form.errors)
            logger.error(p_form.errors)
            messages.error(
                request,
                "Please fix the errors below."
            )

    return render(
        request,
        "listings/edit_profile.html",
        {
            "u_form": u_form,
            "p_form": p_form,
            "p": profile,
        },
    )


@login_required
def account_settings(request):
    current_token = request.COOKIES.get(DEVICE_COOKIE_NAME)
    current_hash = hash_token(current_token) if current_token else None

    devices = list(request.user.trusted_devices.order_by("-last_seen_at"))
    for device in devices:
        device.is_current = bool(current_hash) and device.token_hash == current_hash

    return render(
        request,
        "listings/account_settings.html",
        {"devices": devices},
    )


def _style_password_form(form):
    # PasswordChangeForm's default widgets carry no CSS class - every
    # other form field in the app gets "input" via its widget attrs
    # (see UserUpdateForm/ProfileUpdateForm in forms.py), so match that
    # here rather than leaving these three fields looking unstyled.
    autocompletes = {
        "old_password": "current-password",
        "new_password1": "new-password",
        "new_password2": "new-password",
    }
    for name, field in form.fields.items():
        field.widget.attrs.update({
            "class": "input",
            "autocomplete": autocompletes.get(name, ""),
        })
    return form


@login_required
def change_password(request):
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        _style_password_form(form)

        if form.is_valid():
            user = form.save()
            # Otherwise Django's session auth hash check logs the user
            # out immediately - changing your own password shouldn't
            # end your current session.
            update_session_auth_hash(request, user)
            # A new password ends trust on every other device, so anyone
            # who knew the old one has to confirm by email again.
            forget_devices(user, keep_request=request)

            messages.success(request, "Password changed. Other devices will need to confirm it's you next time they sign in.")
            return redirect("account_settings")

        messages.error(request, "Please fix the errors below.")
    else:
        form = _style_password_form(PasswordChangeForm(request.user))

    return render(request, "listings/change_password.html", {"form": form})


@login_required
@require_POST
def revoke_trusted_device(request, device_id):
    device = get_object_or_404(
        TrustedDevice, id=device_id, user=request.user
    )
    device.delete()

    messages.success(
        request,
        "Device removed. It will need to verify again next time it signs in.",
    )
    return redirect("account_settings")

