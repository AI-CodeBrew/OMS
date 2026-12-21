"""OMS renewing a store's 1-hour Shopify token by itself.

User, 2026-12-15: "the saamano token is 1 hour and we also have refresh
token of saamano too ... so why not to use the refresh token to get a new
access token when a new req happens" - then "build it but be careful when
our shopify connector app is approved we will start getting tokens from app
so no disturbance needed for that connector app".

Why: a store's own Shopify app made on or after 2026-12-01 (a Dev Dashboard
app - Saamano's) only gets expiring tokens: an access token for 1 hour and
a refresh token for 90 days. Each renewal gives a NEW access token AND a NEW
refresh token, and the old refresh token stops working - so the new pair
must be written down at once, and only one renewal may run at a time.

What is written down - ShopifyConnection.oms_token_renewal:

    {"client_id": "...",            # the store's own app
     "refresh_token": "shprt_...",
     "expires_at": "<iso>",         # the access token's
     "refresh_expires_at": "<iso>",
     "tokens": ["<sha256>", ...],   # the access tokens OMS issued, newest first
     "renewed_at": "<iso>", "error": "...", "error_at": "<iso>"}

The client secret is the connection's webhook_secret (a custom app's API
secret is both).

The FynkTech AI connector app is never disturbed:
- its stores have no oms_token_renewal, so nothing here applies to them;
- its own refresh_token / access_token_expires_at / refresh_token_expires_at
  columns on the same table are never read or written here (its renewer
  picks every row whose refresh_token isn't '' - OMS's stores keep '');
- a store counts as OMS's to renew only while its access_token is the one
  OMS itself put there last (tokens[0]). The moment anything else writes the
  token - the connector, a reconnect through the app, the Advanced connect
  form - OMS stops renewing that store, by itself, with nobody having to
  switch anything off.

How: every Shopify call goes through shopify_client._http, which asks
usable_token() first (a token about to run out is renewed before the call)
and after_unauthorized() on a 401 (renewed, or a newer one picked up, and
tried once more). Only a token OMS issued is ever swapped - a token being
tried out (the Advanced connect form checks a pasted one) goes through as
it is. A daemon thread (start_background_keepalive) renews any such store
whose refresh token has under 30 days left, so a store nobody pushes to for
months doesn't lose it.

Renewals run on their own thread (so their own database connection and
transaction): a renewal Shopify has already done must be saved even if the
request that set it off later rolls back - otherwise the store's only
working refresh token would be lost.
"""

import hashlib
import logging
import threading
import time
from datetime import timedelta

import requests

logger = logging.getLogger(__name__)

# Renew this long before the access token runs out.
RENEW_BEFORE = timedelta(minutes=5)
# After a failed renewal, wait this long before the next try.
RETRY_AFTER = timedelta(minutes=5)
# The keepalive renews a refresh token with less than this left.
KEEPALIVE_BEFORE = timedelta(days=30)
# How long a store's state is cached in this process: a renewing store
# briefly (another machine may renew it), every other store longer - its
# cached "not OMS's" just means its token goes through untouched.
_CACHE_RENEWING = timedelta(seconds=60)
_CACHE_OTHER = timedelta(minutes=5)
# Old tokens still accepted for swapping (rows read before a renewal).
_KEEP_TOKENS = 3

_cache = {}
_cache_lock = threading.Lock()
_renew_lock = threading.Lock()


def _now():
    from django.utils import timezone

    return timezone.now()


def _digest(token):
    return hashlib.sha256((token or "").encode()).hexdigest()


def _parse(value):
    from django.utils.dateparse import parse_datetime

    return parse_datetime(value) if value else None


def _state(access_token, renewal):
    """The store's renewal state, or None when OMS doesn't renew it: no
    renewal written down, or its token isn't the one OMS put there last."""
    renewal = renewal or {}
    tokens = renewal.get("tokens") or []
    if not (renewal.get("client_id") and renewal.get("refresh_token") and tokens):
        return None
    if tokens[0] != _digest(access_token):
        return None
    return {
        "token": access_token,
        "tokens": set(tokens),
        "expires_at": _parse(renewal.get("expires_at")),
        "error_at": _parse(renewal.get("error_at")),
    }


