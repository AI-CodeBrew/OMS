"""The Orders page's "Push to Shopify" list - OMS edits and cancels that
haven't reached Shopify yet, pushed only when someone ticks and confirms them.

User, 2026-12-15: "the behaviour should be same as inventory push to shopify
should show any pending changes like in inventory and when clicked push it
should push so any change that we dont want to push can be selected and
skipped". Decisions the same day: edits and cancels WAIT here (nothing goes by
itself); an unticked line stays in the list for later; status pushes
(fulfillment + tracking, tags, undone bookings) stay automatic
(services.sync_order_to_shopify).

What waits is written on the order, in Order.shopify_synced["pending_push"]:

    {"rev": 7,                                   # goes up with every change
     "fields": {"customer_name": 5, "city": 7},  # field -> rev it last changed at
     "items": 6, "paid": 6, "cancel": 7,         # products / mark paid / cancel
     "open": true, "error": "...", "error_at": "..."}

A line is one of those keys ("customer_name", ..., "items", "paid", "cancel").
The list hands each line's rev out, and a push sends only lines whose rev is
still the one the list showed - a line changed meanwhile is refused as
"changed since the list was loaded", like the inventory push's expected
values. A pushed line is crossed off; the rest stay.

Edits made after edit pushes went live (EDIT_PUSH_LIVE_SINCE, Fly v205) but
before this list existed have no pending_push yet: they are read from the
activity log (the Edit requests) and from the OMS cancels since then, as
rev 0 lines, and written down the first time the list or a push touches them.

The list reads each order from Shopify (one call per 20 orders) to show
"Shopify -> OMS" and to drop lines Shopify already has (cancelled there,
paid there, same address...). Without Shopify (token refused) it shows OMS's
side only, like the inventory list.
"""

import json
import logging
from datetime import datetime
from datetime import timezone as datetime_timezone

from django.conf import settings
from django.db import transaction
from django.db.models.expressions import RawSQL
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from oms.models import Order, OrderItem

from . import services, shopify_client
from .models import ShopifyConnection

logger = logging.getLogger(__name__)

PENDING_KEY = "pending_push"
EDIT_FIELDS = services._PUSH_ADDRESS_FIELDS | {"customer_email"}
LINE_ORDER = (
    "customer_name", "customer_phone", "address_line1", "address_line2", "city", "postal_code", "country",
    "customer_email", "items", "paid", "cancel",
)
LABELS = {
    "customer_name": "Name",
    "customer_phone": "Phone",
    "address_line1": "Address",
    "address_line2": "Address line 2",
    "city": "City",
    "postal_code": "Postal code",
    "country": "Country",
    "customer_email": "Email",
    "items": "Products",
    "paid": "Mark as paid",
    "cancel": "Cancel the order",
}
# Shopify's shipping-address field for each OMS field (customer_email is the
# order's email, not the address's).
_SHOPIFY_FIELD = {
    "customer_name": "name",
    "customer_phone": "phone",
    "address_line1": "address1",
    "address_line2": "address2",
    "city": "city",
    "postal_code": "zip",
    "country": "countryCodeV2",
}
EDIT_PUSH_LIVE_SINCE = datetime(2026, 12, 14, 13, 37, tzinfo=datetime_timezone.utc)
_PAYMENT_KEYS = {"amount_paid", "payment_status", "payment_gateway"}
MAX_LISTED = 200
MAX_PER_PUSH = 5


# --- writing down -------------------------------------------------------------

def _lines(pending):
    """{line: rev} of a pending_push record."""
    lines = dict((pending or {}).get("fields") or {})
    for key in ("items", "paid", "cancel"):
        if (pending or {}).get(key):
            lines[key] = pending[key]
    return lines


def _record(lines, *, rev, base=None):
    """A pending_push record holding `lines` ({line: rev})."""
    record = {k: v for k, v in (base or {}).items() if k in ("error", "error_at")}
    record["rev"] = rev
    record["fields"] = {k: v for k, v in lines.items() if k in EDIT_FIELDS}
    for key in ("items", "paid", "cancel"):
        if key in lines:
            record[key] = lines[key]
    record["open"] = bool(lines)
    if not lines:
        record.pop("error", None)
        record.pop("error_at", None)
    return record


