import uuid

from django.db import models

from core.models import TenantScopedModel


class SmartlaneBusinessConfig(models.Model):
    """The OMS's own credentials as an onboarded Smartlane *business*.

    Platform-level on purpose - a plain Model, not TenantScopedModel. This
    belongs to the deployment, not to any org, and TenantManager would hide
    it from exactly the person who administers it (a super admin carries no
    organization_id). Effectively a singleton; load() is the only accessor.

    client_id/client_secret/jwt_token are stored plaintext, matching
    ShopifyConnection and SmartlaneConnection above - the same
    field-level-encryption caveat applies to all three.

    jwt_token is the HMAC key Smartlane call an "Auth token" (base64 of
    client_id:client_secret:ip). It is not fetched from /portal; they
    issue it and we paste it here. Calls fail with "Invalid Authentication
    Code" until this value and the PHP-style hex HMAC match.
    """

    SINGLETON_PK = 1

    id = models.PositiveSmallIntegerField(primary_key=True, default=SINGLETON_PK, editable=False)
    business_code = models.CharField(max_length=100, blank=True, default="")
    client_id = models.CharField(max_length=255, blank=True, default="")
    client_secret = models.CharField(max_length=255, blank=True, default="")
    jwt_token = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=False)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    last_verify_error = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"integrations"."smartlane_business_config"'

    def __str__(self):
        return f"Smartlane business {self.business_code or '(unconfigured)'}"

    @classmethod
    def load(cls):
        """The row, creating a blank one on first access so callers never
        have to handle None."""
        config, _ = cls.objects.get_or_create(pk=cls.SINGLETON_PK)
        return config

    @property
    def is_configured(self):
        return bool(self.business_code and self.jwt_token)


class SmartlaneCourierOffering(models.Model):
    """A courier the platform offers to organizations, e.g. "Smartlane - Trax".

    This catalog is ours, not Smartlane's: their Business API has no
    courier-list endpoint, so there is nothing to fetch. What it does have
    is warehouses, and the working theory (see the plan's open questions -
    unconfirmed with Smartlane) is that a warehouse is what binds a store's
    booking to a carrier. So each row here is really a warehouse template:
    approving an org for this offering means creating a warehouse for their
    store from these settings, and booking against that warehouse code is
    what selects the courier.

    Platform-level for the same reason as SmartlaneBusinessConfig - a super
    admin has no organization_id, so TenantManager would hide it from them.
    """

    SERVICE_TYPE_CHOICES = [
        ("overnight", "Overnight"),
        ("overland", "Overland"),
    ]

    id = models.BigAutoField(primary_key=True)
    # Write-once: org onboarding records reference offerings by key rather
    # than by FK, so renaming one after the fact would orphan them. The
    # update path ignores this field for that reason.
    key = models.SlugField(max_length=50, unique=True)
    # What tenants pick from, e.g. "Smartlane - Trax".
    label = models.CharField(max_length=100)
    # The carrier alone, e.g. "Trax" - what goes into the Smartlane-side
    # warehouse name. Kept separate from label because the two have
    # different audiences: rendering "{org} - {label}" would produce
    # "Fynk Tech - Smartlane - Trax", where the real warehouses on the
    # Smartlane portal are named like "Fynk Tech-Trax".
    carrier_name = models.CharField(max_length=100, blank=True, default="")
    service_type = models.CharField(
        max_length=20, choices=SERVICE_TYPE_CHOICES, default="overland"
    )
    # Rendered per org when the warehouse is created. Placeholders:
    # {org} and {carrier}.
    warehouse_name_template = models.CharField(
        max_length=150, blank=True, default="{org} - {carrier}"
    )
    auto_booking = models.BooleanField(default=True)
    notes = models.CharField(max_length=500, blank=True, default="")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"integrations"."smartlane_courier_offerings"'
        ordering = ["sort_order", "label"]

    def __str__(self):
        return self.label

    def warehouse_name_for(self, organization_name):
        template = self.warehouse_name_template or "{org} - {carrier}"
        carrier = self.carrier_name or self.label
        return (
            template.replace("{org}", organization_name)
            .replace("{carrier}", carrier)
            .replace("{label}", self.label)
        )


