import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from corsheaders.defaults import default_headers as default_cors_headers
from dotenv import load_dotenv

# backend/config/settings/base.py -> backend/
BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv(BASE_DIR / ".env.backend")


def env(key, default=None, required=False):
    value = os.environ.get(key, default)
    if required and not value:
        raise RuntimeError(f"{key} is not set (expected in backend/.env.backend)")
    return value


SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-insecure-secret-key-change-me")

INSTALLED_APPS = [
    # Must be first - Django Channels docs: this overrides `runserver` to
    # run through Daphne (ASGI) instead of Django's plain dev server, so
    # local dev speaks WebSocket the same way production does.
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "channels",
    "rest_framework",
    "corsheaders",
    "core",
    "oms",
    "wms",
    "finance",
    "integrations",
]

MIDDLEWARE = [
    # Must stay first (outermost): gives the request's DB connection back to
    # the pool from the thread that used it, even when Daphne kills the
    # request - see core/db_release.py (live pool leak 2026-12-09).
    "core.db_release.ReleaseDbConnectionMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    # TODO(re-enable): IP allowlist for /api/core/admin/*.
    # "core.middleware.AdminIPAllowlistMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Resolves organization_id/user_id/is_super_admin from the Supabase JWT
    # for every request; must run before any view or DRF permission check.
    "core.middleware.TenantMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
# Only used by gunicorn/manage.py's WSGI path; the real request path in
# production is config.asgi (Daphne, see backend/fly.toml) so WebSocket
# connections have somewhere to go.
ASGI_APPLICATION = "config.asgi.application"


# --- Database ---------------------------------------------------------------
# DATABASE_URL must be Supabase's *pooler* connection string (session or
# transaction mode). Supabase's direct-connection host is IPv6-only; on a
# network without IPv6 egress it fails DNS/connect entirely.
_db_url = env("DATABASE_URL", required=True)
_db = urlparse(_db_url)

# Longest any single query may run before Postgres cancels it (core/
# db_backend - after the 2026-12-04 outage, where hung queries held every
# pool connection). 0 = no limit. Never on the transaction pooler (6543):
# a session SET there would stick to a shared server connection, and it's
# the port the `fly ssh` shell uses for migrations, which may run long.
DB_STATEMENT_TIMEOUT_MS = 0 if _db.port == 6543 else int(env("DB_STATEMENT_TIMEOUT_MS", default="30000"))

DATABASES = {
    "default": {
        # Django's PostgreSQL backend + the time limit above.
        "ENGINE": "core.db_backend",
        "STATEMENT_TIMEOUT_MS": DB_STATEMENT_TIMEOUT_MS,
        "NAME": _db.path.lstrip("/"),
        # urlparse does NOT percent-decode credentials - a password with
        # special characters (@, !, etc.) will silently fail auth without
        # this unquote().
        "USER": unquote(_db.username or ""),
        "PASSWORD": unquote(_db.password or ""),
        "HOST": _db.hostname,
        "PORT": _db.port or 5432,
        # Without this, a DNS/network blip while connecting to Supabase's
        # pooler hangs indefinitely instead of raising - which is fatal for
        # the background Shopify sync thread specifically: a hung connect()
        # call inside job.save() never raises an exception for the thread's
        # own try/except to catch, so it just silently stops making
        # progress instead of failing loudly. A short timeout turns that
        # into a real, catchable OperationalError instead.
        "OPTIONS": {
            "connect_timeout": 10,
            # psycopg3 prepares statements automatically after a few
            # executions. Supabase's pooler in transaction mode hands each
            # transaction a different backend, so a statement prepared on
            # one is missing on the next and the query fails. None turns
            # preparation off entirely.
            "prepare_threshold": None,
            # The actual fix for the per-request connect cost. CONN_MAX_AGE
            # keeps one connection per *thread*, which does nothing under
            # Daphne because each request is served on a different thread -
            # measured: every request re-paid the full ~1.18s TLS+auth to
            # ap-south-1 even with CONN_MAX_AGE=60. This pool is shared by
            # every thread in the process, so that cost is paid min_size
            # times at startup and then amortised away.
            "pool": {
                "min_size": 2,
                "max_size": 10,
                # Fail fast rather than queue forever if the pool is
                # drained - matches connect_timeout's intent above.
                "timeout": 10,
            },
        },
        # Must be 0: Django refuses to start if CONN_MAX_AGE is set
        # alongside OPTIONS["pool"], and with a pool it would be
        # meaningless anyway - the pool owns connection lifetime now.
        #
        # History worth keeping: this was 0 originally because the session
        # pooler (port 5432) caps at 15 connections and Daphne's threads
        # each held one open, overflowing it with EMAXCONNSESSION and
        # 500'ing /orders and /dashboard. It was then briefly 60 on the
        # transaction pooler, which turned out to change nothing measurable
        # for the reason described in OPTIONS["pool"] above.
        "CONN_MAX_AGE": 0,
        # Required with CONN_MAX_AGE > 0: the pooler can drop an idle
        # connection between requests, and without this Django hands the
        # dead socket to the next request as a hard 500 instead of quietly
        # reopening it.
        "CONN_HEALTH_CHECKS": True,
        # Transaction mode gives each transaction a different server
        # connection, so a server-side cursor opened by one statement is
        # gone by the next. Django uses them for .iterator(); this makes it
        # stream rows client-side instead.
        "DISABLE_SERVER_SIDE_CURSORS": True,
    }
}


# --- Supabase -----------------------------------------------------------
SUPABASE_URL = env("SUPABASE_URL", required=True)
SUPABASE_ANON_KEY = env("SUPABASE_ANON_KEY")
SUPABASE_SERVICE_ROLE_KEY = env("SUPABASE_SERVICE_ROLE_KEY", required=True)
SUPABASE_JWT_SECRET = env("SUPABASE_JWT_SECRET", required=True)

# Absolute session lifetime from sign-in (core/session_policy.py) - token
# refreshes, reloads and store switches don't extend it. The frontend's
# SESSION_MAX_AGE_HOURS (lib/sessionClock.js) must match.
SESSION_MAX_AGE_SECONDS = int(float(env("SESSION_MAX_AGE_HOURS", default="12")) * 3600)
# Refuse tokens of sessions that were logged out (row gone from Supabase's
# auth.sessions) instead of honouring them until they expire.
SESSION_CHECK_REVOKED = env("SESSION_CHECK_REVOKED", default="true").lower() == "true"

# Where generated load sheets / airway bills are kept (oms/storage.py) - a
# Bunny.net Storage zone. ACCESS_KEY is the zone's own password (Storage
# Zone > FTP & API Access), not the account API key. REGION is the zone's
# primary region prefix ("sg", "ny", "uk", ...), blank for Falkenstein.
# Without a zone + key, or with PRINT_BATCH_STORAGE=filesystem, they go to
# local disk instead (not persistent on Fly).
PRINT_BATCH_STORAGE = env("PRINT_BATCH_STORAGE", default="bunny")
BUNNY_STORAGE_ZONE = env("BUNNY_STORAGE_ZONE", default="")
BUNNY_STORAGE_ACCESS_KEY = env("BUNNY_STORAGE_ACCESS_KEY", default="")
BUNNY_STORAGE_REGION = env("BUNNY_STORAGE_REGION", default="")


# --- Redis / Realtime -------------------------------------------------------
# Backs two things: the order-counts cache (core/redis_client.py) and the
# WebSocket push that tells an open Orders page a new order arrived
# (core/realtime.py, core/consumers.py). Any standard redis:// URL works -
# the oms-redis Fly app (backend/deploy/redis/fly.toml), Upstash, or a
# local redis-server. Left blank (local development, by choice), there is
# no Redis at all: the cache is skipped (core/redis_client._NoRedis) and the
# WebSocket push runs in this one process's memory.
REDIS_URL = env("REDIS_URL", default="")

if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [
                    {
                        "address": REDIS_URL,
                        # Fail fast if Redis is unreachable.
                        "socket_connect_timeout": 2,
                        # Must be None, not omitted. redis-py 8 defaults
                        # socket_timeout to 5s, which races channels_redis
                        # BZPOPMIN (also 5s) and drops every idle Orders socket.
                        "socket_timeout": None,
                    }
                ]
            },
        }
    }
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    # Reads identity already parsed by TenantMiddleware - never re-decodes
    # the JWT.
    "DEFAULT_AUTHENTICATION_CLASSES": ["core.authentication.SupabaseJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
}

