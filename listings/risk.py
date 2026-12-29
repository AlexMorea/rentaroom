"""
Warning signs that a listing may be a scam - for the admin review queue.

Most signs only put a listing in the review queue. A score of HOLD_AT
(85) or more - several strong signs at once - also holds the listing:
it comes off the site until the safety team approves it in admin
("Approve and publish", or by ticking the landlord's "Verified landlord"
box, which approves all their held listings). Nothing here blocks an
account. Each check looks
for a pattern seen in rental scams, using data the app already has (no ID
documents, nothing new asked of landlords):

- burst            several listings from one account within an hour
- many_cities      one account listing in 3+ cities or 2+ provinces in a week
- template_titles  the same title pattern at the same price, 3+ times in a week
                   (e.g. "<Area> Cottage For Rent Close To ..." at R1,800 in
                   Soweto, Gugulethu, Germiston and Randburg)
- copied_listing   near-identical wording to another account's listing
- shared_device    the account was signed into on a browser other listing
                   accounts also used (our own login cookie, see
                   accounts.devices - shared phones exist, so it's a hint)
- shared_phone     the listing's number is also on another account
- low_price        under half the usual rent for that city and room type
- scam_words       phrases scammers use ("deposit to secure", "I'm overseas")
- contact_in_text  a phone number, email or WhatsApp link in the listing's
                   own text, to move tenants off Rooms4You (the form now
                   refuses these; this catches listings from before)
- no_photos        no photos at all (weak on its own)

Verified landlords skip the volume checks (burst, many_cities,
template_titles): an agency we've checked posting many rooms is normal.

Scores add up to a level: high (50+), medium (25+), low (1+), none.
A listing an admin marked as reviewed isn't held again unless a new kind
of sign appears.
`assess_rooms()` stores the result on each Room; see the
flag_risky_listings command (hourly) and the save hook in signals.
"""
from __future__ import annotations

import hashlib
import logging
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from difflib import SequenceMatcher
from urllib.parse import urlencode

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

LEVEL_NONE, LEVEL_LOW, LEVEL_MEDIUM, LEVEL_HIGH = "none", "low", "medium", "high"
LEVEL_CHOICES = [
    (LEVEL_NONE, "None"),
    (LEVEL_LOW, "Low"),
    (LEVEL_MEDIUM, "Medium"),
    (LEVEL_HIGH, "High"),
]
HIGH_AT, MEDIUM_AT = 50, 25
# Held off the site until reviewed. Reaching it takes several strong signs
# at once (e.g. scam phrases + copied wording + a shared phone number).
HOLD_AT = 85

WEIGHTS = {
    "burst": 30,
    "many_cities": 30,
    "template_titles": 25,
    "copied_listing": 35,
    "shared_device": 25,
    "shared_phone": 30,
    "low_price": 20,
    "scam_words": 35,
    "contact_in_text": 20,
    "no_photos": 5,
}
VOLUME_FLAGS = {"burst", "many_cities", "template_titles"}
FLAG_LABELS = {
    "burst": "Many listings at once",
    "many_cities": "Listings in many cities",
    "template_titles": "Same title pattern and price",
    "copied_listing": "Copied wording",
    "shared_device": "Shared browser",
    "shared_phone": "Shared phone number",
    "low_price": "Price too good to be true",
    "scam_words": "Scam phrases",
    "contact_in_text": "Contact details in the text",
    "no_photos": "No photos",
}