class SmartlaneStoreLink(TenantScopedModel):
    """One organization's onboarding onto the platform's Smartlane business
    account, and the store it becomes.

    Two review gates, which is why there are more statuses than feels
    necessary. The super admin can send the KYC on to Smartlane, who run
    their own review (pending_approval -> in_review), or reject it. The org
    goes active when the super admin approves it with the API key and
    warehouse code booking runs on (see business_services.
    activate_store_link) - with or without that Smartlane step. Nothing
    here books anything until active.

    Tenant-scoped so an org sees only its own request. The catalog it
    references (SmartlaneCourierOffering) is platform-level, hence keys in
    a JSON list rather than a many-to-many.
    """

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("pending_approval", "Pending approval"),
        ("rejected", "Rejected"),
        ("in_review", "In review with Smartlane"),
        ("active", "Active"),
        ("in_active", "Inactive"),
    ]
    # The three Smartlane itself reports back from GET /store.
    SMARTLANE_STATUSES = {"active", "in_active", "in_review"}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")

    # --- KYC, in the order Smartlane's doc lists it ---
    kyc_name = models.CharField(max_length=255, blank=True, default="")
    kyc_logo_url = models.URLField(max_length=500, blank=True, default="")
    # Their doc: "shopify, wordpress, api - in case of business : Api".
    kyc_platform = models.CharField(max_length=50, blank=True, default="api")
    kyc_industry = models.CharField(max_length=150, blank=True, default="")
    kyc_ntn = models.CharField(max_length=50, blank=True, default="")
    kyc_years_in_business = models.PositiveSmallIntegerField(null=True, blank=True)
    kyc_business_address = models.CharField(max_length=500, blank=True, default="")
    # Confirmed by Smartlane's real Postman collection to be genuine KYC
    # fields (their doc's prose field list omitted city/state/CNIC
    # entirely) - kyc_city was originally added believing it was only
    # needed for warehouse provisioning, but the KYC body itself requires
    # it too. kyc_zip_code remains warehouse-only - not part of KYC.
    kyc_city = models.CharField(max_length=100, blank=True, default="")
    kyc_state = models.CharField(max_length=100, blank=True, default="")
    kyc_zip_code = models.CharField(max_length=20, blank=True, default="")
    kyc_avg_order_value = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    kyc_avg_monthly_sales = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    kyc_annual_retail_sales = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    kyc_poc_name = models.CharField(max_length=150, blank=True, default="")
    kyc_email = models.CharField(max_length=255, blank=True, default="")
    kyc_phone = models.CharField(max_length=50, blank=True, default="")
    kyc_poc_cnic = models.CharField(max_length=50, blank=True, default="")

    # SmartlaneCourierOffering.key values - keys not FKs, so the catalog can
    # be reordered or pruned without rewriting requests. See that model's
    # note on why key is write-once.
    requested_offerings = models.JSONField(default=list, blank=True)

    smartlane_store_id = models.CharField(max_length=100, blank=True, default="")

    requested_by_user_id = models.UUIDField(null=True, blank=True)
    requested_at = models.DateTimeField(null=True, blank=True)
    reviewed_by_email = models.CharField(max_length=255, blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Rejection reason, shown to the org - the whole point of rejecting is
    # telling them what to fix.
    review_note = models.CharField(max_length=500, blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    # Whatever Smartlane's KYC call answered, kept verbatim for debugging.
    last_submit_response = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = '"integrations"."smartlane_store_links"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization"], name="integrations_one_smartlane_store_per_org"
            )
        ]

    def __str__(self):
        return f"Smartlane store link ({self.status})"

    @property
    def is_live(self):
        return self.status == "active" and bool(self.smartlane_store_id)