_cors_origins = env("CORS_ORIGINS", default="http://localhost:3001")
CORS_ALLOWED_ORIGINS = [o.strip() for o in _cors_origins.split(",") if o.strip()]
# x-scan-session: a paired phone's scanner token (core/scan_sessions.py).
CORS_ALLOW_HEADERS = (
    *default_cors_headers,
    "x-act-as-organization",
    "x-dispatch-hub",
    "x-org-all-stores",
    "x-scan-session",
)
# Print-by-courier names a courier that failed; the browser hides any
# response header not listed here.
CORS_EXPOSE_HEADERS = ["X-Print-Failed"]


# --- Integrations ---------------------------------------------------------
SHOPIFY_API_VERSION = env("SHOPIFY_API_VERSION", default="2024-10")

# Smartlane's consignment API root, per their API Documentation page. Kept
# in settings rather than hardcoded because they have more than one live
# deployment on this domain (v2 and gcp both answer, with separate token
# stores) - pointing at the wrong one rejects a perfectly good API key with
# a bare 401, which is exactly what happened here.
# The production root, confirmed working against a live token. Smartlane's
# own documentation (both the PDF and the portal page) gives .dev hosts -
# gcp.smartlane.dev and v2.smartlane.dev - which are their development
# deployments and reject production tokens with a bare 401.
SMARTLANE_API_BASE_URL = env(
    "SMARTLANE_API_BASE_URL", default="https://smartapi.pk/api/production/consignment"
)