BURST_WINDOW = timedelta(hours=1)
BURST_MIN = 3
SPREAD_WINDOW = timedelta(days=7)
TEMPLATE_WINDOW = timedelta(days=7)
TEMPLATE_MIN = 3  # this listing plus two others
TEMPLATE_SIMILARITY = 0.8
COPY_SIMILARITY = 0.75
# Before the slow letter-by-letter comparison, two descriptions must share
# at least this share of their words (2 x shared / both totals). Copies the
# comparison flags share 65% or more even with letters changed all through
# them, so this never skips a real copy; it skips most unrelated adverts,
# which kept the check from slowing down as the number of adverts grew.
COPY_WORD_OVERLAP = 0.5
# Results of the letter-by-letter comparison, remembered per pair of
# descriptions (by their text), so each hourly run only compares adverts
# that are new or whose wording changed. Without this, every run redid
# every pair: two minutes of a half-CPU server at a few hundred adverts.
COPY_CACHE_PREFIX = "risk:copy:v1:"
COPY_CACHE_SECONDS = 35 * 24 * 60 * 60
LOW_PRICE_RATIO = 0.5
LOW_PRICE_MIN_COMPARABLES = 5
# Rooms looked at by the cross-listing checks. Older listings are only
# compared against for copies of them, not re-flagged themselves.
ASSESS_WINDOW = timedelta(days=30)

SCAM_PHRASES = (
    "deposit to secure",
    "deposit first",
    "pay first",
    "pay before viewing",
    "pay to view",
    "viewing fee",
    "holding fee",
    "reservation fee",
    "send the deposit",
    "eft the deposit",
    "i am overseas",
    "i'm overseas",
    "im overseas",
    "out of the country",
    "courier the keys",
    "keys will be couriered",
    "send you the keys",
    "no viewing",
    "viewing not possible",
    "western union",
    "moneygram",
    "gift card",
    "bitcoin",
    "crypto",
)

_WORD_RE = re.compile(r"[a-z]+")


@dataclass
class Assessment:
    score: int = 0
    level: str = LEVEL_NONE
    flags: list[dict] = field(default_factory=list)

    def add(self, code: str, detail: str, links: list[tuple[str, str]] | None = None):
        self.flags.append({"code": code, "detail": detail, "links": links or []})
        self.score += WEIGHTS[code]

    def finish(self) -> Assessment:
        self.score = min(self.score, 100)
        if self.score >= HIGH_AT:
            self.level = LEVEL_HIGH
        elif self.score >= MEDIUM_AT:
            self.level = LEVEL_MEDIUM
        elif self.score > 0:
            self.level = LEVEL_LOW
        return self


def _digits(number: str) -> str:
    """The last 9 digits - the same SA number however it was typed."""
    digits = re.sub(r"\D", "", number or "")
    return digits[-9:] if len(digits) >= 9 else ""


