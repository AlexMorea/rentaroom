import hashlib
import logging
import time
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.cache import cache, caches
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import (
    Avg,
    Case,
    Count,
    Exists,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    When,
)
from django.db.models.deletion import ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.views.decorators.http import require_POST

from accounts.utils import require_active_membership
from billing.boosts import featured_room_ids
from placements.models import Placement, Waitlist
from utils.email import send_template_email

from trust.models import FraudReport
from trust.scam_detection import auto_flag_if_scammy

from ..analytics import record_room_view
from ..forms import DUPLICATE_LISTING_MESSAGE, RoomForm
from ..models import Contact, Favorite, Room, RoomImage
from ..contact_text import hide_contact_details
from ..risk import hold_if_high_risk
from ..search import apply_search, best_correction, parse_query, suggestions
from ..seasonal import hero_season
from ..seo import ld_json
from ..utils import clear_room_list_cache
from .helpers import get_or_create_membership, is_landlord
from .room_image_views import skipped_images_message, store_room_images

POPULAR_SCORE_THRESHOLD = getattr(settings, "POPULAR_SCORE_THRESHOLD", 100)

logger = logging.getLogger(__name__)


def _favorited_ids_for(request, room_ids):
    """Which of these room ids the current user has already saved -
    scoped to just the current page's rooms (cheap, indexed lookup),
    mirroring how popular_ids is computed fresh alongside the room list
    rather than baked into the cached room-id/HTML payloads."""
    if not request.user.is_authenticated:
        return set()
    return set(
        Favorite.objects.filter(user=request.user, room_id__in=room_ids)
        .values_list("room_id", flat=True)
    )


# ---------------------------------------------------------------------
# Browse / search (the most-hit page on the site)
# ---------------------------------------------------------------------
# 12 per batch (was 8): fewer "Show more" waits, and Browse now loads
# the next batch by itself as people near the bottom.
ROOM_LIST_PAGE_SIZE = 12
ROOM_LIST_CACHE_SECONDS = 60
# How many matching room ids one cached result keeps: 125 pages of 8.
# The old cache kept EVERY matching id and the fast path rebuilt them as
# a CASE WHEN with one branch per id - with 100k rooms that is a
# multi-hundred-KB SQL statement on every page view. Pages past this
# are computed live (in practice only scrapers go that deep).
ROOM_LIST_MAX_CACHED_IDS = 1000

# Everything a room card (listings/_room_cards.html) reads. is_available
# and deposit_amount were missing from the old .only() list, so every
# card lazily loaded each of them with its own query (16 extra queries
# per page of 8).
# Shown to a landlord whose new listing is held for review. Says nothing
# about why: the warning signs stay with the safety team.
HELD_FOR_REVIEW_MESSAGE = (
    "Thanks, your advert is saved. We check some new adverts before they go live, "
    "and we're checking yours now. It usually takes less than a day, and we'll email "
    "you when it's live. You can add photos in the meantime."
)

HELD_STATUS_MESSAGE = (
    "This advert is waiting for our review, so it isn't on the site yet. "
    "We'll email you as soon as it's live."
)

ROOM_CARD_FIELDS = (
    "id", "title", "price", "deposit_amount", "location", "latitude", "longitude",
    "score", "hits", "created_at", "owner_id", "is_available",
    "available_units", "total_units", "availability_status", "available_from",
    "room_type", "last_confirmed_at",
)

ROOM_LIST_FILTER_PARAMS = ("q", "location", "type", "sort", "min_price", "max_price", "exact", "verified")


class _RoomIdPage:
    """Sequence of room ids for Paginator: the cached ids, falling back
    to a live query for slices past the cached cap."""

    def __init__(self, ids, total, live_ids_qs=None):
        self.ids = ids
        self.total = total
        self.live_ids_qs = live_ids_qs

    def count(self):
        return self.total

    def __len__(self):
        return self.total

    def __getitem__(self, item):
        if isinstance(item, slice) and self.live_ids_qs is not None and (item.stop or 0) > len(self.ids):
            return list(self.live_ids_qs[item])
        return self.ids[item]


def room_list_cache_version():
    """Bumped by listings.utils.clear_room_list_cache() whenever a room
    changes; every room-list cache key includes it. Starts from a
    timestamp rather than 1, so if the key is ever lost (cache cleared or
    evicted) the new version can't collide with keys cached before."""
    version = cache.get("room_list_version")
    if version is None:
        version = time.time_ns()
        if not cache.add("room_list_version", version, None):
            version = cache.get("room_list_version") or version
    return version


