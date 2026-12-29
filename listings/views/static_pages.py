import logging
import os
from functools import lru_cache
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.mail import BadHeaderError, EmailMessage
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from billing import pricing
from placements.models import Placement

from ..forms import ContactMessageForm
from ..seasonal import hero_season
from utils import ratelimit

from ..models import SIGNED_UP, Contact, Profile, Room, RoomStat
from .auth_views import _client_ip

CONTACT_RECIPIENT_EMAIL = settings.COMPANY_EMAIL

# Contact form throttle, mirroring the signup one in auth_views: counts
# every POST from a network, so a script can't flood the inbox.
CONTACT_MAX_ATTEMPTS = 5
CONTACT_WINDOW_SECONDS = 3600

# Site-wide counters on the home/services pages. They were four to five
# COUNT(*) queries on every hit - full scans of the rooms, contacts,
# reviews and profiles tables, on the page a viral link sends everyone
# to. Nobody needs them to the second.
SITE_STATS_CACHE_SECONDS = 300


def _cached_counts(key, compute):
    data = cache.get(key)
    if data is None:
        data = compute()
        cache.set(key, data, SITE_STATS_CACHE_SECONDS)
    return data

logger = logging.getLogger(__name__)


def home(request):
    q = (request.GET.get("q") or "").strip()
    location = (request.GET.get("location") or "").strip()
    room_type = (request.GET.get("type") or "").strip()

    # redirect search to room list
    if request.GET.get("go") == "1":
        # urlencode: raw values used to be pasted in, so "&" or "#" in a
        # search broke it and a newline (%0A) crashed the redirect (500).
        querystring = urlencode(
            [(k, v) for k, v in (("q", q), ("location", location), ("type", room_type)) if v]
        )

        return redirect(
            f"/rooms/?{querystring}"
            if querystring
            else "/rooms/"
        )

    # Honest numbers only. "Rooms advertised" counts the rooms Browse shows
    # (not held, hidden or removed ones), and people only count once they've
    # finished sign-up (see SIGNED_UP; Profiles admin -> "home page numbers"
    # shows who is and isn't counted). Staff, and staff test enquiries, are
    # left out.
    signed_up = Profile.objects.filter(SIGNED_UP)
    stats = _cached_counts("site_stats:home:v3", lambda: {
        "room_count": Room.objects.filter(is_available=True).count(),
        "contact_count": Contact.objects.filter(user__is_staff=False).count(),
        "landlord_count": signed_up.filter(role="landlord").count(),
        "member_count": signed_up.count(),
    })

    context = {
        **stats,
        # Seasonal hero decorations ("festive" in December) - see listings/seasonal.py.
        "hero_season": hero_season(),

        "values": {
            "q": q,
            "location": location,
            "type": room_type,
        },

        "selected": {
            "any": room_type == "",
            "Single Room": room_type == "Single Room",
            "Shared Room": room_type == "Shared Room",
            "Bachelor": room_type == "Bachelor",
            "Ensuite": room_type == "Ensuite",
            "Student Accommodation": room_type == "Student Accommodation",
            "Backroom": room_type == "Backroom",
            "Cottage": room_type == "Cottage",
            "Apartment": room_type == "Apartment",
            "House": room_type == "House",
        },
    }

    return render(
        request,
        "listings/home.html",
        context
    )


def about(request):
    return render(request, "listings/about.html")


def support(request):
    return render(request, "listings/support.html")


def terms(request):
    return render(
        request,
        "listings/terms.html"
    )


def privacy(request):
    return render(
        request,
        "listings/privacy.html"
    )


def safety(request):
    return render(
        request,
        "listings/safety.html"
    )


def services(request):
    stats = _cached_counts("site_stats:services:v1", lambda: {
        "rooms_available": Room.objects.filter(is_available=True).count(),
        "total_rooms": Room.objects.count(),
        "contacts_made": RoomStat.objects.filter(stat_type__startswith="contact").count(),
        # Real, dual-confirmed move-ins (the old "success" RoomStat type
        # was never written anywhere, so this always showed 0).
        "move_ins": Placement.objects.filter(
            status__in=[Placement.STATUS_MOVED_IN, Placement.STATUS_SUCCESS_FEE_DUE, Placement.STATUS_PAID]
        ).count(),
    })
    from accounts import founding

    context = {
        **stats,
        "pro_from": pricing.PRO_BANDS[0].monthly_price,
        "boost_from": pricing.BOOST_OPTIONS[0].price,
        "founding_open": founding.programme_open(),
        "founding_free_until": founding.free_until(),
    }
    return render(request, "listings/services.html", context)


def contact(request):
    if request.method == "POST" and (request.POST.get("website") or "").strip():
        # Honeypot tripped. Answer exactly as a real send would, so the
        # bot has no signal that it was caught - nothing is emailed.
        logger.info("Contact form honeypot triggered from IP %s", _client_ip(request))
        messages.success(request, "Thanks for getting in touch. We'll reply as soon as we can.")
        return redirect("contact")

    if request.method == "POST":
        contact_key = f"contact_attempts:{_client_ip(request)}"

        if ratelimit.hit(contact_key, CONTACT_MAX_ATTEMPTS, CONTACT_WINDOW_SECONDS):
            messages.error(
                request,
                "Too many messages from this network. Please try again later, or email "
                f"{CONTACT_RECIPIENT_EMAIL} directly.",
            )
            return render(request, "listings/contact.html", {"form": ContactMessageForm(request.POST)})

        form = ContactMessageForm(request.POST)

        if form.is_valid():
            name = form.cleaned_data["name"]
            email = form.cleaned_data["email"]
            reason = dict(ContactMessageForm.REASON_CHOICES)[form.cleaned_data["reason"]]
            message = form.cleaned_data["message"]

            try:
                EmailMessage(
                    subject=f"[Rooms4You Contact] {reason} from {name}",
                    body=f"From: {name} <{email}>\nReason: {reason}\n\n{message}",
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[CONTACT_RECIPIENT_EMAIL],
                    reply_to=[email],
                ).send()
                messages.success(
                    request,
                    "Thanks for getting in touch. We'll reply as soon as we can.",
                )
                return redirect("contact")
            except BadHeaderError:
                messages.error(request, "Part of your message couldn't be sent. Please check it and try again.")
            except Exception:
                logger.exception("Failed to send contact form email")
                messages.error(
                    request,
                    "We couldn't send your message just now. Please email "
                    f"{CONTACT_RECIPIENT_EMAIL} directly instead.",
                )
        else:
            messages.error(request, "Please fix the errors below.")
    else:
        form = ContactMessageForm()

    return render(request, "listings/contact.html", {"form": form})


