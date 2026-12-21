"""The Orders page's field filters (frontend OrderFieldFilters): OMS Order
ID, Store Order ID, Customer Name, Phone, Tracking (typed values) and Store,
City, Province, Courier, Tag, City Fix (picked from a list - filter_options
below gives the choices). Organization is the existing `store` param (organization ids).

Each filter is a query param holding a JSON array. Several values in one
filter match any of them; several filters together must all match. Read by
OrderViewSet._apply_filters, so the list, the tab counts and the CSV export
all follow them."""

import json
import re

from django.db.models import Count, Func, Q, Value
from django.db.models.functions import Lower, Trim

# Filters typed in (one or more values each).
TEXT_FILTERS = ("f_oms_id", "f_store_order_id", "f_customer", "f_phone", "f_tracking")
# Filters picked from filter_options' list.
LIST_FILTERS = ("f_shop", "f_city", "f_province", "f_courier", "f_tag", "f_city_fix", "f_receiving")
ALL_FILTERS = TEXT_FILTERS + LIST_FILTERS

# Picked under Province for orders whose city has no province on the super
# admin's City list; under Courier for orders with no courier yet.
UNKNOWN_PROVINCE = "Unknown"
NO_COURIER = "__none__"
# City Fix's choices - Order.city_fix (oms.city_fixer).
CITY_FIX_CHOICES = [
    ("auto", "City fixed - automatically"),
    ("manual", "City fixed - by hand"),
    ("check", "City check needed"),
]
# Receiving Status's choices (oms.services.receiving_status, user
# 2026-11-26) - Return in Transit and Returned orders, by what the Returns
# Desk did with the parcel.
RECEIVING_CHOICES = [
    ("not_received", "Not Received"),
    ("good", "Received - Good"),
    ("bad", "Received - Damaged / Lost"),
]


def _receiving_q(value):
    from oms.services import RETURNABLE_STATUSES

    returns = Q(status="returned") | Q(return_in_progress_at__isnull=False, status__in=RETURNABLE_STATUSES)
    if value == "not_received":
        return returns & Q(return_received_at__isnull=True)
    received = Q(return_received_at__isnull=False)
    if value == "bad":
        return received & Q(return_condition="bad")
    return received & ~Q(return_condition="bad")


def _values(params, key):
    raw = params.get(key)
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw.split(",")
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def _city_norm(qs):
    # Lahore / lahore / " Lahore " are one city.
    return qs.annotate(_city_norm=Lower(Trim("city")))


def _digits(field):
    # Phone with every space, dash and + taken out.
    return Func(field, Value(r"\D"), Value(""), Value("g"), function="REGEXP_REPLACE")


def _province_keys():
    """{province: [city key, ...]} from the super admin's City list."""
    from .models import City

    keys = {}
    for name_key, province in City.objects.exclude(province="").values_list("name_key", "province"):
        keys.setdefault(province, []).append(name_key)
    return keys


def _any(conditions):
    combined = Q()
    for condition in conditions:
        combined |= condition
    return combined


def apply_field_filters(qs, params):
    oms_ids = [int(v) for v in _values(params, "f_oms_id") if v.isdigit()]
    if _values(params, "f_oms_id"):
        qs = qs.filter(supabase_order_no__in=oms_ids)

    numbers = _values(params, "f_store_order_id")
    if numbers:
        # 12787 finds #12787 and its renumbered #12787-1; the # is optional.
        conditions = []
        for number in numbers:
            pattern = rf"^#?{re.escape(number.lstrip('#'))}(-[0-9]+)?$"
            conditions += [Q(order_number__iregex=pattern), Q(original_order_number__iregex=pattern)]
        qs = qs.filter(_any(conditions))

    names = _values(params, "f_customer")
    if names:
        qs = qs.filter(_any(Q(customer_name__icontains=n) for n in names))

    phones = [re.sub(r"\D", "", p) for p in _values(params, "f_phone")]
    phones = [p for p in phones if p]
    if phones:
        # 03001234567, +923001234567 and 3001234567 are one number - match
        # on the last 10 digits.
        qs = qs.annotate(_phone_digits=_digits("customer_phone"), _phone2_digits=_digits("secondary_phone"))
        conditions = []
        for phone in phones:
            tail = phone[-10:]
            conditions += [Q(_phone_digits__contains=tail), Q(_phone2_digits__contains=tail)]
        qs = qs.filter(_any(conditions))

    trackings = _values(params, "f_tracking")
    if trackings:
        qs = qs.filter(_any(Q(tracking_number__icontains=t) for t in trackings))

    shops = _values(params, "f_shop")
    if shops:
        qs = qs.filter(shop__in=shops)

    cities = [c.lower() for c in _values(params, "f_city")]
    provinces = _values(params, "f_province")
    if cities or provinces:
        qs = _city_norm(qs)
    if cities:
        qs = qs.filter(_city_norm__in=cities)
    if provinces:
        by_province = _province_keys()
        conditions = [
            Q(_city_norm__in=by_province.get(p, [])) for p in provinces if p != UNKNOWN_PROVINCE
        ]
        if UNKNOWN_PROVINCE in provinces:
            known = [key for keys in by_province.values() for key in keys]
            conditions.append(~Q(_city_norm__in=known))
        qs = qs.filter(_any(conditions))

    couriers = _values(params, "f_courier")
    if couriers:
        conditions = [Q(courier__name__in=[c for c in couriers if c != NO_COURIER])]
        if NO_COURIER in couriers:
            conditions.append(Q(courier__isnull=True))
        qs = qs.filter(_any(conditions))

    tags = _values(params, "f_tag")
    if tags:
        qs = qs.filter(_tag_filter_q(tags))

    fixes = [v for v in _values(params, "f_city_fix") if v in dict(CITY_FIX_CHOICES)]
    if _values(params, "f_city_fix"):
        qs = qs.filter(city_fix__in=fixes)

    receiving = [v for v in _values(params, "f_receiving") if v in dict(RECEIVING_CHOICES)]
    if _values(params, "f_receiving"):
        qs = qs.filter(_any([_receiving_q(v) for v in receiving])) if receiving else qs.none()

    return qs