def _load(shop_domain, *, fresh=False):
    now = _now()
    with _cache_lock:
        hit = _cache.get(shop_domain)
    if hit and not fresh:
        loaded_at, state = hit
        if now - loaded_at < (_CACHE_RENEWING if state else _CACHE_OTHER):
            return state
    from .models import ShopifyConnection

    row = (
        ShopifyConnection.all_objects.filter(shop_domain=shop_domain)
        .values("access_token", "oms_token_renewal")
        .first()
    )
    state = _state(row["access_token"], row["oms_token_renewal"]) if row else None
    with _cache_lock:
        _cache[shop_domain] = (now, state)
    return state


def forget(shop_domain=None):
    """Drops the cached state (all stores when no shop is given)."""
    with _cache_lock:
        if shop_domain:
            _cache.pop(shop_domain, None)
        else:
            _cache.clear()


def usable_token(shop_domain, token):
    """The token to call Shopify with: `token` itself unless it's one OMS
    issued for a store it renews - then the current one, renewed first if it
    runs out within RENEW_BEFORE."""
    state = _load(shop_domain)
    if state is None or _digest(token) not in state["tokens"]:
        return token
    expires_at = state["expires_at"]
    if expires_at and expires_at > _now() + RENEW_BEFORE:
        return state["token"]
    return renew(shop_domain, used=token) or state["token"]


def after_unauthorized(shop_domain, token):
    """Shopify answered 401 to `token`: the token to try once more with, or
    None (not one OMS issued, or no new one could be had)."""
    state = _load(shop_domain, fresh=True)
    if state is None or _digest(token) not in state["tokens"]:
        return None
    if state["token"] != token:
        return state["token"]  # renewed meanwhile - a row read before that
    return renew(shop_domain, used=token, force=True)


def renew(shop_domain, *, used=None, force=False):
    """Renews the store's token on a thread of its own (see the module
    docstring) and returns the new access token - or the current one when
    another process already renewed it, or None when it can't be renewed."""
    result = {}

    def run():
        from django.db import connections

        try:
            result["token"] = _renew(shop_domain, used=used, force=force)
        except Exception:  # noqa: BLE001 - never breaks the Shopify call
            logger.exception("shopify token renewal failed for %s", shop_domain)
        finally:
            connections.close_all()

    with _renew_lock:
        worker = threading.Thread(target=run, name="shopify-token-renew", daemon=True)
        worker.start()
        worker.join(timeout=60)
    return result.get("token")


def _renew(shop_domain, *, used, force):
    from django.db import transaction

    from .models import ShopifyConnection

    with transaction.atomic():
        row = ShopifyConnection.all_objects.select_for_update().filter(shop_domain=shop_domain).first()
        state = _state(row.access_token, row.oms_token_renewal) if row else None
        if state is None:
            forget(shop_domain)
            return None
        now = _now()
        expires_at = state["expires_at"]
        still_good = expires_at and expires_at > now + timedelta(minutes=1)
        if used and used != row.access_token and still_good:
            forget(shop_domain)
            return row.access_token  # another request renewed it meanwhile
        if not force and expires_at and expires_at > now + RENEW_BEFORE:
            return row.access_token
        if state["error_at"] and state["error_at"] > now - RETRY_AFTER:
            return None  # failed a moment ago - not hammering Shopify

        renewal = dict(row.oms_token_renewal)
        try:
            resp = requests.post(
                f"https://{shop_domain}/admin/oauth/access_token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": renewal["client_id"],
                    "client_secret": row.webhook_secret,
                    "refresh_token": renewal["refresh_token"],
                },
                timeout=20,
            )
        except requests.RequestException as exc:
            resp, failure = None, f"no answer from Shopify ({type(exc).__name__})"
        if resp is not None and resp.ok:
            data = resp.json()
        else:
            if resp is not None:
                try:
                    code = (resp.json() or {}).get("error") or ""
                except ValueError:
                    code = ""
                failure = f"Shopify answered {resp.status_code} {code}".strip()
            renewal.update(error=failure, error_at=now.isoformat())
            ShopifyConnection.all_objects.filter(pk=row.pk).update(oms_token_renewal=renewal)
            forget(shop_domain)
            logger.warning("shopify token renewal for %s failed: %s", shop_domain, failure)
            return None

        token = data["access_token"]
        renewal.pop("error", None)
        renewal.pop("error_at", None)
        renewal.update(
            refresh_token=data.get("refresh_token") or renewal["refresh_token"],
            expires_at=(now + timedelta(seconds=int(data.get("expires_in") or 3600))).isoformat(),
            tokens=[_digest(token), *(renewal.get("tokens") or [])][:_KEEP_TOKENS],
            renewed_at=now.isoformat(),
        )
        if data.get("refresh_token_expires_in"):
            renewal["refresh_expires_at"] = (now + timedelta(seconds=int(data["refresh_token_expires_in"]))).isoformat()
        ShopifyConnection.all_objects.filter(pk=row.pk).update(access_token=token, oms_token_renewal=renewal)
    forget(shop_domain)
    logger.info("shopify token renewed for %s - good until %s", shop_domain, renewal["expires_at"])
    return token


