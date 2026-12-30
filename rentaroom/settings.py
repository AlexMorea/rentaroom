import copy
import os
import re
import secrets
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

try:
    import dj_database_url
except ImportError:
    dj_database_url = None


# ================= CORE =================
# DEBUG should be determined early so we can enforce SECRET_KEY requirements
DEBUG = os.environ.get("DEBUG", "0") == "1"

# Whether flag_overdue_placement_fees actually suspends landlord accounts
# for unpaid Success Fees (14+ days overdue), or just warns and reports
# what it WOULD do. Defaults to False on purpose - this is a real
# consequence for real users and should be a conscious decision, not
# something that ships silently turned on. Flip to True (or set the
# PLACEMENT_FEE_AUTO_SUSPEND=1 env var) once you're ready to enforce it.
PLACEMENT_FEE_AUTO_SUSPEND = os.environ.get("PLACEMENT_FEE_AUTO_SUSPEND", "0") == "1"

# Prefer an explicit SECRET_KEY via env. In development (DEBUG=True) generate
# a strong ephemeral key if none is provided. In production require the env var.
SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = secrets.token_urlsafe(50)
        # Persist a single SECRET_KEY line into .env so sessions remain valid
        # across dev server restarts. Replace an existing SECRET_KEY entry if
        # present, otherwise append.
        try:
            env_path = BASE_DIR / ".env"
            env_text = ""
            if env_path.exists():
                env_text = env_path.read_text(encoding="utf-8")

            if re.search(r"^SECRET_KEY=", env_text, flags=re.M):
                new_text = re.sub(r"^SECRET_KEY=.*$", f"SECRET_KEY={SECRET_KEY}", env_text, flags=re.M)
                env_path.write_text(new_text, encoding="utf-8")
            else:
                with open(env_path, "a", encoding="utf-8") as f:
                    if not env_text.endswith("\n") and env_text:
                        f.write("\n")
                    f.write(f"SECRET_KEY={SECRET_KEY}\n")
        except Exception:
            # best-effort only — don't block startup
            pass
    else:
        raise RuntimeError("The SECRET_KEY environment variable must be set in production.")


# Render sets RENDER_EXTERNAL_HOSTNAME (e.g. rooms4you.onrender.com) on
# every web service. When it's there, trust exactly that host instead of
# every *.onrender.com site - the wildcard also made any other Render
# customer's app a "trusted origin" for CSRF.
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
ALLOWED_HOSTS += [
    RENDER_EXTERNAL_HOSTNAME or ".onrender.com",
    "rooms4you.co.za",
    "www.rooms4you.co.za",
]

extra_hosts = os.environ.get("ALLOWED_HOSTS", "")
if extra_hosts:
    ALLOWED_HOSTS += [h.strip() for h in extra_hosts.split(",") if h.strip()]


CSRF_TRUSTED_ORIGINS = [
    "https://rooms4you.co.za",
    "https://www.rooms4you.co.za",
    f"https://{RENDER_EXTERNAL_HOSTNAME}" if RENDER_EXTERNAL_HOSTNAME else "https://*.onrender.com",
]


# ================= APPS =================
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sitemaps",

    "accounts.apps.AccountsConfig",
    "cloudinary",
    "cloudinary_storage",
    "listings",
    "services",
    "placements",
    "stays",
    "trust",
    "billing",
]

# All users are in South Africa. Without this Django falls back to its
# built-in default (US Central), so admin times, emails and "paid until"
# dates displayed 8 hours off. Datetimes are still stored in UTC.
TIME_ZONE = "Africa/Johannesburg"
USE_TZ = True

# Use BigAutoField by default to silence model warnings about AutoField
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# Crawlers that copy pages to use somewhere else. robots.txt tells them to
# stay out and BlockedBotMiddleware refuses them with a 403, as a backup.
# Comma-separated User-Agent names, matched case-insensitively. Set the
# env var to change the list without a code change.
# - AmaRoomsBot republishes room adverts on another site once a day, so
#   rooms taken since would still show there as available.
# - The rest collect pages to train AI models. They send no tenants.
# Search engines (Googlebot, bingbot, Applebot, PetalBot), link previews
# (WhatsApp, facebookexternalhit) and AI search that links back to the
# page (OAI-SearchBot, ChatGPT-User, PerplexityBot) are not on the list.
# "Google-Extended" and "Applebot-Extended" are robots.txt-only names:
# they opt out of AI training without touching Google or Apple search.
_DEFAULT_BLOCKED_BOTS = (
    "AmaRoomsBot,"
    "GPTBot,ClaudeBot,anthropic-ai,CCBot,Google-Extended,Applebot-Extended,"
    "Bytespider,meta-externalagent,FacebookBot,cohere-ai,cohere-training-data-crawler,"
    "Diffbot,Omgilibot,img2dataset,Timpibot,ImagesiftBot,AI2Bot"
)
BLOCKED_BOT_AGENTS = [
    name.strip()
    for name in os.environ.get("BLOCKED_BOT_AGENTS", _DEFAULT_BLOCKED_BOTS).split(",")
    if name.strip()
]