def room_list_cache_keys(request):
    """(ids_key, ajax_key) for this request. Built only from the filter
    params the view understands - the full URL used to be the key, so any
    junk parameter (?x=123) forced a fresh uncached search and a scraper
    could bust the cache at will; and each signed-in user had their own
    copy of the same results."""
    params = [(name, (request.GET.get(name) or "").strip()) for name in ROOM_LIST_FILTER_PARAMS]
    digest = hashlib.sha1(urlencode(params).encode("utf-8")).hexdigest()
    base = f"v{room_list_cache_version()}:{digest}"
    viewer = request.user.id if request.user.is_authenticated else "anon"
    page = (request.GET.get("page") or "1").strip()[:6]
    return f"room_list_ids:{base}", f"room_list:{viewer}:{base}:p{page}"


def _room_cards(ids):
    """The rooms for one page of cards, in `ids` order, with everything
    the card template needs loaded up front (owner profile, images,
    rating) - 3 queries in total, regardless of page size."""
    if not ids:
        return []
    rooms = (
        Room.objects.filter(id__in=ids)
        .select_related("owner__profile")
        .only(*ROOM_CARD_FIELDS)
        .prefetch_related(
            Prefetch("images", queryset=RoomImage.objects.only("id", "image", "room_id"))
        )
        # avg_rating_value / reviews_count (not the avg_rating/review_count
        # properties, which each run a query per card).
        .annotate(avg_rating_value=Avg("reviews__rating"), reviews_count=Count("reviews"))
    )
    by_id = {room.id: room for room in rooms}
    return [by_id[i] for i in ids if i in by_id]


def _popular_room_ids():
    use_materialized = getattr(settings, "USE_MATERIALIZED_SCORE", True)
    cache_key_popular = f"popular_ids_v1:{'mat' if use_materialized else 'calc'}:{POPULAR_SCORE_THRESHOLD}"
    popular_ids = cache.get(cache_key_popular)
    if popular_ids is not None:
        return popular_ids

    if use_materialized:
        popular_ids = list(
            Room.objects.filter(is_available=True, score__gte=POPULAR_SCORE_THRESHOLD)
            .order_by("-score", "-hits", "-created_at")
            .values_list("id", flat=True)[:20]
        )
    else:
        # fallback to computed score when materialized score is disabled
        annotated = (
            Room.objects.filter(is_available=True)
            .annotate(
                views_count=Count("roomstat", filter=Q(roomstat__stat_type="view"), distinct=True),
                contacts_count=Count("roomstat", filter=Q(roomstat__stat_type__startswith="contact"), distinct=True),
                favorites_count=Count("favorited_by", distinct=True),
                reviews_count=Count("reviews", distinct=True),
            )
            .annotate(
                score=ExpressionWrapper(
                    F("hits") * 3
                    + F("views_count") * 1
                    + F("contacts_count") * 8
                    + F("favorites_count") * 2
                    + F("reviews_count") * 2,
                    output_field=IntegerField(),
                )
            )
            .filter(score__gte=POPULAR_SCORE_THRESHOLD)
            .order_by("-score", "-hits", "-created_at")
        )
        popular_ids = list(annotated.values_list("id", flat=True)[:20])

    cache.set(cache_key_popular, popular_ids, 300)
    return popular_ids


