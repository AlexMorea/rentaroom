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
| `GUNICORN_KEEPALIVE` | 75 | Seconds an idle connection from Render's proxy stays open. Must be longer than the proxy keeps it, or a request sent down a connection the app just closed fails with a 502. At 5 seconds the load test lost 14 of 5,275 requests this way; at 75, none. |
| `GUNICORN_MAX_REQUESTS` | 20000 | Requests before a worker is replaced (guards against a slow memory leak). Each replacement drops the connections that worker holds, about 17 under load, so keep it high. Memory levelled off at ~100 MB per worker in the load test. |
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

## 7. Load test results (December 2026)

Measured with `locustfile.py` against a copy of the site holding 5,000
adverts, 15,000 photos, 21,500 accounts and 300,000 view records, with
the production settings (2 workers × 4 threads, Redis on) limited to
half a CPU core, the same as Render's Starter plan. "People" are
simulated visitors who each open a page every 3-10 seconds (home,
Browse, search, adverts, guest houses; some signed in; landlords on their
dashboard and inbox). A real visitor reads for longer between pages, so
one simulated person is roughly 3 real ones.

| People at once | Pages per second | Half of pages within | 95 of 100 pages within | Errors |
|---|---|---|---|---|
| 50 | 7.5 | 22 ms | 120 ms | 0 |
| 100 | 15 | 24 ms | 150 ms | 0 |
| 150 | 22 | 28 ms | 290 ms | 0 |
| 200 | 27 | 520 ms | 1.4 s | 0 (slowing: the CPU is full) |

So Starter comfortably serves about **20 pages a second** (about 1,300 a
minute). For scale: 2,000 visitors a day viewing 7 pages each is about
0.5 pages a second in the busiest hour, so the server has plenty of room.

Fixed in this pass (each found by the test):

- The scam check compared every recent advert's wording with every
  other's, after every advert save and again every hour, so the work grew
  with the *square* of the number of adverts. At 400 adverts a month one
  save cost 45 seconds of server time and slowed pages for everyone. Now
  a save re-checks only that landlord's adverts (0.6 s), a quick
  word-overlap test skips unrelated adverts, and answers are remembered,
  so the hourly run takes ~2 s after its first run.
- Building photo links was over half the time of a Browse page; links are
  now remembered per worker. Browse went from 43 ms to 21 ms, and the
  server handles ~60% more people before slowing down.
- Keep-alive and worker restarts (section 3) caused occasional 502s.
- `sitemap.xml` (0.3 s at 5,000 adverts, mostly read by bots) is cached
  for an hour; the daily reply-time job reads all messages in one query
  instead of one per landlord.

Admin → Scheduled job runs now shows how long each job **took**. These jobs
run inside the web server: if `flag_risky_listings` or `compute_scores`
regularly takes over a minute, move them to a Render Cron Job (set
`RUN_SCHEDULED_JOBS_IN_PROCESS=0` on the web service).

To repeat the test, run it against a copy of the site, never the live
one during the day: `locust -f locustfile.py -H https://<copy>`.

## 8. When to upgrade

Check these once a month (and after a busy week). Prices are from the
providers' pages in December 2026; check them before paying.

| Service | Where to look | Upgrade when | To |
|---|---|---|---|
| **Cloudinary** (photos) | Cloudinary console → Usage: credits used of 25 | Over **20 credits** in a month, or a usage warning email | Plus (225 credits, about $89-99 a month). Don't wait for 25: on the Free plan going over can stop photos loading on the site. |
| **Render web service** | Render → rooms4you → Metrics: CPU and response time | CPU over **70%** for an hour or more in busy times, or response times over 1 second | Standard (1 CPU, 2 GB, $25): set `GUNICORN_WORKERS=4`; roughly double the capacity above. |
| **Render web service** | Same page: memory | Memory over **400 MB** (of 512) | Standard, or `GUNICORN_WORKERS=1` as a stop-gap. |
| **Postgres** | Render → database → Info: storage used | Over **80%** of the disk | Add storage (5 GB steps, $0.30 per GB a month). |
| **Key Value (Redis)** | Render → Key Value → Metrics: memory | Over **20 MB** on the free 25 MB instance | Starter 256 MB ($10). If it fills up, the site still works but caches and remembered checks are lost. |
| **Brevo** (email) | Brevo → Usage: emails sent per day | Over **250 a day** on the free plan (limit 300), or the weekly digest growing near it | Starter (from 5,000 emails a month, about $9). Over the limit, emails (sign-up codes too) are not sent. |

How each grows:

- **Cloudinary is likely to need upgrading first.** Estimates (photos vary):
  each advert with 4 photos stores about 5 MB including its resized
  copies (about 200 adverts per credit, and storage adds up over time;
  deleted adverts' photos are removed). Each new advert creates about
  30-60 resized versions as people view it on different screens (20-30
  new adverts per credit). Each visit of 2 Browse pages and 2 adverts
  downloads about 2-3 MB of photos on a phone (350-500 visits per
  credit). Example: 1,000 live adverts (5 credits) + 150 new a month
  (5-7) + 300 visits a day (18-26) is over 25 credits. Cloudinary's Usage
  page shows the real split between storage, resizing and bandwidth.
- **Database:** 5,000 adverts with 21,500 accounts and 300,000 view
  records took 165 MB. View records are the biggest part (about 280 MB per
  million).
- **Render web service:** grows with visitors, not adverts. The
  scam check and Browse no longer slow down as adverts are added.
- **Redis:** about 4 MB at 400 new adverts a month with a few hundred
  people signed in.