# Scraping tools and scripts. They never read robots.txt, so these are
# only refused by BlockedBotMiddleware, and only on GET/HEAD: callbacks
# such as PayFast's payment notification are POSTs and still get through.
# Not applied when DEBUG is on, so local curl and browser checks work.
SCRAPER_TOOL_AGENTS = [
    name.strip()
    for name in os.environ.get(
        "SCRAPER_TOOL_AGENTS",
        "python-requests,python-urllib,aiohttp,httpx,Scrapy,curl/,Wget,Go-http-client,"
        "axios/,node-fetch,HeadlessChrome,PhantomJS,libwww-perl,Apache-HttpClient,colly",
    ).split(",")
    if name.strip()
]

# ================= MIDDLEWARE =================
MIDDLEWARE = [
    # First: answers /healthz before host checks, redirects or sessions,
    # so Render's health check can't be broken by any of them.
    "rentaroom.middleware.HealthCheckMiddleware",
    # Turns away crawlers and scraping tools we block (BLOCKED_BOT_AGENTS,
    # SCRAPER_TOOL_AGENTS above).
    "rentaroom.middleware.BlockedBotMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Compresses HTML/JSON responses (static files are pre-compressed by
    # WhiteNoise). A room-list page is ~120 KB of HTML uncompressed, ~20 KB
    # gzipped - real money on prepaid mobile data. Django's GZip middleware
    # pads responses against BREACH, and CSRF tokens are masked per response.
    "django.middleware.gzip.GZipMiddleware",
    "rentaroom.middleware.WWWRedirectMiddleware",  # SEO: Redirect to canonical www domain
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.MembershipMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "listings.middleware.DisableCacheMiddleware",
    "listings.scheduler.ScheduledJobsMiddleware",
]


ROOT_URLCONF = "rentaroom.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",

                # GOOGLE MAPS KEY
                "listings.context_processors.google_maps_key",
                "listings.context_processors.seo_settings",
                "listings.context_processors.vapid_public_key",
                "listings.context_processors.google_oauth_client_id",
                "listings.context_processors.company_details",
                "listings.context_processors.unread_messages",
            ],
            # {% mark form.field %} / {% form_legend %}: required and
            # optional markers on every form, without a {% load %}.
            "builtins": ["listings.templatetags.form_marks"],
        },
    },
]

WSGI_APPLICATION = "rentaroom.wsgi.application"


# ================= DATABASE =================
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

# Management commands that may legitimately run one long statement
# (building an index on a big table, a data migration, a dump).
_LONG_RUNNING_COMMANDS = {"migrate", "dbshell", "shell", "dumpdata", "loaddata", "createcachetable"}

