"""The first page of the Inventory PDF: which products do well and which
don't, from the last DAYS days' orders - ordered, delivered, returned,
cancelled - so ads can follow (user, 2026-12-30). No ad spend, no costs.

Over every store of the organization, like the Inventory table. An order
counts once per product, whatever the quantity. Delivered % is delivered out
of finished orders (delivered + returned); a parcel on its way back counts
as returned already."""

from collections import Counter
from datetime import timedelta
from html import escape

from django.utils import timezone

DAYS = 60
RECENT_DAYS = 30  # the pace "days of stock" is worked out from
GOOD, WEAK = 65, 50  # Delivered %: from GOOD up is good, under WEAK is weak
MIN_FINISHED = 20  # fewer finished orders say nothing yet
NEW_DAYS = 30  # deliveries show up before returns, so a new product looks better than it is
LOW_STOCK_DAYS, LOW_STOCK_UNITS = 10, 15  # under either is too little to advertise
MIN_CANCELLED, CANCELLED_SHARE = 10, 80
_OUT = ("dispatched", "out_for_delivery", "attempt")

# (key, heading, colour, most rows shown) - together they fit one A4 page.
GROUPS = [
    ("good", f"Best products - delivered {GOOD}% or more", "#16a34a", 8),
    ("weak", f"Weak products - delivered under {WEAK}%", "#dc2626", 4),
    ("average", f"Average products - delivered {WEAK}% to {GOOD - 1}%", "#d97706", 4),
    ("early", "Too early to judge - new, or few finished orders", "#2563eb", 3),
    ("cancelled", "Mostly cancelled orders", "#64748b", 3),
]


def classify(row):
    """(group, next step) of one product's numbers."""
    if row["orders"] >= MIN_CANCELLED and row["cancelled"] * 100 >= CANCELLED_SHARE * row["orders"]:
        return "cancelled", "Check why, no ads yet"
    if row["finished"] < MIN_FINISHED or row["is_new"]:
        return "early", "Wait for more results"
    if row["rate"] < WEAK:
        return "weak", "Stop or cut ads"
    if row["rate"] < GOOD:
        return "average", "Reduce returns first"
    if row["stock"] is not None and row["stock"] <= 0:
        return "good", "No stock, reorder first"
    if row["stock"] is not None and (
        row["stock"] < LOW_STOCK_UNITS or (row["stock_days"] is not None and row["stock_days"] < LOW_STOCK_DAYS)
    ):
        return "good", "Low stock, reorder first"
    return "good", "Run more ads"


def summarise(lines, stock, first_seen, now):
    """Rows from `lines`: (key, name, order id, status, returning, units,
    ordered at). `stock`: {key: (name, quantity)}. `first_seen`: {key: first
    order ever}. Kept apart from the database so it can be checked alone."""
    products = {}
    for key, name, order_id, status, returning, units, ordered_at in lines:
        product = products.setdefault(key, {"names": Counter(), "orders": {}, "recent_units": 0})
        product["names"][name] += 1
        if status == "delivered":
            outcome = "delivered"
        elif status == "returned" or (returning and status in _OUT):
            outcome = "returned"
        elif status == "cancelled":
            outcome = "cancelled"
        else:
            outcome = "open"
        product["orders"][order_id] = outcome
        if status != "cancelled" and ordered_at >= now - timedelta(days=RECENT_DAYS):
            product["recent_units"] += units

    rows = []
    for key, product in products.items():
        outcomes = Counter(product["orders"].values())
        finished = outcomes["delivered"] + outcomes["returned"]
        stock_name, quantity = stock.get(key, ("", None))
        pace = product["recent_units"] / RECENT_DAYS
        row = {
            "sku": "" if key.startswith("name:") else key.upper(),
            "name": stock_name or product["names"].most_common(1)[0][0],
            "orders": len(product["orders"]),
            "delivered": outcomes["delivered"],
            "returned": outcomes["returned"],
            "cancelled": outcomes["cancelled"],
            "open": outcomes["open"],
            "finished": finished,
            "rate": round(outcomes["delivered"] * 100 / finished) if finished else None,
            "stock": quantity,
            "stock_days": max(quantity, 0) / pace if quantity is not None and pace else None,
            "is_new": first_seen.get(key, now) > now - timedelta(days=NEW_DAYS),
        }
        row["group"], row["action"] = classify(row)
        rows.append(row)
    return rows