def _save(order_id, record):
    Order.all_objects.filter(pk=order_id).update(shopify_synced=RawSQL(
        "coalesce(shopify_synced, '{}'::jsonb) || jsonb_build_object(%s, %s::jsonb)",
        [PENDING_KEY, json.dumps(record)],
    ))


def _change(order, change, *, error=None):
    """Runs change(lines, rev) -> lines on the order's record, locked. An
    order with nothing written down yet starts from its activity-log lines
    (_legacy_lines), so those aren't lost. `error`: the last push's refusal
    to keep ("" clears it)."""
    with transaction.atomic():
        row = Order.all_objects.select_for_update().only("id", "organization_id", "shopify_synced").get(pk=order.pk)
        synced = row.shopify_synced or {}
        if PENDING_KEY in synced:
            pending = synced[PENDING_KEY] or {}
            lines = _lines(pending)
        else:
            pending = {}
            lines = _legacy_lines(row.organization_id, [row.pk]).get(str(row.pk), {})
        rev = int(pending.get("rev") or 0) + 1
        record = _record(change(lines, rev), rev=rev, base=pending)
        if error:
            record["error"] = error[:300]
            record["error_at"] = timezone.now().isoformat()
        elif error == "":
            record.pop("error", None)
            record.pop("error_at", None)
        _save(order.pk, record)
    synced = dict(order.shopify_synced or {})
    synced[PENDING_KEY] = record
    order.shopify_synced = synced
    return record


def note_oms_edit(order, *, fields=(), items_changed=False, became_paid=False):
    """oms.services.update_order_detail, after an Edit: the parts Shopify
    should get go into the list. Nothing is sent from here."""
    fields = set(fields) & EDIT_FIELDS
    if not order.shopify_order_id or getattr(order, "shopify_push_off", False):
        return
    if not (fields or items_changed or became_paid):
        return

    def add(lines, rev):
        lines.update({f: rev for f in fields})
        if items_changed:
            lines["items"] = rev
        if became_paid:
            lines["paid"] = rev
        return lines

    _change(order, add)


def note_oms_status(order, from_status, to_status):
    """oms.services._apply_transition: cancelled in OMS -> "Cancel the order"
    goes into the list; taken out of Cancelled (Revert) -> it leaves it."""
    if not order.shopify_order_id or getattr(order, "shopify_push_off", False):
        return
    if to_status == "cancelled":
        _change(order, lambda lines, rev: {**lines, "cancel": rev})
    elif from_status == "cancelled":
        _change(order, lambda lines, rev: {k: v for k, v in lines.items() if k != "cancel"})


# --- edits from before the list (activity log) ---------------------------------