def _search_room_ids(request, *, q, location, room_type, sort, min_price, max_price, exact, verified=False):
    """Runs the search. Returns (payload, ordered_ids_qs): `payload` is
    what gets cached (the first ROOM_LIST_MAX_CACHED_IDS matching ids in
    display order, the total and the "did you mean" bits); the queryset
    serves pages past the cached ids."""
    # Lean base: only ids are selected here. The old base query carried
    # the reviews Avg/Count GROUP BY and the image prefetch through every
    # search step, count() and id list - for all matching rooms, not
    # just the 8 on screen. Cards are built from the page's ids instead.
    rooms_qs = Room.objects.filter(is_available=True)
    # "Verified landlords only" on Browse.
    if verified:
        rooms_qs = rooms_qs.filter(owner__profile__is_verified_landlord=True)

    suggested_location = ""
    searched_location = location

    # ================= SEARCH =================
    # Understands the words (type, budget, postal code, places), fixes
    # misspellings ("mid-rind" -> Midrand) and never matches the whole
    # phrase as one string - see listings/search.py.
    search_info = None
    rank_by_matches = False
    if q:
        parsed = parse_query(q)
        # Explicit Filters choices win over what's read from the text.
        use_type = not room_type
        use_price = not (min_price or max_price)
        if not parsed.is_empty:
            rooms_qs, outcome = apply_search(
                rooms_qs, parsed, use_type=use_type, use_price=use_price, allow_fuzzy=not exact
            )
            rank_by_matches = outcome.rank_by_matches
            understood = []
            if parsed.room_type and use_type and not outcome.relaxed_filters:
                understood.append(parsed.room_type)
            if use_price and not outcome.relaxed_filters:
                if parsed.min_price and parsed.max_price:
                    understood.append(f"R{parsed.min_price:,} to R{parsed.max_price:,}".replace(",", " "))
                elif parsed.max_price:
                    understood.append(f"Up to R{parsed.max_price:,}".replace(",", " "))
                elif parsed.min_price:
                    understood.append(f"From R{parsed.min_price:,}".replace(",", " "))
            if parsed.postal_code:
                understood.append(f"Postal code {parsed.postal_code}")
            search_info = {
                "corrected_text": ", ".join(outcome.corrections.values()),
                "typed_text": ", ".join(outcome.corrections.keys()),
                "mode": outcome.mode,
                "relaxed": outcome.relaxed_filters,
                "understood": understood,
            }

    # ================= LOCATION =================
    if location:
        exact_location_qs = rooms_qs.filter(location__icontains=location)

        if exact_location_qs.exists():
            rooms_qs = exact_location_qs

        else:
            all_locations = cache.get("all_locations")

            if not all_locations:
                all_locations = list(
                    Room.objects.filter(is_available=True)
                    .exclude(location__isnull=True)
                    .exclude(location__exact="")
                    .values_list("location", flat=True)
                    .distinct()
                )
                cache.set("all_locations", all_locations, 3600)

            lowered_map = {}

            for loc in all_locations:
                key = loc.strip().lower()
                if key and key not in lowered_map:
                    lowered_map[key] = loc.strip()

            location_lower = location.lower()

            partial_matches = [
                original
                for key, original in lowered_map.items()
                if location_lower in key or key in location_lower
            ]

            fix = None if exact else best_correction(location)
            close_matches = [fix[0]] if fix else []

            candidate_locations = []

            for loc_name in partial_matches + close_matches:
                if loc_name not in candidate_locations:
                    candidate_locations.append(loc_name)

            if candidate_locations:
                location_filter = Q()

                for loc_name in candidate_locations:
                    location_filter |= Q(location__icontains=loc_name)

                rooms_qs = rooms_qs.filter(location_filter)
                suggested_location = candidate_locations[0]

            else:
                rooms_qs = rooms_qs.none()

    # ================= ROOM TYPE =================
    if room_type:
        rooms_qs = rooms_qs.filter(room_type=room_type)

    # ================= PRICE FILTER =================
    if min_price:
        try:
            rooms_qs = rooms_qs.filter(price__gte=int(min_price))
        except ValueError:
            pass

    if max_price:
        try:
            rooms_qs = rooms_qs.filter(price__lte=int(max_price))
        except ValueError:
            pass

    # ================= SORTING =================
    featured_ids = []

    # Listings without a single photo always come last, whatever the sort:
    # below every room that has photos, even fully occupied ones. (They're
    # also never pinned as Featured - see billing.boosts.)
    # Then rooms with a vacancy before fully occupied ones, so a tenant
    # sees what they can move into first and waitlist rooms after.
    rooms_qs = rooms_qs.annotate(
        has_photo=Exists(RoomImage.objects.filter(room=OuterRef("pk"))),
        is_full=Case(When(available_units__lte=0, then=1), default=0, output_field=IntegerField()),
    )

    # accept both 'new' and 'newest' from templates
    if sort in {"new", "newest"}:
        ordered = rooms_qs.order_by("-has_photo", "is_full", "-created_at", "-id")
    elif sort == "oldest":
        ordered = rooms_qs.order_by("-has_photo", "is_full", "created_at", "id")
    elif sort == "price_low":
        ordered = rooms_qs.order_by("-has_photo", "is_full", "price", "-created_at", "-id")
    elif sort == "price_high":
        ordered = rooms_qs.order_by("-has_photo", "is_full", "-price", "-created_at", "-id")
    elif rank_by_matches:
        # No room had every searched word: most words matched first.
        ordered = rooms_qs.order_by("-has_photo", "-match_count", "is_full", "-score", "-created_at", "-id")
    else:
        # Default 'best match' -- order by composite score then newest,
        # with up to FEATURED_SLOTS boosted rooms pinned on top. Boosts
        # never touch Room.score, so the organic ranking stays honest.
        ordered = rooms_qs.order_by("-has_photo", "is_full", "-score", "-created_at", "-id")
        featured_ids = featured_room_ids(rooms_qs.values("id"))
        if featured_ids:
            ordered = rooms_qs.order_by(
                "-has_photo",
                Case(When(id__in=featured_ids, then=0), default=1, output_field=IntegerField()),
                "is_full",
                "-score",
                "-created_at",
                "-id",
            )

    # "-id" is the final tie-breaker everywhere: without a unique last
    # sort key, rooms with equal score/date could swap places between
    # pages ("Browse more" showing a room twice or skipping one).
    ordered_ids = ordered.values_list("id", flat=True)
    ids = list(ordered_ids[: ROOM_LIST_MAX_CACHED_IDS + 1])
    truncated = len(ids) > ROOM_LIST_MAX_CACHED_IDS
    if truncated:
        ids = ids[:ROOM_LIST_MAX_CACHED_IDS]
        total = ordered_ids.count()
    else:
        total = len(ids)

    # Nothing found: point at areas that do have rooms right now.
    popular_areas = []
    if not total:
        popular_areas = list(
            Room.objects.filter(is_available=True)
            .exclude(suburb="")
            .values("suburb")
            .annotate(rooms=Count("id"))
            .order_by("-rooms", "suburb")[:6]
        )

    payload = {
        "ids": ids,
        "total": total,
        "truncated": truncated,
        "featured_ids": featured_ids,
        "suggested_location": suggested_location,
        "searched_location": searched_location,
        "search_info": search_info,
        "popular_areas": popular_areas,
    }
    return payload, ordered_ids


