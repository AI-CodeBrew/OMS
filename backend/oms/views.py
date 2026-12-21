import csv
import io
import json
import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Count, F, OuterRef, Prefetch, Q, Subquery, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from core.context import current_hub_booking, tenant_context
from core.permissions import RequireAnyModule, RequireModule
from core.redis_client import (
    acquire_rebuild_lock,
    get_cached_counts,
    get_cached_dashboard,
    get_cached_list,
    list_cache_key,
    next_counts_version,
    release_rebuild_lock,
    set_cached_counts,
    set_cached_dashboard,
    set_cached_list,
    wait_for_rebuild,
)
from core.scoping import is_hub_request, org_filter
from core.streaming import streaming_response
from integrations.barqraftar.exceptions import BarqRaftarBookingError
from integrations.leopards.exceptions import LeopardsBookingError
from integrations.models import ShopifyConnection, SmartlaneShipment
from integrations.postex.exceptions import PostExBookingError
from integrations.serializers import SmartlaneShipmentSerializer
from integrations.services import InventorySyncError, create_order_on_shopify
from wms.services import InsufficientStock, stock_stop_stores

from . import csv_report, customers, importers, order_importer, services
from .error_labels import CITY_ISSUE
from .scan_codes import scanned_code
from .order_filters import apply_field_filters as _apply_field_filters
from .models import (
    Courier,
    DispatchBatch,
    DispatchBatchOrder,
    Order,
    OrderItem,
    OrderNote,
    OrderStatusEvent,
    OrderTransaction,
    PrintBatch,
    Ticket,
    TicketMessage,
)
from .serializers import (
    CourierSerializer,
    DispatchBatchSerializer,
    OrderNoteSerializer,
    OrderSerializer,
    OrderStatusEventSerializer,
    OrderSummarySerializer,
    OrderTransactionSerializer,
    PrintBatchSerializer,
    TicketMessageSerializer,
    TicketSerializer,
)

logger = logging.getLogger(__name__)


def _with_tenant_context(organization_id, fn):
    """Runs fn() with the ORM narrowed to one org - for writes made while
    operating the Dispatch Hub, whose ambient context is scoped to every
    Hub store at once (see core/context.py's tenant_context)."""
    with tenant_context(organization_id):
        return fn()


def _oms_courier_refusals(organization_id, order_ids, courier):
    """The Dispatch Hub books a store's orders through FynkTech's own
    account (OMS Couriers) only with couriers the store requested on its OMS
    Courier page and the super admin approved (integrations.
    oms_courier_service). Per-order refusals when it isn't, else None."""
    from integrations.models import OmsCourierEnrollment

    if OmsCourierEnrollment.is_enabled_for(organization_id, courier):
        return None
    label = dict(OmsCourierEnrollment.COURIER_CHOICES)[courier]
    numbers = dict(
        Order.all_objects.filter(organization_id=organization_id, id__in=order_ids)
        .values_list("id", "order_number")
    )
    return [
        {
            "order_id": str(oid),
            "order_number": numbers.get(oid) or numbers.get(str(oid)) or "",
            "success": False,
            "error": (
                f"{label} through OMS Courier isn't approved for this store yet - it's requested "
                "on the store's OMS Courier page and approved under OMS Couriers > Requests."
            ),
        }
        for oid in order_ids
    ]


def _hub_push_to_smartlane(order, params, actor):
    """BULK_ACTIONS["push_to_smartlane"] while operating the Dispatch Hub: a
    Smartlane booking goes through FynkTech's own account (OMS Couriers),
    and only for a store whose Smartlane request was approved.
    Booking through the store's OMS Courier (Smartlane Business, account
    "oms") is unchanged."""
    from integrations.models import OmsCourierEnrollment, SmartlaneConnection

    account = params.get("account") or "own"
    if account == SmartlaneConnection.KIND_OWN and not OmsCourierEnrollment.is_enabled_for(
        order.organization_id, OmsCourierEnrollment.COURIER_SMARTLANE
    ):
        raise services.SmartlaneBookingError(
            "Smartlane isn't approved for this store - it has to request it on its OMS Courier "
            "page, and you approve it under OMS Couriers > Requests."
        )
    return services.push_order_to_smartlane(
        order, actor_user_id=actor, force=bool(params.get("force")), account=account,
        via_platform=True,
    )


_BOOKING_ACTIONS = {
    "push_to_smartlane", "push_to_postex", "push_to_postex_oms", "push_to_barqraftar", "push_to_barqraftar_oms",
    "push_to_leopards", "push_to_leopards_oms",
    "auto_book",
}


def _record_hub_booking(request, action_name, results):
    """Stamps Order.hub_dispatched_at on the orders a booking action just
    booked from the Dispatch Hub (the "by FynkTech" tag), and clears it
    when the store books one itself. Runs after the booking, so it tells
    the open Orders pages once per store rather than through each order's
    own event."""
    from core.events import publish_event

    if action_name not in _BOOKING_ACTIONS:
        return
    booked = [r["order_id"] for r in results if r.get("success")]
    if not booked:
        return
    rows = Order.objects.filter(id__in=booked, **org_filter(request))
    stores = set(rows.values_list("organization_id", flat=True))
    rows.update(hub_dispatched_at=timezone.now() if is_hub_request(request) else None)
    for organization_id in stores:
        publish_event("order.updated", {"organization_id": str(organization_id), "source": "hub_dispatch"})


def _json_list(raw):
    """A query param holding a JSON array of strings, or [] when it's
    missing or isn't one."""
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []


def _valid_uuids(values):
    """The values that are real UUIDs (order ids) - anything else dropped."""
    import uuid

    valid = []
    for value in values:
        try:
            valid.append(str(uuid.UUID(str(value))))
        except ValueError:
            continue
    return valid


SEARCHABLE_FIELDS = {
    "order_number": "order_number__icontains",
    "customer_name": "customer_name__icontains",
    "customer_phone": "customer_phone__icontains",
    # Lives on OrderItem, not Order - _apply_filters below joins through
    # the reverse FK and dedupes with .distinct() specifically for this
    # field, since an order with two matching line items would otherwise
    # come back twice.
    "product_name": "items__product_name__icontains",
}

BULK_ACTIONS = {
    "acknowledge": lambda order, params, actor: services.acknowledge_order(
        order, actor_user_id=actor
    ),
    "confirm": lambda order, params, actor: services.confirm_order(
        order, city_ok=params.get("city_ok", True), actor_user_id=actor
    ),
    "resolve_city_issue": lambda order, params, actor: services.resolve_city_issue(
        order, new_city=params.get("city", order.city), actor_user_id=actor
    ),
    "assign_courier": lambda order, params, actor: services.assign_courier(
        order, courier_id=params["courier_id"], actor_user_id=actor
    ),
    "approve": lambda order, params, actor: services.approve_order(order, actor_user_id=actor),
    "self_deliver": lambda order, params, actor: services.self_deliver(order, actor_user_id=actor),
    "mark_ready_to_pick": lambda order, params, actor: services.mark_ready_to_pick(
        order, actor_user_id=actor
    ),
    "queue_for_dispatch": lambda order, params, actor: services.queue_for_dispatch(
        order, actor_user_id=actor
    ),
    "mark_dispatch_issue": lambda order, params, actor: services.mark_dispatch_issue(
        order, note=params.get("note", ""), actor_user_id=actor
    ),
    "retry_dispatch": lambda order, params, actor: services.retry_dispatch(order, actor_user_id=actor),
    "mark_delivered": lambda order, params, actor: services.mark_delivered(order, actor_user_id=actor),
    "shipper_advice": lambda order, params, actor: services.set_shipper_advice(
        order, advice=str(params.get("advice") or ""), remarks=str(params.get("remarks") or ""),
        actor_user_id=actor,
    ),
    "revert_cancelled": lambda order, params, actor: services.revert_cancelled_order(
        order, actor_user_id=actor
    ),
    "revert_to_confirmation": lambda order, params, actor: services.revert_to_awaiting_confirmation(
        order, tag=str(params.get("tag") or ""), actor_user_id=actor
    ),
    "update_tag": lambda order, params, actor: services.set_order_tag(
        order, tag=str(params.get("tag") or ""), actor_user_id=actor
    ),
    # New orders handled outside OMS - see services.set_outcome_by_hand.
    "mark_dispatched_by_hand": lambda order, params, actor: services.set_outcome_by_hand(
        order, "dispatched", actor_user_id=actor
    ),
    "mark_delivered_by_hand": lambda order, params, actor: services.set_outcome_by_hand(
        order, "delivered", actor_user_id=actor
    ),
    "mark_returned_by_hand": lambda order, params, actor: services.set_outcome_by_hand(
        order, "returned", actor_user_id=actor
    ),
    "revert_status": lambda order, params, actor: services.revert_to_previous_status(
        order, actor_user_id=actor
    ),
    "cancel": lambda order, params, actor: services.cancel_order(
        order, reason=str(params.get("reason") or "").strip(), actor_user_id=actor
    ),
    "dispatch": lambda order, params, actor: services.dispatch_order(
        order, tracking_number=params.get("tracking_number", ""), actor_user_id=actor
    ),
    "cancel_fulfillment": lambda order, params, actor: services.cancel_fulfillment(
        order, actor_user_id=actor
    ),
    "push_to_smartlane": lambda order, params, actor: services.push_order_to_smartlane(
        order, actor_user_id=actor, force=bool(params.get("force")),
        account=params.get("account") or "own",
    ),
    "abandon_booking": lambda order, params, actor: services.abandon_smartlane_booking(
        order, actor_user_id=actor
    ),
    "request_dispatch": lambda order, params, actor: services.request_dispatch(
        order, actor_user_id=actor
    ),
    "withdraw_dispatch_request": lambda order, params, actor: services.withdraw_dispatch_request(
        order, actor_user_id=actor
    ),
    # Assigning Courier's Edit Order: the booking is cancelled first, then
    # the order is back in Awaiting Confirmation (tagged, store order ID
    # 1001 -> 1001-1) for its edit - see services.unbook_for_edit.
    "edit_order": lambda order, params, actor: services.unbook_for_edit(order, actor_user_id=actor),
}

# Booked (or picked up) one store's batch at a time rather than order by
# order - see bulk_action.
# auto_book: BarqRaftar for an order in one of BarqRaftar's cities,
# PostEx for one in PostEx's, else tagged No City Matched (see
# services.auto_book_routes).
COURIER_BATCH_ACTIONS = {
    "push_to_barqraftar", "push_to_barqraftar_oms", "barqraftar_ready_for_pickup",
    "push_to_postex", "push_to_postex_oms", "auto_book",
    "push_to_leopards", "push_to_leopards_oms",
}

# Assigning Courier's Change Courier: what the picker's value books with -
# (booking action, its params, the courier's name, through FynkTech's
# account). The name is the Courier row the booking gives the order.
CHANGE_COURIER_TARGETS = {
    "smartlane": ("push_to_smartlane", {"account": "own"}, "Smartlane", False),
    "oms_courier": ("push_to_smartlane", {"account": "oms"}, "OMS Courier", False),
    "barqraftar": ("push_to_barqraftar", {}, "BarqRaftar", False),
    "barqraftar_oms": ("push_to_barqraftar_oms", {}, "BarqRaftar", True),
    "postex": ("push_to_postex", {}, "PostEx", False),
    "postex_oms": ("push_to_postex_oms", {}, "PostEx", True),
    "leopards": ("push_to_leopards", {}, "Leopards", False),
    "leopards_oms": ("push_to_leopards_oms", {}, "Leopards", True),
}


# The Dispatch Hub's print-by-courier: the order couriers come in the PDF,
# and each Courier row's name (lowercase) to its place there.
PRINT_COURIER_ORDER = ("BarqRaftar", "PostEx", "Leopards", "Smartlane", "OMS Courier")
# Leopards is not matched by courier name: every store has a manual courier
# called "Leopards" and Smartlane routes parcels to a "leopards" carrier too -
# only an active Leopards booking (LeopardsShipment) sends an order there.
PRINT_COURIER_LABELS = {name.lower(): name for name in PRINT_COURIER_ORDER if name != "Leopards"}


# Role pages (core.pages) for the order APIs - see core.permissions.view_pages.
# Every page that shows orders may read them; changing an order is for the
# Orders and Critical Orders pages.
ORDER_VIEW_PAGES = (
    "oms.dashboard", "oms.orders", "oms.critical_orders",
    "wms.packing", "wms.returns_desk", "reports", "batch", "tickets",
)
ORDER_EDIT_PAGES = ("oms.orders", "oms.critical_orders")


class OrderPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    # Generous cap - the frontend lets users type a custom row count, not
    # just the 10/25/50/100 presets.
    max_page_size = 1000