def _legacy_lines(organization_id, order_ids=None):
    """{order id (str): {line: 0}} - edits and cancels from EDIT_PUSH_LIVE_SINCE
    on orders with nothing written down yet. An edit the push marker is
    already past (Shopify got it) is left out."""
    from core.models import OrganizationAuditLog
    from oms.models import OrderStatusEvent

    edits = {}
    lines = OrganizationAuditLog.all_objects.filter(
        organization_id=organization_id,
        action="request.order-detail",
        request_method__in=("PATCH", "PUT"),
        entity_type="order",
        created_at__gte=EDIT_PUSH_LIVE_SINCE,
        status_code__lt=400,
    )
    if order_ids is not None:
        lines = lines.filter(entity_id__in=[str(i) for i in order_ids])
    for order_id, at, metadata in lines.values_list("entity_id", "created_at", "metadata"):
        body = (metadata or {}).get("body") or {}
        keys = set(body.get("keys") or []) if body.get("_truncated") else set(body)
        found = keys & EDIT_FIELDS
        if "items" in keys:
            found.add("items")
        if keys & _PAYMENT_KEYS:
            found.add("paid")
        if found:
            edit = edits.setdefault(order_id, {"lines": set(), "at": at})
            edit["lines"] |= found
            edit["at"] = max(edit["at"], at)

    cancels = OrderStatusEvent.all_objects.filter(
        organization_id=organization_id, to_status="cancelled", created_at__gte=EDIT_PUSH_LIVE_SINCE
    )
    if order_ids is not None:
        cancels = cancels.filter(order_id__in=list(order_ids))
    cancelled = {str(i) for i in cancels.values_list("order_id", flat=True)}

    wanted = set(edits) | cancelled
    if not wanted:
        return {}
    out = {}
    orders = Order.all_objects.filter(
        organization_id=organization_id, id__in=list(wanted), shopify_order_id__isnull=False, shopify_push_off=False
    ).only("id", "status", "shopify_synced")
    for order in orders:
        synced = order.shopify_synced or {}
        if PENDING_KEY in synced:
            continue
        key = str(order.id)
        found = {}
        edit = edits.get(key)
        upto = parse_datetime(synced.get("oms_push_upto") or "")
        if edit and not (upto and upto >= edit["at"]):
            found.update({line: 0 for line in edit["lines"]})
        if key in cancelled and order.status == "cancelled":
            found["cancel"] = 0
        if found:
            out[key] = found
    return out


# --- the list -------------------------------------------------------------------

def _connection(organization_id):
    return ShopifyConnection.all_objects.filter(organization_id=organization_id, is_connected=True).first()


def _pending_orders(organization_id):
    """[(order, {line: rev})] - everything waiting, newest order first. Only
    orders placed in the last 60 days (services.in_shopify_window) - Shopify
    won't open older ones; theirs stay written down, just not listed."""
    legacy = _legacy_lines(organization_id)
    orders = Order.all_objects.filter(
        organization_id=organization_id, shopify_order_id__isnull=False, shopify_push_off=False
    ).filter(**{f"shopify_synced__{PENDING_KEY}__open": True}).filter(services.in_shopify_window())
    found = [(o, _lines((o.shopify_synced or {}).get(PENDING_KEY))) for o in orders]
    if legacy:
        found += [
            (o, legacy[str(o.id)])
            for o in Order.all_objects.filter(id__in=list(legacy)).filter(services.in_shopify_window())
        ]
    found = [(o, lines) for o, lines in found if lines]
    found.sort(key=lambda pair: pair[0].created_at, reverse=True)
    return found


def pending_count(organization_id):
    """How many orders wait in the list - the button's number."""
    return len(_pending_orders(organization_id))


def _items_text(rows):
    return ", ".join(f"{name} ×{qty}" for name, qty in rows) or "(none)"


def _oms_items(order):
    return list(OrderItem.all_objects.filter(order_id=order.id).order_by("created_at", "id"))


def _shopify_lines(node):
    lines = []
    for ln in ((node.get("lineItems") or {}).get("nodes") or []):
        quantity = int(ln.get("currentQuantity") if ln.get("currentQuantity") is not None else ln.get("quantity") or 0)
        if quantity > 0:
            lines.append({**ln, "quantity": quantity})
    return lines


def _norm(value):
    return " ".join(str(value or "").split()).casefold()


def _oms_country_code(order):
    country = (order.country or "").strip()
    return services._COUNTRY_CODES.get(country.lower()) or (country.upper() if len(country) == 2 else "")


def _shopify_field(node, field):
    if field == "customer_email":
        return node.get("email") or ""
    address = node.get("shippingAddress") or {}
    if field == "customer_name":
        return " ".join(p for p in ((address.get("firstName") or "").strip(), (address.get("lastName") or "").strip()) if p)
    return address.get(_SHOPIFY_FIELD[field]) or ""