def _requested_page_start(raw_page):
    try:
        return max(int(raw_page) - 1, 0) * ROOM_LIST_PAGE_SIZE
    except (TypeError, ValueError):
        return 0


def room_list(request):
    # ================= REQUEST PARAMS =================
    q = (request.GET.get("q") or "").strip()
    location = (request.GET.get("location") or "").strip()
    room_type = (request.GET.get("type") or "").strip()
    sort = (request.GET.get("sort") or "").strip()

    min_price = (request.GET.get("min_price") or "").strip()
    max_price = (request.GET.get("max_price") or "").strip()
    # "Search instead for <exactly what I typed>" - no spelling fixes.
    exact = request.GET.get("exact") == "1"
    verified = request.GET.get("verified") == "1"

    # ================= SANITIZE INPUT =================
    # whitelist sort values and room types to avoid unexpected filters
    valid_sorts = {"", "new", "newest", "oldest", "price_low", "price_high"}
    if sort not in valid_sorts:
        sort = ""

    valid_room_types = [t[0] for t in Room.ROOM_TYPES]
    if room_type and room_type not in valid_room_types:
        room_type = ""

    is_ajax = (
        request.GET.get("ajax") == "1"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )

    ids_key, ajax_key = room_list_cache_keys(request)

    # "Browse more" (AJAX) responses are cached whole for a minute. They
    # carry the viewer's saved-room hearts, so they're per user - every
    # anonymous visitor shares one copy.
    if is_ajax:
        cached_payload = caches["pages"].get(ajax_key)
        if cached_payload:
            return JsonResponse(cached_payload)

    # ================= MATCHING ROOM IDS (cached) =================
    # Only ids are cached, never rendered HTML: the navbar carries a
    # session-bound CSRF logout form, so caching full HTML would risk
    # serving one session's token to another.
    page_number = request.GET.get("page") or 1
    payload = cache.get(ids_key)
    live_ids_qs = None
    needs_live_page = (
        payload is not None
        and payload.get("truncated")
        and _requested_page_start(page_number) + ROOM_LIST_PAGE_SIZE > len(payload["ids"])
    )
    if payload is None or needs_live_page:
        payload, live_ids_qs = _search_room_ids(
            request, q=q, location=location, room_type=room_type, sort=sort,
            min_price=min_price, max_price=max_price, exact=exact, verified=verified,
        )
        cache.set(ids_key, payload, ROOM_LIST_CACHE_SECONDS)

    paginator = Paginator(_RoomIdPage(payload["ids"], payload["total"], live_ids_qs), ROOM_LIST_PAGE_SIZE)
    page_obj = paginator.get_page(page_number)
    page_ids = list(page_obj.object_list)
    rooms = _room_cards(page_ids)
    page_obj.object_list = rooms

    featured_ids = payload["featured_ids"]
    suggested_location = payload["suggested_location"]
    searched_location = payload["searched_location"]
    favorited_ids = _favorited_ids_for(request, page_ids)
    popular_ids = _popular_room_ids()

    # ================= AJAX RESPONSE =================
    if is_ajax:
        html = render_to_string(
            "listings/_room_cards.html",
            {
                "rooms": rooms,
                "popular_ids": popular_ids,
                "featured_ids": featured_ids,
                "favorited_ids": favorited_ids,
            },
            request=request,
        )

        ajax_payload = {
            "html": html,
            "page": page_obj.number,
            "num_pages": paginator.num_pages,
            # For "Showing 24 of 48 rooms".
            "total": paginator.count,
            "end_index": page_obj.end_index(),
            "has_next": page_obj.has_next(),
            "has_prev": page_obj.has_previous(),
            "next_page": page_obj.next_page_number() if page_obj.has_next() else None,
            "prev_page": page_obj.previous_page_number() if page_obj.has_previous() else None,
            "suggested_location": suggested_location,
            "searched_location": searched_location,
        }
        caches["pages"].set(ajax_key, ajax_payload, ROOM_LIST_CACHE_SECONDS)
        return JsonResponse(ajax_payload)

    # ================= FULL PAGE =================
    map_rooms = [
        {"id": r.id, "title": hide_contact_details(r.title), "price": r.price, "latitude": r.latitude, "longitude": r.longitude}
        for r in rooms
    ]

    sort_selected = {
        "best": sort == "",
        "new": sort == "new",
        "price_low": sort == "price_low",
        "price_high": sort == "price_high",
    }

    show_location_suggestion = (
        bool(suggested_location)
        and bool(searched_location)
        and suggested_location.strip().lower()
        != searched_location.strip().lower()
    )

    return render(
        request,
        "listings/room_list.html",
        {
            "map_rooms": map_rooms,
            "rooms": rooms,
            "page_obj": page_obj,
            "paginator": paginator,
            "values": {
                "q": q,
                "location": location,
                "type": room_type,
                "sort": sort,
                "min_price": min_price,
                "max_price": max_price,
                "verified": verified,
            },
            "sort_selected": sort_selected,
            "suggested_location": suggested_location,
            "searched_location": searched_location,
            "show_location_suggestion": show_location_suggestion,
            "popular_ids": popular_ids,
            "featured_ids": featured_ids,
            "favorited_ids": favorited_ids,
            "search_info": payload["search_info"],
            "popular_areas": payload["popular_areas"],
            # December: fairy lights over the hero photo - listings/seasonal.py.
            "hero_season": hero_season(),
        },
    )


