"""Customer profiling (user, 2026-12-04) - for the super admin only.

A customer is a phone number, cleaned like approval_checks.normalize_phone
(Order.customer_phone_key, filled by Postgres - migration 0061), across
every store in OMS.

Delivery ratio = delivered / (delivered + returned). An order on its way
back counts as returned (user); cancelled orders and orders still moving
don't count. No delivered or returned order yet: no ratio (a new customer).

Under LOW_RATIO % - even a single returned order (0%), user - the order
shows its ratio in red in Awaiting Confirmation, so the team calls the
customer before approving it. That is only in the super admin's All Orders
and Dispatch Hub (ratio_allowed): never a store login, never an
organization's "All stores", never a single store opened by the super admin
(user). The super admin's Customers page (customer_admin_views) lists every
customer.

Counted live, not stored: one indexed GROUP BY per page keeps it always
right (~17k orders). A summary table kept by a trigger can replace it if
this ever gets slow.
"""

import re
from collections import Counter

from django.db.models import Count, F, FloatField, Max, Min, Q, Value
from django.db.models.functions import Cast, Coalesce, NullIf

from core.scoping import is_hub_request

from .approval_checks import PHONE_DIGITS, normalize_phone
from .models import Order

# Red under this (%) - Awaiting Confirmation and the Customers page.
LOW_RATIO = 30
# Green from this (%) on, on the Customers page; amber in between.
GOOD_RATIO = 70
# Orders listed on one customer's profile.
PROFILE_ORDER_LIMIT = 500
PAGE_SIZE_MAX = 200

_FINAL = ("delivered", "returned", "cancelled")
DELIVERED_Q = Q(status="delivered")
# Returned, or on its way back (the Return in Transit card).
RETURNED_Q = Q(status="returned") | (Q(return_in_progress_at__isnull=False) & ~Q(status__in=_FINAL))
CANCELLED_Q = Q(status="cancelled")


def phone_key(raw):
    """The customer key for a phone - the same answer as the SQL function
    oms.phone_key (migration 0061) - or None when it can't be read."""
    key = normalize_phone(re.sub(r"[^0-9]", "", raw or ""))
    return key if len(key) == PHONE_DIGITS and key.startswith("0") else None


def ratio_allowed(request):
    """Whether this request may see customers' delivery ratios on orders:
    a super admin in All Orders or the Dispatch Hub, only."""
    return (
        bool(getattr(request, "is_super_admin", False))
        and is_hub_request(request)
        and not getattr(request, "org_all_stores", False)
    )


def _awaiting_statuses():
    from .services import WORKFLOW_CARD_STATUSES

    return WORKFLOW_CARD_STATUSES["awaiting_confirmation"]


def _counts():
    return {
        "orders": Count("id"),
        "delivered": Count("id", filter=DELIVERED_Q),
        "returned": Count("id", filter=RETURNED_Q),
        "cancelled": Count("id", filter=CANCELLED_Q),
    }


def _stats(row):
    delivered, returned, cancelled = row["delivered"], row["returned"], row["cancelled"]
    finished = delivered + returned
    return {
        "orders": row["orders"],
        "delivered": delivered,
        "returned": returned,
        "cancelled": cancelled,
        "in_progress": row["orders"] - delivered - returned - cancelled,
        "ratio": round(delivered * 100 / finished) if finished else None,
        # Exact, not the rounded ratio - the same test as low_ratio_keys().
        "low": bool(finished) and delivered * 100 < LOW_RATIO * finished,
    }


def ratio_map(orders):
    """{order id: {phone, orders, delivered, returned, cancelled,
    in_progress, ratio, low}} for the orders on the Awaiting Confirmation
    card with a readable phone - the customer's numbers over every store.
    One query for the whole page."""
    awaiting = _awaiting_statuses()
    wanted = [o for o in orders if o.status in awaiting and getattr(o, "customer_phone_key", None)]
    if not wanted:
        return {}
    rows = (
        Order.all_objects.filter(customer_phone_key__in={o.customer_phone_key for o in wanted})
        .values("customer_phone_key")
        .annotate(**_counts())
        .order_by()
    )
    by_key = {row["customer_phone_key"]: _stats(row) for row in rows}
    return {
        str(o.id): {"phone": o.customer_phone_key, **by_key[o.customer_phone_key]}
        for o in wanted
        if o.customer_phone_key in by_key
    }