class OrderViewSet(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {
        "*": {"read": ORDER_VIEW_PAGES, "write": ORDER_EDIT_PAGES},
        "dashboard": {"read": ("oms.dashboard",)},
        "dashboard_breakdown": {"read": ("oms.dashboard",)},
        "returns_summary": {"read": ("wms.returns_desk",)},
        "scan_pack": {"write": ("wms.packing",)},
        "scan_return": {"write": ("wms.returns_desk",)},
        # Critical Orders > Shipper Advice Needed's Auto Reattempt switch.
        "auto_advice": {"read": ORDER_VIEW_PAGES, "write": ("oms.critical_orders",)},
    }
    # Returns Desk and Packing are WMS pages (see frontend's
    # ModuleSidebar.canAccessPath, which already lets wms-only staff onto
    # /returns) but they read order data through this same viewset - a
    # wms-only staff member legitimately needs `list`/`returns-summary` to
    # work for those two pages specifically. Everything else on this
    # viewset (create, update, bulk actions, export, ...) stays oms-only.
    required_any_module = ("oms", "wms")
    # A Returns Associate (staff role "returns") only works Returns Desk and
    # Packing, which need nothing beyond the order list and returns summary.
    returns_associate_actions = ("list", "returns_summary")
    pagination_class = OrderPagination

    def get_permissions(self):
        if self.action in self.returns_associate_actions:
            self.required_any_module = ("oms", "wms", "returns")
            return [RequireAnyModule()]
        if self.action in ("warmup", "counts", "dashboard", "dashboard_breakdown"):
            return [RequireAnyModule()]
        return super().get_permissions()

    def get_queryset(self):
        # Order.objects already scopes to the caller's organization(s) via
        # TenantScopedModel's manager; filtering explicitly here too keeps
        # the query readable without relying on that being remembered. This
        # queryset backs get_object() too, so every detail action (notes,
        # transactions, log, split, loadsheet, ...) is Dispatch-Hub-aware
        # for free.
        qs = services.with_ticket_counts(
            Order.objects.filter(**org_filter(self.request))
            .select_related("courier", "parent_order", "organization")
            .prefetch_related("items")
        )
        return self._apply_filters(qs, self.request.query_params)

    def _list_cache_parts(self, request):
        """Return (status, page, page_size) when this list request is the
        unfiltered tab-switch path, else None. Search/date/city/etc. must
        not share a key with the plain tab view. The Dispatch Hub never
        uses this cache at all - it's keyed per single org, and a hub
        request has none (see core/redis_client.py)."""
        if is_hub_request(request):
            return None
        extra = [
            v
            for k, v in request.query_params.items()
            if k not in ("status", "page", "page_size") and v
        ]
        if extra:
            return None
        if request.query_params.get("status") == "critical":
            # Time-dependent (see services.critical_transit_orders), so a
            # cached page would go stale with nothing to invalidate it.
            return None
        return (
            request.query_params.get("status") or "all",
            request.query_params.get("page") or "1",
            request.query_params.get("page_size") or str(OrderPagination.page_size),
        )

    def _base_order_qs(self, organization_id):
        return services.with_ticket_counts(
            Order.objects.filter(organization_id=organization_id)
            .select_related("courier", "parent_order", "organization")
            .prefetch_related("items")
        )

    def _counts_payload(self, organization_id, *, critical=False):
        """The store's tab counts - from the cache, else one query. With
        critical=True plus the Critical Orders count, which is never cached
        (it changes with the clock): on a miss it comes in the same query."""
        cached = get_cached_counts(organization_id)
        if cached is not None:
            if critical:
                return self._with_critical_count(cached, Order.objects.filter(organization_id=organization_id))
            return cached
        # Same query as core/realtime.py rebuilds on a write - shared so the
        # two can never drift into reporting different numbers. Versioned
        # the same way _refresh_counts is, so a rebuild triggered by this
        # GET request can't clobber a fresher one already written by a
        # concurrent order event (or vice versa) - see
        # redis_client.next_counts_version.
        version = next_counts_version(organization_id)
        counts = services.compute_order_counts(organization_id, critical=critical)
        set_cached_counts(
            organization_id, {k: v for k, v in counts.items() if k != "critical"}, version=version
        )
        return counts

    @staticmethod
    def _with_critical_count(counts, qs):
        """`counts` plus the Critical Orders tab's number - computed fresh on
        every call rather than stored in the (cached) per-status counts,
        since it changes with time, not only when an order does. Returns a
        copy so the cached dict is never touched."""
        return {**counts, "critical": qs.filter(services._critical_transit_q()).count()}

    def _tab_list_payload(self, request, tab_status, page_size):
        organization_id = request.organization_id
        cached = get_cached_list(organization_id, tab_status, "1", str(page_size))
        if cached is not None:
            return cached

        # Cache miss. core/realtime.py drops these keys and pushes "refetch"
        # to every open tab at once, so misses arrive in herds - without this
        # each tab would run the identical query below to build identical
        # bytes. One caller wins the lock and rebuilds; the others wait for
        # its result. wait_for_rebuild() is capped and returns None on
        # timeout or Redis trouble, so the worst case is simply the old
        # behaviour of everyone computing it, never a hung request.
        lock_key = list_cache_key(organization_id, tab_status, "1", str(page_size))
        holds_lock = acquire_rebuild_lock(lock_key)
        if not holds_lock:
            waited = wait_for_rebuild(lock_key)
            if waited is not None:
                return waited

        try:
            return self._build_tab_list_payload(
                request, organization_id, tab_status, page_size
            )
        finally:
            if holds_lock:
                release_rebuild_lock(lock_key)

    def _build_tab_list_payload(self, request, organization_id, tab_status, page_size):
        qs = self._base_order_qs(organization_id)
        if tab_status != "all":
            # Same filter list() applies - Booking Pending and Awaiting
            # Dispatched go by the courier's status too, not only the order's.
            qs = self._apply_filters(qs, {"status": tab_status})
        total = qs.count()
        rows = list(qs[:page_size])
        probability_map = services.get_probability_map(
            organization_filter={"organization_id": organization_id},
            phone_numbers=[o.customer_phone for o in rows],
        )
        serializer = self.get_serializer(
            rows,
            many=True,
            context={
                **self.get_serializer_context(),
                "probability_map": probability_map,
                "duplicate_map": services.get_duplicate_map(rows),
                "advice_map": services.advice_open_map(rows),
            },
        )
        payload = {
            "count": total,
            "next": None,
            "previous": None,
            "results": serializer.data,
        }
        set_cached_list(organization_id, tab_status, "1", str(page_size), payload)
        return payload

    def _dashboard_payload(self, queryset):
        status_rows = queryset.values("status").annotate(count=Count("id"))
        status_breakdown = {value: 0 for value, _label in Order.STATUS_CHOICES}
        for row in status_rows:
            status_breakdown[row["status"]] = row["count"]
        trend_rows = (
            queryset.annotate(
                day=TruncDate(Coalesce("placed_at", "created_at"), tzinfo=services.BUSINESS_TZ)
            )
            .values("day")
            .annotate(count=Count("id"))
            .order_by("day")
        )
        trend = [{"date": row["day"].isoformat(), "count": row["count"]} for row in trend_rows]
        grand_total_expr = (
            F("total_amount")
            - F("coupon_discount")
            - F("gift_card_discount")
            - F("loyalty_amount")
            - F("wallet_amount")
            + F("total_tax")
            + F("donation_amount")
            + F("shipping_amount")
            + F("express_stitching_amount")
        )
        # COD orders only - a Shopify order paid online carries its whole
        # total as amount_paid (integrations.services._shopify_payment),
        # which would read as cash collected.
        money = queryset.filter(payment_gateway="cod").aggregate(
            grand_total_sum=Sum(grand_total_expr), paid_sum=Sum("amount_paid"),
            extra_discount_sum=Sum("extra_discount"),
        )
        grand_total_sum = money["grand_total_sum"] or 0
        paid_sum = money["paid_sum"] or 0
        # The OMS-side discount lowers only what's left to collect.
        pending_receivable = max(grand_total_sum - (money["extra_discount_sum"] or 0) - paid_sum, 0)
        city_breakdown = list(
            queryset.exclude(city="")
            .values("city")
            .annotate(count=Count("id"))
            .order_by("-count")[:8]
        )
        courier_breakdown = list(
            queryset.filter(courier__isnull=False)
            .values(name=F("courier__name"))
            .annotate(count=Count("id"))
            .order_by("-count")[:8]
        )
        return {
            "total_orders": queryset.count(),
            "status_breakdown": status_breakdown,
            "delivery_performance": services.delivery_performance(queryset),
            "trend": trend,
            "cod_summary": {
                "collected": str(paid_sum),
                "pending": str(pending_receivable),
                "grand_total": str(grand_total_sum),
            },
            "city_breakdown": city_breakdown,
            "courier_breakdown": courier_breakdown,
        }

    def list(self, request, *args, **kwargs):
        cache_parts = self._list_cache_parts(request)
        if cache_parts:
            cached = get_cached_list(request.organization_id, *cache_parts)
            if cached is not None:
                return Response(cached)

        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        rows = page if page is not None else queryset
        phone_numbers = [o.customer_phone for o in rows]
        probability_map = services.get_probability_map(
            organization_filter=org_filter(request), phone_numbers=phone_numbers
        )
        rows = list(rows)
        serializer = self.get_serializer(
            rows, many=True, context={
                **self.get_serializer_context(),
                "probability_map": probability_map,
                "duplicate_map": services.get_duplicate_map(rows),
                "advice_map": services.advice_open_map(rows),
                # Super admin's All Orders / Dispatch Hub only (user).
                "customer_ratio_map": (
                    customers.ratio_map(rows) if customers.ratio_allowed(request) else {}
                ),
            }
        )
        if page is not None:
            payload = self.get_paginated_response(serializer.data).data
        else:
            payload = serializer.data
        if cache_parts:
            set_cached_list(request.organization_id, *cache_parts, payload)
        return Response(payload)

    def _apply_filters(self, qs, params):
        # A Dashboard card (and one of its types) - see
        # services.filter_dashboard_type.
        if params.get("dash_group"):
            qs = services.filter_dashboard_type(qs, params["dash_group"], params.get("dash_type") or "")
        # Awaiting Confirmation's "Low delivery ratio": customers under
        # customers.LOW_RATIO % over every store. Super admin's All Orders /
        # Dispatch Hub only - ignored anywhere else.
        if params.get("low_ratio") and customers.ratio_allowed(self.request):
            qs = qs.filter(customer_phone_key__in=customers.low_ratio_keys())
        status_param = params.get("status")
        if status_param:
            status_list = [s.strip() for s in status_param.split(",") if s.strip()]
            if len(status_list) == 1 and status_list[0].startswith("card:"):
                # One of the Orders page's cards (services.WORKFLOW_CARDS) -
                # several statuses each, so the card value never clashes
                # with a status of the same name.
                card = status_list[0][len("card:"):]
                if card in services.WORKFLOW_CARDS or card == "all_returns":
                    qs = services.card_queryset(qs, card)
                elif card != "all":
                    qs = qs.none()
            elif status_list == ["critical"]:
                # Not a real status - in transit too long, longest first.
                qs = services.critical_transit_orders(qs).order_by("_in_transit_since")
            elif status_list == ["booking_pending"] and not params.get("status_exact"):
                # The Orders tab: plus booked orders the courier still calls
                # queue / Unbooked / Pending (those also stay in Ready to
                # Print). status_exact asks for the plain status.
                qs = services.booking_pending_orders(qs)
            elif status_list == ["new"] and not params.get("status_exact"):
                # The New tab also holds Awaiting Confirmation
                # (awaiting_approval) - it has no tab of its own any more.
                qs = qs.filter(status__in=services.NEW_TAB_STATUSES)
            elif status_list == ["awaiting_dispatched"] and not params.get("status_exact"):
                # The Orders tab: load sheet made, or the courier already
                # says Awaiting Pickup / Booked / ready (those also stay in
                # Ready to Print). status_exact asks for the plain status -
                # the Packing page's "Packed".
                qs = services.awaiting_dispatch_orders(qs)
            else:
                qs = qs.filter(status__in=status_list)
            if status_list == ["ready_to_print"]:
                # Default ordering (Order.Meta.ordering = -created_at) sorts
                # by when the row was first created, not by when it most
                # recently reached Ready to Print - an order re-absorbed or
                # re-processed later should surface first, same way a fresh
                # one does. OrderStatusEvent is the audit trail already
                # written by every _transition (see oms/services.py) and
                # already used the same way by DailyReadyToPrintView.
                latest_ready_to_print = (
                    OrderStatusEvent.objects.filter(
                        order=OuterRef("pk"), to_status="ready_to_print"
                    )
                    .order_by("-created_at")
                    .values("created_at")[:1]
                )
                qs = qs.annotate(_ready_to_print_at=Subquery(latest_ready_to_print)).order_by(
                    "-_ready_to_print_at"
                )

        search = params.get("search")
        search_field = params.get("search_field", "order_number")
        if search:
            # Comma-separated terms are OR'd together - lets a bulk lookup
            # like "87364,7386473,8343" find every one of those orders in
            # a single search, same comma convention `status` above
            # already uses for its own multi-value filter.
            terms = [t.strip() for t in search.split(",") if t.strip()]
            if terms and search_field == "all":
                # The orders page's single search box: a term matches if it
                # appears in any of these, so nobody has to pick a field.
                condition = Q()
                for term in terms:
                    condition |= (
                        Q(order_number__icontains=term)
                        | Q(customer_name__icontains=term)
                        | Q(customer_phone__icontains=term)
                        | Q(tracking_number__icontains=term)
                        | Q(city__icontains=term)
                        | Q(items__product_name__icontains=term)
                        | Q(items__barcode__icontains=term)
                    )
                    if term.isdigit():
                        condition |= Q(supabase_order_no=int(term))
                # A subquery, not a join: joined to its items, an order with
                # two products came back as two rows, and counts() (which
                # groups this queryset) counted it twice - "All 3" over a
                # list of 2 (seen live on #1044, 2026-11-17).
                qs = qs.filter(id__in=Order.all_objects.filter(condition).values("id"))
            elif terms:
                lookup = SEARCHABLE_FIELDS.get(search_field, SEARCHABLE_FIELDS["order_number"])
                condition = Q()
                for term in terms:
                    condition |= Q(**{lookup: term})
                if search_field == "product_name":
                    # Subquery for the same reason as above (no duplicate rows).
                    qs = qs.filter(id__in=Order.all_objects.filter(condition).values("id"))
                else:
                    qs = qs.filter(condition)

        # The Critical Orders page's cards - one reason's orders.
        reason_filter = services.CRITICAL_REASON_FILTERS.get(params.get("critical_reason") or "")
        if reason_filter:
            qs = reason_filter(qs)

        # Dispatch Hub only (meaningless, and never sent, otherwise - a
        # single-store page already implies exactly one store) - narrows
        # the combined view down to the picked stores (comma-separated ids).
        stores = [s.strip() for s in (params.get("store") or "").split(",") if s.strip()]
        if stores:
            qs = qs.filter(organization_id__in=stores)

        # Orders containing any of these products - the Dispatch Hub's
        # Products picker. Exact names, sent as a JSON array since a name
        # can itself contain a comma. A subquery rather than a join, so an
        # order with two matching lines isn't counted twice (counts()
        # groups this queryset).
        products = _json_list(params.get("product"))
        if products:
            qs = qs.filter(
                id__in=OrderItem.objects.filter(product_name__in=products).values("order_id")
            )

        # The Orders page's field filters (OrderFieldFilters) - each a JSON
        # array; several values in one filter match any of them, and
        # several filters together must all match.
        qs = _apply_field_filters(qs, params)

        # Dispatch Hub: only the orders stores have asked FynkTech to ship
        # and that haven't been booked yet.
        if params.get("dispatch_requested") == "yes":
            qs = qs.filter(
                dispatch_requested_at__isnull=False,
                status__in=services.DISPATCH_REQUESTABLE_STATUSES,
            )

        city = params.get("city")
        if city:
            qs = qs.filter(city__icontains=city)

        courier_id = params.get("courier_id")
        if courier_id:
            qs = qs.filter(courier_id=courier_id)

        gateway = params.get("gateway")
        if gateway:
            qs = qs.filter(payment_gateway=gateway)

        # Returns desk: split courier-reported returns into what the
        # warehouse has physically scanned back in and what it hasn't.
        received = params.get("received")
        if received == "yes":
            qs = qs.filter(return_received_at__isnull=False)
        elif received == "no":
            qs = qs.filter(return_received_at__isnull=True)

        return_condition = params.get("return_condition")
        if return_condition in ("good", "bad"):
            qs = qs.filter(return_condition=return_condition)

        # Returns desk "Return in Progress" bucket: Smartlane has reported
        # the courier is bringing the parcel back, but it hasn't been
        # formally marked "returned" yet - see return_in_progress_at on
        # Order and _resolve_return_in_progress in integrations.services.
        return_in_progress = params.get("return_in_progress")
        if return_in_progress == "yes":
            qs = qs.filter(return_in_progress_at__isnull=False).exclude(status="returned")

        date_from = params.get("date_from")
        date_to = params.get("date_to")
        if date_from or date_to:
            # Filter by when the order was actually placed (Shopify's own
            # created_at, see Order.placed_at), falling back to this row's
            # own created_at for manually-created orders that have no
            # placed_at - not by when we happened to fetch/sync it.
            # The day in Pakistan time (services.BUSINESS_TZ), not UTC.
            qs = qs.annotate(
                effective_day=TruncDate(Coalesce("placed_at", "created_at"), tzinfo=services.BUSINESS_TZ)
            )
            if date_from:
                qs = qs.filter(effective_day__gte=date_from)
            if date_to:
                qs = qs.filter(effective_day__lte=date_to)

        return qs

    @action(detail=False, methods=["get"], url_path="product-names")
    def product_names(self, request):
        """Distinct product names matching `q`, for the search bar's
        product-name autocomplete - a plain list, not paginated, capped at
        10 since it's suggestions, not a browsable result set."""
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return Response({"results": []})
        names = (
            OrderItem.objects.filter(product_name__icontains=q, **org_filter(request))
            .order_by("product_name")
            .values_list("product_name", flat=True)
            .distinct()[:10]
        )
        return Response({"results": list(names)})

    @action(detail=False, methods=["get"], url_path="tags")
    def tags(self, request):
        """The tags this store's orders already carry - Update Tag's
        dropdown (a new one can still be typed)."""
        names = (
            Order.objects.filter(**org_filter(request))
            .exclude(tag="")
            .order_by("tag")
            .values_list("tag", flat=True)
            .distinct()[:200]
        )
        return Response({"results": list(names)})

    @action(detail=False, methods=["get"], url_path="critical-summary")
    def critical_summary(self, request):
        """The Critical Orders page's cards: each reason with its count,
        for this store (or the Dispatch Hub's stores, narrowed by `store`)."""
        qs = self._apply_filters(
            Order.objects.filter(**org_filter(request)),
            {"store": request.query_params.get("store") or ""},
        )
        return Response({"reasons": services.critical_summary(qs)})

    # -- Auto Shipper Advice (user, 2026-11-26 - oms.auto_advice) -------------

    @staticmethod
    def _auto_advice_scope(request):
        """("store", [org]) for one store (or a super admin acting as it),
        ("hub", [hub orgs]) inside the Dispatch Hub, (None, []) for the
        super admin's all-stores view - no switch there."""
        from core.middleware import HUB_HEADER

        if is_hub_request(request):
            if (request.META.get(HUB_HEADER) or "") == "all":
                return None, []
            return "hub", [str(i) for i in request.organization_ids]
        if getattr(request, "organization_id", None):
            return "store", [str(request.organization_id)]
        return None, []

    @action(detail=False, methods=["get", "post"], url_path="auto-advice")
    def auto_advice(self, request):
        """Critical Orders > Shipper Advice Needed's Auto Reattempt switch.
        GET: {scope, enabled, hub_on, mode, today, log}. POST {enabled}:
        turn it on/off for this store, or - inside the Dispatch Hub - for
        every Hub store."""
        from . import auto_advice

        scope, org_ids = self._auto_advice_scope(request)
        if request.method == "POST":
            if not scope:
                return Response({"detail": "Open a store or the Dispatch Hub to switch Auto Shipper Advice."},
                                status=status.HTTP_400_BAD_REQUEST)
            try:
                auto_advice.set_switch(
                    scope=scope, organization_id=org_ids[0] if scope == "store" else None,
                    enabled=bool(request.data.get("enabled")), actor_user_id=getattr(request, "user_id", None),
                    actor_email=getattr(request, "auth_email", "") or "",
                )
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(auto_advice.status_for(scope=scope, organization_ids=org_ids))

    # -- Fix Cities (user, 2026-11-23 - oms.city_fixer) ------------------------

    @staticmethod
    def _page_params(raw):
        """The Orders page's filters, minus the tab and paging - Fix Cities
        always works on the Awaiting Confirmation card."""
        skip = {"status", "status_exact", "page", "page_size", "count_only"}
        return {k: str(v) for k, v in (raw or {}).items() if k not in skip and v not in (None, "")}

    def _card_orders(self, request, params, order_ids=None):
        from .city_fixer import CARD_STATUSES

        qs = Order.objects.filter(**org_filter(request), status__in=CARD_STATUSES)
        if order_ids:
            return qs.filter(id__in=_valid_uuids(order_ids))
        return self._apply_filters(qs, params)

    @action(detail=False, methods=["post"], url_path="fix-cities")
    def fix_cities(self, request):
        """POST {order_ids?, filters?} - the Fix Cities button: the ticked
        orders, or else every order in Awaiting Confirmation the page shows
        (its search / filters). Sure fixes are made straight away, the rest
        marked for checking. Returns {summary, fixed, check}."""
        from . import city_fixer

        order_ids = request.data.get("order_ids") or []
        qs = self._card_orders(request, self._page_params(request.data.get("filters")), order_ids)
        cities = city_fixer.CityList()
        # Read light first: only orders whose city is wrong, or that wait
        # in Need checking, are loaded in full.
        wanted = [
            pk for pk, city, fix in qs.order_by().values_list("id", "city", "city_fix")
            if fix == Order.CITY_FIX_CHECK or not cities.ok(city)
        ]
        orders = list(
            Order.objects.filter(id__in=wanted[: city_fixer.MAX_ORDERS])
            .select_related("organization")
            .order_by("placed_at", "created_at")
        )
        result = city_fixer.run(orders, actor_user_id=request.user_id, cities=cities)
        result["summary"]["too_many"] = max(0, len(wanted) - city_fixer.MAX_ORDERS)
        return Response(result)

    @action(detail=False, methods=["get"], url_path="fix-cities/review")
    def fix_cities_review(self, request):
        """GET ?<page filters> - the popup reopened: orders in Awaiting
        Confirmation still waiting for a city check (with suggestions), and
        the fixed ones (for Undo). count_only=1: just the two counts, for
        the button."""
        from . import city_fixer

        qs = self._card_orders(request, self._page_params(request.query_params.dict()))
        if request.query_params.get("count_only"):
            counts = dict(qs.order_by().exclude(city_fix="").values_list("city_fix").annotate(n=Count("id")))
            return Response({
                "need_check": counts.get(Order.CITY_FIX_CHECK, 0),
                "fixed": counts.get(Order.CITY_FIX_AUTO, 0) + counts.get(Order.CITY_FIX_MANUAL, 0),
            })
        orders = list(
            qs.filter(city_fix__in=[Order.CITY_FIX_CHECK, Order.CITY_FIX_AUTO, Order.CITY_FIX_MANUAL])
            .select_related("organization")
            .order_by("placed_at", "created_at")[:1000]
        )
        return Response(city_fixer.review(orders))

    @action(detail=False, methods=["get"], url_path="shopify-pending")
    def shopify_pending(self, request):
        """GET - the Push to Shopify list: OMS edits and cancels not on
        Shopify yet (integrations.shopify_order_push). count_only=1: just
        {count, connected}, for the button. One store at a time - not the Dispatch Hub."""
        from core.platform_service import is_platform_organization
        from integrations import shopify_order_push

        if is_platform_organization(request.organization_id):
            return Response({"detail": "Open a store to push its orders to Shopify."}, status=status.HTTP_400_BAD_REQUEST)
        if request.query_params.get("count_only"):
            return Response({
                "count": shopify_order_push.pending_count(request.organization_id),
                "connected": shopify_order_push._connection(request.organization_id) is not None,
            })
        return Response(shopify_order_push.pending_order_changes(request.organization_id))

    @action(detail=False, methods=["post"], url_path="shopify-push")
    def shopify_push(self, request):
        """POST {changes: [{id, lines: {line: rev}}]} - the ticked lines of
        the Push to Shopify list, a few orders at a time. Answers {results}."""
        from core.platform_service import is_platform_organization
        from integrations import shopify_order_push

        if is_platform_organization(request.organization_id):
            return Response({"detail": "Open a store to push its orders to Shopify."}, status=status.HTTP_400_BAD_REQUEST)
        changes = request.data.get("changes")
        if not isinstance(changes, list) or not changes or not all(isinstance(c, dict) for c in changes):
            return Response({"detail": "changes is required"}, status=status.HTTP_400_BAD_REQUEST)
        if len(changes) > shopify_order_push.MAX_PER_PUSH:
            return Response(
                {"detail": f"Send at most {shopify_order_push.MAX_PER_PUSH} orders per request"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not all(isinstance(c.get("lines"), dict) for c in changes) or len(_valid_uuids([c.get("id") for c in changes])) != len(changes):
            return Response({"detail": "Each change needs an order id and its lines"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            return Response(shopify_order_push.push_order_changes(request.organization_id, changes))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["post"], url_path="fix-city")
    def fix_city(self, request):
        """POST {fixes: [{order_id, city}]} - a person's picks in the popup
        (one, or Use all suggested). The city must be on the list. Returns
        {results: [{order_id, success, error?, order?}]}."""
        from . import city_fixer

        fixes = request.data.get("fixes") or []
        if not isinstance(fixes, list) or not fixes:
            return Response({"detail": "Nothing to fix."}, status=status.HTTP_400_BAD_REQUEST)
        wanted = {str(f.get("order_id")): str(f.get("city") or "").strip() for f in fixes if isinstance(f, dict)}
        orders = {
            str(o.id): o
            for o in Order.objects.filter(id__in=_valid_uuids(wanted), **org_filter(request)).select_related("organization")
        }
        cities = city_fixer.CityList()
        learned = set()
        results = []
        for order_id, city in wanted.items():
            order = orders.get(order_id)
            if order is None:
                results.append({"order_id": order_id, "success": False, "error": "Order not found"})
                continue
            try:
                city_fixer.fix_by_hand(order, city, actor_user_id=request.user_id, cities=cities, learned=learned)
                results.append({"order_id": order_id, "success": True, "order": city_fixer.row(order)})
            except ValueError as exc:
                results.append({"order_id": order_id, "order_number": order.order_number, "success": False,
                                "error": str(exc)})
        return Response({"results": results})

    @action(detail=False, methods=["post"], url_path="undo-city-fix")
    def undo_city_fix(self, request):
        """POST {order_id} - puts a fixed city back; the order goes back to
        Need checking."""
        from . import city_fixer

        ids = _valid_uuids([request.data.get("order_id")])
        order = Order.objects.filter(id__in=ids, **org_filter(request)).select_related("organization").first()
        if order is None:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            city_fixer.undo(order, actor_user_id=request.user_id)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        cities = city_fixer.CityList()
        diagnosis = city_fixer.diagnose(order.city, city_fixer.order_address(order), cities)
        return Response({"order": city_fixer.row(order, city_fixer.as_suggestion(diagnosis, cities))})

    @action(detail=False, methods=["get"], url_path="filter-options")
    def filter_options(self, request):
        """The choices of one list filter on the Orders page (`field`:
        f_shop / f_city / f_province / f_courier / ..., or `store` - the
        Dispatch Hub's Organization picker) - over the orders the page
        shows with every OTHER filter applied (tab, dates, search, ...), each
        with its order count. `q` narrows by name."""
        from .order_filters import OPTION_FIELDS, filter_options

        field = request.query_params.get("field") or ""
        if field not in OPTION_FIELDS:
            return Response({"detail": "Unknown filter."}, status=status.HTTP_400_BAD_REQUEST)
        params = request.query_params.copy()
        for key in ("field", "q", "page", "page_size", field):
            params.pop(key, None)
        qs = self._apply_filters(Order.objects.filter(**org_filter(request)), params)
        rows, truncated = filter_options(qs, field, request.query_params.get("q") or "")
        return Response({"results": rows, "truncated": truncated})

    @action(detail=False, methods=["get"], url_path="store-products")
    def store_products(self, request):
        """Dispatch Hub's Products picker: each distinct product in the
        picked stores' orders (`store`, comma-separated ids - required) that
        the page shows - its tab, dates, search and other filters, like
        filter_options - with how many orders it's in, most ordered first.
        So a date range lists only that range's products (user, 2026-12-21).
        `q` narrows by name. Capped, since it's a picker."""
        params = request.query_params.copy()
        stores = [s.strip() for s in (params.get("store") or "").split(",") if s.strip()]
        if not stores:
            return Response({"results": [], "truncated": False})
        q = (params.get("q") or "").strip()
        # Products are counted over the view without the Products filter
        # itself, so ticking one doesn't hide the rest.
        for key in ("q", "page", "page_size", "product"):
            params.pop(key, None)
        orders = self._apply_filters(Order.objects.filter(**org_filter(request)), params)
        items = OrderItem.objects.filter(order_id__in=orders.values("id"))
        if q:
            items = items.filter(product_name__icontains=q)
        limit = 500
        rows = list(
            items.values("product_name")
            .annotate(order_count=Count("order_id", distinct=True))
            .order_by("-order_count", "product_name")[: limit + 1]
        )
        return Response({"results": rows[:limit], "truncated": len(rows) > limit})

    def _resolve_target_org(self, request):
        """The org a write with no order-id context (create, CSV import)
        should land in: request.organization_id normally, or an explicit
        `organization_id` from the request naming one of the Dispatch Hub's
        own stores when operating the Hub (it has no single org of its
        own). Returns (organization_id, error_response | None)."""
        if not is_hub_request(request):
            return request.organization_id, None
        target = request.data.get("organization_id")
        if not target or str(target) not in request.organization_ids:
            return None, Response(
                {"detail": "organization_id is required and must be one of the Dispatch Hub's stores."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return str(target), None

    def create(self, request, *args, **kwargs):
        organization_id, error = self._resolve_target_org(request)
        if error:
            return error
        # "Also create on Shopify": Shopify numbers the order. Otherwise a
        # blank order number gets the one after the store's newest order.
        on_shopify = str(request.data.get("create_on_shopify") or "").lower() in ("true", "1")
        # An order's "Recreate" - a Replacement or a New order, made from
        # `recreated_from`. Never created on Shopify.
        recreate_type = str(request.data.get("recreate_type") or "").strip()
        recreated_from = None
        if recreate_type:
            if recreate_type not in dict(Order.RECREATE_TYPE_CHOICES):
                return Response({"detail": "Unknown recreate type."}, status=status.HTTP_400_BAD_REQUEST)
            # Replacement: never on Shopify - it keeps the original's number
            # plus R. New order: a real new order, pushed to Shopify when the
            # store has it connected, so Shopify numbers it.
            if recreate_type == "replacement":
                on_shopify = False
            else:
                on_shopify = ShopifyConnection.all_objects.filter(
                    organization_id=organization_id, is_connected=True
                ).exists()
            recreated_from = Order.all_objects.filter(
                id=request.data.get("recreated_from"), organization_id=organization_id
            ).first()
            if not recreated_from:
                return Response(
                    {"detail": "The order being recreated wasn't found in this store."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        serializer = self.get_serializer(data=request.data)
        serializer.fields["order_number"].required = False
        serializer.fields["order_number"].allow_blank = True
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if recreate_type == "replacement":
            # The original's store order ID plus R (R2, R3 ... after that).
            data["order_number"] = services.next_replacement_number(recreated_from)
        else:
            # Not on Shopify: numbered OMS Order ID + "M" (15420M) once it's
            # saved - a placeholder until then. Never a Shopify-style number,
            # which the store's next real Shopify order would collide with.
            data["order_number"] = services.manual_order_placeholder()
        m_number = not on_shopify and recreate_type != "replacement"

        # The store (shop name) picked on the form - one of this org's stores.
        shop = str(request.data.get("shop") or "").strip()
        if shop and shop not in {o["store_name"] for o in services.store_options([organization_id])}:
            return Response({"detail": "Pick one of this organization's stores."}, status=status.HTTP_400_BAD_REQUEST)

        # Everything a courier booking needs - the same columns the import
        # template requires (see order_importer.REQUIRED_COLUMNS).
        required = {
            "customer_name": "Customer name",
            "customer_phone": "Phone",
            "address_line1": "Address",
            "city": "City",
        }
        missing = [label for field, label in required.items() if not str(data.get(field) or "").strip()]
        items = data.get("items") or []
        if not items:
            missing.append("At least one product")
        for index, item in enumerate(items, start=1):
            if not str(item.get("product_name") or "").strip():
                missing.append(f"Product name (item {index})")
            if not item.get("quantity"):
                missing.append(f"Quantity (item {index})")
            if not item.get("weight_grams"):
                missing.append(f"Weight (item {index})")
        if missing:
            return Response(
                {"detail": "Please fill in: " + ", ".join(missing)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not on_shopify and not m_number and Order.all_objects.filter(
            organization_id=organization_id, order_number=data["order_number"]
        ).exists():
            return Response(
                {"detail": f"Order number {data['order_number']} already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        extra_fields = {
            field: data[field]
            for field in (
                "customer_email", "secondary_phone", "address_line1", "address_line2",
                "postal_code", "city", "payment_gateway", "shipping_amount",
            )
            if field in data
        }
        if shop:
            extra_fields["shop"] = shop
        if recreated_from:
            extra_fields["recreate_type"] = recreate_type
            extra_fields["recreated_from"] = recreated_from
            # Same Store Name as the order it was recreated from.
            if recreated_from.shop:
                extra_fields["shop"] = recreated_from.shop
        placed_at = order_importer._parse_order_date(str(request.data.get("order_date") or "").strip())
        if placed_at:
            extra_fields["placed_at"] = placed_at
        # A flat amount off the items (the form's Discount) - stored as the
        # order's coupon discount, the same field Shopify's discounts fill.
        try:
            discount = Decimal(str(request.data.get("discount") or 0))
        except InvalidOperation:
            discount = Decimal("-1")
        items_total = sum(Decimal(str(i.get("unit_price") or 0)) * (i.get("quantity") or 0) for i in items)
        if discount < 0 or discount > items_total:
            return Response(
                {"detail": "Discount must be between 0 and the products total."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if discount:
            extra_fields["coupon_discount"] = discount

        def _do_create():
            if on_shopify:
                return create_order_on_shopify(
                    organization_id,
                    customer_name=data["customer_name"],
                    customer_phone=data.get("customer_phone", ""),
                    items=items,
                    extra_fields=extra_fields,
                    note=str(request.data.get("notes") or "").strip(),
                    actor_user_id=request.user_id,
                )
            with transaction.atomic():
                created = services.create_order(
                    organization_id=organization_id,
                    order_number=data["order_number"],
                    customer_name=data["customer_name"],
                    customer_phone=data.get("customer_phone", ""),
                    items=items,
                    extra_fields=extra_fields,
                    note=str(request.data.get("notes") or "").strip(),
                )
                if m_number:
                    services.assign_manual_order_number(created)
            return created

        # In Hub mode the ambient context is scoped to every Hub store, not
        # this one specific org - narrow it for the write itself so
        # TenantScopedModel writes (and anything _apply_transition-style
        # that reads `.objects` right back) land correctly.
        try:
            order = (
                _do_create()
                if not is_hub_request(request)
                else _with_tenant_context(organization_id, _do_create)
            )
        except InventorySyncError as exc:
            # Shopify refused it (or isn't connected) - nothing was created.
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if is_hub_request(request):
            # Made by the Hub for the Hub to ship - counts as sent for
            # dispatch, like a store's own "Send for dispatch".
            order.dispatch_requested_at = timezone.now()
            Order.all_objects.filter(id=order.id).update(dispatch_requested_at=order.dispatch_requested_at)
        output = self.get_serializer(order)
        return Response(output.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="new-order-info")
    def new_order_info(self, request):
        """What the Manual Order form needs before it opens: whether the
        store can create the order on Shopify too, and the order number it
        gets otherwise."""
        organization_id = request.organization_id
        if is_hub_request(request):
            organization_id = request.query_params.get("organization_id")
            if str(organization_id) not in request.organization_ids:
                return Response({"shopify_connected": False, "next_order_number": ""})
        return Response({
            "shopify_connected": ShopifyConnection.all_objects.filter(
                organization_id=organization_id, is_connected=True
            ).exists(),
            # Not on Shopify, an order is numbered OMS Order ID + M on save.
            "next_order_number": "",
            "stores": services.store_options([organization_id]),
        })

    @action(detail=False, methods=["get"], url_path="store-options")
    def store_options(self, request):
        """The Manual Order form's Store picker: every store this user can
        book for - {store_id, store_name, organization_id,
        organization_name} - the store's own in a store, every Hub store's
        in the Dispatch Hub / All Orders."""
        org_ids = request.organization_ids if is_hub_request(request) else [request.organization_id]
        return Response({"results": services.store_options(org_ids)})

    @action(detail=False, methods=["get"], url_path="product-lookup")
    def product_lookup(self, request):
        """The Manual Order form's product name <-> SKU fill: up to 20
        {product_name, sku} of one store (`organization_id`, needed in the
        Hub) matching `q` by name or SKU - its inventory first, then the
        products on its past orders."""
        organization_id = request.organization_id
        if is_hub_request(request):
            organization_id = request.query_params.get("organization_id")
            if str(organization_id) not in request.organization_ids:
                return Response({"results": []})
        return Response({
            "results": services.product_lookup(organization_id, request.query_params.get("q") or "")
        })

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        probability_map = services.get_probability_map(
            organization_filter=org_filter(request), phone_numbers=[instance.customer_phone]
        )
        serializer = self.get_serializer(
            instance,
            context={
                **self.get_serializer_context(),
                "probability_map": probability_map,
                "with_previous_status": True,
                # Every Shipper Advice given on this order (detail only).
                "with_advice_history": True,
                "duplicate_map": services.get_duplicate_map([instance]),
                "advice_map": services.advice_open_map([instance]),
            },
        )
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        # Orders are never deleted - cancel them instead. A deleted order
        # would leave a hole in the OMS Order IDs (supabase_order_no, kept
        # gapless) and take its history, payments and stock moves with it.
        return Response(
            {"detail": "Orders can't be deleted - cancel the order instead."},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def update(self, request, *args, **kwargs):
        # Default ModelSerializer.update() can't handle the nested `items`
        # write (it's a reverse FK manager, not a plain attribute) - bypass
        # it the same way create() bypasses serializer.save(), and route
        # through services.update_order_detail instead. Read-only fields
        # (status, courier, timestamps, ...) are simply absent from
        # validated_data, so they can't be smuggled in through this path.
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        items = serializer.validated_data.pop("items", None)
        before = {field: getattr(instance, field) for field in serializer.validated_data}
        items_before = services.order_items_summary(instance) if items is not None else None
        try:
            order = services.update_order_detail(instance, fields=serializer.validated_data, items=items)
        except services.InvalidTransition as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if getattr(request, "is_super_admin", False):
            self._notify_store_of_edit(request, order, services.order_changes(order, before, items_before))
        output = self.get_serializer(
            order, context={**self.get_serializer_context(), "with_previous_status": True}
        )
        return Response(output.data)

    @staticmethod
    def _notify_store_of_edit(request, order, changes):
        """FynkTech's super admin changed a store's order (from the Dispatch
        Hub or operating the store): tell the store, under its header's bell,
        exactly what changed - saved, so it stays on record. Never fails the
        edit itself."""
        if not changes:
            return
        from core import notification_service
        from core.models import Notification

        summary = "; ".join(f"{c['label']}: {c['old']} -> {c['new']}" for c in changes[:3])
        if len(changes) > 3:
            summary += f" (+{len(changes) - 3} more)"
        try:
            notification_service.notify(
                order.organization_id,
                kind=Notification.KIND_ORDER_EDITED,
                title=f"FynkTech edited order {order.order_number}",
                message=summary,
                order=order,
                changes=changes,
                actor_email=getattr(request, "auth_email", "") or "",
            )
        except Exception:
            logger.exception("could not notify the store about the edit to %s", order.order_number)

    @action(detail=False, methods=["get"], url_path="dashboard-breakdown")
    def dashboard_breakdown(self, request):
        """GET ?group=<card>&date_from&date_to - the Dashboard card's orders
        split into its OMS types (services.dashboard_types), for the popup
        a card click opens."""
        group = request.query_params.get("group") or ""
        if group not in services.DASHBOARD_GROUPS:
            return Response({"detail": "Unknown dashboard card."}, status=status.HTTP_400_BAD_REQUEST)
        params = request.query_params.copy()
        for key in ("group", "dash_group", "dash_type", "status"):
            params.pop(key, None)
        qs = self._apply_filters(Order.objects.filter(**org_filter(request)), params)
        types = services.dashboard_types(qs, group)
        return Response({"group": group, "types": types, "total": sum(t["count"] for t in types)})

    @action(detail=False, methods=["get"])
    def counts(self, request):
        # Deliberately ignore `status` here (even if the caller passes one) -
        # counts must reflect every tab, not just the active one.
        params_without_status = request.query_params.copy()
        params_without_status.pop("status", None)

        # The unfiltered shape is the hot path (every status-tab click hits
        # this with no other params) so it's the only one worth caching -
        # see core/redis_client.py. A request carrying search/date/city/etc
        # filters bypasses the cache entirely rather than risk serving one
        # filter combination's counts under another's key. The Dispatch
        # Hub spans several orgs, which that single-org cache was never
        # keyed for, so it always takes this uncached path too.
        cacheable = not any(v for v in params_without_status.values()) and not is_hub_request(
            request
        )
        if cacheable:
            return Response(self._counts_payload(request.organization_id, critical=True))

        qs = self._apply_filters(
            Order.objects.filter(**org_filter(request)), params_without_status
        )
        # Every tab's number in one query (services.order_counts).
        return Response(services.order_counts(qs, critical=True))

    @action(detail=False, methods=["get"])
    def warmup(self, request):
        """Load every Orders status tab (page 1) plus requested Dashboard
        ranges in one request. One DB connection, Redis filled, so the
        first paint is complete and a later tab click does not hit
        Postgres. Called again after a WebSocket invalidation.

        No-op in the Dispatch Hub: every cache this fills is keyed per
        single org (core/redis_client.py), and list()/counts()/dashboard()
        already compute directly - with nothing missing - whenever
        is_hub_request() is true, so there's nothing useful to pre-warm."""
        if is_hub_request(request):
            return Response({"counts": None, "lists": {}, "dashboards": {}})
        try:
            page_size = int(request.query_params.get("page_size") or OrderPagination.page_size)
        except (TypeError, ValueError):
            page_size = OrderPagination.page_size
        page_size = min(max(page_size, 1), OrderPagination.max_page_size)
        organization_id = request.organization_id

        counts = self._counts_payload(organization_id, critical=True)
        lists = {"all": self._tab_list_payload(request, "all", page_size)}
        # The Orders page's cards - the tabs it actually shows.
        for card in services.WORKFLOW_CARDS:
            lists[f"card:{card}"] = self._tab_list_payload(request, f"card:{card}", page_size)

        dashboards = {}
        for raw in request.query_params.getlist("dash"):
            if "|" not in raw:
                continue
            date_from, date_to = raw.split("|", 1)
            cached = get_cached_dashboard(organization_id, date_from, date_to)
            if cached is not None:
                dashboards[f"{date_from}|{date_to}"] = cached
                continue
            qs = self._apply_filters(
                Order.objects.filter(organization_id=organization_id),
                {"date_from": date_from, "date_to": date_to},
            )
            payload = self._dashboard_payload(qs)
            set_cached_dashboard(organization_id, date_from, date_to, payload)
            dashboards[f"{date_from}|{date_to}"] = payload

        return Response({"counts": counts, "lists": lists, "dashboards": dashboards})

    @action(
        detail=False,
        methods=["post"],
        url_path="import-csv",
        parser_classes=[MultiPartParser, FormParser],
    )
    def import_csv(self, request):
        """Applies a courier/settlement sheet onto existing orders.

        `courier` (smartlane / postex / barqraftar) says the sheet is that
        courier's own portal export - see importers.COURIER_SHEETS; without
        it the sheet is the courier aggregator's.

        Defaults to a dry run - the caller must pass apply=true to actually
        write, so the UI can show what would change first.
        """
        courier = str(request.data.get("courier") or "").strip().lower()
        if courier and courier not in importers.COURIER_SHEETS and courier != importers.STATUS_UPDATE_SHEET:
            return Response(
                {"detail": f"Unknown courier sheet {courier!r}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        organization_id = request.organization_id
        if is_hub_request(request):
            # Order numbers are only unique per store, so a Hub import has
            # to name the one store the sheet belongs to.
            organization_id = str(request.data.get("store") or "")
            if organization_id not in {str(o) for o in request.organization_ids}:
                return Response(
                    {"detail": "Choose which Dispatch Hub store this sheet is for."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        upload = request.FILES.get("file")
        if not upload:
            return Response(
                {"detail": "Attach a CSV file as 'file'"}, status=status.HTTP_400_BAD_REQUEST
            )

        def _flag(name):
            return str(request.data.get(name, "")).lower() in ("1", "true", "yes")

        try:
            result = _with_tenant_context(
                organization_id,
                lambda: importers.run_import(
                    organization_id,
                    upload,
                    dry_run=not _flag("apply"),
                    overwrite_final=_flag("overwrite_final"),
                    courier=courier,
                    actor_user_id=request.user_id,
                ),
            )
        except UnicodeDecodeError:
            return Response(
                {"detail": "Could not read the file - please upload a UTF-8 CSV."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(result)

    @action(detail=False, methods=["get"], url_path="import-template")
    def import_template(self, request):
        """The blank CSV a manual store fills in and re-uploads to import-orders.
        In the Dispatch Hub / All Orders it starts with a Store ID column."""
        response = HttpResponse(
            order_importer.template_csv(with_store_id=is_hub_request(request)), content_type="text/csv"
        )
        response["Content-Disposition"] = 'attachment; filename="order_import_template.csv"'
        return response

    @action(
        detail=False,
        methods=["post"],
        url_path="import-orders",
        parser_classes=[MultiPartParser, FormParser],
    )
    def import_orders(self, request):
        """Creates new orders from a spreadsheet (manual stores - no
        Shopify/webhook feed). Unlike import-csv above, this one CREATES
        rows rather than updating existing ones; see oms.order_importer.

        Defaults to a dry run - the caller must pass apply=true to write.
        """
        upload = request.FILES.get("file")
        if not upload:
            return Response(
                {"detail": "Attach a CSV file as 'file'"}, status=status.HTTP_400_BAD_REQUEST
            )

        apply = str(request.data.get("apply", "")).lower() in ("1", "true", "yes")
        # "Also create on Shopify": a few orders a call, from position
        # `start` - the popup calls again with the reply's `next` until it's
        # None (order_importer, "Order numbers" section).
        on_shopify = str(request.data.get("on_shopify", "")).lower() in ("1", "true", "yes")
        try:
            start = max(int(request.data.get("start") or 0), 0)
        except (TypeError, ValueError):
            start = 0
        # Dispatch Hub / All Orders: one file, several stores - each row's
        # Store ID says which (order_importer.apply_import_multi).
        if is_hub_request(request):
            try:
                if apply:
                    result = order_importer.apply_import_multi(
                        request.organization_ids, upload,
                        on_shopify=on_shopify, start=start, actor_user_id=request.user_id,
                    )
                else:
                    result = order_importer.preview_import_multi(request.organization_ids, upload)
            except UnicodeDecodeError:
                return Response(
                    {"detail": "Could not read the file - please upload a UTF-8 CSV."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(result)
        try:
            if apply:
                # The store's own name - not a separate "Manual" store.
                shop_label = services.default_store_name(request.organization_id)
                result = order_importer.apply_import(
                    request.organization_id, upload, shop_label=shop_label,
                    on_shopify=on_shopify, start=start, actor_user_id=request.user_id,
                )
            else:
                result = order_importer.preview_import(request.organization_id, upload)
        except UnicodeDecodeError:
            return Response(
                {"detail": "Could not read the file - please upload a UTF-8 CSV."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(result)

    @action(detail=False, methods=["get"], url_path="returns-summary")
    def returns_summary(self, request):
        """Counts for the returns desk, split three ways: not yet scanned,
        scanned and good (restocked), scanned and bad (damaged, never
        touches inventory - see wms.services.restock_from_return).
        `received` only counts the good outcome, matching what the desk's
        "Received" card means to a warehouse operator."""
        # Drop `received`/`return_condition` before filtering - these
        # counts must describe every bucket, not just whichever one is
        # currently being viewed.
        params = request.query_params.copy()
        params.pop("received", None)
        params.pop("return_condition", None)
        if params.get("export") == "csv":
            return self._returns_csv(request, params)
        qs = self._apply_filters(
            Order.objects.filter(status="returned", **org_filter(request)),
            params,
        )
        returned = qs.count()
        received_all = qs.filter(return_received_at__isnull=False).count()
        received = qs.filter(return_received_at__isnull=False, return_condition="good").count()
        damaged = qs.filter(return_received_at__isnull=False, return_condition="bad").count()
        # Return in Transit - the courier is bringing it back, it isn't
        # Returned yet, so it can't have been received.
        not_received = self._apply_filters(
            services.card_queryset(Order.objects.filter(**org_filter(request)), "return_in_transit"),
            params,
        ).count()

        # Separate from the three buckets above - these orders haven't
        # reached status="returned" yet, so they're outside `qs` entirely.
        in_progress_qs = self._apply_filters(
            Order.objects.filter(
                return_in_progress_at__isnull=False, **org_filter(request)
            ).exclude(status="returned"),
            params,
        )
        # The desk's cards (user, 2026-11-26): Return in Transit parcels can
        # be received too - Total = In Transit (not received) + Awaiting
        # Scan + Received (either).
        desk = self._apply_filters(
            services.card_queryset(Order.objects.filter(**org_filter(request)), "all_returns"), params,
        ).aggregate(
            total=Count("id"),
            transit_waiting=Count("id", filter=Q(status__in=services.RETURNABLE_STATUSES,
                                                 return_received_at__isnull=True)),
            received=Count("id", filter=Q(return_received_at__isnull=False)),
            received_in_transit=Count("id", filter=Q(status__in=services.RETURNABLE_STATUSES,
                                                     return_received_at__isnull=False)),
        )
        return Response(
            {
                # The Reports page's tiles - Returned orders, as before.
                "total_returns": returned,
                "awaiting_scan": returned - received_all,
                "received_all": received_all,
                "not_received": not_received,
                # Received split by outcome - all good vs. any damaged/lost.
                "received": received,
                "damaged": damaged,
                "return_in_progress": in_progress_qs.count(),
                # The Returns Desk's cards.
                "desk_total": desk["total"],
                "desk_in_transit": desk["transit_waiting"],
                "desk_awaiting_scan": returned - received_all,
                "desk_received": desk["received"],
                "desk_received_in_transit": desk["received_in_transit"],
            }
        )

    def _returns_csv(self, request, params):
        """Day-by-day breakdown for the Report page, bucketed by
        returned_at (the day the courier reported it back) - return-in-
        progress orders aren't in that queryset yet (see returns_summary),
        so they're tallied separately by return_in_progress_at and merged
        into the same date rows."""
        qs = self._apply_filters(
            Order.objects.filter(status="returned", **org_filter(request)),
            params,
        ).annotate(_date=Coalesce(TruncDate("returned_at"), TruncDate("created_at")))
        by_day = qs.values("_date").annotate(
            total=Count("id"),
            good=Count("id", filter=Q(return_received_at__isnull=False, return_condition="good")),
            bad=Count("id", filter=Q(return_received_at__isnull=False, return_condition="bad")),
        )

        in_progress_qs = self._apply_filters(
            Order.objects.filter(
                return_in_progress_at__isnull=False, **org_filter(request)
            ).exclude(status="returned"),
            params,
        ).annotate(_date=Coalesce(TruncDate("return_in_progress_at"), TruncDate("created_at")))
        in_progress_by_day = dict(
            in_progress_qs.values_list("_date").annotate(n=Count("id"))
        )

        rows_by_date = {}
        for row in by_day:
            rows_by_date[row["_date"]] = row
        for date, n in in_progress_by_day.items():
            rows_by_date.setdefault(date, {"total": 0, "good": 0, "bad": 0})["in_progress"] = n

        header = [
            "Date", "Total Returns", "Return in Progress",
            "Received (Good)", "Received (Bad)", "Awaiting Scan",
        ]

        def rows():
            yield header
            for date in sorted(rows_by_date, key=lambda d: (d is None, d)):
                row = rows_by_date[date]
                total = row.get("total", 0)
                good = row.get("good", 0)
                bad = row.get("bad", 0)
                yield [
                    date.isoformat() if date else "",
                    total,
                    row.get("in_progress", 0),
                    good,
                    bad,
                    total - good - bad,
                ]

        class Echo:
            def write(self, value):
                return value

        writer = csv.writer(Echo())
        response = streaming_response(
            (writer.writerow(row) for row in rows()), content_type="text/csv"
        )
        date_from = request.query_params.get("date_from") or "all"
        date_to = request.query_params.get("date_to") or "all"
        response["Content-Disposition"] = f'attachment; filename="returns_report_{date_from}_to_{date_to}.csv"'
        return response

    @action(detail=False, methods=["get"])
    def dashboard(self, request):
        extra = [
            v
            for k, v in request.query_params.items()
            if k not in ("date_from", "date_to") and v
        ]
        # Dashboard caching is keyed per single org - a Hub request always
        # computes directly, same as counts()/list() above.
        cacheable = not extra and not is_hub_request(request)
        date_from = request.query_params.get("date_from") or ""
        date_to = request.query_params.get("date_to") or ""
        if cacheable:
            cached = get_cached_dashboard(request.organization_id, date_from, date_to)
            if cached is not None:
                return Response(cached)

        queryset = self._apply_filters(
            Order.objects.filter(**org_filter(request)), request.query_params
        )
        payload = self._dashboard_payload(queryset)
        if cacheable:
            set_cached_dashboard(request.organization_id, date_from, date_to, payload)
        return Response(payload)

    def _order_orgs_in_hub(self, request, order_ids):
        """{order_id: organization_id} for exactly the selected ids that
        belong to one of the Hub's own stores - used to split a batch
        BarqRaftar call (which only takes one org at a time) into one call
        per store, without trusting ids the client sent but doesn't
        actually have Hub access to."""
        rows = Order.objects.filter(id__in=order_ids, **org_filter(request)).values_list(
            "id", "organization_id"
        )
        return {str(oid): str(org_id) for oid, org_id in rows}

    @action(detail=False, methods=["get"], url_path="dispatch-hub-membership")
    def dispatch_hub_membership(self, request):
        """Whether the caller's own store is on the Dispatch Hub - the Orders
        page offers "Send for dispatch" only when it is."""
        from core.models import DispatchHubStore

        if is_hub_request(request):
            return Response({"in_dispatch_hub": False})
        return Response(
            {
                "in_dispatch_hub": DispatchHubStore.objects.filter(
                    organization_id=request.organization_id
                ).exists()
            }
        )

    @action(detail=False, methods=["post"], url_path="bulk-action")
    def bulk_action(self, request):
        action_name = request.data.get("action")
        order_ids = request.data.get("order_ids") or []
        params = request.data.get("params") or {}
        # A Hub booking tags each order "by FynkTech" as soon as it's booked
        # (Order.save) - _record_hub_booking at the end stays as a backstop.
        booking = action_name in _BOOKING_ACTIONS or action_name == "change_courier"
        token = current_hub_booking.set(is_hub_request(request) and booking)
        try:
            response = self._bulk_action(request, action_name, order_ids, params)
        finally:
            current_hub_booking.reset(token)
        # (user, 2026-11-23) Each booking click is a batch - one per store -
        # of exactly the orders it booked; the skipped ones aren't in it.
        results = getattr(response, "data", None)
        if booking and isinstance(results, dict) and isinstance(results.get("results"), list):
            from .batch_services import record_booking_batches

            booked = _valid_uuids(r.get("order_id") for r in results["results"] if r.get("success"))
            results["batches"] = record_booking_batches(booked, actor_user_id=request.user_id)
        return response

    def _bulk_action(self, request, action_name, order_ids, params):
        # Booked in one batch (not per order through BULK_ACTIONS below) so
        # that "create a pickup request" on a multi-order booking makes ONE
        # pickup request, not one per order - see
        # integrations.barqraftar.services.book_orders, whose result shape
        # matches BULK_ACTIONS' own loop exactly (including
        # error_code="insufficient_stock"), so the stock-shortage modal and
        # its force-retry need no frontend changes. book_orders() takes one
        # org at a time, so a Dispatch Hub selection spanning several
        # stores is split into one batch call per store and the per-order
        # results merged back into a single list, same shape either way.
        # "push_to_postex" (integrations.postex.services.book_orders) rides
        # the same per-store split - same result shape, same one-org-at-a-
        # time constraint.
        # In the Dispatch Hub both book through FynkTech's own account
        # (via_platform - decided here, never by the client), and only for
        # stores whose request for that courier was approved.
        # "push_to_postex_oms" / "push_to_barqraftar_oms" are a store booking
        # its own orders through FynkTech's account (OMS Courier) - same
        # approval check.
        # An organization with "Stop If No Stock" on
        # (Organization.stop_when_no_stock) gets no booking without the stock
        # for it - "process anyway" (force) isn't honoured; a short order
        # stays in Approved, tagged Stock Not Available
        # (services.flag_stock_shortages). Any other organization's orders
        # are booked whatever the stock: it's still deducted, so it can go
        # negative.
        if action_name in _BOOKING_ACTIONS or action_name == "change_courier":
            params = {k: v for k, v in params.items() if k != "force"}

        # Limited stock goes to prepaid orders first, then oldest first
        # (services.allocate_stock); the orders it can't cover are refused
        # here, before any courier is asked.
        # In the Dispatch Hub that check is strict: nothing reaches Assigning
        # Courier unless its stock is confirmed in the store's warehouse - a
        # store with no warehouse, or an item with no SKU, is refused too
        # (wms.services.check_order_stock). That covers both ways in: a
        # courier booking from Approved (Awaiting Courier), and Dispatch /
        # Queue for dispatch on a Self Delivered order.
        stock_refused = []
        hub = is_hub_request(request)
        if action_name in _BOOKING_ACTIONS:
            order_ids, stock_refused = self._allocate_stock(request, order_ids, strict=hub)
        elif hub and action_name in ("dispatch", "queue_for_dispatch"):
            order_ids, stock_refused = self._allocate_stock(
                request, order_ids, statuses=("approved",), strict=True
            )

        if action_name in COURIER_BATCH_ACTIONS:
            results = self._courier_batch_action(request, action_name, order_ids, params) + stock_refused
            services.flag_stock_shortages(results)
            _record_hub_booking(request, action_name, results)
            return Response({"results": results})
        if action_name == "change_courier":
            target = CHANGE_COURIER_TARGETS.get(str(params.get("courier") or ""))
            if not target:
                return Response(
                    {"detail": "Pick the courier to book with instead."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Leopards picked: its Service (Overnight / OverLand) goes along.
            extra = {"service": params.get("service")} if target[0] in ("push_to_leopards", "push_to_leopards_oms") else {}
            return Response({"results": self._change_courier(request, order_ids, target, extra=extra)})

        handler = BULK_ACTIONS.get(action_name)
        if not handler:
            return Response(
                {"detail": f"Unknown action {action_name!r}"}, status=status.HTTP_400_BAD_REQUEST
            )
        if action_name == "cancel" and not str((params or {}).get("reason") or "").strip():
            return Response(
                {"detail": "A cancellation reason is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        if action_name == "push_to_smartlane" and is_hub_request(request):
            # Through FynkTech's own account - decided here, never by params.
            handler = _hub_push_to_smartlane

        results = self._run_per_order(request, action_name, handler, order_ids, params) + stock_refused
        services.flag_stock_shortages(results)
        _record_hub_booking(request, action_name, results)
        return Response({"results": results})

    def _allocate_stock(self, request, order_ids, *, statuses=("awaiting_assigning",), strict=False):
        """(order ids to book, in stock priority order; insufficient_stock
        results for the rest). Only orders in `statuses` (still waiting for
        a courier, by default) take part - any other is passed through for
        the action to refuse with its own reason, and so is every order of
        an organization that doesn't stop on stock. strict: see
        wms.services.check_order_stock."""
        orders = list(
            Order.objects.filter(id__in=order_ids, status__in=statuses, **org_filter(request))
            .filter(organization_id__in=stock_stop_stores())
            .prefetch_related("items")
        )
        fits, short = services.allocate_stock(orders, strict=strict)
        waiting = {str(o.id) for o in orders}
        ids = [str(o.id) for o in fits] + [str(oid) for oid in order_ids if str(oid) not in waiting]
        refused = [
            {
                "order_id": str(order.id), "order_number": order.order_number, "success": False,
                "error": str(InsufficientStock(shortages)),
                "error_code": "insufficient_stock", "shortages": shortages,
            }
            for order, shortages in short
        ]
        return ids, refused

    def _change_courier(self, request, order_ids, target, extra=None):
        """Cancels each order's booking with its current courier, then books
        it with the picked one. The old booking goes first, and an order
        whose courier won't cancel (already picked up, API down) is left
        exactly as it was - never booked twice. One whose old booking was
        cancelled but whose new booking then failed is back in Approved,
        tagged Courier Change Failed, with no tracking number at all rather
        than the stale one."""
        booking_action, booking_params, courier_name, via_platform = target
        reason = f"Change courier to {courier_name}"
        actor = request.user_id
        orders_by_id = {
            str(order.id): order
            for order in Order.objects.filter(id__in=order_ids, **org_filter(request)).select_related(
                "courier"
            )
        }
        results = []
        unbooked = []
        for order_id in order_ids:
            order = orders_by_id.get(str(order_id))
            if not order:
                results.append({"order_id": order_id, "success": False, "error": "Not found"})
                continue
            current = (order.courier.name if order.courier_id else "").strip().lower()
            if current == courier_name.lower() and bool(order.platform_reference) == via_platform:
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": f"Already booked with {courier_name}.",
                    }
                )
                continue
            try:
                _with_tenant_context(
                    order.organization_id,
                    lambda order=order: services.unbook_from_assigning(
                        order, flag=services.FLAG_COURIER_CHANGE_FAILED, reason=reason,
                        actor_user_id=actor,
                    ),
                )
                unbooked.append(str(order.id))
            except (services.InvalidTransition, services.SmartlaneBookingError,
                    BarqRaftarBookingError, PostExBookingError, LeopardsBookingError) as exc:
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": f"Old booking not cancelled, nothing changed - {exc}",
                    }
                )
            except Exception as exc:  # noqa: BLE001 - reported per order, like _run_per_order
                logger.exception("Change courier failed for order %s", order.order_number)
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": f"Old booking not cancelled - {exc.__class__.__name__}: {exc}",
                    }
                )
        if not unbooked:
            return results

        # force: the stock these orders held was only just put back by the
        # cancel above - they already had it.
        params = {**booking_params, **(extra or {}), "force": True}
        if booking_action in COURIER_BATCH_ACTIONS:
            booked = self._courier_batch_action(request, booking_action, unbooked, params)
        else:
            handler = (
                _hub_push_to_smartlane if is_hub_request(request) else BULK_ACTIONS[booking_action]
            )
            booked = self._run_per_order(request, booking_action, handler, unbooked, params)
        _record_hub_booking(request, booking_action, booked)
        numbers = {oid: order.order_number for oid, order in orders_by_id.items()}
        for row in booked:
            row = {**row, "order_number": row.get("order_number") or numbers.get(str(row["order_id"]), "")}
            if not row.get("success"):
                row["error"] = (
                    f"Old booking cancelled, but booking with {courier_name} failed - "
                    f"{row.get('error') or 'unknown error'}. It's back in Approved; book it again."
                )
                row.pop("error_code", None)
            results.append(row)
        return results

    def _courier_batch_action(self, request, action_name, order_ids, params):
        """The BarqRaftar/PostEx/Leopards batch actions (see bulk_action) - per-order
        results, same shape as BULK_ACTIONS' loop."""
        from integrations.barqraftar import services as barqraftar_services
        from integrations.leopards import services as leopards_services
        from integrations.models import OmsCourierEnrollment
        from integrations.postex import services as postex_services

        hub = is_hub_request(request)
        org_by_order = (
            self._order_orgs_in_hub(request, order_ids)
            if hub
            else {str(oid): request.organization_id for oid in order_ids}
        )
        by_org = {}
        for order_id in order_ids:
            org_id = org_by_order.get(str(order_id))
            if org_id:
                by_org.setdefault(org_id, []).append(order_id)

        results = []
        for org_id, ids in by_org.items():
            if action_name == "auto_book":
                # Split by the couriers' city lists, then each part books
                # exactly as its own courier's button would.
                barqraftar_ids, postex_ids, unmatched_ids, error = _with_tenant_context(
                    org_id,
                    lambda ids=ids, org_id=org_id: services.auto_book_routes(org_id, ids, via_platform=hub),
                )
                if error:
                    results += [{"order_id": str(oid), "success": False, "error": error} for oid in ids]
                    continue
                if barqraftar_ids:
                    results += self._courier_batch_action(request, "push_to_barqraftar", barqraftar_ids, params)
                if postex_ids:
                    results += self._courier_batch_action(request, "push_to_postex", postex_ids, params)
                # Just "City Issue" (oms.error_labels, user 2026-12-09); the
                # order still gets its No City Matched tag.
                results += [
                    {"order_id": str(oid), "success": False, "error": CITY_ISSUE}
                    for oid in unmatched_ids
                ]
            elif action_name in ("push_to_postex", "push_to_postex_oms"):
                via_platform = hub or action_name == "push_to_postex_oms"
                refused = via_platform and _oms_courier_refusals(
                    org_id, ids, OmsCourierEnrollment.COURIER_POSTEX
                )
                if refused:
                    results += refused
                    continue
                results += _with_tenant_context(
                    org_id,
                    lambda ids=ids, org_id=org_id, via_platform=via_platform: postex_services.book_orders(
                        org_id, ids, actor_user_id=request.user_id,
                        force=bool(params.get("force")), via_platform=via_platform,
                    ),
                )
            elif action_name in ("push_to_leopards", "push_to_leopards_oms"):
                via_platform = hub or action_name == "push_to_leopards_oms"
                refused = via_platform and _oms_courier_refusals(
                    org_id, ids, OmsCourierEnrollment.COURIER_LEOPARDS
                )
                if refused:
                    results += refused
                    continue
                results += _with_tenant_context(
                    org_id,
                    lambda ids=ids, org_id=org_id, via_platform=via_platform: leopards_services.book_orders(
                        org_id, ids, actor_user_id=request.user_id,
                        force=bool(params.get("force")), via_platform=via_platform,
                        # Picked in Book with Leopards for these orders only;
                        # none -> the Booking Settings' Number of pieces.
                        pieces=leopards_services.piece_choice((params or {}).get("pieces")),
                        # Overnight (default) / OverLand, picked in Assign
                        # Courier for these orders.
                        service=leopards_services.service_choice((params or {}).get("service")),
                    ),
                )
            elif action_name in ("push_to_barqraftar", "push_to_barqraftar_oms"):
                via_platform = hub or action_name == "push_to_barqraftar_oms"
                refused = via_platform and _oms_courier_refusals(
                    org_id, ids, OmsCourierEnrollment.COURIER_BARQRAFTAR
                )
                if refused:
                    results += refused
                    continue
                results += _with_tenant_context(
                    org_id,
                    lambda ids=ids, org_id=org_id, via_platform=via_platform: barqraftar_services.book_orders(
                        org_id, ids, actor_user_id=request.user_id,
                        force=bool(params.get("force")), via_platform=via_platform,
                    ),
                )
            else:
                results += _with_tenant_context(
                    org_id,
                    lambda ids=ids, org_id=org_id: barqraftar_services.mark_ready_for_pickup(
                        org_id, ids
                    ),
                )
        missing = set(str(oid) for oid in order_ids) - set(org_by_order)
        results += [
            {"order_id": order_id, "success": False, "error": "Not found"}
            for order_id in missing
        ]
        return results

    def _run_per_order(self, request, action_name, handler, order_ids, params):
        """Runs `handler` on each order, collecting per-order results -
        every failure is reported for its own order, never a 500."""
        from . import approval_checks

        orders_by_id = {
            str(order.id): order
            for order in Order.objects.filter(id__in=order_ids, **org_filter(request))
        }
        # The approval checks' city list / SKU-list lookups once for the
        # whole action, not once per order (approval_checks.batch).
        with approval_checks.batch(cities=[o.city for o in orders_by_id.values()]):
            return self._run_each(request, action_name, handler, order_ids, params, orders_by_id)

    def _run_each(self, request, action_name, handler, order_ids, params, orders_by_id):
        actor = request.user_id
        results = []
        for order_id in order_ids:
            order = orders_by_id.get(str(order_id))
            if not order:
                results.append({"order_id": order_id, "success": False, "error": "Not found"})
                continue
            try:
                # Narrows the ORM to this order's own store for the
                # handler's duration - a no-op outside the Dispatch Hub
                # (already the same single org), required inside it (the
                # ambient context there spans every Hub store at once).
                _with_tenant_context(order.organization_id, lambda: handler(order, params, actor))
                results.append({"order_id": order_id, "success": True})
            except InsufficientStock as exc:
                # Structured rather than a flat message: the UI needs the
                # per-SKU shortage detail to show what's short.
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": str(exc),
                        "error_code": "insufficient_stock",
                        "shortages": exc.shortages,
                    }
                )
            # BarqRaftarBookingError reaches here via the "cancel" handler
            # below (services.cancel_order can now raise it - see that
            # function's BarqRaftar branch) and via "abandon_booking" if it
            # were ever pointed at a BarqRaftar order; push_to_barqraftar
            # itself never reaches this loop at all (see the special case
            # above).
            except (services.InvalidTransition, services.SmartlaneBookingError,
                    BarqRaftarBookingError, PostExBookingError, LeopardsBookingError) as exc:
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": str(exc),
                    }
                )
            except KeyError as exc:
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": f"Missing required parameter {exc}.",
                    }
                )
            except Exception as exc:  # noqa: BLE001 - see below
                # Anything unforeseen (a courier row that no longer exists, a
                # Smartlane response we couldn't parse, a DB error on one
                # row) used to escape to DRF and 500 the whole request, so
                # the UI could only say "Bulk action failed" with no reason.
                # Report it per order like every other failure instead, and
                # log the traceback so the cause is still recoverable.
                logger.exception(
                    "Bulk action %s failed for order %s", action_name, order.order_number
                )
                results.append(
                    {
                        "order_id": order_id,
                        "order_number": order.order_number,
                        "success": False,
                        "error": f"{exc.__class__.__name__}: {exc}",
                    }
                )
        return results

    def _resolve_scan_org(self, request, order_number):
        """Which store `order_number` belongs to - request.organization_id
        normally, or (order_number being unique per store, not globally)
        whichever one Hub store actually has it when operating the
        Dispatch Hub. Returns (organization_id, result_dict | None)."""
        if not is_hub_request(request):
            return request.organization_id, None
        matches = list(
            Order.objects.filter(order_number=order_number, **org_filter(request))
            .values_list("organization_id", flat=True)
            .distinct()
        )
        if not matches:
            return None, {"success": False, "reason": "not_found", "order_number": order_number}
        if len(matches) > 1:
            return None, {
                "success": False,
                "reason": "That order number exists in more than one Hub store - open the "
                "specific store to scan it.",
                "order_number": order_number,
            }
        return str(matches[0]), None

    @action(detail=False, methods=["post"], url_path="scan-dispatch")
    def scan_dispatch(self, request):
        # A scanner's QR text ("CN,code,COD" on Leopards' slip) - see oms/scan_codes.py.
        order_number = scanned_code(request.data.get("order_number"))
        if not order_number:
            return Response({"detail": "order_number is required"}, status=status.HTTP_400_BAD_REQUEST)
        organization_id, error = self._resolve_scan_org(request, order_number)
        if error:
            return Response(error)
        result = _with_tenant_context(
            organization_id,
            lambda: services.scan_dispatch(
                organization_id=organization_id,
                order_number=order_number,
                tracking_number=scanned_code(request.data.get("tracking_number")),
                actor_user_id=request.user_id,
            ),
        )
        return Response(result)

    @action(detail=False, methods=["post"], url_path="scan-pack")
    def scan_pack(self, request):
        """Assigning Courier's Scan - a parcel's barcode (tracking number,
        or else order number) marks it Packed (services.scan_pack). Leopards'
        QR text ("CN,code,COD") is cut down to the CN - oms/scan_codes.py."""
        code = scanned_code(request.data.get("code"))
        if not code:
            return Response({"detail": "code is required"}, status=status.HTTP_400_BAD_REQUEST)
        numbers = [code] if code.startswith("#") else [code, f"#{code}"]
        candidates = list(
            Order.objects.filter(
                Q(tracking_number=code) | Q(order_number__in=numbers), **org_filter(request)
            ).select_related("courier")[:5]
        )
        # The label's barcode is the tracking number, so that match wins
        # over an order number that happens to read the same.
        by_tracking = [o for o in candidates if o.tracking_number == code]
        matches = by_tracking or candidates
        if len(matches) > 1:
            return Response(
                {
                    "success": False,
                    "order_number": code,
                    "reason": "More than one order has this code - open the order to pack it.",
                }
            )
        order = matches[0] if matches else None
        if order is None:
            return Response(services.scan_pack(None, code=code))
        return Response(
            _with_tenant_context(
                order.organization_id,
                lambda: services.scan_pack(
                    order, code=code, actor_user_id=request.user_id,
                    actor_email=getattr(request, "auth_email", "") or "",
                ),
            )
        )

    @action(detail=False, methods=["post"], url_path="scan-return")
    def scan_return(self, request):
        order_number = scanned_code(request.data.get("order_number"))
        if not order_number:
            return Response({"detail": "order_number is required"}, status=status.HTTP_400_BAD_REQUEST)
        organization_id, error = self._resolve_scan_org(request, order_number)
        if error:
            return Response(error)
        result = _with_tenant_context(
            organization_id,
            lambda: services.scan_return(
                organization_id=organization_id,
                order_number=order_number,
                reason=(request.data.get("reason") or "").strip(),
                actor_user_id=request.user_id,
            ),
        )
        return Response(result)

    def _print_document_html(self, order, title):
        items_rows = "".join(
            f"<tr><td>{item.product_name}</td><td>{item.quantity}</td></tr>"
            for item in order.items.all()
        ) or "<tr><td colspan='2'>No items</td></tr>"
        address = " ".join(filter(None, [order.address_line1, order.address_line2]))
        return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title} - {order.order_number}</title>
<style>
  body {{ font-family: Arial, sans-serif; color: #0f172a; padding: 32px; max-width: 640px; margin: 0 auto; }}
  h1 {{ font-size: 20px; margin: 0 0 4px; }}
  .sub {{ color: #64748b; font-size: 13px; margin-bottom: 20px; }}
  .tracking {{ font-family: 'Courier New', monospace; font-size: 22px; font-weight: bold;
    letter-spacing: 2px; background: #f1f5f9; padding: 10px 14px; border-radius: 6px; display: inline-block; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 16px; }}
  th, td {{ text-align: left; padding: 6px 4px; border-bottom: 1px solid #e2e8f0; font-size: 13px; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 16px; font-size: 13px; }}
  .label {{ color: #64748b; font-size: 11px; text-transform: uppercase; }}
  .print-btn {{ margin-top: 24px; padding: 8px 16px; }}
  @media print {{ .print-btn {{ display: none; }} }}
</style></head>
<body>
  <h1>{title}</h1>
  <p class="sub">Order {order.order_number} &middot; {order.courier.name if order.courier_id else "Smartlane"}</p>
  <div class="tracking">{order.tracking_number or "No tracking number"}</div>
  <div class="grid">
    <div><div class="label">Customer</div>{order.customer_name}</div>
    <div><div class="label">Phone</div>{order.customer_phone}</div>
    <div><div class="label">Address</div>{address}</div>
    <div><div class="label">City</div>{order.city}</div>
    <div><div class="label">Amount</div>Rs {order.amount_receivable}</div>
    <div><div class="label">Payment</div>{order.payment_gateway.upper()}</div>
  </div>
  <table><thead><tr><th>Item</th><th>Qty</th></tr></thead><tbody>{items_rows}</tbody></table>
  <button class="print-btn" onclick="window.print()">Print</button>
</body></html>"""

    @action(detail=True, methods=["get"])
    def loadsheet(self, request, pk=None):
        # Downloading no longer transitions the order - it stays visibly
        # "Ready to Print" through as many downloads as needed, only a
        # real dispatch signal moves it on. See ALLOWED_TRANSITIONS.
        order = self.get_object()
        return HttpResponse(self._print_document_html(order, "Loadsheet"), content_type="text/html")

    @action(detail=True, methods=["get"], url_path="airway-bill")
    def airway_bill(self, request, pk=None):
        order = self.get_object()
        return HttpResponse(self._print_document_html(order, "Airway Bill"), content_type="text/html")

    def _smartlane_connection_or_error(self, orders):
        """The one account these orders were booked through - Smartlane only
        prints an account's own consignments, so orders split across the
        org's own Smartlane and OMS Courier have to be printed separately."""
        from integrations.models import SmartlaneConnection

        connections = {}
        for order in orders:
            connection = SmartlaneConnection.for_order(order)
            if connection:
                connections[connection.id] = connection
        if not connections:
            return None, Response(
                {"detail": "Connect Smartlane from the Integrations page first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(connections) > 1:
            names = " and ".join(sorted(c.courier_name for c in connections.values()))
            return None, Response(
                {"detail": f"These orders were booked through {names} - print each one separately."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return next(iter(connections.values())), None

    @staticmethod
    def _group_orders_by_org(orders):
        """[(organization_id, orders)] - one group per store, and a store's
        Dispatch Hub bookings through FynkTech's own account (Order.
        platform_reference) in a group of their own, since that account
        prints them. Preserves first-seen order so a single-store selection
        (the overwhelming common case, including every non-Hub request)
        takes exactly the same path it always did - one group, no merge."""
        groups = {}
        for order in orders:
            key = (str(order.organization_id), bool(order.platform_reference))
            groups.setdefault(key, []).append(order)
        return [(key[0], group) for key, group in groups.items()]

    @staticmethod
    def _merge_pdfs(pdf_byte_list):
        """One store's selection never reaches this - only a Dispatch Hub
        print spanning several stores' own Smartlane accounts does, each
        rendered separately (Smartlane has no multi-account batch call)
        and stitched together here, same pypdf pattern BarqRaftar's label
        merge already uses (integrations/barqraftar/views.py)."""
        if len(pdf_byte_list) == 1:
            return pdf_byte_list[0]
        from pypdf import PdfWriter

        writer = PdfWriter()
        for pdf_bytes in pdf_byte_list:
            writer.append(fileobj=io.BytesIO(pdf_bytes))
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()

    def _save_print_batch(self, *, organization_id, kind, courier, order_numbers, content, content_type, actor_user_id):
        """See oms.batch_services.save_print_batch - shared with PostEx's
        and BarqRaftar's print views."""
        from .batch_services import save_print_batch

        save_print_batch(
            organization_id=organization_id, kind=kind, courier=courier, order_numbers=order_numbers,
            content=content, content_type=content_type, actor_user_id=actor_user_id,
        )

    @action(detail=False, methods=["post"], url_path="smartlane-airway-bill")
    def smartlane_airway_bill(self, request):
        """Real airway bill PDF for the given orders, rendered from
        Smartlane's own portal page (see smartlane_client.render_airway_
        bill_pdf) - matches whichever courier Smartlane actually booked
        (Leopards, BarqRaftar, ...), not a local guess.

        A Dispatch Hub selection can span several stores, each printed
        through its own Smartlane account - rendered one store at a time
        and merged into one PDF (see _group_orders_by_org/_merge_pdfs); a
        single-store selection (every non-Hub request) takes the same one
        group, no-merge path it always did."""
        order_ids = request.data.get("order_ids") or []
        if not order_ids:
            return Response({"detail": "order_ids is required"}, status=status.HTTP_400_BAD_REQUEST)

        orders = list(
            Order.objects.filter(id__in=order_ids, **org_filter(request)).select_related("courier")
        )
        if not orders:
            return Response({"detail": "No matching orders"}, status=status.HTTP_404_NOT_FOUND)

        pdf_parts, error = self._render_smartlane_airway_bills(orders, request.user_id)
        if error:
            return error
        return HttpResponse(self._merge_pdfs(pdf_parts), content_type="application/pdf")

    def _render_smartlane_airway_bills(self, orders, actor_user_id, problems=None):
        """Returns (pdf parts, error response), one store at a time. With
        `problems` (the Dispatch Hub's print-by-courier) a store that fails
        is skipped and noted there, so the other stores still print."""
        from integrations import smartlane_client
        from integrations.models import SmartlaneConnection
        from integrations.print_groups import group_failed, nothing_printed

        pdf_parts = []
        for organization_id, org_orders in self._group_orders_by_org(orders):
            org_order_numbers = [o.order_number for o in org_orders]
            connection, error = self._smartlane_connection_or_error(org_orders)
            if error:
                if problems is None:
                    return None, error
                group_failed(problems, (error.data or {}).get("detail") or "failed", org_order_numbers)
                continue
            try:
                pdf_bytes = smartlane_client.render_airway_bill_pdf(
                    connection.api_key, [SmartlaneConnection.reference_for(o) for o in org_orders]
                )
            except smartlane_client.SmartlaneAPIError as exc:
                failure = group_failed(problems, exc, org_order_numbers)
                if failure:
                    return None, failure
                continue
            self._save_print_batch(
                organization_id=organization_id,
                kind="airway_bill",
                courier="",
                order_numbers=org_order_numbers,
                content=pdf_bytes,
                content_type="application/pdf",
                actor_user_id=actor_user_id,
            )
            pdf_parts.append(pdf_bytes)
        if not pdf_parts:
            return None, nothing_printed(problems)
        return pdf_parts, None

    @action(detail=False, methods=["post"], url_path="smartlane-load-sheet")
    def smartlane_load_sheet(self, request):
        """Real Smartlane-generated load sheet (PDF) for a single courier -
        Smartlane's api only generates one courier at a time, so 'All'
        isn't offered here until orders are known to share one courier;
        callers should let the user pick a specific courier (leopards is
        the only one confirmed live on this account so far)."""
        from integrations import smartlane_client
        from integrations.models import SmartlaneConnection

        courier = (request.data.get("courier") or "").strip().lower()
        order_ids = request.data.get("order_ids") or []
        start_date = request.data.get("start_date")
        end_date = request.data.get("end_date")
        if not courier:
            return Response({"detail": "courier is required"}, status=status.HTTP_400_BAD_REQUEST)
        if courier not in smartlane_client.SUPPORTED_COURIERS:
            return Response(
                {"detail": f"'{courier}' isn't available yet - coming soon."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not order_ids:
            # A date range names no orders to go by, so there's nothing to
            # group by store - the Hub has to be told which store's account
            # to use explicitly, same as create()/import-orders above.
            if is_hub_request(request):
                return Response(
                    {"detail": "Select specific orders to print across Dispatch Hub stores, or "
                               "open the specific store to print by date range."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            connected = SmartlaneConnection.objects.filter(
                organization_id=request.organization_id, is_connected=True
            )
            connection = (
                connected.filter(kind=SmartlaneConnection.KIND_OWN).first() or connected.first()
            )
            if not connection:
                return Response(
                    {"detail": "Connect Smartlane from the Integrations page first."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                pdf_bytes = smartlane_client.render_load_sheet_pdf(
                    connection.api_key, courier=courier, store_order_ids=None,
                    start_date=start_date, end_date=end_date,
                )
            except smartlane_client.SmartlaneAPIError as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
            self._save_print_batch(
                organization_id=request.organization_id,
                kind="loadsheet",
                courier=courier,
                order_numbers=[],
                content=pdf_bytes,
                content_type="application/pdf",
                actor_user_id=request.user_id,
            )
            # A date range names no orders, so none are moved to Awaiting
            # Dispatched - only a sheet for selected orders does that.
            return HttpResponse(pdf_bytes, content_type="application/pdf")

        orders = list(
            Order.objects.filter(id__in=order_ids, **org_filter(request)).select_related("courier")
        )
        if not orders:
            return Response({"detail": "No matching orders"}, status=status.HTTP_404_NOT_FOUND)

        pdf_parts, error = self._render_smartlane_load_sheets(
            orders, courier, request.user_id, start_date=start_date, end_date=end_date,
        )
        if error:
            return error
        return HttpResponse(self._merge_pdfs(pdf_parts), content_type="application/pdf")

    def _render_smartlane_load_sheets(self, orders, courier, actor_user_id, start_date=None, end_date=None):
        """One Smartlane courier's load sheets for `orders`, a store at a
        time. Hands the orders over. Returns (pdf parts, error response)."""
        from integrations import smartlane_client
        from integrations.models import SmartlaneConnection

        pdf_parts = []
        for organization_id, org_orders in self._group_orders_by_org(orders):
            connection, error = self._smartlane_connection_or_error(org_orders)
            if error:
                return None, error
            org_order_numbers = [o.order_number for o in org_orders]
            try:
                pdf_bytes = smartlane_client.render_load_sheet_pdf(
                    connection.api_key, courier=courier,
                    store_order_ids=[SmartlaneConnection.reference_for(o) for o in org_orders],
                    start_date=start_date, end_date=end_date,
                )
            except smartlane_client.SmartlaneAPIError as exc:
                return None, Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
            self._save_print_batch(
                organization_id=organization_id,
                kind="loadsheet",
                courier=courier,
                order_numbers=org_order_numbers,
                content=pdf_bytes,
                content_type="application/pdf",
                actor_user_id=actor_user_id,
            )
            pdf_parts.append(pdf_bytes)
            # Handed over - out of Ready to Print, into Awaiting Dispatched.
            services.mark_orders_handed_over(
                org_orders, actor_user_id=actor_user_id, note="Smartlane load sheet",
            )
        return pdf_parts, None

    def _render_smartlane_load_sheets_any_courier(self, orders, actor_user_id, problems=None):
        """Smartlane makes a load sheet for one courier at a time and we
        don't know which one it booked each order with, so ask for every
        courier and keep whichever come back. A courier with none of these
        orders is refused by Smartlane - expected, so only a store (booking
        account) that got no sheet from any courier is a failure. Asked per
        store: one store having nothing with a courier used to throw away
        every other store's sheet for that courier too. With `problems` a
        store that got nothing is noted there and the rest still print."""
        from integrations import smartlane_client
        from integrations.print_groups import group_failed

        pdf_parts, first_error = [], None
        for _organization_id, org_orders in self._group_orders_by_org(orders):
            store_parts, store_error = [], None
            for courier in sorted(smartlane_client.SUPPORTED_COURIERS):
                parts, error = self._render_smartlane_load_sheets(org_orders, courier, actor_user_id)
                if error:
                    store_error = store_error or error
                else:
                    store_parts += parts
            if store_parts:
                pdf_parts += store_parts
                continue
            first_error = first_error or store_error
            if problems is not None and store_error is not None:
                group_failed(problems, (store_error.data or {}).get("detail") or "failed",
                             [o.order_number for o in org_orders])
        if pdf_parts:
            return pdf_parts, None
        if problems:
            from integrations.print_groups import nothing_printed

            return None, nothing_printed(problems)
        return None, first_error

    @action(detail=False, methods=["post"], url_path="print-by-courier")
    def print_by_courier(self, request):
        """Dispatch Hub: {kind: loadsheet|airway_bill, order_ids} -> one
        PDF, courier after courier (PRINT_COURIER_ORDER). A courier that
        fails is left out and named in the X-Print-Failed header, so the
        others still download; a load sheet that already worked is safe to
        ask for again. Stores keep their own per-courier print."""
        if not is_hub_request(request):
            return Response(
                {"detail": "Only the Dispatch Hub prints by courier."}, status=status.HTTP_403_FORBIDDEN
            )
        kind = request.data.get("kind")
        order_ids = request.data.get("order_ids") or []
        if kind not in ("loadsheet", "airway_bill") or not order_ids:
            return Response(
                {"detail": "kind (loadsheet or airway_bill) and order_ids are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        orders = list(
            Order.objects.filter(id__in=order_ids, **org_filter(request)).select_related("courier")
        )
        if not orders:
            return Response({"detail": "No matching orders"}, status=status.HTTP_404_NOT_FOUND)

        from integrations.barqraftar import views as barqraftar_views
        from integrations.leopards import views as leopards_views
        from integrations.leopards.models import LeopardsShipment
        from integrations.pdf_layout import n_up, per_page_from
        from integrations.postex import views as postex_views

        # Airway bills only: PostEx's and Leopards' bills 2 or 4 to an A4
        # sheet (user, 2026-12-02). The other couriers' labels keep their
        # own size.
        per_page = per_page_from(request.data) if kind == "airway_bill" else 1

        leopards_order_ids = set(
            LeopardsShipment.objects.filter(order_id__in=[o.id for o in orders], is_active=True)
            .exclude(tracking_number="").values_list("order_id", flat=True)
        )
        # An order no integration booked goes to Smartlane, same as the
        # stores' print picker.
        by_courier = {}
        for order in orders:
            name = order.courier.name.strip() if order.courier_id else ""
            if order.id in leopards_order_ids:
                label = "Leopards"
            else:
                label = PRINT_COURIER_LABELS.get(name.lower(), "Smartlane")
            by_courier.setdefault(label, []).append(order)

        pdf_parts, failed = [], []
        for label in PRINT_COURIER_ORDER:
            group = by_courier.get(label)
            if not group:
                continue
            ids = [str(o.id) for o in group]
            # One store, account or order that can't be printed never blocks
            # the rest of its courier: it's left out, noted here, and named
            # in X-Print-Failed (integrations/print_groups.py).
            problems = []
            if label == "BarqRaftar":
                render = barqraftar_views.render_load_sheets if kind == "loadsheet" else barqraftar_views.render_labels
                parts, error = render(ids, request.user_id, problems)
            elif label == "PostEx":
                render = postex_views.render_load_sheets if kind == "loadsheet" else postex_views.render_airway_bills
                parts, error = render(ids, request.user_id, problems)
                if parts and per_page > 1:
                    parts = [n_up(self._merge_pdfs(parts), per_page)]
            elif label == "Leopards":
                render = leopards_views.render_load_sheets if kind == "loadsheet" else leopards_views.render_airway_bills_for_hub
                parts, error = render(ids, request.user_id, problems)
                if parts and per_page > 1:
                    parts = [n_up(self._merge_pdfs(parts), per_page)]
            elif kind == "loadsheet":
                parts, error = self._render_smartlane_load_sheets_any_courier(group, request.user_id, problems)
            else:
                parts, error = self._render_smartlane_airway_bills(group, request.user_id, problems)
            if error:
                detail = str((error.data or {}).get("detail") or "failed")
                failed.append(f"{label}: {detail}")
            else:
                pdf_parts += parts
                failed += [f"{label}: {problem}" for problem in problems]

        if not pdf_parts:
            return Response({"detail": "; ".join(failed)}, status=status.HTTP_502_BAD_GATEWAY)
        response = HttpResponse(self._merge_pdfs(pdf_parts), content_type="application/pdf")
        if failed:
            # A header can't carry a line break or non-latin text.
            text = "; ".join(failed).encode("ascii", "replace").decode()
            response["X-Print-Failed"] = " ".join(text.split())[:1000]
        return response

    @action(detail=True, methods=["get", "post"])
    def notes(self, request, pk=None):
        order = self.get_object()
        if request.method == "POST":
            kind = request.data.get("kind", "note")
            body = (request.data.get("body") or "").strip()
            if not body:
                return Response({"detail": "body is required"}, status=status.HTTP_400_BAD_REQUEST)
            note = OrderNote.objects.create(
                organization_id=order.organization_id,
                order=order,
                kind=kind,
                body=body,
                author_user_id=request.user_id,
            )
            return Response(OrderNoteSerializer(note).data, status=status.HTTP_201_CREATED)

        kind = request.query_params.get("kind")
        qs = order.notes.all()
        if kind:
            qs = qs.filter(kind=kind)
        return Response(OrderNoteSerializer(qs, many=True).data)

    @action(detail=True, methods=["get", "post"])
    def transactions(self, request, pk=None):
        order = self.get_object()
        if request.method == "POST":
            serializer = OrderTransactionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            transaction = OrderTransaction.objects.create(
                organization_id=order.organization_id, order=order, **serializer.validated_data
            )
            return Response(OrderTransactionSerializer(transaction).data, status=status.HTTP_201_CREATED)

        return Response(OrderTransactionSerializer(order.transactions.all(), many=True).data)

    @action(detail=True, methods=["get"])
    def log(self, request, pk=None):
        order = self.get_object()
        return Response(OrderStatusEventSerializer(order.status_events.all(), many=True).data)

    @action(detail=True, methods=["get"])
    def tracking(self, request, pk=None):
        """Everything Smartlane reported about this order's consignment
        (integrations.models.SmartlaneShipment) - null until a Smartlane
        poll, webhook or backfill has seen it."""
        order = self.get_object()
        shipment = SmartlaneShipment.all_objects.filter(order=order).first()
        return Response({
            "smartlane": SmartlaneShipmentSerializer(shipment).data if shipment else None,
            "dispatch_hub": bool(order.platform_reference),
        })

    @action(detail=True, methods=["get"], url_path="customer-history")
    def customer_history(self, request, pk=None):
        order = self.get_object()
        if not order.customer_phone:
            return Response([])
        siblings = (
            Order.objects.filter(
                organization_id=order.organization_id, customer_phone=order.customer_phone
            )
            .exclude(id=order.id)
            .order_by("-created_at")
        )
        return Response(OrderSummarySerializer(siblings, many=True).data)

    @action(detail=True, methods=["get"], url_path="split-orders")
    def split_orders(self, request, pk=None):
        order = self.get_object()
        return Response(OrderSummarySerializer(order.split_orders.all(), many=True).data)

    @action(detail=True, methods=["post"])
    def split(self, request, pk=None):
        order = self.get_object()
        item_splits = request.data.get("items") or []
        if not item_splits:
            return Response({"detail": "items is required"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            child = services.split_order(order, item_splits=item_splits, actor_user_id=request.user_id)
        except OrderItem.DoesNotExist:
            return Response({"detail": "Unknown item_id"}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(child).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def export(self, request):
        org_kwargs = org_filter(request)
        # StreamingHttpResponse doesn't actually run its generator until
        # after this view returns and the middleware chain has already
        # unwound - by then TenantMiddleware's contextvar has been reset,
        # so anything here that relied on ambient tenant context (rather
        # than an explicit filter) would silently see none and return
        # nothing (not an error - the tenant-scoped manager just fails
        # closed). `all_objects` + the org_kwargs captured above now, while
        # the context is still valid, removes that dependency entirely -
        # both querysets are correct regardless of when the generator
        # actually iterates them.
        # Export menu's "Selected orders": `ids` (a JSON array) - exactly
        # those orders, whatever the page's filters. Otherwise every order
        # the page's filters (tab, dates, search, Filters - Courier Wise is
        # f_courier) select.
        selected_ids = _valid_uuids(_json_list(request.query_params.get("ids")))
        if request.query_params.get("ids"):
            queryset = Order.all_objects.filter(**org_kwargs, id__in=selected_ids)
        else:
            queryset = self._apply_filters(
                Order.all_objects.filter(**org_kwargs), request.query_params
            )
        template = request.query_params.get("template", "all")
        items_prefetch = Prefetch("items", queryset=OrderItem.all_objects.filter(**org_kwargs))

        class Echo:
            def write(self, value):
                return value

        def dummy_email(order):
            # Smartlane's template requires an email per row - orders placed
            # without one (common for COD checkouts) get a synthesized
            # placeholder instead of an empty cell, since a blank email is
            # what triggers the courier portal to reject the row.
            slug = "".join(order.customer_name.lower().split()) or "customer"
            return f"{slug}@gmail.com"

        if template == "smartlane":
            queryset = queryset.prefetch_related(items_prefetch)
            header = [
                "Amount",
                "Weight",
                "Product",
                "Description",
                "Product Count",
                "City",
                "Name",
                "Payment Method",
                "Order No.",
                "Email",
                "Phone No.",
                "Special Handling",
                "Address",
                "Warehouse",
            ]

            def rows():
                yield header
                for order in queryset.iterator(chunk_size=500):
                    items = list(order.items.all())
                    product = "; ".join(f"{item.barcode},{item.product_name}" for item in items) or (
                        f",{order.order_number}"
                    )
                    description = "; ".join(
                        f"{item.product_name} (Qty: {item.quantity})" for item in items
                    ) or order.order_number
                    product_count = sum(item.quantity for item in items) or 1
                    weight_kg = sum((item.weight_grams or 0) * item.quantity for item in items) / 1000
                    address = " ".join(filter(None, [order.address_line1, order.address_line2]))
                    yield [
                        str(order.amount_receivable),
                        f"{weight_kg:.2f}" if weight_kg else "",
                        product,
                        description,
                        product_count,
                        order.city,
                        order.customer_name,
                        order.payment_gateway,
                        order.order_number,
                        order.customer_email or dummy_email(order),
                        order.customer_phone,
                        0,
                        address,
                        # No warehouse/WMS module exists yet to source this
                        # from - left blank rather than fabricated.
                        "",
                    ]

            filename = "orders_smartlane.csv"
        else:
            # "All" - the orders report (oms/orders_report.py, shared with
            # the live data API): one row per line item.
            from .orders_report import all_orders_report

            header, report_rows = all_orders_report(queryset, org_kwargs)

            def rows():
                yield header
                yield from report_rows

            filename = "orders_all.csv"

        writer = csv.writer(Echo())
        response = streaming_response(
            (writer.writerow(row) for row in rows()), content_type="text/csv"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class CourierViewSet(viewsets.ModelViewSet):
    serializer_class = CourierSerializer
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ORDER_VIEW_PAGES, "write": ORDER_EDIT_PAGES}}

    def get_queryset(self):
        return Courier.objects.filter(**org_filter(self.request))

    def list(self, request, *args, **kwargs):
        for organization_id in request.organization_ids or [request.organization_id]:
            if organization_id:
                services.ensure_default_couriers(organization_id)
        return super().list(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        # A hand-added courier belongs to one specific store's account -
        # the Dispatch Hub has no "current store" of its own to assume, so
        # this is one of the few writes it simply doesn't offer (same as
        # import-csv/import-orders above); add it from the store directly.
        if is_hub_request(request):
            return Response(
                {"detail": "Open the specific store to add a courier for it."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(organization_id=self.request.organization_id)


class PrintBatchViewSet(viewsets.ReadOnlyModelViewSet):
    """Every loadsheet/airway-bill ever generated (see OrderViewSet.
    smartlane_load_sheet/smartlane_airway_bill, which save one of these
    each time) - browsable and re-downloadable without re-hitting
    Smartlane. Read-only: batches are a record of what was generated, not
    something users edit."""

    serializer_class = PrintBatchSerializer
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ("batch", "oms.orders", "oms.critical_orders", "wms.packing"),
                         "write": ("batch", "oms.orders", "oms.critical_orders")}}
    pagination_class = OrderPagination

    def get_queryset(self):
        qs = PrintBatch.objects.filter(**org_filter(self.request)).select_related("organization")
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        # updated_at, not created_at - matches Meta.ordering and what the
        # "GENERATED" column actually displays (a reprint updates this row
        # rather than creating a new one, see _save_print_batch).
        date_from = self.request.query_params.get("date_from")
        if date_from:
            qs = qs.filter(updated_at__date__gte=date_from)
        date_to = self.request.query_params.get("date_to")
        if date_to:
            qs = qs.filter(updated_at__date__lte=date_to)
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(order_numbers__icontains=q)
        return qs

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        batch = self.get_object()
        ext = "pdf" if batch.content_type == "application/pdf" else "html"
        # Don't hold a pool connection through the Bunny download.
        from .storage import release_db_connection

        release_db_connection()
        try:
            with batch.file.open("rb") as handle:
                content = handle.read()
        except (FileNotFoundError, ValueError):
            # Saved to the machine's own disk before documents moved to
            # persistent storage (oms/storage.py), and lost on a redeploy.
            return Response(
                {"detail": "This document's file is no longer available - generate it again."},
                status=status.HTTP_404_NOT_FOUND,
            )
        # ?inline=1 is the Batch page's Print button - opened in the
        # browser's PDF viewer instead of saved.
        disposition = "inline" if request.query_params.get("inline") else "attachment"
        response = HttpResponse(content, content_type=batch.content_type)
        response["Content-Disposition"] = (
            f'{disposition}; filename="{batch.kind}-{batch.updated_at:%Y-%m-%d}.{ext}"'
        )
        return response


class DispatchBatchViewSet(viewsets.ReadOnlyModelViewSet):
    """The Batch page's History: one card per batch of orders printed
    together, with every load sheet/airway bill generated for it (filed by
    oms.batch_services.save_print_batch). The documents themselves are
    downloaded through PrintBatchViewSet.download - the saved copy, never
    regenerated.

    Filters: date_from/date_to (the batch's creation date), courier (the
    batch's or any of its documents'), kind (has a document of that kind),
    q (an order number in the batch, removed ones included)."""

    serializer_class = DispatchBatchSerializer
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ("batch", "oms.orders", "oms.critical_orders", "wms.packing"),
                         "write": ("batch", "oms.orders", "oms.critical_orders")}}
    pagination_class = OrderPagination

    def get_queryset(self):
        qs = (
            DispatchBatch.objects.filter(**org_filter(self.request))
            .select_related("organization")
            .prefetch_related(
                # all_objects: the batches are already org-scoped above.
                Prefetch("entries", queryset=DispatchBatchOrder.all_objects.select_related("order__courier")),
                Prefetch("documents", queryset=PrintBatch.all_objects.order_by("kind", "-updated_at")),
            )
        )
        params = self.request.query_params
        date_from = params.get("date_from")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        date_to = params.get("date_to")
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        courier = (params.get("courier") or "").strip().lower()
        if courier:
            from .batch_services import BOOKING_COURIER_KEYS

            match = Q(courier=courier) | Q(documents__courier=courier)
            # A booking batch of several couriers (Auto Book) names none -
            # it matches through its orders' courier.
            names = [name for name, key in BOOKING_COURIER_KEYS.items() if key == courier]
            if names:
                match |= Q(source=DispatchBatch.SOURCE_BOOKING, entries__order__courier__name__iexact=names[0])
            qs = qs.filter(match)
        kind = params.get("kind")
        if kind:
            qs = qs.filter(documents__kind=kind)
        q = (params.get("q") or "").strip()
        if q:
            qs = qs.filter(entries__order_number__icontains=q)
        if courier or kind or q:
            # Each join above can repeat a batch once per matching row.
            qs = qs.distinct()
        return qs

    @action(detail=False, methods=["get"])
    def couriers(self, request):
        """Every courier this store's batches name - the History courier
        filter's options."""
        scope = org_filter(request)
        names = set(
            DispatchBatch.objects.filter(**scope).exclude(courier="").values_list("courier", flat=True)
        ) | set(
            PrintBatch.objects.filter(**scope, batch__isnull=False)
            .exclude(courier="").values_list("courier", flat=True)
        )
        return Response(sorted(names))

    @action(detail=True, methods=["post"], url_path="remove-orders")
    def remove_orders(self, request, pk=None):
        """POST {order_numbers} - takes those orders out of this batch.
        The orders and the documents already generated stay exactly as
        they were (see batch_services.remove_orders)."""
        from .batch_services import remove_orders

        batch = self.get_object()
        order_numbers = [str(n) for n in (request.data.get("order_numbers") or []) if str(n).strip()]
        if not order_numbers:
            return Response({"detail": "order_numbers is required"}, status=status.HTTP_400_BAD_REQUEST)
        removed = remove_orders(batch, order_numbers, actor_user_id=request.user_id)
        if not removed:
            return Response(
                {"detail": "None of those orders are in this batch."}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response(self.get_serializer(self.get_queryset().get(pk=batch.pk)).data)


class DailyReadyToPrintView(APIView):
    """One row per calendar date, listing every order that reached Ready to
    Print that day - independent of whether anyone has printed an airway
    bill/load sheet for them yet (that's PrintBatch/PrintBatchViewSet above,
    a record of what was manually generated; this is what's actually
    eligible to be).

    Built entirely from OrderStatusEvent, the permanent audit trail every
    status transition already writes (see oms.services._transition) - no
    new model or write path needed, this is a pure read."""

    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ("batch", "oms.orders", "oms.critical_orders", "wms.packing"),
                         "write": ("batch", "oms.orders", "oms.critical_orders")}}

    def get(self, request):
        events = (
            OrderStatusEvent.objects.filter(to_status="ready_to_print", **org_filter(request))
            .select_related("order", "order__courier", "order__organization")
            .prefetch_related("order__items")
        )

        date_from = request.query_params.get("date_from")
        date_to = request.query_params.get("date_to")
        if date_from:
            events = events.filter(created_at__date__gte=date_from)
        if date_to:
            events = events.filter(created_at__date__lte=date_to)
        if not date_from and not date_to:
            # Unbounded by default would mean scanning this org's entire
            # history every time the tab is opened - recent activity is
            # what this view is for, older days are still reachable via
            # the date filter.
            events = events.filter(created_at__date__gte=timezone.now().date() - timedelta(days=30))

        by_date = {}
        for event in events.order_by("-created_at"):
            order = event.order
            if order is None:
                continue
            day = timezone.localtime(event.created_at).date().isoformat()
            bucket = by_date.setdefault(day, {})
            bucket[order.id] = order  # dedupe if an order re-entered the status same day

        results = []
        for day in sorted(by_date, reverse=True):
            orders = list(by_date[day].values())
            results.append({
                "date": day,
                "order_count": len(orders),
                # Minimal per-order shape (not the full OrderSerializer).
                # courier_name is the booking integration the order went out
                # through (frontend orderBookingAccount) - the page splits
                # each day by it, since BarqRaftar's and PostEx's documents
                # only cover their own parcels. items is for
                # AirwayBillFilterModal's product-wise split of Smartlane
                # orders (it only reads .id and .items[].product_name).
                "orders": [
                    {
                        "id": str(order.id),
                        "order_number": order.order_number,
                        "store_name": order.organization.name,
                        "courier_name": order.courier.name if order.courier_id else "",
                        "items": [
                            {"product_name": item.product_name}
                            for item in order.items.all()
                        ],
                    }
                    for order in orders
                ],
            })
        return Response(results)


class TicketViewSet(viewsets.ModelViewSet):
    """Support tickets - either attached to one order or standalone
    (Ticket.order is nullable). Listing is narrower than every other
    tenant viewset here: with no `order` filter, `list` only returns
    tickets *this user* created (the Tickets page's "My Tickets"), or with
    `scope=admin` the ones FynkTech's super admin raised for the store
    ("By Admin");
    filtered by `?order=<id>` it returns every ticket on that order
    regardless of who raised it (an order's Tickets tab, same visibility
    model as OrderNote - any org member can see it). Retrieve/messages
    are always org-scoped only, so a ticket reached via the order tab
    stays reachable by id too."""

    serializer_class = TicketSerializer
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ORDER_VIEW_PAGES,
                         "write": ("tickets", "oms.orders", "oms.critical_orders")}}
    pagination_class = OrderPagination

    def get_queryset(self):
        qs = Ticket.objects.filter(**org_filter(self.request)).select_related("order")
        if self.action == "list":
            order_id = self.request.query_params.get("order")
            if order_id:
                qs = qs.filter(order_id=order_id)
            elif self.request.query_params.get("scope") == "admin":
                # The store's "By Admin" view: what FynkTech's super admin
                # raised for this store, whoever at the store is looking.
                qs = qs.filter(ticket_type="admin")
            else:
                qs = qs.filter(created_by_user_id=self.request.user_id)

            status_filter = self.request.query_params.get("status")
            if status_filter:
                qs = qs.filter(status=status_filter)
            type_filter = self.request.query_params.get("type")
            if type_filter:
                qs = qs.filter(ticket_type=type_filter)
            q = (self.request.query_params.get("q") or "").strip()
            if q:
                condition = (
                    Q(category__icontains=q)
                    | Q(sub_category__icontains=q)
                    | Q(description__icontains=q)
                    | Q(order__order_number__icontains=q)
                )
                # "#000123" / "000123" / "123" finds that ticket by its number.
                number = q.removeprefix("#").lstrip("0")
                if number.isdigit():
                    condition |= Q(number=int(number))
                qs = qs.filter(condition)
        return qs

    def create(self, request, *args, **kwargs):
        # A standalone ticket (no order) has nothing to infer a store from -
        # the Dispatch Hub has no "current store" of its own, so it needs
        # one named explicitly. A ticket raised from an order's own Tickets
        # tab (the normal path) already carries one in its validated data
        # (see perform_create), so this never blocks that.
        if is_hub_request(request) and not request.data.get("order"):
            target = request.data.get("organization_id")
            if not target or str(target) not in request.organization_ids:
                return Response(
                    {"detail": "organization_id is required for a standalone ticket raised "
                               "from the Dispatch Hub."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        order = serializer.validated_data.get("order")
        organization_id = (
            str(order.organization_id) if order else self.request.data.get("organization_id")
        ) or self.request.organization_id
        serializer.save(
            organization_id=organization_id,
            created_by_user_id=self.request.user_id,
            created_by_email=getattr(self.request, "auth_email", "") or "",
            status="open",
            # FynkTech's super admin (e.g. from the Dispatch Hub) vs the
            # store itself - see Ticket.TYPE_CHOICES.
            ticket_type="admin" if getattr(self.request, "is_super_admin", False) else "customer",
        )

    @action(detail=True, methods=["get", "post"])
    def messages(self, request, pk=None):
        ticket = self.get_object()
        if request.method == "POST":
            body = (request.data.get("body") or "").strip()
            if not body:
                return Response({"detail": "body is required"}, status=status.HTTP_400_BAD_REQUEST)
            message = TicketMessage.objects.create(
                organization_id=ticket.organization_id,
                ticket=ticket,
                body=body,
                author_user_id=request.user_id,
                author_role="tenant",
                author_email=getattr(request, "auth_email", "") or "",
            )
            # A ticket the customer keeps replying to should reopen rather
            # than silently sit resolved.
            if ticket.status == "resolved":
                ticket.status = "open"
                ticket.save(update_fields=["status"])
            return Response(TicketMessageSerializer(message).data, status=status.HTTP_201_CREATED)

        # Internal (superadmin-only) notes never reach a tenant, regardless
        # of which ticket they're asking about.
        return Response(
            TicketMessageSerializer(ticket.messages.filter(is_internal=False), many=True).data
        )


class CityNamesView(APIView):
    """The couriers' city list (oms.City, kept by the super admin) as
    plain names - the suggestions in Resolve City Issue, so a store
    can pick the exact spelling the couriers use."""

    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ORDER_VIEW_PAGES, "write": ORDER_EDIT_PAGES}}

    def get(self, request):
        from .models import City

        return Response({"cities": list(City.objects.order_by("name").values_list("name", flat=True))})


class ReportView(APIView):
    """Order-count summary for a date range, one row per status, plus a
    CSV export of the same - the sidebar "Report" page's data source."""

    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ("reports",), "write": ("reports",)}}

    def _scoped_queryset(self, request):
        qs = Order.objects.filter(**org_filter(request))
        date_from = request.query_params.get("date_from")
        date_to = request.query_params.get("date_to")
        date_field = Coalesce("placed_at", "created_at")
        if date_from:
            qs = qs.annotate(_date=date_field).filter(_date__date__gte=date_from)
        if date_to:
            qs = qs.annotate(_date=date_field).filter(_date__date__lte=date_to)
        return qs

    def _counts(self, qs):
        by_status = dict(qs.values_list("status").annotate(n=Count("id")))
        total = sum(by_status.values())
        return {
            "total_orders": total,
            "new": by_status.get("new", 0),
            "pending": by_status.get("pending_cc", 0) + by_status.get("pending_cod", 0),
            "awaiting_assigning": by_status.get("awaiting_assigning", 0),
            "ready_to_print": by_status.get("ready_to_print", 0) + by_status.get("ready_to_pick", 0),
            "dispatched": by_status.get("dispatched", 0),
            "delivered": by_status.get("delivered", 0),
            "returned": by_status.get("returned", 0),
            "cancelled": by_status.get("cancelled", 0),
        }

    def get(self, request):
        # "export=csv" not "format=csv" - "format" is DRF's own reserved
        # query param for content-type negotiation (?format=json etc.);
        # using it here made DRF's DefaultContentNegotiation try to find a
        # renderer for "csv", find none, and raise its own Http404 before
        # this view's code ever ran at all.
        if request.query_params.get("export") == "csv":
            return self._csv(request)
        return Response(self._counts(self._scoped_queryset(request)))

    def _csv(self, request):
        qs = self._scoped_queryset(request).annotate(
            _date=Coalesce(TruncDate("placed_at"), TruncDate("created_at"))
        )
        by_day = (
            qs.values("_date", "status")
            .annotate(n=Count("id"))
            .order_by("_date")
        )
        rows_by_date = {}
        for row in by_day:
            rows_by_date.setdefault(row["_date"], {})[row["status"]] = row["n"]

        header = [
            "Date", "Total Orders", "New", "Prepaid", "Pending COD",
            "Awaiting Assigning", "Ready to Print", "Ready to Pick",
            "Dispatched", "Delivered", "Returned", "Cancelled",
        ]

        def rows():
            yield header
            for date, counts in sorted(rows_by_date.items()):
                total = sum(counts.values())
                yield [
                    date.isoformat() if date else "",
                    total,
                    counts.get("new", 0),
                    counts.get("pending_cc", 0),
                    counts.get("pending_cod", 0),
                    counts.get("awaiting_assigning", 0),
                    counts.get("ready_to_print", 0),
                    counts.get("ready_to_pick", 0),
                    counts.get("dispatched", 0),
                    counts.get("delivered", 0),
                    counts.get("returned", 0),
                    counts.get("cancelled", 0),
                ]

        class Echo:
            def write(self, value):
                return value

        writer = csv.writer(Echo())
        response = streaming_response(
            (writer.writerow(row) for row in rows()), content_type="text/csv"
        )
        date_from = request.query_params.get("date_from") or "all"
        date_to = request.query_params.get("date_to") or "all"
        response["Content-Disposition"] = f'attachment; filename="report_{date_from}_to_{date_to}.csv"'
        return response