def room_search_suggest(request):
    """Live suggestions under the search box (places and room types),
    tolerant of typos. Public and cheap: results are cached for a minute."""
    items = suggestions((request.GET.get("q") or "")[:60])
    for item in items:
        item["url"] = f"{reverse('room_list')}?q={quote(item['label'])}"
    return JsonResponse({"suggestions": items})


def room_detail(request, pk):

    room = get_object_or_404(
        Room.objects
        .select_related("owner__profile")
        .prefetch_related(
            Prefetch(
                "images",
                queryset=RoomImage.objects.only(
                    "id",
                    "image",
                    "room_id"
                )
            )
        ),
        pk=pk,
        is_available=True
    )

    # View tracking: once per visitor per room per 30 minutes, inline on
    # this request's own DB connection - see listings/analytics.py for
    # why the old thread-per-view approach was replaced.
    record_room_view(request, room.id)

    is_saved = False

    if (
        request.user.is_authenticated
        and hasattr(request.user, "profile")
        and request.user.profile.role == "tenant"
    ):
        is_saved = Favorite.objects.filter(
            user=request.user,
            room_id=room.id
        ).exists()

    # Fully occupied but still listed (is_available stays True so it
    # keeps showing up while landlords build a waitlist ahead of the
    # room actually re-opening - see Room.availability_status "from").
    room_is_full = not room.is_available or room.available_units <= 0
    waitlist_entry = None
    waitlist_count = 0
    if room_is_full:
        waitlist_count = Waitlist.objects.filter(room=room, status=Waitlist.STATUS_WAITING).count()
        if request.user.is_authenticated:
            waitlist_entry = Waitlist.objects.filter(
                room=room, tenant=request.user, status=Waitlist.STATUS_WAITING
            ).first()

    canonical_url = f"https://www.rooms4you.co.za{reverse('room_detail', args=[room.id])}"
    image_urls = [img.image.url for img in room.images.all()] or [
        f"https://www.rooms4you.co.za{static('images/logo-social.png')}"
    ]

    offer = {
        "@type": "Offer",
        "url": canonical_url,
        "priceCurrency": "ZAR",
        "price": str(room.price),
        "availability": (
            "https://schema.org/InStock"
            if room.available_units > 0
            else "https://schema.org/OutOfStock"
        ),
        "availableAtOrFrom": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": room.town or room.suburb,
                "addressRegion": room.province,
                "postalCode": room.postal_code,
                "addressCountry": "ZA",
            },
        },
    }

    if room.latitude is not None and room.longitude is not None:
        offer["availableAtOrFrom"]["geo"] = {
            "@type": "GeoCoordinates",
            "latitude": room.latitude,
            "longitude": room.longitude,
        }

    product_data = {
        "@context": "https://schema.org",
        "@type": "Product",
        # Contact details typed into old listings stay hidden here too.
        "name": hide_contact_details(room.title),
        "description": hide_contact_details(strip_tags(room.description))[:500],
        "image": image_urls,
        "brand": {"@type": "Brand", "name": "Rooms4You"},
        "offers": offer,
    }

    # One aggregate for both numbers (the avg_rating/review_count
    # properties each ran their own query, five times per page view).
    rating = room.reviews.aggregate(avg=Avg("rating"), count=Count("id"))
    room_avg_rating = float(rating["avg"]) if rating["avg"] is not None else None
    room_review_count = rating["count"] or 0

    # Reviews section: every review (newest first), how many gave each
    # star, and whether this visitor can leave (or update) one.
    reviews = list(room.reviews.select_related("user").order_by("-created_at")[:200])
    star_counts = {n: 0 for n in range(1, 6)}
    for review in reviews:
        star_counts[review.rating] = star_counts.get(review.rating, 0) + 1
    rating_breakdown = [
        {"stars": n, "count": star_counts[n],
         "percent": round(100 * star_counts[n] / room_review_count) if room_review_count else 0}
        for n in range(5, 0, -1)
    ]
    my_review = next((r for r in reviews if request.user.is_authenticated and r.user_id == request.user.id), None)
    my_open_report = None
    if request.user.is_authenticated:
        from trust.models import FraudReport

        my_open_report = FraudReport.objects.filter(
            reporter=request.user, room=room,
            status__in=(FraudReport.STATUS_NEW, FraudReport.STATUS_INVESTIGATING),
        ).first()
    can_review = bool(
        request.user.is_authenticated
        and getattr(getattr(request.user, "profile", None), "role", "") == "tenant"
        and room.owner_id != request.user.id
        and Contact.objects.filter(room=room, user=request.user).exists()
    )

    if room_review_count > 0:
        product_data["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": room_avg_rating,
            "reviewCount": room_review_count,
        }

    breadcrumb_data = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": "https://www.rooms4you.co.za/"},
            {"@type": "ListItem", "position": 2, "name": "Rooms", "item": "https://www.rooms4you.co.za/rooms/"},
            {"@type": "ListItem", "position": 3, "name": hide_contact_details(room.title), "item": canonical_url},
        ],
    }

    owner_profile = getattr(room.owner, "profile", None)

    return render(
        request,
        "listings/room_detail.html",
        {
            "room": room,
            "is_saved": is_saved,
            "has_shown_interest": (
                request.user.is_authenticated
                and Placement.objects.filter(tenant=request.user, room=room).exists()
            ),
            "room_is_full": room_is_full,
            "room_avg_rating": room_avg_rating,
            "room_review_count": room_review_count,
            "room_avg_stars": int(room_avg_rating + 0.5) if room_avg_rating else 0,
            "reviews": reviews,
            "rating_breakdown": rating_breakdown,
            "my_review": my_review,
            "can_review": can_review,
            "my_open_report": my_open_report,
            "waitlist_entry": waitlist_entry,
            "waitlist_count": waitlist_count,
            "product_ld_json": ld_json(product_data),
            "breadcrumb_ld_json": ld_json(breadcrumb_data),
            # "landlord", "agent" or "agency" - how the page refers to
            # whoever listed the room.
            "lister_word": owner_profile.lister_word if owner_profile else "landlord",
            "owner_verified": bool(owner_profile and owner_profile.is_verified_landlord),
            # Short name for "WhatsApp Lerato" / "Sign in to contact
            # Sunrise Rentals": the agency's name, else the person's.
            "lister_short_name": (
                (owner_profile.business_name if owner_profile and owner_profile.is_agency else "")
                or room.owner.first_name
                or "them"
            ),
        },
    )


