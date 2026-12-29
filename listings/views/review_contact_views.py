import logging
import re
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from utils.email import send_template_email

from accounts.push import notify_user
from trust.models import FraudReport

from ..analytics import record_once
from ..contact_limits import LIMIT_MESSAGE, new_contact_blocked
from ..contact_text import hide_contact_details
from ..models import Contact, Message, Review, Room
from ..utils import normalize_sa_phone

logger = logging.getLogger(__name__)


@login_required
@require_POST
def add_review(request, room_id):
    room = get_object_or_404(Room, id=room_id)
    reviews_url = reverse("room_detail", args=[room.id]) + "#reviews"

    # ROLE CHECK (SYSTEM MESSAGE INSTEAD OF RAW ERROR)
    if hasattr(request.user, "profile") and request.user.profile.role != "tenant":
        messages.warning(request, "Only tenants can review rooms.")
        return redirect(reviews_url)

    # Only tenants who've actually reached out about this room can review
    # it - otherwise anyone could review any room sight unseen, and since
    # reviews now feed the ranking score, that'd be an easy way to game it.
    if not Contact.objects.filter(room=room, user=request.user).exists():
        messages.warning(
            request,
            "You can review a room after contacting the landlord about it."
        )
        return redirect(reviews_url)

    rating = request.POST.get("rating")
    comment = (request.POST.get("comment") or "").strip()[:1000]

    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = None

    if rating is None or not (1 <= rating <= 5):
        messages.error(request, "Please tap a star to choose your rating (1 to 5).")
        return redirect(reviews_url)

    _review, created = Review.objects.update_or_create(
        room=room,
        user=request.user,
        defaults={
            "rating": rating,
            "comment": comment
        }
    )

    messages.success(request, "Thanks! Your review is posted." if created else "Your review is updated.")
    return redirect(reviews_url)


VALID_REPORT_REASONS = {choice for choice, _label in FraudReport.CATEGORY_CHOICES}


@login_required
@require_POST
def report_room(request, pk):
    room = get_object_or_404(Room, pk=pk)
    report_url = reverse("room_detail", args=[room.id]) + "#report"

    reason = (request.POST.get("reason") or "").strip()
    detail = (request.POST.get("detail") or "").strip()[:1500]

    if room.owner_id == request.user.id:
        messages.info(request, "You can't report your own advert.")
        return redirect(report_url)

    # reason required
    if not reason:
        messages.error(
            request,
            "Please choose what's wrong with this advert."
        )
        return redirect(report_url)

    # if "other", require detail
    if reason.lower() == "other" and not detail:
        messages.error(
            request,
            "Please tell us what happened, so our team knows what to check."
        )
        return redirect(report_url)

    # One open report per person per listing: a second tap shouldn't file
    # (and email the team about) the same thing twice.
    existing = FraudReport.objects.filter(
        reporter=request.user, room=room,
        status__in=(FraudReport.STATUS_NEW, FraudReport.STATUS_INVESTIGATING),
    ).first()
    if existing:
        messages.info(
            request,
            f"You've already reported this advert (ref {existing.reference_code}). Our team is looking into it.",
        )
        return redirect(report_url)

    logger.info(
        f"ROOM REPORT | room={room.id} | "
        f"user={request.user.id if request.user.is_authenticated else 'anonymous'} | "
        f"reason={reason} | detail={detail}"
    )

    # Persist the report so the Trust & Safety team can actually see and
    # action it, instead of it only ever existing as a log line nobody
    # queries. The room-detail form's reason values (spam/scam/abuse/
    # wrong_info) are a subset of FraudReport's categories, so they map
    # straight across.
    report = FraudReport.objects.create(
        reporter=request.user if request.user.is_authenticated else None,
        room=room,
        reported_user=room.owner,
        category=reason if reason in VALID_REPORT_REASONS else FraudReport.CATEGORY_OTHER,
        detail=detail,
    )

    messages.success(
        request,
        f"Thanks, your report was received (ref {report.reference_code}). "
        "Our Trust & Safety team will check this advert."
    )

    return redirect(report_url)


def full_room_message(room) -> str:
    """What WhatsApp and email start with when the room is full, so the
    landlord sees straight away that the tenant knows it's taken. Rooms
    with space start as before (WhatsApp empty, email "I'm interested")."""
    title = hide_contact_details(room.title).strip()
    if len(title) > 60:
        title = title[:59].rstrip() + "…"
    return (
        f'Hi, I saw your room "{title}" on Rooms4You is full. '
        "Please let me know when a spot opens, or if you have another room available."
    )