# Smartlane's *Business* API - a completely separate product from the
# consignment API above. There, each org brings its own bearer key; here
# the OMS itself is the onboarded business and each org is a "store"
# underneath it, with HMAC-signed requests. The two run side by side (see
# integrations/smartlane_business_client.py). This default is Smartlane's
# TEST environment, which is the only one they have given us - they issue
# production credentials only after verifying the integration works here.
SMARTLANE_BUSINESS_API_BASE_URL = env(
    "SMARTLANE_BUSINESS_API_BASE_URL", default="https://smartapi.pk/business"
)
# Must be a publicly reachable URL for Shopify's webhook deliveries to
# actually arrive - on localhost, webhook registration succeeds but
# delivery never will until this is tunneled (ngrok etc.) or deployed.
PUBLIC_BACKEND_URL = env("PUBLIC_BACKEND_URL", default="http://localhost:8000")

# Starts integrations.poller's background thread (see IntegrationsConfig.ready)
# so Smartlane statuses update on their own instead of only on a manual Sync
# click. Off by default so it never fires during local manage.py commands/tests -
# only fly.toml's [env] turns it on, for the real deployed server.
SMARTLANE_AUTO_POLL = env("SMARTLANE_AUTO_POLL", default="false").lower() == "true"
SMARTLANE_AUTO_POLL_INTERVAL_SECONDS = int(env("SMARTLANE_AUTO_POLL_INTERVAL_SECONDS", default="900"))

# BarqRaftar's own consignment API - a direct integration, separate from
# (and unrelated to) Smartlane's own routing of some parcels to a courier
# it also happens to call "BarqRaftar" (see integrations/smartlane_client.py's
# SUPPORTED_COURIERS). Per their Postman collection.
BARQRAFTAR_API_BASE_URL = env("BARQRAFTAR_API_BASE_URL", default="https://barqraftar.pk/api/v1")
# Same reasoning/convention as SMARTLANE_AUTO_POLL just above - off by
# default so it never fires during local manage.py commands/tests.
BARQRAFTAR_AUTO_POLL = env("BARQRAFTAR_AUTO_POLL", default="false").lower() == "true"
BARQRAFTAR_AUTO_POLL_INTERVAL_SECONDS = int(env("BARQRAFTAR_AUTO_POLL_INTERVAL_SECONDS", default="900"))
# How many days back each BarqRaftar sync reads BarqRaftar's own order list
# to adopt bookings made on its portal, outside OMS, by reference (see
# barqraftar/services.adopt_portal_bookings - orders that already carry a
# tracking number are looked up by it directly, no window involved). The
# poller's first cycle after a (re)start reads the longer BACKFILL window
# once, so older orders get picked up too. 0 turns adoption off entirely.
BARQRAFTAR_ADOPT_LOOKBACK_DAYS = int(env("BARQRAFTAR_ADOPT_LOOKBACK_DAYS", default="3"))
BARQRAFTAR_ADOPT_BACKFILL_DAYS = int(env("BARQRAFTAR_ADOPT_BACKFILL_DAYS", default="90"))