class SmartlaneStoreWarehouse(TenantScopedModel):
    """A warehouse Smartlane created for a store, one per requested courier
    offering - this is the row that actually binds a booking to a carrier
    (see SmartlaneCourierOffering.warehouse_name_for and the plan's open
    question this design rests on).

    Created automatically once a SmartlaneStoreLink goes active (see
    business_services.provision_warehouses) rather than by hand. Kept even
    if provisioning fails, with the error recorded, so the admin page can
    show what needs retrying instead of silently having nothing.
    """

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("active", "Active"),
        ("failed", "Failed"),
        ("revoked", "Revoked"),
    ]

    store_link = models.ForeignKey(
        SmartlaneStoreLink, on_delete=models.CASCADE, related_name="warehouses"
    )
    offering = models.ForeignKey(
        SmartlaneCourierOffering, on_delete=models.PROTECT, related_name="+"
    )
    smartlane_warehouse_code = models.CharField(max_length=100, blank=True, default="")
    name = models.CharField(max_length=150, blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_provision_error = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        db_table = '"integrations"."smartlane_store_warehouses"'
        constraints = [
            models.UniqueConstraint(
                fields=["store_link", "offering"],
                name="integrations_one_warehouse_per_store_offering",
            )
        ]

    def __str__(self):
        return f"{self.name or self.offering_id} ({self.status})"


class SmartlaneRequest(TenantScopedModel):
    """One tenant-initiated ask that needs a super-admin OK before it reaches
    Smartlane: register/update a webhook, edit or revoke a warehouse, or apply
    for financing. Same two-step shape as SmartlaneStoreLink's onboarding gate
    (submit -> pending_approval -> admin approve/reject -> approval is what
    actually calls Smartlane), shared across three request types instead of
    three near-identical models - see business_services.approve_request for
    the per-type dispatch.
    """

    TYPE_CHOICES = [
        ("webhook", "Webhook"),
        ("warehouse_edit", "Warehouse edit/revoke"),
        ("finance", "Finance application"),
    ]
    STATUS_CHOICES = [
        ("pending_approval", "Pending approval"),
        ("rejected", "Rejected"),
        ("approved", "Approved"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store_link = models.ForeignKey(
        SmartlaneStoreLink, on_delete=models.CASCADE, related_name="requests"
    )
    request_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending_approval")
    # request_type-specific fields, e.g.
    #  webhook: {"url": "...", "type": "..."}
    #  warehouse_edit: {"warehouse_id": 5, "action": "edit"|"revoke", "name": ..., "shipper_name": ...,
    #                    "email": ..., "phone": ..., "address": ..., "city": ..., "area": ...,
    #                    "zip_code": ..., "service_type": ..., "auto_booking": true}
    #  finance: {"product_code": "..."}
    payload = models.JSONField(default=dict)
    requested_by_user_id = models.UUIDField(null=True, blank=True)
    requested_at = models.DateTimeField(null=True, blank=True)
    reviewed_by_email = models.CharField(max_length=255, blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=500, blank=True, default="")
    last_response = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = '"integrations"."smartlane_requests"'
        ordering = ["-requested_at", "-created_at"]

    def __str__(self):
        return f"Smartlane {self.request_type} request ({self.status})"


class ShopifyConnection(TenantScopedModel):
    """One Shopify store per organization. access_token/webhook_secret are
    stored plaintext for now, matching the legacy public.shopify_integrations
    table this replaces - worth hardening (field-level encryption) before
    onboarding real external tenants, same caveat as that legacy table."""

    shop_domain = models.CharField(max_length=255, unique=True)
    shop_name = models.CharField(max_length=255, blank=True, default="")
    access_token = models.CharField(max_length=255)
    webhook_secret = models.CharField(max_length=255)
    currency = models.CharField(max_length=10, blank=True, default="")
    is_connected = models.BooleanField(default=False)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    # Toggle from the integrations page - lets a tenant pause writes from
    # both the manual "Sync now" and the order webhook without disconnecting
    # (which would drop credentials/webhook registrations entirely).
    auto_sync_orders = models.BooleanField(default=True)
    # Separate opt-in toggle for the *outbound* direction - fulfillment/
    # tracking + an OMS:<Status> tag pushed to Shopify on every OMS status
    # change (see integrations.services.sync_order_to_shopify). Defaults to
    # off: unlike importing orders, writing to a merchant's live Shopify
    # order is not something to switch on silently for existing connections.
    push_status_to_shopify = models.BooleanField(default=False)
    # True once webhooks are successfully registered - toggleable from the
    # integrations page (see ShopifyConnectionView.patch), which calls
    # register/unregister_webhook against the ids stored below.
    webhooks_active = models.BooleanField(default=False)
    # Shopify webhook ids from the last successful registration, so they
    # can actually be unregistered again when the user turns this off -
    # without this there'd be no way to find them to delete.
    webhook_ids = models.JSONField(default=list, blank=True)
    # A store whose 1-hour token OMS renews itself (integrations.
    # shopify_token): its own Shopify app's client id, refresh token and
    # expiry times. NULL for every other store - the FynkTech AI connector's
    # stores included: the connector keeps its own refresh_token /
    # access_token_expires_at columns on this table (not in this model, never
    # touched by OMS). Nullable with no default, so the connector's own
    # INSERT (an explicit column list) keeps working.
    oms_token_renewal = models.JSONField(null=True, blank=True, default=None)

    class Meta:
        db_table = '"integrations"."shopify_connections"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization"], name="integrations_one_shopify_connection_per_org"
            )
        ]

    def __str__(self):
        return self.shop_domain


class SmartlaneConnection(TenantScopedModel):
    """A Smartlane courier account an organization books through - up to
    one of each kind: the org's own (connected from the Smartlane page) and
    OMS Courier (API key set by the platform team, see business_services.
    activate_store_link). api_key books consignments and fetches tracking/
    documents (outbound); separately, Smartlane can also call our webhook
    to report shipment status changes - that side is push, this side is
    pull, they don't depend on each other."""

    KIND_OWN = "own"
    KIND_OMS = "oms"
    KIND_CHOICES = [
        (KIND_OWN, "Organization's own account"),
        (KIND_OMS, "OMS Courier"),
    ]
    # The Courier row an order booked through each account carries - which
    # is also how an order remembers the account to track, print and cancel
    # it through, without a column of its own on Order.
    COURIER_NAMES = {KIND_OWN: "Smartlane", KIND_OMS: "OMS Courier"}

    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_OWN)
    api_key = models.CharField(max_length=255, blank=True, default="")
    # From Smartlane's Store > Warehouse section (or the warehouse/list
    # api) - required on every booking call, consignments must belong to
    # this warehouse.
    store_warehouse_code = models.CharField(max_length=100, blank=True, default="")
    webhook_secret = models.CharField(max_length=255)
    # Identifies which org a webhook POST belongs to (embedded in the
    # callback URL registered with Smartlane) - Smartlane has no
    # per-request "account domain" header the way Shopify does, so this
    # plays that role instead. Never regenerated after connect, so the
    # registered callback URL keeps working across reconnects/edits.
    webhook_token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    is_connected = models.BooleanField(default=False)
    webhooks_active = models.BooleanField(default=False)
    last_event_at = models.DateTimeField(null=True, blank=True)
    events_received_count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = '"integrations"."smartlane_connections"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "kind"],
                name="integrations_one_smartlane_connection_per_kind",
            )
        ]

    def __str__(self):
        return f"Smartlane {self.kind} ({self.organization_id})"

    @property
    def webhook_path(self):
        return f"/api/integrations/smartlane/webhook/{self.webhook_token}/"

    @property
    def courier_name(self):
        return self.COURIER_NAMES[self.kind]

    @classmethod
    def for_order(cls, order):
        """The connected account to track, print or cancel `order` through:
        the one it was booked with, going by its courier. An order booked
        through neither (no courier yet, or another courier) falls back to
        whichever account the org has connected, its own first. A Dispatch
        Hub booking (Order.platform_reference) is FynkTech's own account's."""
        if order.platform_reference:
            from core.platform_service import platform_organization_id

            return cls.all_objects.filter(
                organization_id=platform_organization_id(), kind=cls.KIND_OWN, is_connected=True
            ).first()
        connected = cls.all_objects.filter(
            organization_id=order.organization_id, is_connected=True
        )
        name = order.courier.name if order.courier_id else ""
        for kind, courier_name in cls.COURIER_NAMES.items():
            if name == courier_name:
                return connected.filter(kind=kind).first()
        return connected.filter(kind=cls.KIND_OWN).first() or connected.first()


    @staticmethod
    def reference_for(order):
        """What the booking account knows `order` by - its store-coded
        reference when booked through FynkTech's account from the Dispatch
        Hub, else its own order number."""
        return order.platform_reference or order.order_number


