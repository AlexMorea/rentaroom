# Scaling & incident runbook

How Rooms4You is set up to survive a traffic spike (a viral TikTok, a
news mention), what to configure on Render, and what to do when it
happens. The code side is done; this page is the platform side.

Render's numbers below come from Render's public docs at the time of
writing. Confirm them on your own dashboard; plans change.

---

## 1. One-time Render settings (do these before launch)

Current setup (web service on the **Starter** plan, 512 MB):

| Where | Value | Why |
|---|---|---|
| Build Command | `pip install -r requirements.txt` (unchanged) | Static files are **not** collected at build time: `staticfiles/` is committed. After changing anything in `static/`, run `python manage.py collectstatic --noinput` locally and commit `staticfiles/` with it, or `{% static %}` can't find the new file. |
| Start Command | `gunicorn rentaroom.wsgi:application` | Drop `--timeout 120`: `gunicorn.conf.py` (loaded automatically) sets gthread workers, threads and timeouts, and command-line flags override it. |
| Pre-Deploy Command | `python manage.py migrate --noinput` | The build command never ran migrations. Starter is a paid plan, so Render runs this once per deploy, after the build and before the new version takes traffic; a failed migration stops the deploy instead of shipping half-migrated. |
| Health Check Path | `/healthz` | Answered before host checks, redirects and sessions, so a healthy instance is never marked down. `/healthz?db=1` also checks Postgres (use it for an external uptime monitor, not for Render's check). |

Also:

| Where | Value | Why |
|---|---|---|
| New → Key Value (Redis) | create one in the **same region** as the web service and copy its *internal* URL | Shared cache: rate limits, room-list cache and view de-duplication then work across all workers and instances (with the in-memory fallback each worker has its own copy). Sessions automatically move to Redis-backed `cached_db`. |
| Web service → Environment | `REDIS_URL=<internal Key Value URL>` | |
| Web service → Environment | `GUNICORN_WORKERS` per plan (table below) | |
| Postgres | not on the Free plan | Render's free Postgres databases expire and have no backups. Use a paid instance before you have real landlords and tenants on it. |

Optional but recommended: put the domain behind your own Cloudflare zone
(free plan) for a WAF, bot fight mode and an edge rate-limit rule on
`/login/`, `/register/` and `/password-reset/`.

## 2. Concurrency and the connection budget

Each gunicorn **thread** handles one request at a time and holds at most
one Postgres connection (`DB_CONN_MAX_AGE`, default 60s). Each worker also
has up to `BACKGROUND_MAX_WORKERS` (default 4) background threads for
email/push, which touch the database rarely, plus the scheduler thread.

```
connections ≈ instances × GUNICORN_WORKERS × (GUNICORN_THREADS + 2)
```

Keep that **under ~80% of the database's limit**. Render documents the
limit by database RAM: up to 6 GB → 97 connections, 6-10 GB → 197,
10 GB+ → 397. A `psql` session, the admin and migrations use some too.

| Web instance (RAM) | `GUNICORN_WORKERS` | `GUNICORN_THREADS` | Concurrent requests per instance | DB connections per instance |
|---|---|---|---|---|
| Starter (512 MB) | 2 | 4 | 8 | ~12 |
| Standard (2 GB) | 4 | 4 | 16 | ~24 |
| Pro (4 GB) | 8 | 4 | 32 | ~48 |

Example: 3 Standard instances = ~72 connections, which fits a 97-connection
database. Beyond that, enable Render's connection pooling (PgBouncer) for
the database, or move the app to Django's built-in pool:

```python
# settings.py, needs `psycopg[binary,pool]` in requirements.txt (Django picks
# psycopg 3 automatically once it's installed - test before deploying).
DATABASES["default"]["CONN_MAX_AGE"] = 0
DATABASES["default"]["OPTIONS"]["pool"] = {"min_size": 2, "max_size": 6, "timeout": 10}
```

With a transaction-mode PgBouncer in front, also set
`DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True` and
`DB_STATEMENT_TIMEOUT_MS=0` (PgBouncer rejects the `options` startup
parameter; set the timeout on the database instead, below).

## 3. Environment variables added in this pass

| Variable | Default | Meaning |
|---|---|---|
| `GUNICORN_WORKERS` / `WEB_CONCURRENCY` | 2 | Worker processes (bounded by RAM, ~150 MB each). |
| `GUNICORN_THREADS` | 4 | Threads per worker. |
| `GUNICORN_TIMEOUT` | 60 | Seconds a worker's main loop may go silent before it's replaced (logs every thread's stack first). Not a per-request limit with threaded workers; requests are bounded by the DB statement timeout and each outbound call's own timeout. |
| `DB_CONN_MAX_AGE` | 60 | Seconds a DB connection is reused. |
| `DB_CONNECT_TIMEOUT` | 5 | Give up connecting after this many seconds instead of hanging a thread. |
| `DB_STATEMENT_TIMEOUT_MS` | 15000 | Postgres cancels any statement slower than this (not applied to `migrate`). `0` disables. |
| `REDIS_MAX_CONNECTIONS` | 50 | Per-process Redis pool size. |
| `BACKGROUND_MAX_WORKERS` | 4 | Threads per worker sending email/push/WhatsApp. |
| `BACKGROUND_MAX_PENDING` | 1000 | Queue cap per worker; beyond it new sends are dropped and logged (protects memory if Brevo is down). |
| `CLIENT_IP_HEADERS` | `HTTP_CF_CONNECTING_IP,HTTP_TRUE_CLIENT_IP` | Headers trusted for the visitor IP (rate limits). |
| `TRUSTED_PROXY_COUNT` | 0 | Proxies you control appending to `X-Forwarded-For`, used only if none of the headers above is present. |
| `LOG_LEVEL` | INFO | Root log level. |

At startup each process logs `Client IP resolved from ...` once. On Render
it should say `HTTP_CF_CONNECTING_IP`. If it says `HTTP_X_FORWARDED_FOR`,
the rate limits are keyed on a spoofable value; tell us.

## 4. When traffic spikes

1. **Watch** Render → Metrics: CPU, memory, response time; the logs show
   `%(L)s` (seconds) per request at the end of each access-log line.
2. **CPU high, memory fine** → add instances (Render → Scaling), or turn
   on autoscaling (paid). Check the connection budget first.
3. **Memory high** → lower `GUNICORN_WORKERS` by one or move up an
   instance size; never raise workers on a 512 MB instance.
4. **Database at its connection limit** (`FATAL: too many connections`
   in logs) → lower `DB_CONN_MAX_AGE` to `0`, reduce instances × workers,
   or enable pooling (section 2).
5. **Brevo/WhatsApp slow or down** → nothing to do in the app: sends are
   off the request path. `Background queue full` in the logs means mail
   is being dropped; it recovers on its own.
6. **Take load off the web service**: `RUN_SCHEDULED_JOBS_IN_PROCESS=0`
   pauses the hourly ranking job and the nudges until the spike is over;
   `SCHEDULED_EMAIL_JOBS_ENABLED=0` pauses only the emails.
7. **Bot flood on login/signup** → it already gets 429s per IP; add a
   Cloudflare rate-limit rule if it continues.

## 5. Data safety

- **Backups:** use a paid Render Postgres plan (daily backups and
  point-in-time recovery). Also keep your own off-platform copy at least
  weekly; it's what saves you if the Render account itself is the problem:
  `pg_dump --format=custom --no-owner "$DATABASE_URL" > rooms4you-$(date +%F).dump`
  Store it encrypted (it contains personal information, POPIA). Restore-test
  it once a quarter into a scratch database.
- **Constraints:** migration `0031` added CHECK constraints (price ≥ 0,
  1 ≤ total units, available ≤ total, review rating 1-5) as `NOT VALID`:
  enforced on every new or changed row, but existing rows weren't checked,
  so the deploy couldn't fail on old data. Check old rows once:

  ```sql
  ALTER TABLE listings_room VALIDATE CONSTRAINT room_price_not_negative;
  ALTER TABLE listings_room VALIDATE CONSTRAINT room_total_units_positive;
  ALTER TABLE listings_room VALIDATE CONSTRAINT room_available_within_total;
  ALTER TABLE listings_review VALIDATE CONSTRAINT review_rating_1_to_5;
  ```

  If one fails, fix the offending rows it names, then run it again.
- **Migrations on big tables:** `AddIndex` takes a write lock while it
  builds. Fine for today's table sizes. Once `listings_roomstat` or
  `listings_message` have millions of rows, add indexes with
  `CREATE INDEX CONCURRENTLY` in a non-atomic migration, as `0031` does.
- **Statement timeout on the database itself** (needed with PgBouncer):
  `ALTER DATABASE <name> SET statement_timeout = '15s';`

## 6. Growth checkpoints

| Signal | Action |
|---|---|
| First paying landlords / real tenant data | Paid Postgres plan with backups; Redis (Key Value) on. |
| p95 response > 500 ms or CPU > 70% sustained | Second web instance (or Standard plan). |
| > 2 web instances, or DB connections > 70% of limit | Connection pooling (section 2). |
| `listings_roomstat` > 5 M rows | Roll old "view" rows up into a daily per-room table and delete raw rows older than 90 days (scores use all-time counts today, so change `compute_scores` at the same time). |
| Email volume > Brevo plan / queue drops | Move sends to Celery + Redis (the tasks module exists; `utils/background.py` is the single place to switch). |
| Rooms > 50k or search p95 > 300 ms | Postgres full-text search (`SearchVector` + GIN) instead of per-word `icontains`. |