def _with_scores(rows):
    """Grouped rows plus the two signs the ratio filters test - no division:
    ratio < LOW_RATIO  <=>  delivered*(100-LOW) - returned*LOW < 0."""
    return rows.annotate(
        finished=F("delivered") + F("returned"),
        low_score=F("delivered") * (100 - LOW_RATIO) - F("returned") * LOW_RATIO,
        good_score=F("delivered") * (100 - GOOD_RATIO) - F("returned") * GOOD_RATIO,
    )


def low_ratio_keys():
    """Subquery: every phone key whose delivery ratio is under LOW_RATIO
    (at least one returned order). For the Awaiting Confirmation filter."""
    rows = (
        Order.all_objects.filter(customer_phone_key__isnull=False)
        .values("customer_phone_key")
        .annotate(delivered=Count("id", filter=DELIVERED_Q), returned=Count("id", filter=RETURNED_Q))
        .order_by()
    )
    return _with_scores(rows).filter(low_score__lt=0).values("customer_phone_key")


def _search_keys(q):
    """Subquery of phone keys matching `q` - a phone (any format, or part of
    one), or part of a name or email used on any of the customer's orders."""
    match = Q(customer_name__icontains=q) | Q(customer_email__icontains=q)
    key = phone_key(q)
    digits = re.sub(r"[^0-9]", "", q)
    if key:
        match |= Q(customer_phone_key=key)
    elif len(digits) >= 3:
        if digits.startswith("92") and len(digits) > 4:
            digits = digits[2:]
        match |= Q(customer_phone_key__contains=digits.lstrip("0") or digits)
    return Order.all_objects.filter(match, customer_phone_key__isnull=False).values("customer_phone_key")


RATIO_FILTERS = {
    "low": Q(low_score__lt=0),
    "mid": Q(low_score__gte=0, good_score__lt=0, finished__gt=0),
    "good": Q(good_score__gte=0, finished__gt=0),
    "new": Q(finished=0),
}
ORDERINGS = {"orders", "delivered", "returned", "cancelled", "ratio", "stores", "last_order"}


def _latest_details(keys):
    """{phone key: {name, email, city}} from each customer's latest order;
    an empty email falls back to the latest one they gave."""
    latest = (
        Order.all_objects.filter(customer_phone_key__in=keys)
        .order_by("customer_phone_key", F("placed_at").desc(nulls_last=True), "-created_at")
        .distinct("customer_phone_key")
        .values("customer_phone_key", "customer_name", "customer_email", "city")
    )
    out = {
        row["customer_phone_key"]: {
            "name": row["customer_name"], "email": row["customer_email"], "city": row["city"],
        }
        for row in latest
    }
    missing = [k for k, v in out.items() if not v["email"]]
    if missing:
        emails = (
            Order.all_objects.filter(customer_phone_key__in=missing)
            .exclude(customer_email="")
            .order_by("customer_phone_key", "-created_at")
            .distinct("customer_phone_key")
            .values_list("customer_phone_key", "customer_email")
        )
        for key, email in emails:
            out[key]["email"] = email
    return out


def summary():
    """The Customers page's header: customers, how many are under
    LOW_RATIO, and orders whose phone can't be read (no customer)."""
    return {
        "customers": Order.all_objects.filter(customer_phone_key__isnull=False)
        .values("customer_phone_key").distinct().count(),
        "low": low_ratio_keys().count(),
        "unreadable_orders": Order.all_objects.filter(customer_phone_key__isnull=True).count(),
        "low_ratio": LOW_RATIO,
        "good_ratio": GOOD_RATIO,
    }