# "store": the Dispatch Hub / All Orders' Organization picker (the `store`
# param, organization ids) - only the stores with orders in the view.
OPTION_FIELDS = ("f_shop", "f_city", "f_province", "f_courier", "f_tag", "f_city_fix", "f_receiving", "store")
OPTION_LIMIT = 300


def _to_be_printed_q():
    """Assigning Courier orders with a tracking number and nothing printed
    yet - the card's own "To be printed" (oms.services.workflow_tag): not
    packed, not Booking Pending, no print tag and not To be packed."""
    from oms.services import PRINT_TAGS, TAG_TO_BE_PACKED, WORKFLOW_CARD_STATUSES

    assigning = WORKFLOW_CARD_STATUSES["assigning_courier"]
    return (
        Q(status__in=assigning)
        & Q(packed_at__isnull=True)
        & Q(tracking_number__gt="")
        & ~Q(status="booking_pending")
        & ~Q(tag__in=PRINT_TAGS | {TAG_TO_BE_PACKED})
    )


def _not_packed_tag_q(tags):
    """Orders carrying one of these tags, not yet scan-packed - a packed
    order shows Packed, whatever was printed for it."""
    return Q(tag__in=list(tags), packed_at__isnull=True)


def _packed_q():
    """Scan-packed on Assigning Courier (packed_at set)."""
    from oms.services import WORKFLOW_CARD_STATUSES

    assigning = WORKFLOW_CARD_STATUSES["assigning_courier"]
    return Q(status__in=assigning, packed_at__isnull=False)


def _tag_choices():
    """The Tag filter's fixed choices - Assigning Courier's, in the order an
    order moves through them, then Update Tag's stock tags:
    [(value, label, Q, also-accepted values)]."""
    from oms.services import (
        UNBOOKED_STATUSES,
        AIRWAYBILL_PRINTED_TAGS, TAG_AIRWAYBILL_PRINTED, TAG_LOADSHEET_PRINTED, TAG_PACKED,
        TAG_TO_BE_PACKED, TAG_TO_BE_PRINTED,
    )

    return [
        (TAG_TO_BE_PRINTED, "To be printed", _to_be_printed_q(), {"To Be Printed"}),
        (TAG_AIRWAYBILL_PRINTED, "Airwaybill Printed", _not_packed_tag_q(AIRWAYBILL_PRINTED_TAGS),
         {"Printed Airwaybill", "Printed Airwaybills"}),
        (TAG_LOADSHEET_PRINTED, "Loadsheet Printed", _not_packed_tag_q({TAG_LOADSHEET_PRINTED}),
         {"Printed Loadsheet"}),
        (TAG_TO_BE_PACKED, "To be packed", _not_packed_tag_q({TAG_TO_BE_PACKED}), {"To Be Packed"}),
        (TAG_PACKED, "Packed", _packed_q(), set()),
        # Update Tag's "can be packed" - before printing (To be packed is printed).
        # Only before a booking - after it the order shows To be printed (and
        # is found under it) until printed.
        ("Ready to Pack", "Ready to Pack", Q(tag__iexact="Ready to Pack", status__in=UNBOOKED_STATUSES),
         {"Ready To Pack"}),
        # Update Tag's stock tags - set by hand while an order waits for stock.
        ("Awaiting Stock/China", "Awaiting Stock/China", Q(tag="Awaiting Stock/China"), set()),
        ("Awaiting Stock/Local", "Awaiting Stock/Local", Q(tag="Awaiting Stock/Local"), set()),
    ]