# --- connecting a store's own app from the screen (user, 2026-12-21) -----------
# "i want the auto refresh token 1 hour one and a 90 days one ... so we can
# connect a store manually from UI": Integrations > Shopify > Advanced with a
# Client ID does what was done by hand for Saamano - the app's install token
# (shpat_) swapped once for a 1-hour access token + 90-day refresh token, then
# handed to OMS to renew (set_up below).

_TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
_OFFLINE_TOKEN = "urn:shopify:params:oauth:token-type:offline-access-token"


class TokenError(Exception):
    """Shopify didn't give the tokens - the message is for the screen and
    never holds a token or secret."""


def get_expiring_tokens(shop_domain, *, client_id, client_secret, access_token="", refresh_token=""):
    """A store's own app (Shopify Dev Dashboard): its 1-hour access token +
    90-day refresh token, newly issued by Shopify.

    - refresh_token given: renewed once now, so OMS starts from a pair whose
      expiry it knows (the given one is used up by this - Shopify replaces it).
    - else: Shopify's one-time token exchange of the app's install token
      (`access_token`, shpat_) - what was run for Saamano on 2026-12-15.

    Returns {access_token, refresh_token, expires_at, refresh_expires_at,
    scope}. Raises TokenError."""
    if refresh_token:
        data = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        }
    else:
        data = {
            "grant_type": _TOKEN_EXCHANGE,
            "client_id": client_id,
            "client_secret": client_secret,
            "subject_token": access_token,
            "subject_token_type": _OFFLINE_TOKEN,
            "requested_token_type": _OFFLINE_TOKEN,
            "expiring": "1",
        }
    try:
        resp = requests.post(f"https://{shop_domain}/admin/oauth/access_token", data=data, timeout=20)
    except requests.RequestException as exc:
        raise TokenError(f"No answer from Shopify ({type(exc).__name__}) - try again.") from None
    if not resp.ok:
        try:
            body = resp.json() or {}
        except ValueError:
            body = {}
        code = str(body.get("error") or "")
        if resp.status_code == 404:
            message = f"Shopify has no store at {shop_domain} - check the store URL (…myshopify.com)."
        elif code == "invalid_client":
            message = "Shopify didn't accept the Client ID / Client secret - both must be from this store's own app."
        elif refresh_token:
            message = (
                "Shopify didn't accept the refresh token - it may be used up already (every renewal gives a "
                "new one) or belong to another app."
            )
        else:
            message = (
                "Shopify didn't accept the access token for the swap - it must be this app's install token "
                "(shpat_…) for this store. A token from a 1-hour / 90-day pair needs its refresh token too."
            )
        detail = str(body.get("error_description") or code or "").strip()
        for secret in (client_secret, access_token, refresh_token):
            if secret:
                detail = detail.replace(secret, "***")
        raise TokenError(f"{message} (Shopify: {resp.status_code}{' ' + detail[:160] if detail else ''})")

    result = resp.json() or {}
    if not result.get("access_token") or not result.get("refresh_token"):
        raise TokenError(
            "Shopify gave no refresh token - this app's token never expires, so connect it without a Client ID."
        )
    now = _now()
    refresh_in = result.get("refresh_token_expires_in")
    return {
        "access_token": result["access_token"],
        "refresh_token": result["refresh_token"],
        "expires_at": now + timedelta(seconds=int(result.get("expires_in") or 3600)),
        "refresh_expires_at": now + timedelta(seconds=int(refresh_in)) if refresh_in else None,
        "scope": result.get("scope") or "",
    }