@login_required
def create_room(request):
    # A tenant account used to be bounced to the login page here, which
    # looked like a broken signup. Offer the switch to landlord instead.
    if not is_landlord(request.user):
        return redirect("become_landlord")

    # ALWAYS ensure membership exists (SAFE)
    membership = get_or_create_membership(request.user)

    # Listing is free and unlimited - only a Trust & Safety suspension
    # blocks it.
    if not membership.can_create_listing():
        messages.error(
            request,
            "Your account is suspended, so you can't add adverts right now. "
            "Please contact support@rooms4you.co.za."
        )
        return redirect("dashboard")

    form = RoomForm(request.POST or None, request.FILES or None, user=request.user)

    # rendering uses the canonical create_room template

    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                room = form.save(commit=False)
                room.owner = request.user
                room.full_clean()
                room.save()

        except ValidationError as e:
            form.add_error(None, e)
            return render(request, "listings/create_room.html", {"form": form})

        except IntegrityError:
            form.add_error(None, DUPLICATE_LISTING_MESSAGE)
            return render(request, "listings/create_room.html", {"form": form})

        # IMAGES
        uploaded_images = request.FILES.getlist("images")[:10]
        # A storage hiccup on one photo must not lose the listing.
        added, _skipped = store_room_images(room, uploaded_images)

        # A listing with very strong scam warning signs is held for review
        # instead of going live (listings/risk.py, HOLD_AT). Checked here,
        # not in the background, so it's never visible in the meantime.
        try:
            held = hold_if_high_risk(room)
        except Exception:  # noqa: BLE001 - a failed check must never lose the listing
            logger.exception("Risk check failed for new room %s", room.id)
            held = False

        if held:
            messages.info(request, HELD_FOR_REVIEW_MESSAGE)
        else:
            messages.success(request, "Your room is live. Add or change photos below.")
        if len(uploaded_images) > added:
            messages.warning(request, skipped_images_message(len(uploaded_images) - added))

        clear_room_list_cache(request.user.id)

        # EMAIL AFTER COMMIT. Outside an atomic block on_commit runs right
        # away, so an email outage raised straight out of this view: the
        # room was saved, but the landlord got an error page, tried again
        # and was told they'd "already posted this listing".
        def send_room_live_email():
            try:
                send_template_email(
                    subject="Your room is now live on Rooms4You",
                    to_email=request.user.email,
                    template="emails/room_live.html",
                    context={"room": room}
                )
            except Exception:  # noqa: BLE001 - the listing is already live
                logger.exception("Failed to send room-live email for room %s", room.id)

        if not held:
            transaction.on_commit(send_room_live_email)

        transaction.on_commit(lambda: auto_flag_if_scammy(
            text=f"{room.title}\n\n{room.description}",
            source_key=f"room:{room.id}",
            category=FraudReport.CATEGORY_DEPOSIT_SCAM,
            room=room,
            reported_user=room.owner,
        ))

        return redirect("upload_room_images", room.id)

    return render(request, "listings/create_room.html", {"form": form})