# PostEx's Merchant (COD) API - its own direct integration
# (integrations/postex/), unrelated to Smartlane or BarqRaftar. Its poller
# backs up PostEx's status webhook (configured on PostEx's own portal). Same
# off-by-default convention as the pollers above.
POSTEX_API_BASE_URL = env(
    "POSTEX_API_BASE_URL", default="https://api.postex.pk/services/integration/api/order"
)
POSTEX_AUTO_POLL = env("POSTEX_AUTO_POLL", default="false").lower() == "true"
POSTEX_AUTO_POLL_INTERVAL_SECONDS = int(env("POSTEX_AUTO_POLL_INTERVAL_SECONDS", default="900"))
# Same as BARQRAFTAR_ADOPT_* above, for PostEx (postex/services.
# adopt_portal_bookings). PostEx's list is read a week per call, so the
# 90-day backfill is ~13 calls, once per restart.
POSTEX_ADOPT_LOOKBACK_DAYS = int(env("POSTEX_ADOPT_LOOKBACK_DAYS", default="3"))
POSTEX_ADOPT_BACKFILL_DAYS = int(env("POSTEX_ADOPT_BACKFILL_DAYS", default="90"))

# Leopards Courier's Merchant API v2 - its own direct integration
# (integrations/leopards/), unrelated to Smartlane's routing of some parcels
# to a carrier it calls "leopards". Production by default; point it at
# https://merchantapistaging.leopardscourier.com/api to test with staging
# credentials. Its poller backs up Leopards' Push API status webhook. Same
# off-by-default convention as the pollers above.
LEOPARDS_API_BASE_URL = env(
    "LEOPARDS_API_BASE_URL", default="https://merchantapi.leopardscourier.com/api"
)
LEOPARDS_AUTO_POLL = env("LEOPARDS_AUTO_POLL", default="false").lower() == "true"
LEOPARDS_AUTO_POLL_INTERVAL_SECONDS = int(env("LEOPARDS_AUTO_POLL_INTERVAL_SECONDS", default="900"))