class SmartlaneShipment(TenantScopedModel):
    """Everything Smartlane reports about one order's consignment - every
    field of its /track row and status webhook, plus the latest shipper
    advice - kept as Smartlane sends it (services.record_smartlane_shipment).
    The order itself only takes what it already has a field for (Sub
    Status, CN, return reason, paid, tag); the rest lives here. One row per
    order: a rebooked order is still the same store_order_id at Smartlane,
    whose /track answers with the latest consignment."""

    SETTLEMENT_SETTLED = "Settled"

    order = models.OneToOneField(
        "oms.Order", on_delete=models.CASCADE, related_name="smartlane_shipment"
    )
    # SmartlaneConnection.courier_name of the account that reported it.
    account = models.CharField(max_length=50, blank=True, default="")
    store_id = models.CharField(max_length=50, blank=True, default="")
    store_order_id = models.CharField(max_length=100, blank=True, default="")
    consignment_id = models.CharField(max_length=50, blank=True, default="")
    consignment_number = models.CharField(max_length=100, blank=True, default="")
    batch_id = models.CharField(max_length=50, blank=True, default="")
    warehouse_code = models.CharField(max_length=100, blank=True, default="")
    warehouse_name = models.CharField(max_length=255, blank=True, default="")
    # The real carrier Smartlane routed it to ("leopards", "barq_raftar") -
    # the order's own courier stays the Smartlane account it was booked
    # through, which is how it's tracked/printed/cancelled.
    carrier = models.CharField(max_length=50, blank=True, default="")
    state = models.CharField(max_length=50, blank=True, default="")
    courier_status = models.CharField(max_length=255, blank=True, default="")
    # "Pending" until Smartlane pays the store the parcel's COD, then
    # "Settled" (only ever seen on delivered parcels).
    courier_settlement = models.CharField(max_length=50, blank=True, default="")
    order_label = models.CharField(max_length=255, blank=True, default="")
    # The carrier's reason the parcel is coming back (Leopards' "Ready for
    # Return - <REASON>" step in tracking_history).
    return_reason = models.CharField(max_length=255, blank=True, default="")
    qrcode_url = models.CharField(max_length=500, blank=True, default="")
    barcode_url = models.CharField(max_length=500, blank=True, default="")

    # Smartlane's per-stage times - null until that stage happens.
    queued_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    out_for_delivery_at = models.DateTimeField(null=True, blank=True)
    attempted_at = models.DateTimeField(null=True, blank=True)
    return_in_progress_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    returned_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    disputed_at = models.DateTimeField(null=True, blank=True)

    # The carrier's own scan history, newest first: [{"status", "date"}].
    tracking_history = models.JSONField(default=list, blank=True)
    last_payload = models.JSONField(default=dict, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)

    # Smartlane's Shipper Advice webhook - the carrier asking us to choose
    # Reattempt or Return before `expiry`.
    advice_reason = models.CharField(max_length=255, blank=True, default="")
    advice_actions = models.JSONField(default=list, blank=True)
    advice_expiry = models.CharField(max_length=50, blank=True, default="")
    advice_received_at = models.DateTimeField(null=True, blank=True)
    last_advice_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = '"integrations"."smartlane_shipments"'
        indexes = [
            models.Index(
                fields=["organization", "courier_settlement"],
                name="sl_shipment_settlement_idx",
            ),
            models.Index(fields=["organization", "carrier"], name="sl_shipment_carrier_idx"),
        ]

    def __str__(self):
        return f"Smartlane shipment {self.store_order_id} ({self.consignment_number or 'no CN yet'})"


