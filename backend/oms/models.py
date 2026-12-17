import uuid
from decimal import Decimal

from django.db import models
from django.db.models import F, Func
from django.db.models.expressions import RawSQL
from django.utils import timezone

from core.models import TenantScopedModel

from .storage import print_batch_storage


class Courier(TenantScopedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = '"oms"."couriers"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="oms_courier_name_per_org"
            )
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name


def _next_supabase_order_no():
    """No longer used (Order.supabase_order_no's numbers now come from
    oms.next_oms_order_no(), migration 0044) - kept only because migration
    0023 imports it.

    Atomically claims the next value of the oms.orders_supabase_no_seq
    Postgres sequence (created in the migration that adds this field) -
    one DB round trip, race-free by construction, regardless of which code
    path is creating the Order (manual, Shopify webhook, CSV import,
    Smartlane absorb). A plain app-level counter would need every one of
    those call sites to coordinate; nextval() needs none of them to know
    about each other."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval('oms.orders_supabase_no_seq')")
        return cursor.fetchone()[0]


class Order(TenantScopedModel):
    STATUS_CHOICES = [
        # Entry state for every synced/imported order - "nobody has looked
        # at this yet". CS moves it into Awaiting Assigning (see
        # services.acknowledge_order) once they start working it, which is
        # what separates "untouched inbox" from "in progress". Pending
        # CC/COD below are legacy - nothing new enters them any more.
        ("new", "New"),
        ("pending_cc", "Prepaid"),
        ("pending_cod", "Pending COD"),
        ("city_issue", "City Issue"),
        ("awaiting_assigning", "Approved (Awaiting Courier)"),
        ("awaiting_approval", "Awaiting Confirmation"),
        ("approved", "Approved"),
        # Reached from awaiting_assigning when a courier booking is pushed
        # to Smartlane (see services.push_order_to_smartlane) - parallel
        # to, not a replacement for, the manual approve/dispatch path
        # above. Smartlane's /create call doesn't return a consignment
        # number synchronously (see smartlane_client.create_booking) - it
        # only arrives later via /track polling or the webhook - so an
        # order sits here, with no tracking_number yet, until one does.
        ("booking_pending", "Awaiting Booking"),
        ("ready_to_print", "Ready to Print"),
        ("ready_to_pick", "Ready to Pick"),
        ("dispatch_issue", "Dispatch Issue"),
        ("awaiting_dispatched", "Awaiting Dispatched"),
        ("dispatched", "Dispatched"),
        # Smartlane-reported sub-stages of "dispatched" - richer than a
        # plain "still moving" bucket, but still no manual action of their
        # own (only ever reached via Smartlane data, see
        # integrations.services.apply_smartlane_status).
        ("out_for_delivery", "Out for Delivery"),
        ("attempt", "Delivery Attempt Failed"),
        ("delivered", "Delivered"),
        ("cancelled", "Cancelled"),
        ("returned", "Returned"),
    ]
    GATEWAY_CHOICES = [
        ("cc", "CC"),
        ("cod", "COD"),
    ]
    PAYMENT_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("partially_paid", "Partially Paid"),
        ("paid", "Paid"),
    ]
    FULFILLMENT_STATUS_CHOICES = [
        ("unfulfilled", "Unfulfilled"),
        ("fulfilled", "Fulfilled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # The OMS Order ID: a plain, globally sequential, human-readable order
    # number - unlike `id` (a random UUID, meaningless to read) or
    # `order_number` (Shopify's own number, absent/arbitrary for
    # non-Shopify orders). Global across every organization, not per-org,
    # by design (confirmed with the user).
    #
    # Gapless: the database fills it in on INSERT from a one-row counter
    # (oms.next_oms_order_no(), migration 0044) that is bumped inside the
    # INSERT itself - a failed or rolled-back insert rolls the counter back
    # too, so no number is ever skipped, unlike the old nextval() sequence.
    # Every insert path (manual order, Shopify webhook, CSV import,
    # Smartlane absorb) gets it with no app-level counting. Orders can't be
    # deleted through the API (OrderViewSet.destroy), so numbers don't go
    # missing that way either.
    supabase_order_no = models.PositiveIntegerField(
        null=True,
        blank=True,
        unique=True,
        editable=False,
        db_default=RawSQL("oms.next_oms_order_no()", []),
    )
    order_number = models.CharField(max_length=50)
    # Set the first time a booking cancel renumbers the order (1001 ->
    # 1001-1, see services._back_to_confirmation_after_cancel): the number
    # it had before. Screens and the report show this; the database,
    # couriers and Shopify sync keep order_number.
    original_order_number = models.CharField(max_length=50, blank=True, default="")
    customer_name = models.CharField(max_length=255)
    customer_phone = models.CharField(max_length=50, blank=True, default="")
    # The customer across every store (customer profiling, user 2026-12-04):
    # the phone cleaned the way approval_checks.normalize_phone does it -
    # "+92 305-4094932" -> "03054094932" - by the SQL function oms.phone_key
    # (migration 0061); NULL when it can't be read as an 11-digit number.
    # Postgres fills it on every write (webhooks, imports, bulk updates), so
    # it can't drift from the phone. Read by oms.customers.
    customer_phone_key = models.GeneratedField(
        expression=Func(
            F("customer_phone"), function="oms.phone_key", output_field=models.CharField(max_length=11)
        ),
        output_field=models.CharField(max_length=11),
        db_persist=True,
    )
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="pending_cod")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Set only for orders synced from Shopify - lets webhook/sync upsert
    # idempotently instead of creating duplicates on redelivery.
    shopify_order_id = models.BigIntegerField(null=True, blank=True)
    # The Shopify Fulfillment created for this order (see integrations.
    # services.sync_order_to_shopify) - once set, later status changes post
    # a Fulfillment Event against this same id (Shopify's "Delivery status"
    # timeline) instead of trying to create a second fulfillment.
    shopify_fulfillment_id = models.BigIntegerField(null=True, blank=True)

    payment_gateway = models.CharField(max_length=10, choices=GATEWAY_CHOICES, default="cod")
    # Independent of `status` - a COD order can be Approved/Dispatched while
    # still Pending here until cash is actually collected on delivery.
    payment_status = models.CharField(
        max_length=20, choices=PAYMENT_STATUS_CHOICES, default="pending"
    )
    # Independent of `status` too - mirrors Shopify's own fulfillment_status,
    # not the internal dispatch pipeline.
    fulfillment_status = models.CharField(
        max_length=15, choices=FULFILLMENT_STATUS_CHOICES, default="unfulfilled"
    )

    city = models.CharField(max_length=100, blank=True, default="")
    # Fix Cities (user, 2026-11-23 - oms.city_fixer): "auto" = OMS corrected
    # a misspelt city from the address, "manual" = a person picked it in the
    # Fix Cities popup (or by Edit), "check" = Fix Cities couldn't be sure and
    # the order waits in the popup's Need checking list. Shown as its own
    # badge beside the city, never in `tag` (an order has one tag, and OMS
    # replaces it as the order moves on).
    CITY_FIX_AUTO = "auto"
    CITY_FIX_MANUAL = "manual"
    CITY_FIX_CHECK = "check"
    city_fix = models.CharField(max_length=10, blank=True, default="", db_default="")
    # The city as it came in before the first fix - what Undo puts back.
    city_before_fix = models.CharField(max_length=100, blank=True, default="", db_default="")
    # Why: "'Sargodha' is in the address", "Could be Mirpur (AJK) or Mirpur Khas", ...
    city_fix_note = models.CharField(max_length=255, blank=True, default="", db_default="")
    # Denormalized label (ShopifyConnection.shop_domain for synced orders,
    # "Manual" for manually-created ones) - no multi-shop-per-org model yet.
    shop = models.CharField(max_length=150, blank=True, default="")

    courier = models.ForeignKey(
        Courier, on_delete=models.SET_NULL, null=True, blank=True, related_name="orders"
    )
    tracking_number = models.CharField(max_length=100, blank=True, default="")
    # Set when the Dispatch Hub booked this order through FynkTech's own
    # courier account (the super admin's OMS Couriers tab - see core.
    # platform_service) instead of the store's: the reference that account
    # knows it by. For Smartlane that's store code + order number, since it
    # reports by this id alone. For PostEx, BarqRaftar and Leopards it's the
    # plain order number (older bookings: store code-number) and may repeat
    # across stores - they go by tracking number. While set, tracking,
    # printing, cancelling and status sync all go through FynkTech's
    # account. Empty for a booking made through the store's own account.
    platform_reference = models.CharField(max_length=100, blank=True, default="", db_index=True)
    # The courier's own word for where the parcel is - PostEx's "PostEx
    # WareHouse", BarqRaftar's "Received at FC", Smartlane's courier status -
    # as last reported (services.record_courier_status) or read off its
    # sheet (importers.py). `status` lumps many of these together (every
    # "still moving" one is Dispatched); the orders list shows this beside
    # it as the Sub Status. db_default too, not just default: Django drops a
    # plain default from the column once it's added, and then any code that
    # doesn't know this field yet (an older deploy on the same database)
    # fails every order INSERT on the NOT NULL.
    courier_status = models.CharField(max_length=100, blank=True, default="", db_default="")
    # The courier's tag for the order, from FynkTech's status sheet (only
    # Leopards so far - integrations.leopards.status_map): "Rider on the
    # Way", "Waiting for Shipper Advice", ... Kept apart from `tag`, which
    # people set by hand, so a courier update never overwrites theirs.
    courier_tag = models.CharField(max_length=100, blank=True, default="", db_default="")
    # The courier's latest reason for a failed delivery ("CASH NOT
    # AVAILABLE") - shown on the order and in the Shipper Advice popup.
    courier_reason = models.CharField(max_length=255, blank=True, default="", db_default="")
    # Last time integrations.services.poll_smartlane_statuses asked Smartlane
    # about this order - null means never checked. Drives the poll query's
    # ordering (never-checked/longest-since-checked first) so a broad "check
    # every non-final order" sweep rotates through the backlog instead of
    # hammering the same ones every cycle. Set on both a match and a "no,
    # Smartlane doesn't know this order" response - either way it's been
    # asked, and needs to fall further back in the queue than orders not
    # asked about yet.
    smartlane_checked_at = models.DateTimeField(null=True, blank=True)
    issue_note = models.CharField(max_length=255, blank=True, default="")
    return_reason = models.CharField(max_length=255, blank=True, default="")
    # Undelivered's Shipper Advice - what the store tells the courier to do
    # after a failed delivery (Reattempt / Return) and its remarks.
    shipper_advice = models.CharField(max_length=20, blank=True, default="", db_default="")
    shipper_advice_remarks = models.CharField(max_length=255, blank=True, default="", db_default="")
    shipper_advice_at = models.DateTimeField(null=True, blank=True)
    # The note the customer left at checkout (Shopify's order `note`),
    # refreshed on every Shopify sync. Distinct from issue_note, which is
    # our own team's.
    customer_note = models.TextField(blank=True, default="", db_default="")
    # When this order first got a tracking number - the courier booking
    # actually landing, whichever path set it (direct booking, Smartlane's
    # late consignment number, Shopify's fulfillment, a sheet import). Set
    # in save() below, never cleared.
    booked_at = models.DateTimeField(null=True, blank=True)

    # When the order was actually placed (Shopify's order created_at for
    # synced orders). Distinct from `created_at` (TenantScopedModel's
    # auto_now_add), which is when this row was written here - those two
    # can differ by however long the order sat in Shopify before a sync
    # pulled it in. Null for manually-created orders; falls back to
    # `created_at` for display (see OrderSerializer.get_placed_at).
    placed_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    # Smartlane's "return_in_progress" stage - the parcel is already on its
    # way back from the customer, but the return isn't final yet (that's
    # returned_at below). Purely informational: does not change `status`,
    # which stays wherever it already was (almost always dispatched/
    # out_for_delivery/attempt). An earlier point on the exact same returns
    # timeline return_received_at (further below) tracks the tail end of -
    # belongs to WMS's returns-desk domain, not a new OMS pipeline status.
    return_in_progress_at = models.DateTimeField(null=True, blank=True)
    # When the courier reported the parcel as coming back.
    returned_at = models.DateTimeField(null=True, blank=True)
    # When the warehouse physically received and scanned it back in - a
    # separate, later event to returned_at, and the gap between the two is
    # exactly the "returned by courier but not yet in our hands" queue the
    # returns desk works from. Set by wms.services.restock_from_return.
    return_received_at = models.DateTimeField(null=True, blank=True)
    return_received_by = models.UUIDField(null=True, blank=True)
    # Membership has no cached display name (Supabase Auth owns that, not
    # Django), so the acting user's email is captured directly here at scan
    # time - same reason core.models.OrganizationAuditLog stores actor_email
    # rather than just actor_user_id.
    return_received_by_email = models.CharField(max_length=255, blank=True, default="")
    # Set alongside return_received_at, at the same scan - the warehouse
    # inspects the parcel the moment it's received, there's no separate
    # later inspection step. "good" restocks it (see
    # wms.services.restock_from_return); "bad" marks it received (it's
    # out of the awaiting-scan queue either way) but deliberately never
    # touches StockItem/StockMovement, since damaged units aren't sellable
    # stock.
    RETURN_CONDITION_CHOICES = [("good", "Good"), ("bad", "Bad")]
    return_condition = models.CharField(
        max_length=10, choices=RETURN_CONDITION_CHOICES, blank=True, default=""
    )
    # What the returns desk counted, per line, when it scanned the parcel:
    # [{key, sku, product_name, quantity, good, damaged, lost}]. Only the
    # good units went back into stock. return_condition is "good" when
    # every unit was good, else "bad". Null for parcels received before
    # this existed (or by the bulk Mark Good/Damaged, which records it too).
    return_breakdown = models.JSONField(null=True, blank=True)

    # Packing bench: stamped by wms.views.PackingView when a Ready to Pick
    # parcel is scanned as packed (-> awaiting_dispatched). No separate
    # packing record - these two fields are the whole of it.
    packed_at = models.DateTimeField(null=True, blank=True)
    packed_by_email = models.CharField(max_length=255, blank=True, default="")
    # How many times the courier has taken it out for delivery - bumped on
    # every move into out_for_delivery (services._apply_transition), so the
    # same courier event repeated never counts twice. Tells a first failed
    # attempt from a second one.
    delivery_attempts = models.PositiveSmallIntegerField(default=0, db_default=0)
    # Why an order is back in Approved after it had a booking: its booking
    # was cancelled for Edit Order ("cancelled_from_assigning"), or a
    # Change Courier cancelled the old booking but the new one failed
    # ("courier_change_failed"). Cleared once it leaves Approved again.
    workflow_flag = models.CharField(max_length=40, blank=True, default="", db_default="")

    # --- Customer/shipping profile (denormalized on Order, same convention
    # as customer_name/customer_phone - a real cross-order Customer model is
    # out of scope for now) ---
    customer_email = models.CharField(max_length=255, blank=True, default="")
    secondary_phone = models.CharField(max_length=50, blank=True, default="")
    address_line1 = models.CharField(max_length=255, blank=True, default="")
    address_line2 = models.CharField(max_length=255, blank=True, default="")
    country = models.CharField(max_length=100, blank=True, default="")
    postal_code = models.CharField(max_length=50, blank=True, default="")
    cnic = models.CharField(max_length=30, blank=True, default="")
    customer_tags = models.CharField(max_length=255, blank=True, default="")
    # Free-form label on the order itself (distinct from customer_tags,
    # which describes the customer). Set by hand or from a courier/finance
    # sheet during CSV import.
    tag = models.CharField(max_length=100, blank=True, default="")
    # Why the order was cancelled, whoever cancelled it: the reason typed
    # when cancelling in OMS (required there), or Shopify's own cancel
    # reason. Shown in the orders table's Tag column - kept apart from
    # `tag` so it never overwrites (or gets pushed to Shopify as) a tag.
    cancel_reason = models.CharField(max_length=255, blank=True, default="", db_default="")
    # Courier or accounting invoice reference, imported from the courier's
    # settlement sheet rather than generated here.
    invoice_number = models.CharField(max_length=100, blank=True, default="")
    # What the courier charged the store for this parcel, from its sheet
    # (oms/importers.py). Kept apart from shipping_amount on purpose: that
    # one is what the customer paid and counts towards the order total,
    # which must stay the Shopify order's own. Null until a sheet says.
    courier_charges = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    customer_type = models.CharField(max_length=50, blank=True, default="")
    expected_delivery_date = models.DateField(null=True, blank=True)
    # Free text, distinct from `courier` (this order's assigned courier) -
    # a customer-level preference, not an order-level assignment.
    preferred_courier = models.CharField(max_length=150, blank=True, default="")
    # Manually set - no risk-scoring logic exists to derive this.
    risk_status = models.CharField(max_length=50, blank=True, default="")
    price_conversion_rate = models.DecimalField(max_digits=10, decimal_places=4, default=1)
    order_source = models.CharField(max_length=50, blank=True, default="")
    # The "Order No" of the file an Import made this order from
    # (oms.order_importer). The order itself is numbered by Shopify or OMS
    # ID + M, so this is what tells a re-upload of the same file that the
    # order is already in. Blank for every other order. db_default too, so
    # any insert that doesn't name it still works.
    import_ref = models.CharField(max_length=50, blank=True, default="", db_default="")
    shipping_type = models.CharField(max_length=50, blank=True, default="")
    agent_id = models.CharField(max_length=50, blank=True, default="")

    # Set when a store that's in the Dispatch Hub marks this order as "please
    # dispatch this one for us" (see services.request_dispatch) - the Hub
    # flags it so the super admin knows FynkTech has to ship it, rather than
    # the store handling it itself. Cleared on withdrawal; ignored once the
    # order is booked (the Hub only shows it while the order is pre-booking).
    dispatch_requested_at = models.DateTimeField(null=True, blank=True)
    # When the Dispatch Hub booked this order with a courier - FynkTech
    # shipping it, whether or not the store sent it for dispatch. Cleared
    # when the store books it itself. Behind the "by FynkTech" tag.
    hub_dispatched_at = models.DateTimeField(null=True, blank=True)

    # --- Money breakdown. Grand total / amount receivable / owed-to-customer
    # are computed (see serializers.py), not stored, to avoid drift with
    # total_amount (treated as Subtotal - the sum of line items). ---
    coupon_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Discount given here in OMS on top of Shopify's (coupon_discount, which
    # every Shopify sync overwrites with Shopify's own figure). Lowers only
    # what's left to collect (amount_receivable) - the grand total stays
    # Shopify's total. Can be negative: a discount edited below Shopify's.
    extra_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gift_card_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    loyalty_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    wallet_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_tax = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    donation_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    shipping_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    express_stitching_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    parent_order = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="split_orders"
    )

    # Set when this order was made with an order's "Recreate" - a
    # Replacement (shown with an "R" next to its number) or a plain New
    # order - and which order it was recreated from. Recreated orders are
    # never created on Shopify.
    RECREATE_TYPE_CHOICES = [
        ("replacement", "Replacement"),
        ("new", "New order"),
    ]
    recreate_type = models.CharField(
        max_length=12, choices=RECREATE_TYPE_CHOICES, blank=True, default="", db_default=""
    )
    recreated_from = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="recreations"
    )

    # "Keep updating orders from Shopify" stores only: what Shopify last sent
    # for this order ({"fields": {...}, "items": [...]}), so a later Shopify
    # edit changes only what changed ON SHOPIFY - anything else, including
    # what OMS's team edited here, is left as it is
    # (integrations.services.upsert_order_from_shopify).
    shopify_synced = models.JSONField(null=True, blank=True)

    # Never send anything about this order to Shopify - no status tag, no
    # fulfillment, not even from "Push all statuses now" (user, 2026-11-20:
    # One Stations' 821 old orders from its 22 Oct import, which OMS never
    # dispatched). Checked in integrations.services.sync_order_to_shopify,
    # shopify_push_queue.queue_order_push and push_statuses_to_shopify.
    shopify_push_off = models.BooleanField(default=False, db_default=False)

    class Meta:
        db_table = '"oms"."orders"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "order_number"], name="oms_order_number_per_org"
            ),
            models.UniqueConstraint(
                fields=["organization", "shopify_order_id"],
                name="oms_shopify_order_id_per_org",
                condition=models.Q(shopify_order_id__isnull=False),
            ),
        ]
        ordering = ["-created_at"]
        # Every page load filters/sorts by these - status (tabs, report),
        # created_at (default ordering, every unfiltered list), phone
        # (get_probability_map's per-page GROUP BY). None were indexed
        # despite being the most common WHERE/ORDER BY on the biggest
        # table in the app (9,000+ rows and growing) - a real, measurable
        # contributor to the app feeling slow at this scale, not a guess.
        indexes = [
            models.Index(fields=["organization", "status"], name="oms_order_org_status_idx"),
            models.Index(fields=["organization", "-created_at"], name="oms_order_org_created_idx"),
            models.Index(fields=["organization", "-placed_at"], name="oms_order_org_placed_idx"),
            models.Index(fields=["organization", "customer_phone"], name="oms_order_org_phone_idx"),
            models.Index(
                fields=["organization", "smartlane_checked_at"],
                name="oms_order_org_sl_checked_idx",
            ),
            # A customer's orders in every store (oms.customers).
            models.Index(
                fields=["customer_phone_key"],
                name="oms_order_phone_key_idx",
                condition=models.Q(customer_phone_key__isnull=False),
            ),
        ]

    def __str__(self):
        return self.order_number

    def save(self, *args, **kwargs):
        # Stamped here rather than at each booking call site - a tracking
        # number arrives through a dozen paths, and every one saves the
        # order. A save limited to update_fields gets booked_at added to it.
        if self.tracking_number and not self.booked_at:
            from core.context import current_hub_booking

            self.booked_at = timezone.now()
            stamped = {"booked_at"}
            # Booked from the Dispatch Hub: the "by FynkTech" tag, set per
            # order as it's booked (see core.context.current_hub_booking).
            if current_hub_booking.get():
                self.hub_dispatched_at = self.booked_at
                stamped.add("hub_dispatched_at")
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, *stamped}
        # Fulfillment is OMS's own (user, 2026-11-19): Fulfilled once booked
        # and the courier's tracking number is in, Unfulfilled again when the
        # booking is undone (oms.services.fulfillment_for). Here for the same
        # reason as booked_at - status and tracking change through many paths.
        update_fields = kwargs.get("update_fields")
        if update_fields is None or {"status", "tracking_number"} & set(update_fields):
            from .services import UNFULFILLED_STATUSES, fulfillment_for

            wanted = None
            if fulfillment_for(self.status, self.tracking_number) == "fulfilled":
                wanted = "fulfilled"
            elif self.status in UNFULFILLED_STATUSES:
                wanted = "unfulfilled"
            if wanted and wanted != self.fulfillment_status:
                self.fulfillment_status = wanted
                if update_fields is not None:
                    kwargs["update_fields"] = {*update_fields, "fulfillment_status"}
        super().save(*args, **kwargs)

    @property
    def grand_total(self):
        return (
            self.total_amount
            - self.coupon_discount
            - self.gift_card_discount
            - self.loyalty_amount
            - self.wallet_amount
            + self.total_tax
            + self.donation_amount
            + self.shipping_amount
            + self.express_stitching_amount
        )

    @property
    def is_fully_prepaid(self):
        # Prepaid (not COD) or marked Paid - nothing to collect on delivery.
        # A Partially Paid order is left out: its advance is typed in.
        if self.payment_status == "paid":
            return True
        return self.payment_gateway != "cod" and self.payment_status != "partially_paid"

    @property
    def amount_receivable(self):
        # Whatever amount_paid doesn't cover. An edit to a prepaid / Paid
        # order moves amount_paid with the new total (is_fully_prepaid,
        # services.update_order_detail), so its receivable stays 0. A Paid order with no amount_paid recorded (older rows,
        # CSV imports) is taken as paid in full, never as cash to collect.
        if self.payment_status == "paid" and not self.amount_paid:
            return Decimal("0")
        return max(self.grand_total - self.extra_discount - self.amount_paid, 0)

    @property
    def owed_to_customer(self):
        return max(self.amount_paid - self.grand_total, 0)


class OrderItem(TenantScopedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product_name = models.CharField(max_length=255)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    vendor = models.CharField(max_length=150, blank=True, default="")
    barcode = models.CharField(max_length=100, blank=True, default="")
    # Stock units of `barcode` in ONE of this line (user, 2026-11-19): a
    # "Pack of 2" is 2 - stock moves by quantity x pack_units. Set when the
    # order comes in, from the organization's product list
    # (oms.product_skus); price is never affected.
    pack_units = models.PositiveIntegerField(default=1, db_default=1)
    compare_at_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    weight_grams = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = '"oms"."order_items"'

    def __str__(self):
        return f"{self.product_name} x{self.quantity}"


class OrderStatusEvent(TenantScopedModel):
    """Generic audit trail for every Order.status transition. One shared
    table instead of per-type Dispatch/Return models - core.events.publish_event
    is in-process/ephemeral, so this is the only persisted history."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_events")
    from_status = models.CharField(max_length=30)
    to_status = models.CharField(max_length=30)
    note = models.CharField(max_length=255, blank=True, default="")
    # Supabase auth.users.id - same non-FK pattern as core.Membership.user_id.
    actor_user_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = '"oms"."order_status_events"'
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_id}: {self.from_status} -> {self.to_status}"