# Auto Shipper Advice (oms.auto_advice, user 2026-11-26) - every order a
# courier opens for advice, in a store (or the Dispatch Hub) whose switch is
# on, gets "Reattempt" by itself. "dry_run" (default): only logs what it
# would send; "live": sends; "off": the background check doesn't run.
AUTO_SHIPPER_ADVICE_MODE = env("AUTO_SHIPPER_ADVICE_MODE", default="dry_run").strip().lower()
AUTO_SHIPPER_ADVICE_INTERVAL_SECONDS = int(env("AUTO_SHIPPER_ADVICE_INTERVAL_SECONDS", default="300"))
# OMS's own order webhooks on the "Keep updating orders from Shopify" stores
# (integrations/shopify_webhook_check.py). On wherever the courier pollers
# are (the real server) unless set; off locally.
SHOPIFY_WEBHOOK_CHECK = (
    env("SHOPIFY_WEBHOOK_CHECK", default="true" if SMARTLANE_AUTO_POLL else "false").lower() == "true"
)
SHOPIFY_WEBHOOK_CHECK_INTERVAL_SECONDS = int(env("SHOPIFY_WEBHOOK_CHECK_INTERVAL_SECONDS", default="300"))
# Keeps the refresh token alive on the stores whose 1-hour token OMS renews
# itself (integrations/shopify_token.py) - renews one with under 30 days
# left. On wherever the courier pollers are (the real server) unless set;
# off locally. Renewing when a call needs it works either way.
SHOPIFY_TOKEN_KEEPALIVE = (
    env("SHOPIFY_TOKEN_KEEPALIVE", default="true" if SMARTLANE_AUTO_POLL else "false").lower() == "true"
)
SHOPIFY_TOKEN_KEEPALIVE_INTERVAL_SECONDS = int(env("SHOPIFY_TOKEN_KEEPALIVE_INTERVAL_SECONDS", default="43200"))
SHOPIFY_TOKEN_KEEPALIVE_START_DELAY_SECONDS = int(env("SHOPIFY_TOKEN_KEEPALIVE_START_DELAY_SECONDS", default="300"))
# Order-sync safety for the Shopify test / app-review stores only
# (services.SHOPIFY_ORDER_CHECK_STORES - md-files/SHOPIFY_ORDER_SYNC_SAFETY_PLAN.md).
# "Sync New Orders" there looks this far back before its bookmark and
# fetches only the orders OMS doesn't have.
SHOPIFY_SYNC_OVERLAP_HOURS = int(env("SHOPIFY_SYNC_OVERLAP_HOURS", default="72"))
# The automatic order check (integrations/shopify_reconcile.py) on those
# stores: off / dry_run (only logs what it would create) / on.
SHOPIFY_RECONCILE = env("SHOPIFY_RECONCILE", default="off").strip().lower()
SHOPIFY_RECONCILE_INTERVAL_SECONDS = int(env("SHOPIFY_RECONCILE_INTERVAL_SECONDS", default="300"))
SHOPIFY_RECONCILE_LOOKBACK_HOURS = int(env("SHOPIFY_RECONCILE_LOOKBACK_HOURS", default="72"))
SHOPIFY_RECONCILE_MAX_PER_ROUND = int(env("SHOPIFY_RECONCILE_MAX_PER_ROUND", default="100"))
# First round this long after the server starts - the courier pollers all
# start at boot (outage note 2026-12-04).
SHOPIFY_RECONCILE_START_DELAY_SECONDS = int(env("SHOPIFY_RECONCILE_START_DELAY_SECONDS", default="180"))
# Logs the database pool (core/pool_monitor.py): once a minute how many of
# its connections are in use and how many requests waited or timed out, and
# a warning within seconds when it's full - so if it fills up again the log
# shows it (outage 2026-12-04). On where fly.toml sets it, off locally.
DB_POOL_MONITOR = env("DB_POOL_MONITOR", default="false").lower() == "true"
DB_POOL_MONITOR_INTERVAL_SECONDS = int(env("DB_POOL_MONITOR_INTERVAL_SECONDS", default="60"))
# The monitor rebuilds a stuck pool by itself (core/pool_monitor.py,
# live outage 2026-12-09): at once when connections were lost, or after
# this many seconds full with requests waiting.
DB_POOL_SELF_HEAL = env("DB_POOL_SELF_HEAL", default="true").lower() == "true"
DB_POOL_STUCK_SECONDS = int(env("DB_POOL_STUCK_SECONDS", default="120"))
# The read-only live data API's key (oms/export_api.py) - sent as the
# X-API-Key header. Empty = the API is switched off. Set as a Fly secret.
EXPORT_API_KEY = env("EXPORT_API_KEY", default="")
# createShipper (a store's OMS Courier request, on approval) wants a bank id
# from getBankList. FynkTech's account is the one paid, so any valid id does -
# the one the Postman collection used is the default.
LEOPARDS_DEFAULT_BANK_ID = int(env("LEOPARDS_DEFAULT_BANK_ID", default="1"))

# Comma-separated client IPs allowed to hit /api/core/admin/*
ADMIN_IP_ALLOWLIST = env(
    "ADMIN_IP_ALLOWLIST",
    default="127.0.0.1,::1",
)


# --- Logging --------------------------------------------------------------
# Everything goes to stdout, which is what Fly (and `docker logs`, and
# runserver) captures. LOG_LEVEL=DEBUG turns on full request/response
# bodies in the Smartlane client without changing anything else.
LOG_LEVEL = env("LOG_LEVEL", default="INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)-8s %(name)s | %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "standard",
        },
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        # Unhandled exceptions in views. Django only writes these out when a
        # handler is attached - without this block a 500 in production left
        # no trace at all, which is exactly what happened with the bulk
        # action failures.
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        # Our own code, named per app so the integrations can be turned up
        # to DEBUG without drowning in noise from everything else.
        "oms": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "integrations": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "wms": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "core": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}