def _words(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


def title_pattern(room) -> str:
    """The title with its own place names and numbers taken out, so
    "Pimville Zone 2 Cottage For Rent Close To Taxi" and "Germiston
    Cottage For Rent Close To Taxi" read the same."""
    places = set()
    for value in (room.suburb, room.town, room.city, room.location, room.province):
        places.update(_words(value))
    return " ".join(w for w in _words(room.title) if w not in places)


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    matcher = SequenceMatcher(None, a, b)
    if matcher.real_quick_ratio() < COPY_SIMILARITY:
        return 0.0
    return matcher.ratio()


def _text_key(text: str) -> str:
    return hashlib.blake2b(text.encode(), digest_size=10).hexdigest()


def _word_overlap(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def _room_link(room) -> tuple[str, str]:
    return (f"#{room.pk} {room.title[:40]}", reverse("admin:listings_room_change", args=[room.pk]))


def _user_link(user_id, email) -> tuple[str, str]:
    """Opens the account's profile in admin, where Suspend lives."""
    label = email or f"Account #{user_id}"
    return (label, reverse("admin:listings_profile_changelist") + "?" + urlencode({"q": email or user_id}))


class _Context:
    """Everything the checks compare against, loaded once per run."""

    def __init__(self, rooms):
        from accounts.models import TrustedDevice
        from listings.models import Profile, Room

        now = timezone.now()
        recent = list(
            Room.objects.filter(created_at__gte=now - ASSESS_WINDOW)
            .select_related("owner__profile")
            .order_by("created_at")
        )
        known = {r.pk: r for r in recent}
        for room in rooms:
            known.setdefault(room.pk, room)
        self.recent = list(known.values())

        owner_ids = {r.owner_id for r in self.recent}
        self.by_owner: dict[int, list] = defaultdict(list)
        for room in Room.objects.filter(owner_id__in=owner_ids).only(
            "id", "owner_id", "title", "city", "province", "created_at"
        ):
            self.by_owner[room.owner_id].append(room)

        self.verified = set(
            Profile.objects.filter(user_id__in=owner_ids, is_verified_landlord=True).values_list("user_id", flat=True)
        )
        self.lister_ids = set(Room.objects.values_list("owner_id", flat=True).distinct())

        # Browsers (our login cookie) used by more than one account.
        users_by_device: dict[str, set[int]] = defaultdict(set)
        for token_hash, user_id in TrustedDevice.objects.values_list("token_hash", "user_id"):
            users_by_device[token_hash].add(user_id)
        self.device_mates: dict[int, set[int]] = defaultdict(set)
        for users in users_by_device.values():
            if len(users) > 1:
                for user_id in users:
                    self.device_mates[user_id] |= users - {user_id}

        # Numbers -> the accounts that use them, on a profile or a listing.
        self.phone_owners: dict[str, set[int]] = defaultdict(set)
        for user_id, phone, whatsapp in Profile.objects.values_list("user_id", "phone_number", "whatsapp_number"):
            for number in (phone, whatsapp):
                if _digits(number):
                    self.phone_owners[_digits(number)].add(user_id)
        for owner_id, phone, whatsapp in Room.objects.values_list("owner_id", "contact_phone", "contact_whatsapp"):
            for number in (phone, whatsapp):
                if _digits(number):
                    self.phone_owners[_digits(number)].add(owner_id)

        # Usual rent per city and room type, from listings people can see.
        prices: dict[tuple[str, str], list[float]] = defaultdict(list)
        for city, room_type, price in Room.objects.filter(is_available=True).values_list("city", "room_type", "price"):
            prices[((city or "").strip().lower(), room_type)].append(float(price))
        self.median_price = {
            key: statistics.median(values)
            for key, values in prices.items()
            if len(values) >= LOW_PRICE_MIN_COMPARABLES
        }

        from django.contrib.auth.models import User

        linked = set().union(*self.device_mates.values(), *self.phone_owners.values()) if (self.device_mates or self.phone_owners) else set()
        self.emails = dict(User.objects.filter(pk__in=linked).values_list("pk", "email"))

        self.patterns = {r.pk: title_pattern(r) for r in self.recent}
        self.descriptions = {r.pk: " ".join(_words(r.description))[:600] for r in self.recent}
        self.description_words = {pk: frozenset(text.split()) for pk, text in self.descriptions.items()}
        self.description_keys = {pk: _text_key(text) for pk, text in self.descriptions.items()}
        self._copy_memo: dict[str, dict[str, bool]] = {}
        self._copy_dirty: set[str] = set()
        try:
            stored = cache.get_many([COPY_CACHE_PREFIX + k for k in set(self.description_keys.values())])
        except Exception:  # noqa: BLE001 - the cache is only a shortcut
            logger.warning("Could not read remembered copy checks", exc_info=True)
            stored = {}
        for full_key, memo in stored.items():
            if isinstance(memo, dict):
                self._copy_memo[full_key[len(COPY_CACHE_PREFIX):]] = memo

        image_room_ids = set(
            Room.objects.filter(pk__in=[r.pk for r in self.recent], images__isnull=False)
            .values_list("pk", flat=True)
            .distinct()
        )
        self.has_images = image_room_ids


def _context_copied(ctx: _Context, description: str, other_pk: int) -> bool:
    """Whether `description` reads as a copy of another listing's,
    using the remembered answer when both texts are unchanged."""
    other = ctx.descriptions.get(other_pk, "")
    if not other:
        return False
    key = _text_key(description)
    memo = ctx._copy_memo.get(key)
    if memo is None:
        memo = ctx._copy_memo[key] = {}
    other_key = ctx.description_keys[other_pk]
    answer = memo.get(other_key)
    if answer is None:
        answer = _similar(description, other) >= COPY_SIMILARITY
        memo[other_key] = answer
        ctx._copy_dirty.add(key)
    return answer


def _save_copy_memo(ctx: _Context) -> None:
    """Stores the new answers, dropping ones about listings that are no
    longer recent."""
    if not ctx._copy_dirty:
        return
    current = set(ctx.description_keys.values())
    updates = {
        COPY_CACHE_PREFIX + key: {k: v for k, v in ctx._copy_memo[key].items() if k in current}
        for key in ctx._copy_dirty
    }
    try:
        cache.set_many(updates, COPY_CACHE_SECONDS)
    except Exception:  # noqa: BLE001 - the cache is only a shortcut
        logger.warning("Could not store copy checks", exc_info=True)
    ctx._copy_dirty.clear()


def assess(room, ctx: _Context) -> Assessment:
    result = Assessment()
    owner_rooms = ctx.by_owner.get(room.owner_id, [])
    verified = room.owner_id in ctx.verified

    if not verified:
        # Several listings from one account within an hour of this one.
        burst = [r for r in owner_rooms if abs(r.created_at - room.created_at) <= BURST_WINDOW]
        if len(burst) >= BURST_MIN:
            result.add("burst", f"{len(burst)} listings from this account within an hour of each other.")

        # One account listing across several cities or provinces in a week.
        week = [r for r in owner_rooms if abs(r.created_at - room.created_at) <= SPREAD_WINDOW]
        cities = {(r.city or "").strip().lower() for r in week if r.city}
        provinces = {(r.province or "").strip().lower() for r in week if r.province}
        if len(cities) >= 3 or len(provinces) >= 2:
            places = ", ".join(sorted({(r.city or "").strip() for r in week if r.city}))
            result.add("many_cities", f"This account listed in {len(cities)} cities / {len(provinces)} provinces within a week: {places}.")

        # The same title pattern at the same price, 3+ times in a week.
        pattern = ctx.patterns.get(room.pk) or title_pattern(room)
        matches = [
            other for other in ctx.recent
            if other.pk != room.pk
            and abs(other.created_at - room.created_at) <= TEMPLATE_WINDOW
            and abs(float(other.price) - float(room.price)) <= float(room.price) * 0.05
            and _similar(pattern, ctx.patterns.get(other.pk, "")) >= TEMPLATE_SIMILARITY
        ]
        if len(matches) + 1 >= TEMPLATE_MIN:
            other_accounts = len({m.owner_id for m in matches} - {room.owner_id})
            detail = f'{len(matches) + 1} listings with the title pattern "{pattern[:60]}" at R{room.price:.0f} this week'
            detail += f", from {other_accounts + 1} accounts." if other_accounts else ", all from this account."
            result.add("template_titles", detail, [_room_link(m) for m in matches[:6]])

    # Near-identical wording to another account's listing.
    description = ctx.descriptions.get(room.pk) or " ".join(_words(room.description))[:600]
    if len(description) >= 60:
        words = ctx.description_words.get(room.pk) or frozenset(description.split())
        copies = [
            other for other in ctx.recent
            if other.owner_id != room.owner_id
            and _word_overlap(words, ctx.description_words.get(other.pk, frozenset())) >= COPY_WORD_OVERLAP
            and _context_copied(ctx, description, other.pk)
        ]
        if copies:
            result.add(
                "copied_listing",
                f"Wording matches {len(copies)} listing(s) from other accounts.",
                [_room_link(c) for c in copies[:6]],
            )

    # Signed into on a browser that other listing accounts also used.
    mates = ctx.device_mates.get(room.owner_id, set()) & ctx.lister_ids
    if mates:
        result.add(
            "shared_device",
            f"This account shares a browser with {len(mates)} other account(s) that list rooms.",
            [_user_link(uid, ctx.emails.get(uid, "")) for uid in sorted(mates)[:6]],
        )

    # The listing's numbers are also used by another account.
    others = set()
    for number in (room.contact_phone, room.contact_whatsapp):
        if _digits(number):
            others |= ctx.phone_owners.get(_digits(number), set()) - {room.owner_id}
    if others:
        result.add(
            "shared_phone",
            f"This listing's contact number is also used by {len(others)} other account(s).",
            [_user_link(uid, ctx.emails.get(uid, "")) for uid in sorted(others)[:6]],
        )

    # Far below the usual rent for the city and room type.
    median = ctx.median_price.get(((room.city or "").strip().lower(), room.room_type))
    if median and float(room.price) < median * LOW_PRICE_RATIO:
        result.add("low_price", f"R{room.price:.0f} is under half the usual R{median:.0f} for a {room.get_room_type_display().lower()} in {room.city}.")

    # Phrases scammers use.
    text = f" {room.title} {room.description} ".lower()
    found = [phrase for phrase in SCAM_PHRASES if phrase in text]
    if found:
        result.add("scam_words", "Contains: " + ", ".join(f'"{p}"' for p in found[:4]) + ".")

    # A phone number, email or WhatsApp link typed into the text.
    from .contact_text import contact_details_in

    contacts = contact_details_in(f"{room.title}\n{room.description}")
    if contacts:
        result.add("contact_in_text", "Contains: " + ", ".join(f'"{c}"' for c in contacts[:3]) + ".")

    if room.pk not in ctx.has_images:
        result.add("no_photos", "No photos.")

    return result.finish()


def assess_rooms(rooms=None, *, save=True) -> dict[int, Assessment]:
    """Assesses `rooms` (default: every listing from the last 30 days)
    and stores the result on each. A room an admin marked as reviewed
    stays reviewed unless a new kind of warning sign appears."""
    from listings.models import Room

    if rooms is None:
        rooms = list(Room.objects.filter(created_at__gte=timezone.now() - ASSESS_WINDOW))
    else:
        rooms = list(rooms)
    if not rooms:
        return {}

    ctx = _Context(rooms)
    results = {}
    now = timezone.now()
    held_any = False
    for room in rooms:
        result = assess(room, ctx)
        results[room.pk] = result
        if not save:
            continue
        codes = {f["code"] for f in result.flags}
        updates = {
            "risk_score": result.score,
            "risk_level": result.level,
            "risk_flags": result.flags,
            "risk_checked_at": now,
        }
        reviewed = bool(room.risk_reviewed_at)
        if reviewed and codes - set(room.risk_reviewed_flags or []):
            updates["risk_reviewed_at"] = None
            reviewed = False
        # Very high and nobody has cleared it: off the site until reviewed.
        if result.score >= HOLD_AT and not reviewed and not room.held_for_review:
            updates.update(held_for_review=True, held_for_review_at=now, is_available=False)
            held_any = True
        Room.objects.filter(pk=room.pk).update(**updates)
        for name, value in updates.items():
            setattr(room, name, value)
    _save_copy_memo(ctx)
    if held_any:
        from .utils import clear_room_list_cache

        clear_room_list_cache()
    return results


def hold_if_high_risk(room) -> bool:
    """Checks a just-posted listing straight away (instead of seconds
    later in the background), so one that scores HOLD_AT or more never
    goes live. Returns whether it's held."""
    assess_rooms([room])
    return room.held_for_review


def assess_owner(owner_id: int) -> None:
    """After a landlord posts or edits: re-check their listings against
    everything recent. Other accounts' listings that now match theirs are
    re-checked by the hourly run (flag_risky_listings). Re-checking every
    recent listing here, after every save, grew with the square of the
    number of listings and kept the web server busy for a minute or more
    once there were a few hundred a month."""
    from listings.models import Room

    assess_rooms(Room.objects.filter(owner_id=owner_id))