def _describe(order, line, node, items):
    """(oms text, shopify text or None, already on Shopify?) for one line."""
    cancelled_there = bool(node and node.get("cancelledAt"))
    if line == "cancel":
        oms = f"Cancelled in OMS{': ' + order.cancel_reason if order.cancel_reason else ''}"
        if order.status != "cancelled":
            return oms, None, True
        if node is None:
            return oms, None, False
        return oms, ("Cancelled" if cancelled_there else "Not cancelled"), cancelled_there
    if line == "paid":
        oms = f"Paid in OMS (Rs {order.amount_paid})" if order.is_fully_prepaid else "No longer paid in OMS"
        if not order.is_fully_prepaid:
            return oms, None, True
        if node is None:
            return oms, None, False
        status = (node.get("displayFinancialStatus") or "").replace("_", " ").capitalize()
        return oms, status, cancelled_there or node.get("displayFinancialStatus") == "PAID"
    if line == "items":
        oms = _items_text([(i.product_name, i.quantity) for i in items])
        if node is None:
            return oms, None, False
        lines = _shopify_lines(node)
        shop = _items_text([(shopify_client._line_name(ln), ln["quantity"]) for ln in lines])
        wanted = [{"name": i.product_name, "sku": i.barcode or "", "quantity": i.quantity, "price": i.unit_price} for i in items]
        same = not shopify_client.plan_item_edit(lines, wanted, lambda sku: None)
        return oms, shop, cancelled_there or same
    # a customer field
    if line == "country":
        oms_value = order.country or ""
        if node is None:
            return oms_value, None, False
        shop_value = _shopify_field(node, line)
        code = _oms_country_code(order)
        return oms_value, shop_value, cancelled_there or not code or code == (shop_value or "").upper()
    oms_value = getattr(order, line) or ""
    if node is None:
        return oms_value, None, False
    shop_value = _shopify_field(node, line)
    return oms_value, shop_value, cancelled_there or _norm(oms_value) == _norm(shop_value)


def _read_shopify(connection, orders):
    """{shopify order id: node} for these orders, or raises ShopifyAPIError."""
    ids = [o.shopify_order_id for o in orders]
    nodes = {}
    for i in range(0, len(ids), 20):
        for node in shopify_client.fetch_orders_for_review(
            connection.shop_domain, connection.access_token, settings.SHOPIFY_API_VERSION, ids[i:i + 20]
        ):
            nodes[int(str(node["id"]).rsplit("/", 1)[-1])] = node
    return nodes


def pending_order_changes(organization_id):
    """The Push to Shopify list: {live, live_error, total, orders: [{id,
    order_number, status, error, lines: [{key, label, oms, shopify, rev}]}]}.
    Lines Shopify already has are crossed off on the way (when Shopify could
    be read)."""
    found = _pending_orders(organization_id)
    total_waiting = len(found)
    found = found[:MAX_LISTED]
    connection = _connection(organization_id)
    nodes, live, live_error = {}, False, ""
    if connection is None:
        live_error = "This store isn't connected to Shopify."
    elif found:
        try:
            with shopify_client.wait_out_rate_limits():
                nodes = _read_shopify(connection, [o for o, _ in found])
            live = True
        except shopify_client.ShopifyAPIError as exc:
            live_error = str(exc)[:300]

    listed = []
    for order, lines in found:
        node = nodes.get(order.shopify_order_id) if live else None
        if live and node is None:
            live_note = "Not found on Shopify"
        else:
            live_note = ""
        items = _oms_items(order) if "items" in lines else []
        shown, settled = [], []
        for key in sorted(lines, key=LINE_ORDER.index):
            oms_text, shop_text, already = _describe(order, key, node, items)
            if already and (live or key in ("cancel", "paid")):
                settled.append(key)
                continue
            shown.append({"key": key, "label": LABELS[key], "oms": oms_text, "shopify": shop_text, "rev": lines[key]})
        if settled:
            _settle(order, {k: lines[k] for k in settled})
        if shown:
            pending = (order.shopify_synced or {}).get(PENDING_KEY) or {}
            listed.append({
                "id": str(order.id),
                "order_number": order.order_number,
                "status": order.status,
                "status_label": dict(Order.STATUS_CHOICES).get(order.status, order.status),
                "customer_name": order.customer_name,
                "error": pending.get("error") or "",
                "note": live_note,
                "lines": shown,
            })
    return {
        "live": live,
        "live_error": live_error,
        "connected": connection is not None,
        "total": total_waiting,
        "orders": listed,
    }