class OrderNote(TenantScopedModel):
    """Backs three tabs (Notes / Comments / Custom Message) with one table -
    they're all just timestamped text against an order, differing only in
    `kind`."""

    KIND_CHOICES = [
        ("note", "Note"),
        ("comment", "Comment"),
        ("custom_message", "Custom Message"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="notes")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="note")
    body = models.TextField()
    # Supabase auth.users.id - same non-FK pattern as core.Membership.user_id.
    author_user_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = '"oms"."order_notes"'
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} on {self.order_id}"


class OrderTransaction(TenantScopedModel):
    """Manually-logged payment record - no real payment-gateway integration
    exists yet, so this isn't a live transaction feed."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("success", "Success"),
        ("failed", "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="transactions")
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    method = models.CharField(max_length=50, blank=True, default="")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="pending")
    reference = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = '"oms"."order_transactions"'
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.amount} ({self.status}) on {self.order_id}"


class Ticket(TenantScopedModel):
    """A tenant user's support request - either attached to one order or
    standalone (order is nullable). Status is the single source of truth
    for the lifecycle, same pattern as Order.status: raised as open, then
    moved by a super admin through pending / in_progress /
    awaiting_action to resolved (a reply also moves open/pending to
    in_progress on its own)."""

    STATUS_CHOICES = [
        ("open", "Open"),
        ("pending", "Pending"),
        ("in_progress", "In Progress"),
        ("awaiting_action", "Awaiting Action"),
        ("resolved", "Resolved"),
    ]

    # Who raised it, set from the request (never chosen): "customer" is a
    # store - FynkTech's client, whose shop is attached to OMS - and "admin"
    # is FynkTech's own super admin side (dispatching for stores etc.).
    TYPE_CHOICES = [
        ("customer", "By Customer"),
        ("admin", "By Admin"),
    ]

    PRIORITY_CHOICES = [
        ("low", "Low"),
        ("medium", "Medium"),
        ("high", "High"),
        ("urgent", "Urgent"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Separate from the UUID pk on purpose: UUIDs aren't something a
    # customer or agent can read out loud or type into a search box.
    # Django's AutoField must be the primary key, so a second, human-facing
    # sequential number is backed by its own Postgres sequence instead
    # (created in the migration) - db_default means Django omits this
    # column from INSERT entirely and lets the DB assign the next value,
    # same as a real serial/identity column.
    number = models.BigIntegerField(
        unique=True, editable=False, db_default=RawSQL("nextval('oms.tickets_number_seq')", [])
    )
    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name="tickets", null=True, blank=True
    )
    category = models.CharField(max_length=100)
    sub_category = models.CharField(max_length=100, blank=True, default="")
    description = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="open")
    ticket_type = models.CharField(
        max_length=10, choices=TYPE_CHOICES, default="customer", db_default="customer"
    )
    # No longer set or shown anywhere - kept so existing rows stay intact.
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default="medium")
    # Supabase auth.users.id - same non-FK pattern as OrderNote.author_user_id.
    created_by_user_id = models.UUIDField(null=True, blank=True)
    # Denormalized: Supabase Auth owns the display name/email, not Django,
    # and the cross-org admin list needs a "who" without joining auth.users.
    created_by_email = models.CharField(max_length=255, blank=True, default="")
    # No longer set or shown (the admin "Assign to me" action is gone) -
    # kept so existing rows stay intact.
    assigned_to_user_id = models.UUIDField(null=True, blank=True)
    assigned_to_email = models.CharField(max_length=255, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by_user_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = '"oms"."tickets"'
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="oms_ticket_org_created_idx"),
            models.Index(fields=["organization", "created_by_user_id"], name="oms_ticket_org_author_idx"),
            models.Index(fields=["organization", "status"], name="oms_ticket_org_status_idx"),
            models.Index(fields=["organization", "priority"], name="oms_ticket_org_priority_idx"),
        ]

    def __str__(self):
        return f"{self.ticket_number} - {self.category} ({self.status})"

    @property
    def ticket_number(self):
        return f"#{self.number:06d}"


class TicketMessage(TenantScopedModel):
    """One message in a ticket's conversation. author_role is stored at
    write time (not derived from author_user_id) purely so the UI can
    align/label a bubble without a second lookup - there's no Django User
    table to check a role against at render time.

    is_internal marks a superadmin-only note (never returned by the
    tenant-facing messages endpoint) - the standard helpdesk pattern of
    letting support staff leave context for each other on a ticket without
    the customer seeing it. Always False for tenant-authored messages."""

    ROLE_CHOICES = [("tenant", "Tenant"), ("super_admin", "Super Admin")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="messages")
    body = models.TextField()
    author_user_id = models.UUIDField(null=True, blank=True)
    author_role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    author_email = models.CharField(max_length=255, blank=True, default="")
    is_internal = models.BooleanField(default=False)

    class Meta:
        db_table = '"oms"."ticket_messages"'
        # Ascending - this is a conversation thread, it reads top-to-bottom,
        # unlike every other timestamped model here.
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.author_role} on ticket {self.ticket_id}"


class DispatchBatch(TenantScopedModel):
    """One set of orders printed together - what the Batch page's History
    shows as a single card. Its documents (PrintBatch rows: the load sheet,
    the airway bill) are generated separately, from separate endpoints, and
    are filed into the same batch when they cover the same orders (see
    oms.batch_services.save_print_batch)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Human-facing id ("B-000123"), same sequence-backed pattern as
    # Ticket.number.
    number = models.BigIntegerField(
        unique=True, editable=False, db_default=RawSQL("nextval('oms.dispatch_batches_number_seq')", [])
    )
    # Empty until a document names one - a Smartlane airway bill isn't
    # scoped to a courier, its load sheet is. A booking batch names the
    # courier it booked with ("" when one click booked several - Auto Book).
    courier = models.CharField(max_length=50, blank=True, default="")
    created_by_user_id = models.UUIDField(null=True, blank=True)
    # Where the batch came from (user, 2026-11-23): "booking" - one Assign
    # Courier click, holding exactly the orders that click booked
    # (batch_services.record_booking_batches); "print" - a set of orders
    # printed together that no booking batch covers (save_print_batch).
    SOURCE_BOOKING = "booking"
    SOURCE_PRINT = "print"
    SOURCE_CHOICES = [(SOURCE_BOOKING, "Booking"), (SOURCE_PRINT, "Print")]
    source = models.CharField(
        max_length=10, choices=SOURCE_CHOICES, default=SOURCE_PRINT, db_default=SOURCE_PRINT
    )

    class Meta:
        db_table = '"oms"."dispatch_batches"'
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="oms_dbatch_org_created_idx"),
        ]

    def __str__(self):
        return self.batch_number

    @property
    def batch_number(self):
        return f"B-{self.number:06d}" if self.number else ""


