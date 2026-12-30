-- Rooms4You database health check.
--
-- Safe on the live database: one SELECT, it changes nothing.
-- Prints only totals and settings, never names, emails or messages, so the
-- result can be shared with whoever is helping you.
--
-- pgAdmin: open the Query Tool, paste this whole file, press F5.
-- psql:    psql "$DATABASE_URL" -f scripts/db/health_check.sql
--
-- "verdict" is OK, LOOK (worth understanding) or info (just a number).
WITH
rooms AS (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE is_available) AS live,
           count(*) FILTER (WHERE price < 0 OR total_units < 1
                               OR available_units > total_units) AS broken
    FROM listings_room
),
users AS (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE is_superuser AND is_active) AS superusers,
           count(*) FILTER (WHERE p.id IS NULL) AS no_profile
    FROM auth_user u LEFT JOIN listings_profile p ON p.user_id = u.id
),
dupes AS (
    SELECT count(*) AS n FROM (
        SELECT 1 FROM auth_user WHERE email <> ''
        GROUP BY lower(email) HAVING count(*) > 1) d
),
jobs AS (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE last_ok IS FALSE) AS failed,
           string_agg(name, ', ' ORDER BY name) FILTER (WHERE last_ok IS FALSE) AS failed_names,
           max(last_finished_at) AS last_run
    FROM listings_scheduledjobrun
),
conns AS (
    SELECT count(*) AS used,
           count(*) FILTER (WHERE state LIKE 'idle in transaction%'
                              AND now() - state_change > interval '5 minutes') AS stuck,
           current_setting('max_connections')::int AS allowed
    FROM pg_stat_activity WHERE backend_type = 'client backend'
),
cache AS (
    SELECT blks_hit + blks_read AS reads,
           round(100.0 * blks_hit / nullif(blks_hit + blks_read, 0), 1) AS pct
    FROM pg_stat_database WHERE datname = current_database()
),
bad_indexes AS (
    SELECT count(*) AS n, string_agg(indexrelid::regclass::text, ', ') AS names
    FROM pg_index WHERE NOT indisvalid
),
unchecked AS (
    SELECT count(*) AS n, string_agg(conname, ', ' ORDER BY conname) AS names
    FROM pg_constraint WHERE NOT convalidated
),
bloated AS (
    SELECT count(*) AS n,
           string_agg(relname || ' (' || n_dead_tup || ' dead)', ', ' ORDER BY n_dead_tup DESC) AS names
    FROM pg_stat_user_tables
    WHERE n_dead_tup > 1000 AND n_dead_tup > n_live_tup * 0.2
),
wraparound AS (
    SELECT age(datfrozenxid) AS xid_age FROM pg_database WHERE datname = current_database()
),
sizes AS (
    SELECT relname, pg_total_relation_size(relid) AS bytes, n_live_tup,
           row_number() OVER (ORDER BY pg_total_relation_size(relid) DESC) AS place
    FROM pg_stat_user_tables
),
report (n, section, item, result, verdict) AS (
    SELECT 10, 'server', 'Postgres version', current_setting('server_version'), 'info'
    UNION ALL SELECT 11, 'server', 'Database size', pg_size_pretty(pg_database_size(current_database())), 'info'
    UNION ALL SELECT 12, 'server', 'Running since', to_char(pg_postmaster_start_time(), 'YYYY-MM-DD HH24:MI TZ'), 'info'
    UNION ALL SELECT 13, 'server', 'Connections in use', used || ' of ' || allowed,
                     CASE WHEN used > allowed * 0.7 THEN 'LOOK' ELSE 'OK' END FROM conns
    UNION ALL SELECT 14, 'server', 'Transactions left open over 5 min', stuck::text,
                     CASE WHEN stuck > 0 THEN 'LOOK' ELSE 'OK' END FROM conns
    UNION ALL SELECT 15, 'server', 'Reads served from memory', coalesce(pct || '%', 'no data yet'),
                     CASE WHEN reads < 100000 THEN 'info' WHEN pct < 95 THEN 'LOOK' ELSE 'OK' END FROM cache
    UNION ALL SELECT 16, 'server', 'Transaction ID age', xid_age::text,
                     CASE WHEN xid_age > 500000000 THEN 'LOOK' ELSE 'OK' END FROM wraparound

    UNION ALL SELECT 20, 'structure', 'Migrations applied', count(*)::text, 'info' FROM django_migrations
    UNION ALL SELECT 21, 'structure', 'Newest listings migration',
                     coalesce(max(name), 'none'), 'info' FROM django_migrations WHERE app = 'listings'
    UNION ALL SELECT 22, 'structure', 'Fast search (pg_trgm) installed',
                     CASE WHEN count(*) > 0 THEN 'yes' ELSE 'no' END,
                     CASE WHEN count(*) > 0 THEN 'OK' ELSE 'LOOK' END FROM pg_extension WHERE extname = 'pg_trgm'
    UNION ALL SELECT 23, 'structure', 'Broken indexes', n || coalesce(': ' || names, ''),
                     CASE WHEN n > 0 THEN 'LOOK' ELSE 'OK' END FROM bad_indexes
    UNION ALL SELECT 24, 'structure', 'Rules never checked on old rows', n || coalesce(': ' || names, ''),
                     CASE WHEN n > 0 THEN 'LOOK' ELSE 'OK' END FROM unchecked
    UNION ALL SELECT 25, 'structure', 'Tables needing cleanup', n || coalesce(': ' || names, ''),
                     CASE WHEN n > 0 THEN 'LOOK' ELSE 'OK' END FROM bloated

    UNION ALL SELECT 30, 'data', 'Accounts', total::text, 'info' FROM users
    UNION ALL SELECT 31, 'data', 'Active superusers', superusers::text,
                     CASE WHEN superusers > 2 THEN 'LOOK' ELSE 'OK' END FROM users
    UNION ALL SELECT 32, 'data', 'Accounts with no profile', no_profile::text,
                     CASE WHEN no_profile > 0 THEN 'LOOK' ELSE 'OK' END FROM users
    UNION ALL SELECT 33, 'data', 'Emails used by more than one account', n::text,
                     CASE WHEN n > 0 THEN 'LOOK' ELSE 'OK' END FROM dupes
    UNION ALL SELECT 34, 'data', 'Rooms (available / all)', live || ' / ' || total, 'info' FROM rooms
    UNION ALL SELECT 35, 'data', 'Rooms with impossible price or units', broken::text,
                     CASE WHEN broken > 0 THEN 'LOOK' ELSE 'OK' END FROM rooms
    UNION ALL SELECT 36, 'data', 'Expired sessions not cleared', count(*)::text,
                     CASE WHEN count(*) > 10000 THEN 'LOOK' ELSE 'OK' END
                     FROM django_session WHERE expire_date < now() - interval '2 days'

    UNION ALL SELECT 40, 'jobs', 'Scheduled jobs that failed last time',
                     failed || coalesce(': ' || failed_names, ''),
                     CASE WHEN failed > 0 THEN 'LOOK' ELSE 'OK' END FROM jobs
    UNION ALL SELECT 41, 'jobs', 'Last job finished',
                     coalesce(to_char(last_run, 'YYYY-MM-DD HH24:MI TZ'), 'never'),
                     CASE WHEN last_run > now() - interval '3 hours' THEN 'OK' ELSE 'LOOK' END FROM jobs

    UNION ALL SELECT 50 + place::int, 'biggest tables', relname,
                     pg_size_pretty(bytes) || ', about ' || n_live_tup || ' rows', 'info'
                     FROM sizes WHERE place <= 8
)
SELECT section, item, result, verdict FROM report ORDER BY n;