def _settle(order, done, *, error=None):
    """Crosses `done` ({line: rev}) off the order's list - each only if its
    rev is still that one; the rest stay. A rev-0 line (from the activity
    log) writes the order's record down for the first time (_change)."""
    _change(order, lambda lines, rev: {k: v for k, v in lines.items() if not (k in done and done[k] == v)}, error=error)


# --- pushing ----------------------------------------------------------------------

def push_order_changes(organization_id, changes):
    """Sends the ticked lines: `changes` = [{"id": order id, "lines": {line:
    rev}}] (at most MAX_PER_PUSH orders). Each order: its edit lines in one
    go (services.push_order_edit), then its cancel
    (services._push_cancel_and_unbook). Answers {results: [{id,
    order_number, success, pushed: [labels], errors: [...]}]}."""
    connection = _connection(organization_id)
    if connection is None:
        raise ValueError("This store isn't connected to Shopify.")
    args = (connection.shop_domain, connection.access_token, settings.SHOPIFY_API_VERSION)
    results = []
    with shopify_client.wait_out_rate_limits():
        for change in changes:
            order = Order.all_objects.filter(
                organization_id=organization_id, pk=change.get("id"), shopify_order_id__isnull=False
            ).first()
            if order is None:
                results.append({"id": change.get("id"), "success": False, "pushed": [], "errors": ["Order not found"]})
                continue
            if (order.placed_at or order.created_at) < timezone.now() - services.SHOPIFY_ORDER_WINDOW:
                results.append({
                    "id": str(order.id), "order_number": order.order_number, "success": False, "pushed": [],
                    "errors": ["Placed more than 60 days ago - Shopify doesn't allow changes to it"],
                })
                continue
            results.append(_push_one(order, change.get("lines") or {}, connection, args))
    return {"results": results}


def _push_one(order, wanted, connection, args):
    result = {"id": str(order.id), "order_number": order.order_number, "pushed": [], "errors": []}
    if getattr(order, "shopify_push_off", False):
        result["errors"].append("Marked never to be pushed to Shopify")
        result["success"] = False
        return result
    pending = (order.shopify_synced or {}).get(PENDING_KEY)
    lines = _lines(pending) if pending is not None else _legacy_lines(order.organization_id, [order.pk]).get(str(order.pk), {})
    chosen = {}
    for key, rev in wanted.items():
        if key in lines and lines[key] == rev:
            chosen[key] = rev
        elif key in LABELS:
            result["errors"].append(f"{LABELS[key]}: changed since the list was loaded - open the list again")

    done, errors = set(), []
    edit_fields = {k for k in chosen if k in EDIT_FIELDS}
    if edit_fields or "items" in chosen or "paid" in chosen:
        got, refused = services.push_order_edit(
            order, connection, fields=edit_fields, items="items" in chosen, paid="paid" in chosen
        )
        done |= got
        errors += refused
    if "cancel" in chosen:
        order.refresh_from_db()
        if order.status != "cancelled":
            done.add("cancel")  # reverted meanwhile - nothing to cancel
        else:
            refused = services._push_cancel_and_unbook(order, args)
            if refused:
                errors += refused
            else:
                done.add("cancel")

    if done or errors:
        _settle(order, {k: chosen[k] for k in done if k in chosen}, error=errors[0] if errors else "")
    if errors:
        logger.warning("Shopify push from the list failed for order %s: %s", order.order_number, "; ".join(errors))
    result["pushed"] = [LABELS[k] for k in sorted(done & set(chosen), key=LINE_ORDER.index)]
    result["errors"] += errors
    result["success"] = not result["errors"]
    return result