if DATABASE_URL and dj_database_url:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            # Seconds a connection is reused across requests. Each gunicorn
            # thread holds at most one, so the database sees at most
            # instances x workers x threads (+ background threads) - keep
            # that under the plan's connection limit (see
            # docs/scaling_runbook.md). 0 = close after every request.
            conn_max_age=int(os.environ.get("DB_CONN_MAX_AGE", "60")),
            ssl_require=True,
        )
    }

    # prevents stale SSL connection failures
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

    _db_options = DATABASES["default"].setdefault("OPTIONS", {})
    # Fail fast instead of hanging a gunicorn thread when the database is
    # unreachable or out of connections.
    _db_options["connect_timeout"] = int(os.environ.get("DB_CONNECT_TIMEOUT", "5"))
    # TCP keepalives so idle pooled connections dropped by a proxy are
    # noticed instead of hanging the next query.
    _db_options.update({"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3})
    # A runaway query gets cancelled by Postgres instead of holding a
    # connection and a worker until gunicorn kills it. Not applied to
    # migrate & co, which may need one long statement.
    _statement_timeout_ms = int(os.environ.get("DB_STATEMENT_TIMEOUT_MS", "15000"))
    if _statement_timeout_ms and (sys.argv[1:2] or [""])[0] not in _LONG_RUNNING_COMMANDS:
        _db_options["options"] = f"-c statement_timeout={_statement_timeout_ms}"

else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

REDIS_URL = os.getenv("REDIS_URL", "")

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "r4y",
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
                # A slow/unreachable Redis must never hang a request:
                # give up quickly and treat it as a cache miss.
                "SOCKET_CONNECT_TIMEOUT": 2,
                "SOCKET_TIMEOUT": 2,
                "IGNORE_EXCEPTIONS": True,
                "CONNECTION_POOL_KWARGS": {
                    "max_connections": int(os.environ.get("REDIS_MAX_CONNECTIONS", "50")),
                    "health_check_interval": 30,
                    "retry_on_timeout": True,
                },
            },
        }
    }
    # Rendered "Browse more" payloads (~50 KB each). Same Redis - it has
    # its own memory limit and eviction - under a separate alias so the
    # in-memory fallback below can cap them separately.
    CACHES["pages"] = {**copy.deepcopy(CACHES["default"]), "KEY_PREFIX": "r4y-pages"}
    DJANGO_REDIS_LOG_IGNORED_EXCEPTIONS = True

    # Sessions read from Redis, written through to Postgres - one less
    # database query on every signed-in request, and nothing is lost if
    # Redis restarts (it falls back to the database copy).
    SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            # Small entries only (rate-limit counters, view de-dup keys,
            # matching-id lists of a few KB). Django's default of 300 made
            # it evict rate-limit counters within seconds under load. Per
            # process, so each gunicorn worker has its own copy: set
            # REDIS_URL in production so limits and caches are shared.
            "OPTIONS": {"MAX_ENTRIES": int(os.environ.get("LOCMEM_MAX_ENTRIES", "5000"))},
        },
        # Rendered page payloads (~50 KB each) get their own, small cap:
        # local memory can't be limited by size, and a scraper walking
        # thousands of filter/page combinations could otherwise grow each
        # worker past a 512 MB instance's memory. 500 x 50 KB ~ 25 MB.
        "pages": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "pages",
            "OPTIONS": {"MAX_ENTRIES": int(os.environ.get("LOCMEM_PAGES_MAX_ENTRIES", "500"))},
        },
    }

# Every test starts with an empty cache, so counters and cached pages keyed
# by (reused) ids can't leak from one test into the next.
TEST_RUNNER = "rentaroom.test_runner.FreshCacheTestRunner"

# ================= SECURITY =================
# `manage.py test` always runs with the Django test client, which talks
# plain HTTP over an in-memory "testserver" host - never HTTPS. Forcing
# SECURE_SSL_REDIRECT there makes django.middleware.security.SecurityMiddleware
# 301-redirect every single test request before it reaches the view, which
# looks like unrelated view/test breakage but is really just this flag.
RUNNING_TESTS = "test" in sys.argv

if not DEBUG and not RUNNING_TESTS:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
else:
    SECURE_HSTS_SECONDS = 0

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

# Client IP for rate limits - see utils/net.py. Render runs behind
# Cloudflare, which overwrites these headers, so they can't be forged.
CLIENT_IP_HEADERS = [
    h.strip()
    for h in os.environ.get("CLIENT_IP_HEADERS", "HTTP_CF_CONNECTING_IP,HTTP_TRUE_CLIENT_IP").split(",")
    if h.strip()
]
# Number of proxies you control that append to X-Forwarded-For (only
# used when none of the headers above is present).
TRUSTED_PROXY_COUNT = int(os.environ.get("TRUSTED_PROXY_COUNT", "0"))

# A room can have 10 photos; nothing needs more files in one request.
DATA_UPLOAD_MAX_NUMBER_FILES = 20

SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_HTTPONLY = True
SECURE_REFERRER_POLICY = "same-origin"

# Django's SecurityMiddleware defaults this to "same-origin", which blocks
# window.opener/postMessage between a page and a popup it opened - exactly
# the channel Google Identity Services' "Continue with Google" button uses
# to hand back the credential from its popup (see listings/templates/
# listings/login.html and register.html). Without this override, the
# button's popup gets stuck on a blank page after the user picks an
# account and clicks Continue: it can't tell the opener it's done.
# "same-origin-allow-popups" (Google's own recommended value for this
# exact case) keeps the cross-origin isolation for everything else while
# allowing that one opener<->popup handshake.
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin-allow-popups"