@login_required
@user_passes_test(is_landlord)
def edit_room(request, pk):

    if not require_active_membership(request.user):
        messages.error(request, "Your account is suspended, so you can't edit adverts. Please contact support@rooms4you.co.za.")
        return redirect("dashboard")

    room = get_object_or_404(
        Room,
        pk=pk,
        owner=request.user
    )

    form = RoomForm(
        request.POST or None,
        instance=room,
        user=request.user
    )

    if request.method == "POST" and form.is_valid():

            try:

                with transaction.atomic():

                    updated_room = form.save(commit=False)
                    updated_room.owner = request.user
                    # Saving the edit form is the landlord vouching for the
                    # listing right now - same as the dashboard "Confirm"
                    # button. It used to leave the stale clock running, so
                    # an actively edited room could still be flagged stale.
                    updated_room.last_confirmed_at = timezone.now()
                    updated_room.last_nudge_sent_at = None
                    updated_room.full_clean()
                    updated_room.save()

                clear_room_list_cache(request.user.id)

                transaction.on_commit(lambda: auto_flag_if_scammy(
                    text=f"{updated_room.title}\n\n{updated_room.description}",
                    source_key=f"room:{updated_room.id}",
                    category=FraudReport.CATEGORY_DEPOSIT_SCAM,
                    room=updated_room,
                    reported_user=updated_room.owner,
                ))

                messages.success(
                    request,
                    "Advert updated."
                )

                return redirect("dashboard")

            except ValidationError as e:
                form.add_error(None, e)

            except IntegrityError:
                form.add_error(None, DUPLICATE_LISTING_MESSAGE)

    return render(
        request,
        "listings/edit_room.html",
        {"form": form, "room": room}
    )


@login_required
@require_POST
@user_passes_test(is_landlord)
def delete_room(request, pk):

    room = get_object_or_404(
        Room,
        pk=pk,
        owner=request.user
    )

    try:
        room.delete()
    except ProtectedError:
        messages.error(
            request,
            "This advert can't be deleted because a tenant was matched "
            "through it. To hide it, edit the advert and untick "
            '"Show this room publicly".'
        )
        return redirect("dashboard")

    messages.success(
        request,
        "Advert deleted."
    )

    return redirect("dashboard")


