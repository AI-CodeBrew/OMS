"""Automatic order check for the Shopify test / app-review stores
(services.SHOPIFY_ORDER_CHECK_STORES; user, 2026-12-12 - plan in
md-files/SHOPIFY_ORDER_SYNC_SAFETY_PLAN.md).

Why: Shopify's app review store lost #1131-#1144 - their webhooks never
created them in OMS and nothing ever looked again. Webhooks aren't
guaranteed, so every SHOPIFY_RECONCILE_INTERVAL_SECONDS this asks each of
those stores for the ids of its orders from the last
SHOPIFY_RECONCILE_LOOKBACK_HOURS, compares them with OMS, and brings in
only the ones OMS doesn't have (at most SHOPIFY_RECONCILE_MAX_PER_ROUND per
store per round).

Shopify edits (user, 2026-12-12: "changes in any order on shopify should
be changed in oms too for just those 3 stores"): each round also takes the
orders changed on Shopify since the last round and passes the ones OMS has
to upsert_order_from_shopify - the same path as an orders/updated webhook.
So the "Keep updating orders from Shopify" rules decide what changes
(services._shopify_resync_on - the store's switch must be on): only an
order not yet booked, only what changed on Shopify, never its status
otherwise, tags or OMS order number. With the switch off this pass is
skipped.

SHOPIFY_RECONCILE: off / dry_run (only logs what it would do) / on.
Every other store is never touched.

Database: one store at a time; no connection is held while waiting for
Shopify (the 2026-12-04 outage was pollers holding connections during API
calls) - each step takes one, uses it for milliseconds, and hands it back.

A plain daemon thread like integrations/shopify_webhook_check.py, started
from IntegrationsConfig.ready() when SHOPIFY_RECONCILE isn't off.
"""

import logging
import threading
import time
from dataclasses import dataclass
from datetime import timedelta

logger = logging.getLogger(__name__)

MODES = ("dry_run", "on")

_started = False
_lock = threading.Lock()
# (organization_id, shopify_order_id) that failed to come in (e.g. its
# #number is already used by another order) - reported once, then left out
# of later rounds until the server restarts, so the log isn't flooded.
_failed = set()
# organization_id -> from when the next round asks Shopify for changed
# orders. After a restart: SHOPIFY_RECONCILE_LOOKBACK_HOURS back. A round
# that fails (dead token) doesn't move it, so the next good one covers it.
_changes_since = {}
# Re-asks this much before the last round, so a change saved on Shopify
# right as the round ran isn't missed (taking it twice changes nothing).
CHANGES_MARGIN = timedelta(minutes=2)
MAX_CHANGES_PER_ROUND = 250


@dataclass
class Store:
    organization_id: object
    name: str
    shop_domain: str
    access_token: str
    shop_label: str


def _stores():
    """The connected order-check stores with order syncing on - read fresh
    each round, so a reconnect's new token is used at once."""
    from core.models import Organization

    from .models import ShopifyConnection
    from .services import SHOPIFY_ORDER_CHECK_STORES

    names = {
        org_id: name.strip()
        for org_id, name in Organization.objects.values_list("id", "name")
        if (name or "").strip() in SHOPIFY_ORDER_CHECK_STORES
    }
    return [
        Store(c.organization_id, names[c.organization_id], c.shop_domain, c.access_token,
              c.shop_name or c.shop_domain)
        for c in ShopifyConnection.all_objects.filter(
            organization_id__in=names, is_connected=True, auto_sync_orders=True
        ).order_by("shop_domain")
    ]


def _release():
    from django.db import connections

    connections.close_all()


def check_store(store, mode, *, now=None):
    """One store: brings in the orders OMS doesn't have, then takes the
    Shopify changes. Returns {"missing", "created", "failed", "skipped",
    "changed", "changes"} (order names; "changes": why that pass didn't run)."""
    from django.utils import timezone

    from .models import ShopifySyncJob

    now = now or timezone.now()
    result = {"missing": [], "created": [], "failed": [], "skipped": "", "changed": [], "changes": ""}

    # A manual sync is already bringing orders in - not two at once.
    busy = ShopifySyncJob.all_objects.filter(
        organization_id=store.organization_id, status__in=("pending", "running")
    ).exists()
    _release()
    if busy:
        result["skipped"] = "a sync is running"
        return result

    _bring_in_missing(store, mode, now, result)
    _take_shopify_changes(store, mode, now, result)
    return result


def _take_shopify_changes(store, mode, now, result):
    """The orders changed on Shopify since the last round that OMS has, each
    through upsert_order_from_shopify like an orders/updated webhook - the
    resync rules decide what (if anything) changes on it."""
    from django.conf import settings
    from django.utils.dateparse import parse_datetime

    from oms.models import Order

    from . import shopify_client
    from .services import _shopify_resync_on, upsert_order_from_shopify

    org = store.organization_id
    switch_on = _shopify_resync_on(org)
    _release()
    if not switch_on:
        result["changes"] = "switch off"
        return

    since = _changes_since.get(org) or now - timedelta(hours=settings.SHOPIFY_RECONCILE_LOOKBACK_HOURS)
    changed, capped = [], False
    for page in shopify_client.iter_updated_orders(
        store.shop_domain, store.access_token, settings.SHOPIFY_API_VERSION, updated_at_min=since.isoformat()
    ):
        changed.extend(page)
        if len(changed) >= MAX_CHANGES_PER_ROUND:
            changed, capped = changed[:MAX_CHANGES_PER_ROUND], True
            break
    # Next round asks from this one's start (a little before) - or, when
    # there were more than one round takes, from the last change taken.
    next_since = parse_datetime(changed[-1]["updated_at"]) if capped else now - CHANGES_MARGIN

    have = set()
    if changed:
        have = set(
            Order.all_objects.filter(
                organization_id=org, shopify_order_id__in=[o["id"] for o in changed]
            ).values_list("shopify_order_id", flat=True)
        )
        _release()
    # Ones OMS doesn't have are _bring_in_missing's; ones it just brought in
    # are as Shopify has them already.
    todo = [o for o in changed if o["id"] in have and (o.get("name") or "") not in result["created"]]
    names = [o.get("name") or str(o["id"]) for o in todo]

    if mode != "on":
        result["changed"] = names
        if todo:
            logger.warning(
                "shopify order check [dry run]: %s - %d orders changed on Shopify, would take: %s",
                store.name, len(todo), ", ".join(names),
            )
        _changes_since[org] = next_since
        return

    for payload, name in zip(todo, names):
        try:
            upsert_order_from_shopify(org, payload, shop_label=store.shop_label)
            result["changed"].append(name)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the rest
            logger.warning(
                "shopify order check: %s - could not take Shopify changes for %s: %s",
                store.name, name, str(exc).splitlines()[0][:200],
            )
        finally:
            _release()
    _changes_since[org] = next_since
    if result["changed"]:
        logger.info(
            "shopify order check: %s - took Shopify changes on %d orders (resync rules): %s",
            store.name, len(result["changed"]), ", ".join(result["changed"]),
        )