class DispatchBatchOrder(TenantScopedModel):
    """One order in a DispatchBatch. Removing an order from a batch only
    stamps removed_at - the order itself and the documents already
    generated (whose own order_numbers still list it) are left as they
    were."""

    batch = models.ForeignKey(DispatchBatch, on_delete=models.CASCADE, related_name="entries")
    # Nullable + snapshot number: the batch must still read correctly if
    # the order is later deleted.
    order = models.ForeignKey(
        Order, on_delete=models.SET_NULL, null=True, blank=True, related_name="dispatch_batch_entries"
    )
    order_number = models.CharField(max_length=50)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by_user_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = '"oms"."dispatch_batch_orders"'
        ordering = ["order_number"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "order_number"], name="oms_dbatch_order_unique"),
        ]
        indexes = [
            models.Index(fields=["organization", "order_number"], name="oms_dbatch_order_number_idx"),
        ]

    def __str__(self):
        return f"{self.order_number} in {self.batch_id}"


def _print_batch_upload_path(instance, filename):
    # Grouped by org and day so a bucket/filesystem browse isn't one flat
    # folder of thousands of files - date comes from created_at's default
    # (auto_now_add hasn't run yet at upload time, so use utcnow directly).
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m/%d")
    return f"print_batches/{instance.organization_id}/{stamp}/{instance.id}_{filename}"