class OmsCourierEnrollment(TenantScopedModel):
    """A store's request to ship with one courier through OMS Courier -
    FynkTech's own account for it (the super admin's OMS Couriers tab), not
    the store's. Turning a courier on (or changing its details) asks; the
    super admin approves or rejects it with a message on the tab's Requests
    page. The Dispatch Hub books a store's orders through FynkTech's account
    only with couriers that are on and approved (is_enabled_for). Shipper
    details are generic for now; per-courier fields can join later."""

    COURIER_SMARTLANE = "smartlane"
    COURIER_POSTEX = "postex"
    COURIER_BARQRAFTAR = "barq_raftar"
    COURIER_LEOPARDS = "leopards"
    COURIER_CHOICES = [
        (COURIER_SMARTLANE, "Smartlane"),
        (COURIER_POSTEX, "PostEx"),
        (COURIER_BARQRAFTAR, "BarqRaftar"),
        (COURIER_LEOPARDS, "Leopards"),
    ]
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    courier = models.CharField(max_length=20, choices=COURIER_CHOICES)
    # The store's own switch. Turning it off keeps the details and the
    # approval, so turning it back on unchanged needs no new review.
    is_enabled = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    store_name = models.CharField(max_length=255)
    phone = models.CharField(max_length=50)
    pickup_address = models.CharField(max_length=500)
    # Courier-specific form fields beyond the generic three above - for
    # PostEx, its own "Add Address" form (city, address type, shipper,
    # contacts; see oms_courier_views.POSTEX_FIELDS), which becomes a pickup
    # address on FynkTech's PostEx account when approved.
    details = models.JSONField(default=dict, blank=True)
    # What the courier calls the store's address on FynkTech's account once
    # approved - PostEx's addressCode, sent as pickupAddressCode on every
    # booking of this store's orders through FynkTech's account.
    courier_reference = models.CharField(max_length=50, blank=True, default="")
    requested_at = models.DateTimeField(null=True, blank=True)
    # The super admin's message to the store, shown on its OMS Courier page.
    review_note = models.CharField(max_length=500, blank=True, default="")
    reviewed_by_email = models.CharField(max_length=255, blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"integrations"."oms_courier_enrollments"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "courier"], name="integrations_one_oms_courier_enrollment"
            )
        ]

    def __str__(self):
        return f"OMS Courier {self.courier} ({self.organization_id})"

    @classmethod
    def is_enabled_for(cls, organization_id, courier):
        return cls.all_objects.filter(
            organization_id=organization_id, courier=courier, is_enabled=True,
            status=cls.STATUS_APPROVED,
        ).exists()