def connector_owns(connection):
    """True when the FynkTech AI connector looks after this store - its own
    refresh_token column (not in the model - live only; a local test DB has no
    such column) holds a token. OMS never renews those."""
    from django.db import connection as db

    with db.cursor() as cur:
        cur.execute(
            "select 1 from information_schema.columns where table_schema = 'integrations' "
            "and table_name = 'shopify_connections' and column_name = 'refresh_token'"
        )
        if not cur.fetchone():
            return False
        cur.execute(
            "select coalesce(refresh_token, '') from integrations.shopify_connections where id = %s", [connection.pk]
        )
        row = cur.fetchone()
        return bool(row and row[0])


def is_renewed_by_oms(connection):
    return _state(connection.access_token, connection.oms_token_renewal) is not None


def set_up(connection, *, client_id, access_token, refresh_token, expires_at, refresh_expires_at=None):
    """Hands a store's token to OMS to renew from now on (the
    shopify_token_renewal command): its current access token + refresh token
    from Shopify's token exchange, and its own app's client id."""
    from .models import ShopifyConnection

    renewal = {
        "client_id": client_id,
        "refresh_token": refresh_token,
        "expires_at": expires_at.isoformat(),
        "refresh_expires_at": refresh_expires_at.isoformat() if refresh_expires_at else None,
        "tokens": [_digest(access_token)],
        "renewed_at": _now().isoformat(),
    }
    ShopifyConnection.all_objects.filter(pk=connection.pk).update(access_token=access_token, oms_token_renewal=renewal)
    forget(connection.shop_domain)


def stop(connection):
    """OMS stops renewing this store (its refresh token is dropped)."""
    from .models import ShopifyConnection

    ShopifyConnection.all_objects.filter(pk=connection.pk).update(oms_token_renewal=None)
    forget(connection.shop_domain)


def status(connection):
    """What the command shows - never a token."""
    renewal = connection.oms_token_renewal or {}
    state = _state(connection.access_token, renewal)
    return {
        "renewed_by_oms": state is not None,
        "written_down": bool(renewal),
        "token_expires_at": renewal.get("expires_at"),
        "refresh_expires_at": renewal.get("refresh_expires_at"),
        "renewed_at": renewal.get("renewed_at"),
        "error": renewal.get("error"),
        "error_at": renewal.get("error_at"),
    }


# --- keepalive -----------------------------------------------------------------

_keepalive_started = False


def keep_refresh_tokens_alive():
    """One round: renews every store OMS renews whose refresh token has
    less than KEEPALIVE_BEFORE left (each renewal gives a fresh 90 days)."""
    from .models import ShopifyConnection

    now = _now()
    rows = ShopifyConnection.all_objects.filter(is_connected=True, oms_token_renewal__isnull=False).values_list(
        "shop_domain", "access_token", "oms_token_renewal"
    )
    for shop_domain, access_token, renewal in list(rows):
        if _state(access_token, renewal) is None:
            continue
        refresh_expires_at = _parse((renewal or {}).get("refresh_expires_at"))
        if refresh_expires_at is None or refresh_expires_at < now + KEEPALIVE_BEFORE:
            renew(shop_domain, used=access_token, force=True)


def start_background_keepalive():
    """Idempotent - only the first call starts the thread."""
    global _keepalive_started
    with _cache_lock:
        if _keepalive_started:
            return
        _keepalive_started = True
    threading.Thread(target=_keepalive_loop, name="shopify-token-keepalive", daemon=True).start()
    logger.info("shopify token keepalive started")


def _keepalive_loop():
    from django.conf import settings
    from django.db import close_old_connections, connections

    time.sleep(settings.SHOPIFY_TOKEN_KEEPALIVE_START_DELAY_SECONDS)
    while True:
        try:
            close_old_connections()
            keep_refresh_tokens_alive()
        except Exception:
            logger.exception("shopify token keepalive round failed")
        finally:
            # Hand the connection back before sleeping (outage 2026-12-04).
            connections.close_all()
        time.sleep(settings.SHOPIFY_TOKEN_KEEPALIVE_INTERVAL_SECONDS)