class PrintBatch(TenantScopedModel):
    """One generated loadsheet/airway-bill document, kept so it can be
    found and re-downloaded later exactly as it was originally generated -
    not re-fetched from Smartlane, which could return different data if
    anything about those orders changed since (or fail entirely if the
    consignment was later cancelled)."""

    KIND_CHOICES = [
        ("loadsheet", "Load Sheet"),
        ("airway_bill", "Airway Bill"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=15, choices=KIND_CHOICES)
    # Empty for airway_bill - Smartlane's airway/bill api isn't scoped to
    # one courier the way load_sheet is.
    courier = models.CharField(max_length=50, blank=True, default="")
    order_count = models.PositiveIntegerField(default=0)
    # Kept for search (order number lookup) and for display without a join
    # back to orders that may since have changed status/been deleted.
    order_numbers = models.JSONField(default=list, blank=True)
    file = models.FileField(upload_to=_print_batch_upload_path, storage=print_batch_storage)
    content_type = models.CharField(max_length=100, default="application/pdf")
    created_by_user_id = models.UUIDField(null=True, blank=True)
    # The batch card this document shows under on the Batch page.
    batch = models.ForeignKey(
        DispatchBatch, on_delete=models.SET_NULL, null=True, blank=True, related_name="documents"
    )

    class Meta:
        db_table = '"oms"."print_batches"'
        # updated_at, not created_at - a reprint of the same order set
        # reuses its row (see _save_print_batch) and should jump back to
        # the top to reflect what was actually just downloaded.
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.get_kind_display()} ({self.order_count} orders) {self.created_at:%Y-%m-%d}"