# ================= STATIC / MEDIA =================
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"


# ================= CLOUDINARY =================
CLOUDINARY_STORAGE = {
    "CLOUD_NAME": os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip(),
    "API_KEY": os.environ.get("CLOUDINARY_API_KEY", "").strip(),
    "API_SECRET": os.environ.get("CLOUDINARY_API_SECRET", "").strip(),
}

# Django 5.1 dropped the shim that auto-translated the legacy
# STATICFILES_STORAGE/DEFAULT_FILE_STORAGE settings into this dict, so
# setting only the old names (as this project did) silently does
# nothing - both fell back to Django's plain, non-hashing defaults.
# That meant WhiteNoise's manifest/compression pipeline was never
# actually running, and static asset changes needed a manually
# hand-bumped `?v=N` query string to reach anyone with a cached copy.
STORAGES = {
    "default": {
        "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}


# ================= AUTH =================
# Applies wherever a password is set: signup, forgot-password reset,
# change password and the admin. Existing passwords keep working - this
# only checks new ones. (Nothing was configured before, so any password,
# even one character, was accepted.)
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
]

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/dashboard/"
LOGOUT_REDIRECT_URL = "/rooms/"


# ================= WEB PUSH (VAPID) =================
# Same pattern as SECRET_KEY above: require real keys in production, but
# generate an ephemeral pair in DEBUG so local dev/tests work without any
# setup. Real keys for production should be generated once and stored as
# env vars (see accounts/management/commands/generate_vapid_keys.py) -
# rotating them invalidates every existing push subscription.
VAPID_PRIVATE_KEY_PEM = os.environ.get("VAPID_PRIVATE_KEY_PEM", "").strip()
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_CLAIMS_EMAIL = os.environ.get("VAPID_CLAIMS_EMAIL", "safety@rooms4you.co.za").strip()

if not (VAPID_PRIVATE_KEY_PEM and VAPID_PUBLIC_KEY):
    if DEBUG or RUNNING_TESTS:
        from accounts.push import generate_ephemeral_vapid_keys

        VAPID_PRIVATE_KEY_PEM, VAPID_PUBLIC_KEY = generate_ephemeral_vapid_keys()
    else:
        # Don't hard-crash production over an optional feature - push
        # notifications just silently no-op (see accounts/push.py)
        # rather than the whole site going down over missing keys.
        VAPID_PRIVATE_KEY_PEM, VAPID_PUBLIC_KEY = "", ""


# ================= WHATSAPP BUSINESS (Meta Cloud API) =================
# Dormant until real values exist - see utils/whatsapp.py, and
# docs/whatsapp_setup.md for how to get them from Meta Business Manager.
# Every WhatsApp send silently no-ops until both are set; nothing else
# in the app depends on this being configured.
WHATSAPP_ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()

# Approved template *names* - must exactly match what's approved in Meta
# Business Manager > WhatsApp Manager > Message Templates (see
# docs/whatsapp_setup.md for the exact wording to submit for each one).
# Kept as settings rather than hardcoded at each call site, so a
# template can be renamed/resubmitted without touching code.
WHATSAPP_TEMPLATE_OTP = os.environ.get("WHATSAPP_TEMPLATE_OTP", "account_otp").strip()
WHATSAPP_TEMPLATE_DEVICE_OTP = os.environ.get("WHATSAPP_TEMPLATE_DEVICE_OTP", "device_otp").strip()
WHATSAPP_TEMPLATE_WELCOME = os.environ.get("WHATSAPP_TEMPLATE_WELCOME", "welcome").strip()
WHATSAPP_TEMPLATE_WAITLIST_AVAILABLE = os.environ.get(
    "WHATSAPP_TEMPLATE_WAITLIST_AVAILABLE", "waitlist_room_available"
).strip()
WHATSAPP_TEMPLATE_MOVE_IN_NUDGE = os.environ.get(
    "WHATSAPP_TEMPLATE_MOVE_IN_NUDGE", "move_in_confirmation"
).strip()
WHATSAPP_TEMPLATE_PLACEMENT_STALLED = os.environ.get(
    "WHATSAPP_TEMPLATE_PLACEMENT_STALLED", "placement_stalled"
).strip()


# ================= ANDROID TWA (Trusted Web Activity) =================
# Filled in once mobile/android's signing keystore exists - see
# mobile/android/README.md. Until then /.well-known/assetlinks.json
# correctly serves an empty array (no Play Store app claims this domain
# yet), rather than the endpoint 500ing or lying.
TWA_PACKAGE_NAME = os.environ.get("TWA_PACKAGE_NAME", "").strip()
_twa_fingerprints = os.environ.get("TWA_SHA256_FINGERPRINTS", "").strip()
TWA_SHA256_FINGERPRINTS = [f.strip() for f in _twa_fingerprints.split(",") if f.strip()]


# ================= SEASONAL LOOK =================
# Home page hero decorations (see listings/seasonal.py): "auto" follows
# the calendar (festive through December, normal from 1 January SAST),
# "festive" forces the decorations on, "off" never shows them.
SEASONAL_THEME = os.environ.get("SEASONAL_THEME", "auto").strip()


# ================= GOOGLE MAPS =================
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")


# ================= SEO / ANALYTICS =================
# Both blank by default - the site works fine without them. Set these env
# vars once Search Console / GA4 properties exist and the base template
# picks them up automatically, no further deploy needed.
GOOGLE_SITE_VERIFICATION = os.getenv("GOOGLE_SITE_VERIFICATION", "")
GA_MEASUREMENT_ID = os.getenv("GA_MEASUREMENT_ID", "")


# ================= EMAIL =================
def env_bool(name, default="False"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


# ================= BACKGROUND WORK =================
# Email, Web Push and WhatsApp calls run on a small thread pool after the
# request instead of inside it - see utils/background.py. Inline under
# tests so behaviour (and mocks) stay synchronous there.
BACKGROUND_TASKS_ENABLED = env_bool("BACKGROUND_TASKS_ENABLED", "False" if RUNNING_TESTS else "True")
BACKGROUND_MAX_WORKERS = int(os.environ.get("BACKGROUND_MAX_WORKERS", "4"))
BACKGROUND_MAX_PENDING = int(os.environ.get("BACKGROUND_MAX_PENDING", "1000"))

BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()

if BREVO_API_KEY:
    EMAIL_BACKEND = "listings.email_backend.BrevoEmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "thabisomorea@gmail.com")
DEFAULT_FROM_NAME = os.environ.get("DEFAULT_FROM_NAME", "Rooms4You")

# The Rooms4You support WhatsApp (digits only, with country code) behind
# the floating "Help" button and the other "WhatsApp us" links - see
# listings/templatetags/support_tags.py.
SUPPORT_WHATSAPP_NUMBER = os.environ.get("SUPPORT_WHATSAPP_NUMBER", "27717243852").strip()

# Where new fraud reports get emailed for staff triage - see
# trust/signals.py. Defaults to the address already shown across the
# Trust Centre/Report Fraud pages.
SAFETY_TEAM_EMAIL = os.environ.get("SAFETY_TEAM_EMAIL", "safety@rooms4you.co.za")

# ================= GOOGLE SIGN-IN =================
# "Continue with Google" on login/register (see listings/views/auth_views.py
# - google_auth/google_complete_profile). Blank means the button simply
# doesn't render (see listings/templates/listings/login.html) - no crash,
# just no Google option until this is configured. Get this from
# https://console.cloud.google.com/apis/credentials as an OAuth 2.0 "Web
# application" client ID; no client secret is needed for this flow, since
# the browser hands us a signed ID token that we verify directly with
# Google rather than doing a server-side code exchange.
GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()


# ================= LOGGING =================
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    # The app's own loggers (listings.*, accounts.*, utils.*) had no
    # handler, so only WARNING+ reached Render's logs via Python's
    # last-resort handler, and INFO lines (job runs, auto-flags) vanished.
    "root": {
        "handlers": ["console"],
        "level": os.environ.get("LOG_LEVEL", "WARNING" if RUNNING_TESTS else "INFO"),
    },
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "rooms4you_email": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

# ----------------- Popularity & Scoring Defaults -----------------
# Composite popularity score threshold (rooms with score >= this are "popular").
# Can be overridden with the POPULAR_SCORE_THRESHOLD environment variable.
POPULAR_SCORE_THRESHOLD = int(os.environ.get("POPULAR_SCORE_THRESHOLD", "100"))

# Toggle whether the code should prefer a materialized `Room.score` column
# for ordering and badge decisions. Default enabled but override with env var.
USE_MATERIALIZED_SCORE = env_bool("USE_MATERIALIZED_SCORE", "True")

# ----------------- Founding Landlord programme -----------------
# Landlords who sign up on or before the deadline are enrolled
# automatically: Pro free until FREE_UNTIL, then Pro at a locked-in
# founding discount for as long as they stay subscribed - see
# accounts/founding.py and billing/pricing.py.
# Set the deadline to a past date to close the programme to new signups.
FOUNDING_LANDLORD_SIGNUP_DEADLINE = date.fromisoformat(
    os.environ.get("FOUNDING_LANDLORD_SIGNUP_DEADLINE", "2027-01-31")
)
FOUNDING_LANDLORD_FREE_UNTIL = date.fromisoformat(
    os.environ.get("FOUNDING_LANDLORD_FREE_UNTIL", "2027-04-30")
)

# ----------------- Listing Freshness -----------------
# A room the landlord hasn't confirmed in this many days gets a "please
# confirm" nudge (email + push) - see flag_stale_listings. Chosen as two
# weeks: frequent enough that "available" stays meaningfully true, not so
# frequent that landlords tune the nudge out.
LISTING_STALE_DAYS = int(os.environ.get("LISTING_STALE_DAYS", "14"))

# A room still unconfirmed after this many days gets auto-hidden
# (is_available=False) rather than sitting there indefinitely looking
# live. Landlord gets a notification with a one-click reactivate link -
# this is a soft hide, not a delete.
LISTING_AUTO_HIDE_DAYS = int(os.environ.get("LISTING_AUTO_HIDE_DAYS", "30"))

# ...and only after the landlord has ignored a "please confirm" nudge for
# at least this many days, so nobody is ever hidden without warning.
LISTING_HIDE_GRACE_DAYS = int(os.environ.get("LISTING_HIDE_GRACE_DAYS", "7"))

# Hiding unconfirmed listings is OFF by default. With only a handful of
# landlords, it took real rooms off Browse whenever a landlord missed one
# email. Unconfirmed rooms stay listed, but show tenants "Not confirmed
# in N days", rank lower (compute_scores) and keep getting nudges. Set
# LISTING_AUTO_HIDE_ENABLED=1 to bring hiding back once supply is larger.
LISTING_AUTO_HIDE_ENABLED = env_bool("LISTING_AUTO_HIDE_ENABLED", "False")

# A landlord who signed up but still has zero rooms after this many days
# gets the one-time "complete your listing" nudge - see
# flag_landlords_without_listing. Kept short (a few days), since this is
# about un-stalling a fresh signup, not a long-term nag.
LANDLORD_NO_LISTING_NUDGE_DAYS = int(os.environ.get("LANDLORD_NO_LISTING_NUDGE_DAYS", "3"))

# A Placement stuck in an early, non-terminal status (Interested, Viewing
# Scheduled/Completed, Approved) for this many days is "stalled" - see
# placements/management/commands/flag_stalled_placements.py and
# Placement.STALLABLE_STATUSES/is_stalled().
PLACEMENT_STALL_DAYS = int(os.environ.get("PLACEMENT_STALL_DAYS", "7"))

# ----------------- Company details (legal / payment compliance) -----------------
# Shown on Terms, Pricing & Refunds, Contact and the footer - the
# disclosures South African e-commerce law (ECTA s43) and PayFast expect
# from an online business. Anything left blank is simply not shown;
# never put a placeholder here.
COMPANY_LEGAL_NAME = os.environ.get("COMPANY_LEGAL_NAME", "4You (Pty) Ltd").strip()
COMPANY_TRADING_NAME = os.environ.get("COMPANY_TRADING_NAME", "Rooms4You").strip()
COMPANY_REG_NUMBER = os.environ.get("COMPANY_REG_NUMBER", "").strip()
COMPANY_VAT_NUMBER = os.environ.get("COMPANY_VAT_NUMBER", "").strip()
COMPANY_ADDRESS = os.environ.get("COMPANY_ADDRESS", "").strip()
COMPANY_PHONE = os.environ.get("COMPANY_PHONE", "").strip()
COMPANY_DIRECTORS = os.environ.get("COMPANY_DIRECTORS", "").strip()
COMPANY_EMAIL = os.environ.get("COMPANY_EMAIL", "hello@rooms4you.co.za").strip()
COMPANY_SUPPORT_EMAIL = os.environ.get("COMPANY_SUPPORT_EMAIL", "support@rooms4you.co.za").strip()
COMPANY_BILLING_EMAIL = os.environ.get("COMPANY_BILLING_EMAIL", "support@rooms4you.co.za").strip()
COMPANY_PRIVACY_EMAIL = os.environ.get("COMPANY_PRIVACY_EMAIL", "privacy@rooms4you.co.za").strip()
# Where a reply to any automatic email (sign-up code, "your room is live",
# digests...) lands, so a tenant or landlord who hits Reply reaches a
# person instead of the unattended sending address.
DEFAULT_REPLY_TO_EMAIL = os.environ.get("DEFAULT_REPLY_TO_EMAIL", COMPANY_SUPPORT_EMAIL).strip()
COMPANY_SUPPORT_HOURS = os.environ.get("COMPANY_SUPPORT_HOURS", "Monday to Friday, 08:00-17:00 (SAST)").strip()
COMPANY_WEBSITE = os.environ.get("COMPANY_WEBSITE", "https://www.rooms4you.co.za").strip()
# Bump when Terms / Pricing & Refunds / Privacy change materially.
LEGAL_LAST_UPDATED = date.fromisoformat(os.environ.get("LEGAL_LAST_UPDATED", "2026-11-30"))

# ----------------- In-process scheduled jobs -----------------
# Runs the recurring jobs from inside the web app - see
# listings/scheduler.py for the list and times. On by default because no
# Celery worker is deployed; off during tests.
RUN_SCHEDULED_JOBS_IN_PROCESS = env_bool(
    "RUN_SCHEDULED_JOBS_IN_PROCESS", "False" if "test" in sys.argv[1:2] else "True"
)
# The jobs that email/push landlords and tenants (listing-confirm nudges,
# "add your first listing", move-in checks, stalled placements, Monday
# digest). Set SCHEDULED_EMAIL_JOBS_ENABLED=0 to pause them all at once
# without touching ranking.
SCHEDULED_EMAIL_JOBS_ENABLED = env_bool("SCHEDULED_EMAIL_JOBS_ENABLED", "True")

# ----------------- Pricing & payments (see billing/) -----------------
# The room success fee is switched OFF: Rooms4You earns from Pro and
# boosts, not commission. Placements are still tracked through to a
# confirmed move-in (that's the traction number), they just never raise
# an invoice. Only set this to 1 if the business model changes back.
PLACEMENT_SUCCESS_FEE_ENABLED = env_bool("PLACEMENT_SUCCESS_FEE_ENABLED", "False")
# Same for guest houses: a confirmed booking used to raise an 8% fee
# invoice for the host. Off - hosts list and take bookings free.
STAY_BOOKING_FEE_ENABLED = env_bool("STAY_BOOKING_FEE_ENABLED", "False")

# Bakkie4You (moving help) and Guardian4You (viewing safety) are ON HOLD
# while we finish the legal and safety work needed to offer them
# properly: their pages explain them, but nobody can sign up as a
# driver, book a move or start a Guardian session. Guardian's "SOS"
# only records an alert - it doesn't reach anyone yet - so it must not
# be offered as a safety tool until it does. Set to 1 only once each
# service is ready.
BAKKIE4YOU_OPEN = env_bool("BAKKIE4YOU_OPEN", "False")
GUARDIAN4YOU_OPEN = env_bool("GUARDIAN4YOU_OPEN", "False")

# Boosts (paid "Featured" placement in search) stay off until tenants
# launch - selling visibility before there's an audience isn't fair.
# Flip BOOSTS_ENABLED=1 on launch day.
BOOSTS_ENABLED = env_bool("BOOSTS_ENABLED", "False")

# Property management with our licensed partner. OFF until the agreement
# is signed. While off: the management page and request form answer 404
# to the public (staff can preview them), the "Managed" badge never
# shows, and the site keeps saying we never collect rent or deposits.
# Before setting MANAGEMENT_ENABLED=1 on Render, fill in the partner's
# PPRA and Fidelity Fund certificate numbers and, once agreed, the fee.
MANAGEMENT_ENABLED = env_bool("MANAGEMENT_ENABLED", "False")
MANAGEMENT_PARTNER_NAME = os.environ.get("MANAGEMENT_PARTNER_NAME", "Kyalami Property Group").strip()
MANAGEMENT_PARTNER_PPRA_NUMBER = os.environ.get("MANAGEMENT_PARTNER_PPRA_NUMBER", "").strip()
MANAGEMENT_PARTNER_FFC_NUMBER = os.environ.get("MANAGEMENT_PARTNER_FFC_NUMBER", "").strip()
# Monthly fee per property, in Rand (whole number). Blank = the page says
# we confirm the price on the call, before anything is signed.
MANAGEMENT_MONTHLY_FEE = os.environ.get("MANAGEMENT_MONTHLY_FEE", "").strip()
# Inbox that gets an email for every new management request.
MANAGEMENT_LEADS_EMAIL = os.environ.get("MANAGEMENT_LEADS_EMAIL", "").strip() or COMPANY_EMAIL

# Online payments (Pro and Boosts) are off until this is set to 1 on
# Render. Having PayFast credentials isn't enough: until PayFast activates
# the merchant account, its checkout answers "This merchant account is
# currently not able to receive payments", so no buy button is shown and
# the checkout views refuse. Plans and Boosts stay visible meanwhile.
ONLINE_PAYMENTS_ENABLED = env_bool("ONLINE_PAYMENTS_ENABLED", "False")

# PayFast. Checkout is only offered once ONLINE_PAYMENTS_ENABLED is on and
# PAYFAST_MERCHANT_ID and PAYFAST_MERCHANT_KEY are set; PAYFAST_SANDBOX
# stays on until the live merchant account is verified. The passphrase must match the one set
# in the PayFast dashboard (Settings -> Developer settings) - it's
# required for subscriptions.
PAYFAST_MERCHANT_ID = os.environ.get("PAYFAST_MERCHANT_ID", "").strip()
PAYFAST_MERCHANT_KEY = os.environ.get("PAYFAST_MERCHANT_KEY", "").strip()
PAYFAST_PASSPHRASE = os.environ.get("PAYFAST_PASSPHRASE", "").strip()
PAYFAST_SANDBOX = env_bool("PAYFAST_SANDBOX", "True")
# Public base URL PayFast sends payment notifications to. Defaults to
# the canonical site; set to an ngrok/Render preview URL for testing.
PAYFAST_SITE_URL = os.environ.get("PAYFAST_SITE_URL", "https://www.rooms4you.co.za").rstrip("/")

# ----------------- Celery Defaults -----------------
# Broker URL for Celery (empty by default — Celery disabled until configured).
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "")

# Celery beat schedule dictionary placeholder. Populate in production
# settings or via an environment-specific settings module.
#
# NOTE: every scheduled task below ships with force=False (report-only,
# same convention as compute_scores/backfill_hits/flag_overdue_placement_fees) -
# a scheduled job that emails landlords, auto-hides listings, or changes
# a materialized score should be a conscious "yes, turn this on for
# real" decision in a production settings override, not something that
# starts happening silently the moment Celery beat is wired up.
CELERY_BEAT_SCHEDULE = {}

# Default periodic task: compute materialized room scores once per hour.
# Only add the schedule if Celery is installed and `crontab` is available.
try:
    from celery.schedules import crontab

    CELERY_BEAT_SCHEDULE.update({
        "compute-scores-hourly": {
            "task": "listings.tasks.compute_scores_task",
            "schedule": crontab(minute=0, hour="*/1"),
            "args": (False,),
        },
        # Once a day is enough - staleness is measured in days, not hours,
        # and this is the job that actually sends emails/push, so it
        # shouldn't run more often than the nudges it's gating on.
        "flag-stale-listings-daily": {
            "task": "listings.tasks.flag_stale_listings_task",
            "schedule": crontab(minute=0, hour=6),
            "args": (False,),
        },
        # Monday morning - matches how the digest itself is framed
        # ("your week on Rooms4You").
        "landlord-weekly-digest": {
            "task": "listings.tasks.send_landlord_digest_task",
            "schedule": crontab(minute=0, hour=8, day_of_week=1),
            "args": (False,),
        },
        "compute-response-stats-daily": {
            "task": "listings.tasks.compute_response_stats_task",
            "schedule": crontab(minute=30, hour=6),
            "args": (False,),
        },
        # Same window as the other landlord-facing nudges above - one
        # daily pass is enough for a one-time, few-days-after-signup email.
        "flag-landlords-without-listing-daily": {
            "task": "listings.tasks.flag_landlords_without_listing_task",
            "schedule": crontab(minute=15, hour=6),
            "args": (False,),
        },
    })
except Exception:
    # Celery not installed in this environment; leave schedule empty.
    pass