def product_performance(organization_id, *, search=""):
    from django.db.models import F, Min, Q
    from django.db.models.functions import Coalesce

    from core import org_group
    from oms.models import OrderItem

    from .models import StockItem
    from .services import _match_key, stock_org_id

    now = timezone.now()
    lines = OrderItem.all_objects.filter(organization_id__in=org_group.group_ids(organization_id))
    items = StockItem.all_objects.filter(organization_id=stock_org_id(organization_id))
    term = (search or "").strip()
    if term:
        # As the table's search finds them: by SKU or by the stock item's name.
        skus = list(items.filter(product_name__icontains=term).exclude(sku="").values_list("sku", flat=True))
        lines = lines.filter(Q(barcode__icontains=term) | Q(product_name__icontains=term) | Q(barcode__in=skus))
    lines = lines.annotate(ordered_at=Coalesce("order__placed_at", "order__created_at"))
    recent = [
        (_match_key(sku, name), name, order_id, status, returning_at is not None, (quantity or 0) * (pack or 1), at)
        for sku, name, order_id, status, returning_at, quantity, pack, at in lines.filter(
            ordered_at__gte=now - timedelta(days=DAYS)
        ).values_list(
            "barcode", "product_name", "order_id", "order__status", "order__return_in_progress_at",
            "quantity", "pack_units", "ordered_at",
        )
    ]
    first_seen = {}
    for sku, name, first in lines.order_by().values_list("barcode", "product_name").annotate(first=Min("ordered_at")):
        key = _match_key(sku, name)
        first_seen[key] = min(first, first_seen.get(key, first))
    stock = {}
    for sku, name, quantity in items.annotate(q=F("quantity")).values_list("sku", "product_name", "q"):
        key = _match_key(sku, name)
        stock[key] = (name, quantity + stock.get(key, ("", 0))[1])
    return summarise(recent, stock, first_seen, now)


def performance_html(rows):
    """The summary page, or "" when there are no orders to sum up. Uses the
    report's own styles (inventory_pdf)."""
    if not rows:
        return ""
    body = []
    for group, heading, colour, limit in GROUPS:
        found = [r for r in rows if r["group"] == group]
        found.sort(key=lambda r: (-r["rate"], -r["orders"]) if group == "good" else (-r["orders"], r["name"]))
        if not found:
            continue
        more = f" (top {limit} of {len(found)})" if len(found) > limit else ""
        body.append(f"<tr class='g'><td colspan='10' style='color:{colour}'>{escape(heading)}{more}</td></tr>")
        for r in found[:limit]:
            rate = "-" if r["rate"] is None else f"{r['rate']}%"
            stock = "-" if r["stock"] is None else f"{r['stock']:,}"
            numbers = "".join(f"<td class='n'>{r[k]:,}</td>" for k in ("orders", "delivered", "returned", "cancelled", "open"))
            body.append(
                f"<tr><td class='t'>{escape(r['sku'] or '-')}</td><td class='t'>{escape(r['name'] or '-')}</td>{numbers}"
                f"<td class='n strong' style='color:{colour}'>{rate}</td><td class='n'>{stock}</td>"
                f"<td class='t'>{escape(r['action'])}</td></tr>"
            )
    widths = (11, 29, 6, 7, 7, 7, 5, 7, 6, 15)
    heads = ("SKU", "Product Name", "Orders", "Delivered", "Returned", "Cancelled", "Open", "Delivered %", "Stock", "Next Step")
    cols = "".join(f"<col style='width:{w}%'>" for w in widths)
    return (
        f"<div class='perf'><h2>Product Performance <small>last {DAYS} days, every tab and card. "
        "Delivered % = delivered out of delivered + returned (parcels on the way back count as returned)</small></h2>"
        f"<table><colgroup>{cols}</colgroup><thead><tr>"
        + "".join(f"<th class='{'t' if i in (0, 1, 9) else 'n'}'>{h}</th>" for i, h in enumerate(heads))
        + f"</tr></thead><tbody>{''.join(body)}</tbody></table></div><h2>Inventory</h2>"
    )