class SmartlaneSyncJob(TenantScopedModel):
    """Tracks one background Smartlane status-sync run - the manual "Sync
    now" button's equivalent of ShopifySyncJob below, simplified (no
    mode/ranges - poll_smartlane_statuses always checks the same "every
    non-final order" scope, there's no full/incremental/custom distinction
    to make). No FK back to SmartlaneConnection - there's only ever one per
    org, and only the most recent job is ever read (no job-history UI)."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="pending")
    # Cooperative cancellation - same convention as ShopifySyncJob.
    # poll_smartlane_statuses checks this between chunks and stops itself.
    cancel_requested = models.BooleanField(default=False)
    # How many of this run's orders have been asked about so far / were
    # actually recognised+updated by Smartlane, and how many are in scope
    # for this run in total (poll_smartlane_statuses's query result count,
    # capped at its own `limit`) - lets the UI show "X of Y checked".
    checked_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    total_available = models.PositiveIntegerField(null=True, blank=True)
    error_message = models.CharField(max_length=500, blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"integrations"."smartlane_sync_jobs"'
        ordering = ["-created_at"]


class ShopifySyncJob(TenantScopedModel):
    """Tracks one background order-sync run. No FK back to a specific
    ShopifyConnection - there's only ever one per org, and only the most
    recent job is ever read (no job-history UI)."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]
    MODE_CHOICES = [
        ("full", "Full"),
        ("incremental", "Incremental"),
        ("custom", "Custom Range"),
        ("backfill", "Gap Backfill"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="pending")
    mode = models.CharField(max_length=15, choices=MODE_CHOICES)
    # Cooperative cancellation - the running thread checks this after each
    # page and stops itself if set, rather than anything actually killing
    # the thread. Also lets the cancel endpoint give instant UI feedback
    # (it flips `status` to "cancelled" directly too) even for a job whose
    # thread has already died - e.g. a runserver auto-reload mid-sync,
    # which otherwise leaves the row stuck at "running" forever with
    # nothing left able to update it.
    cancel_requested = models.BooleanField(default=False)
    # Only set for mode="custom" - the requested bounds, for display
    # ("Custom: Jul 1 - Jul 31") rather than a real query filter.
    range_from = models.DateField(null=True, blank=True)
    range_to = models.DateField(null=True, blank=True)
    # mode="backfill": a list of {"from": "YYYY-MM-DD", "to": "..."} windows
    # fetched one after another in a single job. Gap backfills are usually
    # several disconnected stretches (a fortnight in June, a day in March),
    # and syncing one span covering all of them would re-pull every
    # complete month in between - the whole point is to fetch only what's
    # actually missing.
    ranges = models.JSONField(default=list, blank=True)
    pages_fetched = models.PositiveIntegerField(default=0)
    total_fetched = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    # Orders that raised an error during upsert (bad/unexpected data) are
    # counted here and skipped rather than aborting the whole sync - see
    # run_shopify_sync. error_message holds the most recent skip reason,
    # not a job-level failure, when skipped_count > 0 but status still
    # reaches "completed".
    skipped_count = models.PositiveIntegerField(default=0)
    # Total orders matching this sync's filters, per Shopify's own count
    # endpoint - fetched once at start so progress can show "X of Y
    # fetched, Z remaining" instead of just a running total.
    total_available = models.PositiveIntegerField(null=True, blank=True)
    # created_at of the last order actually written, updated as the sync
    # progresses (same cadence as the other counters). If this job dies
    # mid-run (e.g. a server restart kills the background thread), the next
    # sync resumes from here via created_at_min instead of restarting from
    # page 1 - see views.ShopifySyncView.post and get.
    resume_cursor = models.DateTimeField(null=True, blank=True)
    error_message = models.CharField(max_length=500, blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"integrations"."shopify_sync_jobs"'
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.mode} sync ({self.status})"


# BarqRaftar's models live in their own subpackage (integrations/barqraftar/),
# in their own Postgres schema, entirely separate from Smartlane/Shopify
# above - see that package's models.py. Django only auto-discovers an app's
# *single* models module (this file) or a models/ package, not an arbitrary
# subpackage, so this import is what makes it find BarqRaftarConnection,
# BarqRaftarShipment and BarqRaftarSyncJob at all. Import only, never edit
# BarqRaftar's own models from here.
from .barqraftar.models import (  # noqa: E402,F401
    BarqRaftarConnection,
    BarqRaftarShipment,
    BarqRaftarSyncJob,
)

# Same reason for PostEx (integrations/postex/, own "postex_integrations"
# schema). Import only, never edit PostEx's models from here.
from .postex.models import (  # noqa: E402,F401
    PostExConnection,
    PostExShipment,
    PostExSyncJob,
)

# Same reason for Leopards Courier (integrations/leopards/, own
# "leopards_integrations" schema). Import only, never edit Leopards' models
# from here.
from .leopards.models import (  # noqa: E402,F401
    LeopardsConnection,
    LeopardsShipment,
    LeopardsSyncJob,
)