class City(models.Model):
    """One city name an order's city must match before the order can be
    Approved (oms.approval_checks) - "LHR" is held back until it reads
    "Lahore". Platform-wide, not per store (so not TenantScopedModel): one
    list for every store, kept by the super admin from the couriers' own
    city lists (oms.city_admin_services) and by hand."""

    SOURCE_CHOICES = [
        ("manual", "Added by hand"),
        ("postex", "PostEx"),
        ("barqraftar", "BarqRaftar"),
        ("leopards", "Leopards"),
    ]

    name = models.CharField(max_length=100)
    # city_key(name) - what matching compares (case/spacing-insensitive).
    name_key = models.CharField(max_length=100, unique=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default="manual")
    # One of pakistan_provinces.PROVINCES, set (and checked) by the super
    # admin on the Cities page - pre-filled from the built-in city list.
    # The orders report's Province column reads it; blank = "Unknown".
    province = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"oms"."cities"'
        ordering = ["name"]

    def __str__(self):
        return self.name


class CitySpelling(models.Model):
    """A misspelt city a person fixed by hand, and what they fixed it to
    (oms.city_fixer) - "sargodah" -> Sargodha. Once the same fix has been
    made LEARNED_AFTER times, Fix Cities makes it by itself. Platform-wide
    like City: a spelling means the same in every store. Undo takes one
    back off `times`."""

    # city_fixer.spelling_key of the typed city ("sargodah").
    typed_key = models.CharField(max_length=100)
    # As the city list spells it.
    city_name = models.CharField(max_length=100)
    times = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"oms"."city_spellings"'
        ordering = ["typed_key"]
        constraints = [
            models.UniqueConstraint(fields=["typed_key", "city_name"], name="city_spelling_unique"),
        ]

    def __str__(self):
        return f"{self.typed_key} -> {self.city_name} ({self.times})"