def _courier_tags():
    """The tags a courier with FynkTech's status sheet gives (Leopards -
    Order.courier_tag): "Rider on the Way", "Waiting for Shipper Advice",
    ..."""
    from integrations.barqraftar.status_map import ALL_TAGS as BARQRAFTAR_TAGS
    from integrations.leopards.status_map import ALL_TAGS as LEOPARDS_TAGS
    from integrations.postex.status_map import ALL_TAGS as POSTEX_TAGS

    from integrations.smartlane_status_map import ALL_TAGS as SMARTLANE_TAGS

    return list(dict.fromkeys([*LEOPARDS_TAGS, *POSTEX_TAGS, *BARQRAFTAR_TAGS, *SMARTLANE_TAGS]))


def _tag_filter_q(tags):
    """Match the fixed Assigning Courier tag filters (several = any of
    them), the couriers' sheet tags (Order.courier_tag), and any other
    Order.tag as itself."""
    choices = _tag_choices()
    courier_tags = set(_courier_tags())
    condition = Q()
    for tag in tags:
        match = next((q for value, _label, q, aliases in choices if tag == value or tag in aliases), None)
        if match is None and tag in courier_tags:
            match = Q(courier_tag=tag)
        condition |= match if match is not None else Q(tag=tag)
    return condition


def filter_options(qs, field, q=""):
    """[{value, label, count}] for one list filter, over `qs` (the orders
    the page shows with every other filter applied), most orders first.
    Returns (rows, truncated)."""
    q = (q or "").strip().lower()
    if field == "f_shop":
        rows = [
            {"value": r["shop"], "label": r["shop"] or "(No store)", "count": r["n"]}
            for r in qs.order_by().values("shop").annotate(n=Count("id"))
            if r["shop"]
        ]
    elif field == "store":
        # Each store with orders in the view (dates, tab, search...), so a
        # date range lists only the stores that had orders in it (user,
        # 2026-12-21).
        rows = [
            {"value": str(r["organization_id"]), "label": r["organization__name"] or "(No name)", "count": r["n"]}
            for r in qs.order_by().values("organization_id", "organization__name").annotate(n=Count("id"))
        ]
    elif field == "f_courier":
        rows = [
            {
                "value": r["courier__name"] or NO_COURIER,
                "label": r["courier__name"] or "No Courier",
                "count": r["n"],
            }
            for r in qs.order_by().values("courier__name").annotate(n=Count("id"))
        ]
    elif field == "f_tag":
        # Fixed Assigning Courier choices (not every free-form Order.tag).
        rows = [
            {"value": value, "label": label, "count": qs.filter(cond).count()}
            for value, label, cond, _aliases in _tag_choices()
        ]
        # The couriers' sheet tags in use - one query for all of them.
        in_use = dict(
            qs.order_by().exclude(courier_tag="").values_list("courier_tag").annotate(n=Count("id"))
        )
        rows += [
            {"value": tag, "label": tag, "count": in_use[tag]}
            for tag in _courier_tags() if in_use.get(tag)
        ]
        if q:
            rows = [
                r for r in rows
                if q in r["label"].lower() or q in r["value"].lower()
            ]
        return rows, False
    elif field == "f_receiving":
        rows = [
            {"value": v, "label": label, "count": qs.order_by().filter(_receiving_q(v)).count()}
            for v, label in RECEIVING_CHOICES
        ]
        if q:
            rows = [r for r in rows if q in r["label"].lower()]
        return rows, False
    elif field == "f_city_fix":
        in_use = dict(qs.order_by().exclude(city_fix="").values_list("city_fix").annotate(n=Count("id")))
        rows = [{"value": v, "label": label, "count": in_use.get(v, 0)} for v, label in CITY_FIX_CHOICES]
        if q:
            rows = [r for r in rows if q in r["label"].lower()]
        return rows, False
    elif field in ("f_city", "f_province"):
        city_rows = _city_norm(qs).order_by().values("_city_norm").annotate(n=Count("id"))
        if field == "f_city":
            rows = [
                {"value": r["_city_norm"], "label": r["_city_norm"].title(), "count": r["n"]}
                for r in city_rows
                if r["_city_norm"]
            ]
        else:
            province_of = {
                key: province for province, keys in _province_keys().items() for key in keys
            }
            totals = {}
            for r in city_rows:
                province = province_of.get(r["_city_norm"] or "", UNKNOWN_PROVINCE)
                totals[province] = totals.get(province, 0) + r["n"]
            rows = [{"value": p, "label": p, "count": n} for p, n in totals.items()]
    else:
        return [], False
    if q:
        rows = [r for r in rows if q in r["label"].lower()]
    rows.sort(key=lambda r: (-r["count"], r["label"].lower()))
    return rows[:OPTION_LIMIT], len(rows) > OPTION_LIMIT