def _bring_in_missing(store, mode, now, result):
    """The orders from the last SHOPIFY_RECONCILE_LOOKBACK_HOURS that are on
    Shopify but not in OMS - brought in (or, dry run, only logged)."""
    from django.conf import settings

    from oms.models import Order

    from . import shopify_client
    from .services import upsert_order_from_shopify

    version = settings.SHOPIFY_API_VERSION
    org = store.organization_id

    since = now - timedelta(hours=settings.SHOPIFY_RECONCILE_LOOKBACK_HOURS)
    remote = []
    for page in shopify_client.iter_order_ids(
        store.shop_domain, store.access_token, version, created_at_min=since.isoformat()
    ):
        remote.extend(page)
    if not remote:
        return

    have = set(
        Order.all_objects.filter(organization_id=org, shopify_order_id__in=remote).values_list(
            "shopify_order_id", flat=True
        )
    )
    _release()
    # Oldest first (Shopify's order), less the ones that already failed.
    missing = [i for i in remote if i not in have and (org, i) not in _failed]
    if not missing:
        return
    batch = missing[: settings.SHOPIFY_RECONCILE_MAX_PER_ROUND]

    orders = []
    for start in range(0, len(batch), 250):
        orders.extend(
            shopify_client.fetch_orders_by_ids(store.shop_domain, store.access_token, version, batch[start : start + 250])
        )
    result["missing"] = [o.get("name") or str(o.get("id")) for o in orders]
    more = f" (+{len(missing) - len(batch)} more next round)" if len(missing) > len(batch) else ""

    if mode != "on":
        logger.warning(
            "shopify order check [dry run]: %s - %d missing in OMS, would bring in: %s%s",
            store.name, len(orders), ", ".join(result["missing"]), more,
        )
        return

    for payload in orders:
        name = payload.get("name") or str(payload.get("id"))
        try:
            # Checked again just before: a webhook may have brought it in
            # meanwhile - an order already in OMS is never touched here.
            if Order.all_objects.filter(organization_id=org, shopify_order_id=payload["id"]).exists():
                continue
            _order, created = upsert_order_from_shopify(org, payload, shop_label=store.shop_label)
            if created:
                result["created"].append(name)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the rest
            _failed.add((org, payload.get("id")))
            result["failed"].append(name)
            logger.warning(
                "shopify order check: %s - could not bring in %s: %s (not retried until restart)",
                store.name, name, str(exc).splitlines()[0][:200],
            )
        finally:
            _release()
    if result["created"]:
        logger.warning(
            "shopify order check: %s - brought in %d missing orders: %s%s",
            store.name, len(result["created"]), ", ".join(result["created"]), more,
        )
    return


def run_round(mode=None):
    """One round over every order-check store. Returns {store name: result}."""
    from django.conf import settings

    from . import shopify_client

    mode = mode or settings.SHOPIFY_RECONCILE
    results = {}
    stores = _stores()
    _release()
    for store in stores:
        try:
            results[store.name] = check_store(store, mode)
        except shopify_client.ShopifyAPIError as exc:
            # Mostly a dead connector token (401) - tried again next round.
            results[store.name] = {"error": str(exc)[:200]}
            logger.info("shopify order check: %s not reachable - %s", store.name, str(exc)[:160])
        except Exception as exc:  # noqa: BLE001 - one store must not stop the others
            results[store.name] = {"error": str(exc)[:200]}
            logger.exception("shopify order check failed for %s", store.name)
        finally:
            _release()
        time.sleep(0.5)  # Shopify allows ~2 calls a second
    return results


def start_background_check():
    """Idempotent - only the first call starts the thread."""
    global _started
    from django.conf import settings

    if settings.SHOPIFY_RECONCILE not in MODES:
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="shopify-order-check", daemon=True).start()
    logger.info(
        "shopify order check started (%s, every %ss)",
        settings.SHOPIFY_RECONCILE, settings.SHOPIFY_RECONCILE_INTERVAL_SECONDS,
    )


def _loop():
    from django.conf import settings
    from django.db import close_old_connections

    time.sleep(settings.SHOPIFY_RECONCILE_START_DELAY_SECONDS)
    while True:
        try:
            close_old_connections()
            run_round()
        except Exception:
            logger.exception("shopify order check round failed")
        finally:
            # Never hold a connection through the sleep (outage 2026-12-04).
            _release()
        time.sleep(settings.SHOPIFY_RECONCILE_INTERVAL_SECONDS)