@login_required
def toggle_room_vacancy(request, room_id):
    """
    A single-click vacancy toggle for the landlord's room list, so
    marking a room occupied/vacant doesn't require opening the full
    edit form and finding the right field.

    Always normalizes availability_status to "now": Room.clean() puts
    extra constraints on "from" (requires available_from, forces
    available_units=0) and "mixed" (available_units must be strictly
    between 0 and total_units) - constraints this quick toggle has no
    way to satisfy without more input from the landlord. "now" has no
    such constraint, and available_units<=0 already renders as "Fully
    occupied" regardless of status text (see Room.availability_badge_text/
    availability_state), so this stays visually correct either way.
    """
    room = get_object_or_404(Room, id=room_id, owner=request.user)

    if request.method != "POST":
        return redirect("landlord_rooms")

    if room.held_for_review:
        messages.info(request, HELD_STATUS_MESSAGE)
        return redirect("landlord_rooms")

    if room.is_available and room.available_units > 0:
        # Occupied rooms stay listed (shown as "Fully occupied") so
        # tenants can still find them and join the waitlist. Only the
        # stale-listing job and account suspension hide a room.
        room.available_units = 0
        room.availability_status = "now"
        messages.success(request, f'"{room.title}" marked as occupied. It stays on the site, marked full, so tenants can join your waitlist.')
    else:
        room.is_available = True
        room.available_units = max(room.total_units, 1)
        room.availability_status = "now"
        messages.success(request, f'"{room.title}" marked as available.')

    # An explicit availability change IS a confirmation the listing is
    # accurate right now - resets the staleness clock same as the
    # dedicated "Confirm" button, so this one click covers both.
    room.last_confirmed_at = timezone.now()
    room.last_nudge_sent_at = None
    room.save()
    clear_room_list_cache(request.user.id)
    return redirect("landlord_rooms")


@login_required
@require_POST
def confirm_room_availability(request, room_id):
    """
    Dashboard "Still accurate? Confirm" button - for when nothing about
    the listing has actually changed, so there's no reason to make the
    landlord open the vacancy toggle just to reset the staleness clock.
    """
    room = get_object_or_404(Room, id=room_id, owner=request.user)
    if room.held_for_review:
        messages.info(request, HELD_STATUS_MESSAGE)
        return redirect("landlord_rooms")
    room.confirm_availability()
    messages.success(request, f'Thanks, "{room.title}" is confirmed as up to date.')
    return redirect("landlord_rooms")


def confirm_availability_via_link(request, signed_token):
    """
    No-login landing page for the one-click links sent in the "please
    confirm" email/push nudge (see flag_stale_listings). Deliberately
    doesn't require login - a landlord replying to an email nudge is the
    exact moment login friction loses the response, and the token itself
    (signed + time-limited) is the auth.
    """
    from django.core import signing

    max_age = (settings.LISTING_AUTO_HIDE_DAYS + settings.LISTING_STALE_DAYS) * 86400

    try:
        payload = signing.loads(
            signed_token, salt="room-availability-confirm", max_age=max_age
        )
    except signing.BadSignature:
        return render(request, "listings/confirm_availability_link.html", {"error": "invalid"})

    room = Room.objects.filter(pk=payload.get("room_id")).first()
    if room is None:
        return render(request, "listings/confirm_availability_link.html", {"error": "invalid"})

    action = payload.get("action")

    if action == "confirm":
        room.confirm_availability()
    elif action == "vacate":
        # Taken, but still listed as full (see toggle_room_vacancy).
        room.is_available = True
        room.available_units = 0
        room.last_confirmed_at = timezone.now()
        room.last_nudge_sent_at = None
        room.save()
        clear_room_list_cache(room.owner_id)
    else:
        return render(request, "listings/confirm_availability_link.html", {"error": "invalid"})

    return render(
        request,
        "listings/confirm_availability_link.html",
        {"room": room, "action": action},
    )


@login_required
@require_POST
def toggle_favorite(request, room_id):

    room = get_object_or_404(Room, id=room_id, is_available=True)

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    # Role check (safe guard)
    profile = getattr(request.user, "profile", None)

    if not profile or profile.role != "tenant":
        if is_ajax:
            return JsonResponse({"error": "Only tenants can save rooms."}, status=403)
        messages.error(request, "Only tenants can save rooms.")
        return redirect("room_detail", pk=room.id)  # ✅ FIXED

    favorite, created = Favorite.objects.get_or_create(
        user=request.user,
        room=room
    )

    if created:
        if not is_ajax:
            messages.success(request, "Room saved.")
    else:
        favorite.delete()
        if not is_ajax:
            messages.info(request, "Room removed from your saved rooms.")

    # The room-card grid (room_list.html) saves/unsaves in place via this
    # branch instead of navigating away - room_detail's existing form
    # POST (no X-Requested-With header) keeps the redirect it always had.
    if is_ajax:
        return JsonResponse({"favorited": created})

    # IMPORTANT FIX HERE TOO
    return redirect("room_detail", pk=room.id)  # ✅ FIXED

