"""
Postgres-only performance and integrity work (a no-op on SQLite, which
local development and CI use).

1. Trigram (pg_trgm) GIN indexes for room search. Search runs
   `field__icontains=word` across title, description and the place
   fields - Django sends that as UPPER("col"::text) LIKE UPPER('%word%'),
   which no ordinary index can serve, so every search word was a full
   scan of the rooms table. Each index below is on exactly that
   expression, so Postgres can answer each word from the indexes (a
   BitmapOr across fields) instead of reading every room. Words under 3
   letters still scan; the search ignores most of those anyway.

2. fillfactor=90 on listings_room leaves room on each page for HOT
   updates (the view counter and hourly score changes rewrite rows in
   place instead of touching every index).

3. random_page_cost=1.1 for this database (Postgres' default of 4 is
   tuned for spinning disks; managed Postgres runs on SSDs). Measured on
   20k seeded rooms: with the default the planner still chose a full scan
   for a typical place search (63-91 ms); with 1.1 it uses the trigram
   indexes (~4 ms). Best-effort: skipped if the user can't ALTER DATABASE.

4. CHECK constraints, added NOT VALID: Postgres enforces them on every
   new and updated row from now on, but doesn't scan or reject rows that
   already exist, so this can't fail a deploy on old data. Run
   `ALTER TABLE ... VALIDATE CONSTRAINT ...` later to check old rows too
   (see docs/scaling_runbook.md).

Indexes are built CONCURRENTLY (no write lock on a live table), which is
why this migration is non-atomic. If the database user can't create the
pg_trgm extension, the trigram indexes are skipped with a warning
instead of failing the deploy.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

TRGM_FIELDS = ("title", "description", "location", "suburb", "town", "city", "province", "room_type")

CHECKS = (
    ("listings_room", "room_price_not_negative", "price >= 0"),
    ("listings_room", "room_total_units_positive", "total_units >= 1"),
    ("listings_room", "room_available_within_total", "available_units <= total_units"),
    ("listings_review", "review_rating_1_to_5", "rating BETWEEN 1 AND 5"),
)


def forwards(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return

    with connection.cursor() as cursor:
        trgm = True
        try:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        except Exception as exc:  # noqa: BLE001 - permissions differ per host
            trgm = False
            logger.warning("pg_trgm unavailable (%s); skipping trigram search indexes", exc)

        if trgm:
            for field in TRGM_FIELDS:
                cursor.execute(
                    f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "room_trgm_{field}" '
                    f'ON "listings_room" USING gin (UPPER(("{field}")::text) gin_trgm_ops)'
                )

        cursor.execute('ALTER TABLE "listings_room" SET (fillfactor = 90)')

        try:
            cursor.execute(
                "DO $$ BEGIN EXECUTE format('ALTER DATABASE %I SET random_page_cost = 1.1', current_database()); END $$"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not set random_page_cost (%s); set it in the database settings instead", exc)

        for table, name, check in CHECKS:
            cursor.execute("SELECT 1 FROM pg_constraint WHERE conname = %s", [name])
            if cursor.fetchone() is None:
                cursor.execute(f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" CHECK ({check}) NOT VALID')


def backwards(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        for table, name, _check in CHECKS:
            cursor.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT IF EXISTS "{name}"')
        cursor.execute('ALTER TABLE "listings_room" RESET (fillfactor)')
        cursor.execute("DO $$ BEGIN EXECUTE format('ALTER DATABASE %I RESET random_page_cost', current_database()); END $$")
        for field in TRGM_FIELDS:
            cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "room_trgm_{field}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("listings", "0030_scaling_indexes"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