class Store(TenantScopedModel):
    """One store inside an organization, by the name its orders carry
    (Order.shop) - an organization can run several. store_id is the store's
    own number, unique across every organization (1, 2, 3 ... from one
    sequence), shown in the orders report beside Client Name and Store
    Name. Rows are made by migration 0046 for the stores that already had
    orders, and on the fly for any new name (services.store_ids_for)."""

    name = models.CharField(max_length=150)
    store_id = models.PositiveIntegerField(
        unique=True, editable=False, db_default=RawSQL("nextval('oms.stores_store_id_seq')", [])
    )

    class Meta:
        db_table = '"oms"."stores"'
        ordering = ["store_id"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="oms_store_name_per_org"),
        ]

    def __str__(self):
        return f"{self.name} ({self.store_id})"


def _receiving_image_upload_path(instance, filename):
    # receivings/<store id>/<kind>/<yyyy/mm/dd>/<receiving id>/<image id>_<name>
    # - in the same Bunny zone as the print batches (oms.storage).
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m/%d")
    return (
        f"receivings/{instance.organization_id}/{instance.receiving.kind}/{stamp}/"
        f"{instance.receiving_id}/{instance.id}_{filename}"
    )


class Receiving(TenantScopedModel):
    """Photos a store takes when goods come in (user, 2026-11-18): a
    courier's load sheet handed back at pickup, returned parcels, or new
    inventory. Belongs to the store it was added in; every store of an
    organization sees the organization's receivings (oms.receivings_api).
    The pictures are ReceivingImage rows, kept in Bunny like the print
    batches."""

    KIND_LOADSHEET = "loadsheet"
    KIND_RETURN = "return"
    KIND_INVENTORY = "inventory"
    KIND_CHOICES = [
        (KIND_LOADSHEET, "Load Sheet Receiving"),
        (KIND_RETURN, "Return Receiving"),
        (KIND_INVENTORY, "Inventory Receiving"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    # The courier's name as the store's couriers list has it; blank allowed
    # for Inventory Receiving (goods from a supplier, not a courier).
    courier = models.CharField(max_length=150, blank=True, default="")
    # The day the goods came in - the uploader's own date (today in their
    # browser), changeable in the popup for pictures added later.
    received_on = models.DateField()
    note = models.TextField(blank=True, default="")
    created_by_user_id = models.UUIDField(null=True, blank=True)
    created_by_email = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        db_table = '"oms"."receivings"'
        ordering = ["-received_on", "-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} {self.courier} {self.received_on}"


class ReceivingImage(TenantScopedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    receiving = models.ForeignKey(Receiving, on_delete=models.CASCADE, related_name="images")
    file = models.FileField(upload_to=_receiving_image_upload_path, storage=print_batch_storage, max_length=500)
    original_name = models.CharField(max_length=255, blank=True, default="")
    content_type = models.CharField(max_length=100, default="image/jpeg")
    size = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = '"oms"."receiving_images"'
        ordering = ["created_at"]

    def __str__(self):
        return self.original_name or str(self.id)


class ProductSku(TenantScopedModel):
    """A product name -> SKU (user, 2026-11-19): an order line whose name is
    exactly `product_name` gets `sku` when the order comes in, whichever way
    it comes (Shopify, manual, edit, CSV import - oms.product_skus). One
    row per store's name; an organization's stores share them (the lookup
    covers every store of the organization), as inventory is organization
    level. Many names can share one SKU ("Pack of 2", other stores' names)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product_name = models.CharField(max_length=255)
    sku = models.CharField(max_length=100)
    # Stock units of `sku` in one of this product - "Pack of 2" = 2.
    units = models.PositiveIntegerField(default=1, db_default=1)

    class Meta:
        db_table = '"oms"."product_skus"'
        ordering = ["product_name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "product_name"], name="oms_product_sku_name_per_org"),
        ]

    def __str__(self):
        return f"{self.product_name} -> {self.sku}"


class AutoAdviceLog(TenantScopedModel):
    """One step of Auto Shipper Advice (oms.auto_advice, user 2026-11-26) on
    an order the courier opened for advice: what it would send (dry run),
    sent, or what the courier refused. Shown in Critical Orders > Shipper
    Advice Needed's log, and read back so it doesn't send twice."""

    RESULT_WOULD_SEND = "would_send"
    RESULT_SENT = "sent"
    RESULT_REFUSED = "refused"
    RESULT_ERROR = "error"
    RESULT_CHOICES = [
        (RESULT_WOULD_SEND, "Would send (dry run)"),
        (RESULT_SENT, "Sent"),
        (RESULT_REFUSED, "Refused by courier"),
        (RESULT_ERROR, "Error"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="auto_advice_logs")
    courier = models.CharField(max_length=50, blank=True, default="")
    advice = models.CharField(max_length=20, default="Reattempt")
    result = models.CharField(max_length=20, choices=RESULT_CHOICES)
    message = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        db_table = '"oms"."auto_advice_log"'
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["order", "-created_at"], name="oms_autoadv_order_idx"),
            models.Index(fields=["organization", "-created_at"], name="oms_autoadv_org_idx"),
        ]

    def __str__(self):
        return f"{self.order_id} {self.result}"
