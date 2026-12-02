from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Count, Q, Sum
from django.utils import timezone

from accounts.models import Membership
from listings.models import Favorite, Profile, Room, RoomStat


# Head start for brand-new listings (see below). 40 points is roughly ten
# real views - enough to surface a new room, not enough to bury a room
# tenants are actually contacting (each contact is worth 8).
NEW_LISTING_BOOST_DAYS = 14
NEW_LISTING_BOOST_POINTS = 40

# Listings from landlords our team has verified sit above otherwise equal
# unverified ones - about six real views' worth. Tenants are told to
# prefer verified listings, and the verification reminders say verified
# listings get a boost in search, so this has to be true.
VERIFIED_BOOST_POINTS = 25


class Command(BaseCommand):
    help = "Compute and store materialized score for rooms. Use --force to apply updates."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Apply updates to DB. Without this flag the command only reports changes.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Number of updates to apply per batch",
        )

    def handle(self, *args, **options):
        force = options["force"]
        batch_size = options["batch_size"]

        self.stdout.write("Computing engagement aggregates...")

        # reviews_count/reviews_rating_sum are deliberately annotated in
        # their OWN query, not alongside views/contacts/favorites below.
        # Combining a Sum with Counts over a *different* reverse relation
        # in one annotate() call joins both tables before aggregating,
        # which silently inflates every aggregate by the other relation's
        # row count (e.g. 1 real review reads back as 4 once a room also
        # has 4 RoomStat rows) - Count can be corrected with
        # distinct=True, but Sum(distinct=True) sums distinct *values*,
        # not distinct rows, so two 5-star reviews would collapse into
        # one 5 instead of 10. Keeping this Sum in its own single-relation
        # query sidesteps the fan-out entirely rather than papering over
        # it. Verified against raw SQL during development.
        review_stats = {
            row["id"]: row
            for row in Room.objects.values("id").annotate(
                reviews_count=Count("reviews"),
                reviews_rating_sum=Sum("reviews__rating"),
            )
        }

        # One GROUP BY per table. This used to be a single query joining
        # rooms -> roomstats -> roomstats -> favourites with COUNT(DISTINCT):
        # the join fans out to views x contacts x favourites rows per room,
        # and RoomStat gains a row on every page view, so the hourly run
        # (inside the web process) got slower with every visitor.
        stat_counts = {
            row["room_id"]: row
            for row in RoomStat.objects.values("room_id").annotate(
                views=Count("id", filter=Q(stat_type="view")),
                contacts=Count("id", filter=Q(stat_type__startswith="contact")),
            )
        }
        favorite_counts = dict(
            Favorite.objects.values("room_id").annotate(n=Count("id")).values_list("room_id", "n")
        )

        qs = Room.objects.only(
            "id", "owner_id", "hits", "score", "created_at", "is_available", "last_confirmed_at"
        )

        verified_owner_ids = set(
            Profile.objects.filter(is_verified_landlord=True).values_list("user_id", flat=True)
        )

        pro_owner_ids = {
            m.user_id
            for m in Membership.objects.filter(tier=Membership.TIER_PRO)
            if m.has_pro
        }

        to_update = []
        processed = 0
        stale_count = 0

        for room in qs.iterator(chunk_size=2000):
            stats = stat_counts.get(room.id, {})
            room.views_count = stats.get("views", 0)
            room.contacts_count = stats.get("contacts", 0)
            room.favorites_count = favorite_counts.get(room.id, 0)
            review_row = review_stats.get(room.id, {})
            reviews_count = review_row.get("reviews_count") or 0
            reviews_rating_sum = review_row.get("reviews_rating_sum") or 0

            # Rating-weighted, not just a raw review count - a room's reviews
            # only used to count toward score regardless of whether they were
            # good or bad, which meant a string of 1-star reviews boosted
            # ranking exactly like 5-star ones. Centered on 3 (neutral) so
            # above-average reviews add score and below-average ones
            # subtract from it - the review system actually has to mean
            # something to the ranking.
            review_quality = reviews_rating_sum - (reviews_count * 3)

            score = (
                (room.hits or 0) * 3
                + (room.views_count or 0) * 1
                + (room.contacts_count or 0) * 8
                + (room.favorites_count or 0) * 2
                + review_quality * 3
            )

            # A listing nobody's confirmed in a while shouldn't keep
            # competing for the same ranking as one that's actually
            # current - soft demotion (grows with how overdue it is,
            # capped) rather than a hard cliff, so it fades rather than
            # vanishing the instant it crosses the threshold.
            if room.is_stale:
                stale_count += 1
                score -= min(room.days_since_confirmed - settings.LISTING_STALE_DAYS, 60) * 2

            # New listings have had no time to earn views, so without help
            # they'd always sit under older rooms. A head start that fades
            # to nothing over NEW_LISTING_BOOST_DAYS gives every new room a
            # fair first look, then real engagement takes over.
            age_days = (timezone.now() - room.created_at).days
            if age_days < NEW_LISTING_BOOST_DAYS:
                score += NEW_LISTING_BOOST_POINTS * (NEW_LISTING_BOOST_DAYS - age_days) // NEW_LISTING_BOOST_DAYS

            if room.owner_id in verified_owner_ids:
                score += VERIFIED_BOOST_POINTS

            # Pro landlords get a small, bounded lift (10%). It only
            # multiplies real engagement - a listing nobody looks at
            # gains nothing - so ranking stays earned, not bought.
            if room.owner_id in pro_owner_ids and score > 0:
                score += score // 10

            # score is a PositiveIntegerField - a room with mostly poor
            # reviews/little engagement, or a heavily stale one, could
            # otherwise compute negative here.
            score = max(0, score)

            if room.score != score:
                room.score = score
                to_update.append(room)

            if len(to_update) >= batch_size:
                if force:
                    # One UPDATE per batch, not one per room.
                    Room.objects.bulk_update(to_update, ["score"], batch_size=batch_size)
                    processed += len(to_update)
                    self.stdout.write(f"Applied {processed} updates so far...")
                else:
                    self.stdout.write(f"Prepared {len(to_update)} updates (use --force to apply)")
                to_update.clear()

        if to_update:
            if force:
                Room.objects.bulk_update(to_update, ["score"], batch_size=batch_size)
                processed += len(to_update)
                self.stdout.write(f"Applied {processed} updates in total.")
            else:
                self.stdout.write(f"Prepared {len(to_update)} updates (use --force to apply) ")

        if stale_count:
            self.stdout.write(f"{stale_count} listing(s) received a staleness penalty.")

        self.stdout.write(self.style.SUCCESS("Score computation finished."))