@login_required
def track_contact(request, room_id, method):
    """
    Direct external contact - Call opens the phone dialer, WhatsApp opens
    a chat with the landlord's real WhatsApp, Email opens a mailto:.
    In-app chat (conversation_thread) stays available alongside these.
    Logged-in members only, and limited per account per day (see
    contact_limits), since each tap reveals the landlord's real details.
    """
    if method not in ["phone", "whatsapp", "email"]:
        return HttpResponseForbidden("Invalid contact method.")

    room = get_object_or_404(Room, id=room_id, is_available=True)

    if request.user.id == room.owner_id:
        messages.error(request, "You can't contact yourself about your own advert.")
        return redirect("room_detail", pk=room.id)

    # Each tap reveals the landlord's real number or address, so one
    # account can't collect them for every room (see contact_limits).
    if new_contact_blocked(request.user, room):
        messages.error(request, LIMIT_MESSAGE)
        return redirect("room_detail", pk=room.id)

    # Only the bookkeeping is de-duplicated. This used to bounce a second
    # tap within 5 minutes straight back to the listing, so a tenant who
    # closed WhatsApp or the dialer and tapped again got nowhere.
    cache_key = f"contact:{request.user.id}:{room.id}:{method}"
    first_tap = not cache.get(cache_key)
    # Only the very first contact by this tenant on this room (by this
    # method) notifies the landlord. The 5-minute cache alone used to
    # let one tenant re-send the "new inquiry" email every 5 minutes.
    first_ever = False

    if first_tap:
        cache.set(cache_key, True, 300)

        first_ever = record_once(room, request.user, f"contact_{method}")
        Contact.objects.get_or_create(room=room, user=request.user)

    phone_raw = (room.contact_phone or "").strip()
    whatsapp_raw = (room.contact_whatsapp or "").strip() or phone_raw
    # wa.me needs the international form - older listings may hold "082...".
    phone_digits = re.sub(r"\D", "", normalize_sa_phone(whatsapp_raw))
    landlord_email = (room.contact_email or room.owner.email or "").strip()

    if method == "phone":
        tel = phone_raw.replace(" ", "")
        if not tel:
            return redirect("room_detail", pk=room.id)

        return render(
            request,
            "listings/external_link.html",
            {
                "title": "Calling…",
                "link": f"tel:{tel}",
                "button_text": "Call now",
                "fallback_text": "If your phone app didn't open, tap the button below.",
            },
        )

    if method == "whatsapp":
        if not phone_digits or len(phone_digits) < 9:
            return redirect("room_detail", pk=room.id)

        whatsapp_url = f"https://wa.me/{phone_digits}"
        if room.is_full:
            whatsapp_url += "?text=" + quote(full_room_message(room))

        return render(
            request,
            "listings/external_link.html",
            {
                "title": "Opening WhatsApp…",
                "link": whatsapp_url,
                "button_text": "Open WhatsApp",
                "fallback_text": "If WhatsApp didn't open, tap the button below.",
            },
        )

    if method == "email":
        if not landlord_email:
            return redirect("room_detail", pk=room.id)

        subject = quote(f"Rooms4You enquiry: {room.title}")
        if room.is_full:
            body = quote(full_room_message(room))
        else:
            body = quote(f"Hi, I'm interested in your room advert ({room.title}) in {room.location}.")
        mailto = f"mailto:{landlord_email}?subject={subject}&body={body}"

        if first_ever:
            try:
                send_template_email(
                    subject=f'Someone is interested in "{room.title}"',
                    to_email=room.owner.email,
                    template="emails/new_inquiry.html",
                    context={
                        "room": room,
                        "user": request.user
                    }
                )
            except Exception:  # noqa: BLE001 - the tenant still gets the landlord's email address
                logger.warning("Failed to send new-inquiry notification email for room %s", room.id, exc_info=True)

            notify_user(
                room.owner,
                title=f"New enquiry on {room.title}",
                body=f"{request.user.first_name or request.user.username} is interested in your advert.",
                url=reverse("room_detail", args=[room.id]),
            )

        return render(
            request,
            "listings/external_link.html",
            {
                "title": "Opening email…",
                "link": mailto,
                "button_text": "Open email",
                "fallback_text": "If your email app didn't open, tap the button below.",
                # mailto: only works if the device has a mail app set as
                # the default handler - not guaranteed, especially on
                # Android. This gives anyone without one a way to still
                # get in touch instead of hitting a dead end.
                "copy_value": landlord_email,
                "copy_label": "Copy landlord's email address",
            },
        )

    return redirect("room_detail", pk=room.id)


@login_required
@require_POST
def mark_success(request, room_id):
    # POST only: as a GET it could be triggered by any <img> tag on any
    # site a signed-in user visited (the page's own form already POSTs).
    room = get_object_or_404(Room, id=room_id)
    record_once(room, request.user, "success")
    messages.success(request, "Thanks for letting us know you moved in.")
    return redirect("room_detail", pk=room.id)