def offline_page(request):
    """Served by the service worker when a navigation request fails
    while offline and nothing cached matches it."""
    return render(request, "listings/offline.html")


def service_worker_view(request):
    """
    Serves the service worker at the site ROOT (e.g. rooms4you.co.za/service-worker.js)
    rather than from /static/js/. A service worker's default scope is
    limited to the directory it's served from - if this lived at
    /static/js/service-worker.js it would only be able to control
    /static/js/*, not the actual site pages. Serving it via a root-level
    view sidesteps needing a Service-Worker-Allowed header on WhiteNoise.
    """
    return HttpResponse(_service_worker_source(), content_type="application/javascript")


@lru_cache(maxsize=1)
def _service_worker_source():
    # Read once per process instead of from disk on every request; the
    # file only changes with a deploy, which restarts the process.
    sw_path = os.path.join(settings.BASE_DIR, "static", "js", "service-worker.js")
    with open(sw_path, "r", encoding="utf-8") as f:
        return f.read()


def robots_txt(request):
    """Tells search engine crawlers what they can index and points them
    at the sitemap. Served dynamically (not a static file) so the
    sitemap URL is always correct without needing to hardcode it twice."""
    lines = []
    for agent in settings.BLOCKED_BOT_AGENTS:
        lines += [f"User-agent: {agent}", "Disallow: /", ""]
    lines += [
        "User-agent: *",
        "Allow: /",
        "Disallow: /dashboard/",
        "Disallow: /landlord/",
        "Disallow: /profile/",
        "Disallow: /inbox/",
        "Disallow: /rooms/*/edit/",
        "Disallow: /rooms/*/images/",
        "Disallow: /rooms/new/",
        "",
        f"Sitemap: https://www.rooms4you.co.za{reverse('sitemap')}",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain")


def assetlinks_json(request):
    """
    Digital Asset Links file Android's Trusted Web Activity uses to
    verify the Play Store app is allowed to open rooms4you.co.za links
    without the browser chrome/URL bar. Package name and cert
    fingerprints come from env vars (settings.TWA_PACKAGE_NAME /
    TWA_SHA256_FINGERPRINTS) instead of being hardcoded here, because
    they don't exist until someone actually generates the Android
    signing keystore (see mobile/android/README.md) - until then this
    correctly serves an empty array rather than 500ing or lying about a
    package that isn't published yet.
    """
    if not (settings.TWA_PACKAGE_NAME and settings.TWA_SHA256_FINGERPRINTS):
        return JsonResponse([], safe=False)

    return JsonResponse([
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": settings.TWA_PACKAGE_NAME,
                "sha256_cert_fingerprints": settings.TWA_SHA256_FINGERPRINTS,
            },
        }
    ], safe=False)



def pricing_refunds(request):
    """Public Pricing & Refunds page - prices come from billing.pricing,
    the same source checkout charges from, so they can't drift."""
    from accounts import founding
    from billing import pricing

    return render(request, "listings/pricing_refunds.html", {
        "bands": [
            {
                "band": band,
                "monthly": pricing.pro_price(band, pricing.CYCLE_MONTHLY),
                "annual": pricing.pro_price(band, pricing.CYCLE_ANNUAL),
                "founding_monthly": pricing.pro_price(band, pricing.CYCLE_MONTHLY, pricing.FOUNDING_DISCOUNT_PERCENT),
            }
            for band in pricing.PRO_BANDS
        ],
        "boost_options": pricing.BOOST_OPTIONS,
        "free_boosts_per_month": pricing.PRO_FREE_BOOSTS_PER_MONTH,
        "founding_discount": pricing.FOUNDING_DISCOUNT_PERCENT,
        "founding_grace_days": pricing.FOUNDING_LOCK_GRACE_DAYS,
        "founding_discount_months": pricing.FOUNDING_DISCOUNT_MONTHS,
        "founding_discount_until": founding.discount_until(),
        "founding_signup_deadline": founding.signup_deadline(),
        "founding_free_until": founding.free_until(),
        "annual_months_charged": pricing.ANNUAL_MONTHS_CHARGED,
        "pro_from": min(pricing.pro_price(band, pricing.CYCLE_MONTHLY) for band in pricing.PRO_BANDS),
        "boost_from": min(option.price for option in pricing.BOOST_OPTIONS),
    })


def for_agents(request):
    """"List with us" page for letting agents and agencies - the link sent
    in the daily agency pitch. Agents and agencies get a landlord account
    (see Profile.lister_type), so the page only explains and links into
    signup with the right type preselected."""
    from accounts import founding

    profile = getattr(request.user, "profile", None) if request.user.is_authenticated else None
    return render(request, "listings/for_agents.html", {
        "founding_open": founding.programme_open(),
        "founding_free_until": founding.free_until(),
        "viewer_role": profile.role if profile else None,
        "viewer_profile": profile,
    })
