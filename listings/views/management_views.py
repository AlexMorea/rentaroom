"""Property management with our licensed partner.

Hidden until settings.MANAGEMENT_ENABLED is on (the partner agreement is
signed): until then the page and its form answer 404 to everyone except
staff, who can preview them.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMessage
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from utils import ratelimit

from ..forms import ManagementRequestForm
from ..models import ManagementRequest
from .auth_views import _client_ip

logger = logging.getLogger(__name__)

# Requests from one network per hour, so a script can't flood the list.
MANAGEMENT_MAX_REQUESTS = 5
MANAGEMENT_WINDOW_SECONDS = 3600
# A second request from the same number while the first is still waiting
# for a call updates that one, so nobody is called twice.
MERGE_WITHIN_DAYS = 14

SENT_MESSAGE = "Thank you. We've got your details and we'll call you to talk it through."


def management_is_live() -> bool:
    return bool(settings.MANAGEMENT_ENABLED)


def _missing_before_launch() -> list[str]:
    """What still has to be filled in on Render before switching on."""
    missing = []
    if not settings.MANAGEMENT_PARTNER_PPRA_NUMBER:
        missing.append("the partner's PPRA registration number (MANAGEMENT_PARTNER_PPRA_NUMBER)")
    if not settings.MANAGEMENT_PARTNER_FFC_NUMBER:
        missing.append("the partner's Fidelity Fund certificate number (MANAGEMENT_PARTNER_FFC_NUMBER)")
    if not settings.MANAGEMENT_MONTHLY_FEE:
        missing.append("the monthly fee (MANAGEMENT_MONTHLY_FEE), or leave it blank to quote on the call")
    return missing


def _initial_for(user) -> dict:
    if not user.is_authenticated:
        return {}
    profile = getattr(user, "profile", None)
    return {
        "name": user.get_full_name() or "",
        "email": user.email or "",
        "phone": getattr(profile, "phone_number", "") or "",
    }


def _save_request(form, user):
    """Saves the request, or updates a recent one from the same number
    that nobody has called yet. Returns (request, is_new)."""
    data = form.cleaned_data
    recent = (
        ManagementRequest.objects.filter(
            phone=data["phone"], status="new",
            created_at__gte=timezone.now() - timedelta(days=MERGE_WITHIN_DAYS),
        )
        .order_by("-created_at")
        .first()
    )
    if recent:
        for field in form.Meta.fields:
            setattr(recent, field, data[field])
        if user.is_authenticated and not recent.user_id:
            recent.user = user
        recent.save()
        return recent, False

    obj = form.save(commit=False)
    if user.is_authenticated:
        obj.user = user
    obj.save()
    return obj, True


def _email_team(request, obj, is_new):
    lines = [
        f"Name: {obj.name}",
        f"Phone: {obj.phone}",
        f"Email: {obj.email or '-'}",
        f"Area: {obj.area}",
        f"Properties: {obj.properties}",
        f"Rooms: {obj.rooms}",
        f"Tenants pay now: {obj.get_rent_collection_display()}",
        f"Best time to call: {obj.best_time or '-'}",
        "",
        obj.message or "(no message)",
        "",
        "Open it in the admin to update the status after the call:",
        request.build_absolute_uri(reverse("admin:listings_managementrequest_change", args=[obj.pk])),
    ]
    heading = "New management request" if is_new else "Management request updated"
    try:
        EmailMessage(
            subject=f"[Rooms4You] {heading}: {obj.name}, {obj.area} ({obj.rooms} rooms)",
            body="\n".join(lines),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[settings.MANAGEMENT_LEADS_EMAIL],
            reply_to=[obj.email] if obj.email else None,
        ).send()
    except Exception:
        # The request is saved and shows in the admin either way.
        logger.exception("Couldn't email the team about management request %s", obj.pk)


def property_management(request):
    is_staff = request.user.is_authenticated and request.user.is_staff
    if not management_is_live() and not is_staff:
        raise Http404

    if request.method == "POST":
        if (request.POST.get("website") or "").strip():
            # Honeypot: answer as a real send would, save nothing.
            logger.info("Management form honeypot triggered from IP %s", _client_ip(request))
            messages.success(request, SENT_MESSAGE)
            return redirect("property_management")

        form = ManagementRequestForm(request.POST)
        if ratelimit.hit(f"management_requests:{_client_ip(request)}",
                         MANAGEMENT_MAX_REQUESTS, MANAGEMENT_WINDOW_SECONDS):
            messages.error(request, "Too many requests from this network. Please try again later, "
                                    "or WhatsApp our support team.")
        elif form.is_valid():
            obj, is_new = _save_request(form, request.user)
            _email_team(request, obj, is_new)
            messages.success(request, SENT_MESSAGE)
            return redirect("property_management")
        else:
            messages.error(request, "Please check the highlighted fields.")
    else:
        form = ManagementRequestForm(initial=_initial_for(request.user))

    fee = settings.MANAGEMENT_MONTHLY_FEE
    return render(request, "listings/property_management.html", {
        "form": form,
        "is_preview": not management_is_live(),
        "missing_before_launch": _missing_before_launch() if is_staff else [],
        "partner_name": settings.MANAGEMENT_PARTNER_NAME,
        "partner_ppra": settings.MANAGEMENT_PARTNER_PPRA_NUMBER,
        "partner_ffc": settings.MANAGEMENT_PARTNER_FFC_NUMBER,
        "monthly_fee": int(fee) if fee.isdigit() else None,
    })