def list_customers(*, q="", ratio="", store="", min_orders=None, ordering="", page=1, page_size=50):
    """One page of customers: {count, page, page_size, results}. Numbers
    always cover every store; `store` only picks customers who ordered
    there at least once."""
    base = Order.all_objects.filter(customer_phone_key__isnull=False)
    if store:
        base = base.filter(
            customer_phone_key__in=Order.all_objects.filter(
                organization_id=store, customer_phone_key__isnull=False
            ).values("customer_phone_key")
        )
    q = (q or "").strip()
    if q:
        base = base.filter(customer_phone_key__in=_search_keys(q))

    rows = _with_scores(
        base.values("customer_phone_key")
        .annotate(
            **_counts(),
            stores=Count("organization_id", distinct=True),
            last_order=Max(Coalesce("placed_at", "created_at")),
            first_order=Min(Coalesce("placed_at", "created_at")),
        )
        .order_by()
    ).annotate(
        ratio=Cast(F("delivered"), FloatField()) * Value(100.0)
        / NullIf(Cast(F("delivered") + F("returned"), FloatField()), Value(0.0)),
    )
    if ratio in RATIO_FILTERS:
        rows = rows.filter(RATIO_FILTERS[ratio])
    if min_orders:
        rows = rows.filter(orders__gte=min_orders)

    field = (ordering or "").lstrip("-")
    if field not in ORDERINGS:
        field, ordering = "last_order", "-last_order"
    descending = (ordering or "").startswith("-")
    expr = F(field).desc(nulls_last=True) if descending else F(field).asc(nulls_last=True)
    rows = rows.order_by(expr, "customer_phone_key")

    page_size = max(1, min(int(page_size or 50), PAGE_SIZE_MAX))
    page = max(1, int(page or 1))
    count = rows.count()
    chunk = list(rows[(page - 1) * page_size: page * page_size])
    details = _latest_details([r["customer_phone_key"] for r in chunk])
    results = []
    for r in chunk:
        key = r["customer_phone_key"]
        results.append({
            "phone": key,
            **details.get(key, {"name": "", "email": "", "city": ""}),
            **_stats(r),
            "stores": r["stores"],
            "last_order_at": r["last_order"],
            "first_order_at": r["first_order"],
        })
    return {"count": count, "page": page, "page_size": page_size, "results": results}


def order_result(order):
    """Delivered / Returned / Returning / Cancelled / In progress - how the
    order counts for the ratio."""
    if order.status == "delivered":
        return "Delivered"
    if order.status == "returned":
        return "Returned"
    if order.status == "cancelled":
        return "Cancelled"
    if order.return_in_progress_at:
        return "Returning"
    return "In progress"


def customer_detail(key):
    """One customer's profile - numbers, per store, every order (newest
    first, at most PROFILE_ORDER_LIMIT) - or None when no order has this
    phone."""
    qs = Order.all_objects.filter(customer_phone_key=key)
    totals = qs.aggregate(
        **_counts(),
        first_order=Min(Coalesce("placed_at", "created_at")),
        last_order=Max(Coalesce("placed_at", "created_at")),
    )
    if not totals["orders"]:
        return None
    orders = list(
        qs.select_related("organization", "courier")
        .order_by(F("placed_at").desc(nulls_last=True), "-created_at")[:PROFILE_ORDER_LIMIT]
    )
    stores = [
        {"store_id": str(row["organization_id"]), "store": row["organization__name"], **_stats(row)}
        for row in qs.values("organization_id", "organization__name").annotate(**_counts()).order_by("-orders")
    ]
    names = Counter((o.customer_name or "").strip() for o in orders if (o.customer_name or "").strip())
    emails = list(dict.fromkeys((o.customer_email or "").strip() for o in orders if (o.customer_email or "").strip()))
    cities = list(dict.fromkeys((o.city or "").strip() for o in orders if (o.city or "").strip()))
    latest = orders[0]
    return {
        "customer": {
            "phone": key,
            "name": latest.customer_name,
            "email": emails[0] if emails else "",
            "city": latest.city,
            "names": [n for n, _ in names.most_common()],
            "emails": emails,
            "cities": cities,
            **_stats(totals),
            "stores": len(stores),
            "first_order_at": totals["first_order"],
            "last_order_at": totals["last_order"],
        },
        "stores": stores,
        "orders": [
            {
                "id": str(o.id),
                "oms_no": o.supabase_order_no,
                "order_number": o.original_order_number or o.order_number,
                "store": o.organization.name if o.organization_id else "",
                "placed_at": o.placed_at or o.created_at,
                "amount": str(o.grand_total),
                "status": o.status,
                "status_label": o.get_status_display(),
                "result": order_result(o),
                "courier": o.courier.name if o.courier_id else "",
                "tracking_number": o.tracking_number,
                "courier_tag": o.courier_tag,
                "reason": o.return_reason or o.cancel_reason or o.courier_reason or "",
                "customer_name": o.customer_name,
                "city": o.city,
            }
            for o in orders
        ],
        "orders_shown": len(orders),
        "low_ratio": LOW_RATIO,
        "good_ratio": GOOD_RATIO,
    }
