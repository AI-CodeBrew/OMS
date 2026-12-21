import uuid

from django.db import models

from .context import current_is_super_admin, current_organization_id, current_organization_ids


class TenantManager(models.Manager):
    """Default manager for TenantScopedModel subclasses. Filters every read
    by the organization resolved for the current request, and fails
    closed (returns nothing) when there's no tenant context at all - e.g.
    a shell or one-off script that never went through TenantMiddleware.
    Use `all_objects` there instead of loosening this default."""

    def get_queryset(self):
        qs = super().get_queryset()
        if current_is_super_admin.get():
            return qs
        organization_ids = current_organization_ids.get()
        if organization_ids:
            return qs.filter(organization_id__in=organization_ids)
        organization_id = current_organization_id.get()
        if organization_id is None:
            return qs.none()
        return qs.filter(organization_id=organization_id)


class TenantScopedModel(models.Model):
    """Base class for every business model. Every table gets an
    organization_id FK to core.Organization plus a manager that scopes
    reads to the current tenant by default, so a forgotten filter() in a
    view can't leak another organization's rows."""

    organization = models.ForeignKey(
        "core.Organization", on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TenantManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True


class Organization(models.Model):
    PLAN_CHOICES = [
        ("free", "Free"),
        ("starter", "Starter"),
        ("growth", "Growth"),
        ("enterprise", "Enterprise"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    plan = models.CharField(max_length=20, choices=PLAN_CHOICES, default="free")
    is_active = models.BooleanField(default=True)
    # True for a store created from the tenant side purely to hold CSV-
    # imported orders (Settings > Stores > "Create manual store") - no
    # Shopify/courier connections expected, orders arrive via
    # oms.order_importer instead. Lets the frontend decide which store
    # switcher entries show "Import orders" vs the usual integration cards.
    is_manual_store = models.BooleanField(default=False)
    # True for the one hidden organization that holds FynkTech's own courier
    # accounts (the super admin's "OMS Courier" tab - see core.
    # platform_service). Reusing a real org lets those accounts live in the
    # same tenant-scoped connection tables and be managed through the same
    # integration screens a store admin uses. Never listed as a store.
    is_platform = models.BooleanField(default=False)
    # The store's short number (1, 2, 3 ... in creation order), so two stores
    # with the same name can still be told apart. Taken from a database
    # sequence on first save - see save().
    store_code = models.PositiveIntegerField(unique=True, null=True, blank=True, editable=False)
    # What FynkTech does for this store (super admin's Stores tab) - blank
    # until set there. Display only; nothing in the app depends on it.
    SERVICE_MODEL_CHOICES = [
        ("all_in_one", "All in One"),        # dispatching, fulfilment and delivery with OMS couriers
        ("fulfilment", "Only Fulfilment"),   # FynkTech dispatches; the store's own courier delivers
        ("courier", "Only Courier"),         # OMS couriers connected; the store dispatches itself
        ("oms_only", "Just OMS"),            # OMS for visibility only
    ]
    service_model = models.CharField(max_length=20, choices=SERVICE_MODEL_CHOICES, blank=True, default="")
    # An organization with several stores: each extra store points at the
    # main one (one level only - a main store never has a parent). The
    # stores keep their own orders, Shopify and couriers; the main store's
    # org_admins can open all of them, and they share ONE inventory, held
    # under the main store (see core.org_group and wms.models).
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="child_stores"
    )
    # Shopify updates to orders already in OMS (super admin's Stores page,
    # test organizations only - integrations.services.SHOPIFY_RESYNC_STORES).
    # Off: an order is taken from Shopify once, when it lands. On: later
    # Shopify updates apply until the order is booked with a courier.
    shopify_resync_orders = models.BooleanField(default=False, db_default=False)
    # Auto Shipper Advice (user, 2026-11-26 - oms.auto_advice): every order
    # of this store that its courier opens for advice gets "Reattempt" by
    # itself. Switched in Critical Orders > Shipper Advice Needed. On the
    # hidden platform organization (is_platform) it's the Dispatch Hub's
    # switch - for every Hub store's orders.
    auto_shipper_advice = models.BooleanField(default=False, db_default=False)
    # "Stop If No Stock" (user, 2026-12-19 - the switch on the store's own
    # IMS > Inventory page). On: an order the warehouse can't cover isn't
    # booked with a courier, from the store or the Dispatch Hub. Off: it's
    # booked and the stock goes negative. Kept on the main store - the stores
    # of an organization share one inventory, so they share this too (read /
    # set it with wms.services.stops_without_stock / set_stop_without_stock,
    # never directly).
    stop_when_no_stock = models.BooleanField(default=False, db_default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"core"."organizations"'
        constraints = [
            models.UniqueConstraint(
                fields=["is_platform"],
                condition=models.Q(is_platform=True),
                name="core_one_platform_organization",
            )
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if self.store_code is None:
            from django.db import connection

            with connection.cursor() as cursor:
                cursor.execute("select nextval('core.organization_store_code_seq')")
                self.store_code = cursor.fetchone()[0]
        super().save(*args, **kwargs)


class Membership(models.Model):
    ROLE_CHOICES = [
        ("org_admin", "Org Admin"),
        ("org_user", "Org User"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="memberships"
    )
    # Supabase auth.users.id - deliberately not a Django FK. Tenant users
    # are managed by Supabase Auth, not Django's own auth system.
    user_id = models.UUIDField()
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="org_user")
    # For org_user: exactly one of oms|wms|finance. Org admin may store all
    # enabled modules or leave empty (treated as full access at runtime).
    # With a role (role_ref) this only mirrors the role's modules, for the
    # login token; the role's page permissions are what's enforced.
    allowed_modules = models.JSONField(default=list, blank=True)
    # The staff login's role (core.Role) - what it may open and change.
    # Org admins have none: full access.
    role_ref = models.ForeignKey(
        "core.Role", null=True, blank=True, on_delete=models.PROTECT, related_name="memberships"
    )
    # This login's own pages, picked on the Team form: {page: "read"|"write"}
    # (core.pages). When set it is what the login may do - ahead of any role.
    page_permissions = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"core"."memberships"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user_id"], name="core_membership_unique_user_per_org"
            )
        ]

    def __str__(self):
        return f"{self.user_id} @ {self.organization_id} ({self.role})"


class Role(TenantScopedModel):
    """A store's own staff role, made by its admin: a name and, per page
    (core.pages.PAGES), "read" or "write". Pages left out: no access."""

    name = models.CharField(max_length=80)
    permissions = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = '"core"."roles"'
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="core_role_name_per_org")
        ]

    def __str__(self):
        return f"{self.name} @ {self.organization_id}"


class OrganizationModule(models.Model):
    MODULE_CHOICES = [
        ("oms", "OMS"),
        # Inventory Management: Inventory + Purchase Orders (moved out of WMS).
        ("ims", "IMS"),
        ("wms", "WMS"),
        ("finance", "Finance"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="modules"
    )
    module = models.CharField(max_length=20, choices=MODULE_CHOICES)
    is_enabled = models.BooleanField(default=False)

    class Meta:
        db_table = '"core"."organization_modules"'
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "module"], name="core_org_module_unique"
            )
        ]

    def __str__(self):
        return f"{self.organization_id}:{self.module}={'on' if self.is_enabled else 'off'}"


class OrganizationAuditLog(TenantScopedModel):
    """Org-wide activity log for the org admin Logs tab and, across every
    store, the super admin's Logs tab (core.activity_log_service)."""

    ROLE_STORE_ADMIN = "store_admin"
    ROLE_STORE_USER = "store_user"
    ROLE_SUPER_ADMIN = "super_admin"
    ROLE_SYSTEM = "system"
    ROLE_CHOICES = [
        (ROLE_STORE_ADMIN, "Store admin"),
        (ROLE_STORE_USER, "Store user"),
        (ROLE_SUPER_ADMIN, "FynkTech"),
        (ROLE_SYSTEM, "System"),
    ]

    # Null for something the super admin did on the platform itself (e.g. on
    # the Tickets or Invoices tab) that names no store - only the super
    # admin's Logs tab shows those; TenantManager never matches them.
    organization = models.ForeignKey(
        "core.Organization", on_delete=models.CASCADE, related_name="+", null=True, blank=True
    )
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_user_id = models.UUIDField(null=True, blank=True)
    actor_email = models.CharField(max_length=255, blank=True, default="")
    actor_role = models.CharField(max_length=20, choices=ROLE_CHOICES, blank=True, default="")
    action = models.CharField(max_length=64)
    # orders|wms|integrations|team|finance|support|store|other - see
    # activity_log_service.category_for.
    category = models.CharField(max_length=20, blank=True, default="")
    entity_type = models.CharField(max_length=64, blank=True, default="")
    entity_id = models.CharField(max_length=64, blank=True, default="")
    summary = models.CharField(max_length=500)
    metadata = models.JSONField(default=dict, blank=True)
    # Where it came from - the request that caused it, when there was one.
    ip_address = models.CharField(max_length=64, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")
    request_method = models.CharField(max_length=8, blank=True, default="")
    request_path = models.CharField(max_length=255, blank=True, default="")
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        db_table = '"core"."organization_audit_logs"'
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="core_audit_org_created"),
            models.Index(fields=["-created_at"], name="core_audit_created"),
        ]

    def __str__(self):
        return f"{self.action} @ {self.organization_id}"


class DispatchHubStore(models.Model):
    """Stores the super admin has pulled into the Dispatch Hub - operated
    together as one multi-store Orders/Batch/Dashboard/Returns/Reports view
    (see middleware.py's X-Dispatch-Hub handling). Platform-level config
    about which orgs are in the Hub, not tenant business data - plain
    Manager, never filtered by TenantManager, same reasoning as
    Organization/Membership above."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(
        Organization, on_delete=models.CASCADE, related_name="dispatch_hub_entry"
    )
    # What FynkTech bills this store per dispatched order - the default an
    # invoice draft starts from (see finance.Invoice in a later phase),
    # editable per invoice afterwards.
    per_order_rate = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    added_by = models.UUIDField(null=True, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"core"."dispatch_hub_stores"'
        ordering = ["organization__name"]

    def __str__(self):
        return f"Dispatch Hub: {self.organization_id}"


class Notification(TenantScopedModel):
    """A message for a store's own users, under the bell in its header -
    FynkTech's super admin changing one of the store's orders (see
    oms.views.OrderViewSet.update) or answering/editing its OMS Courier
    request, so the store knows what changed. No FK to the order (core
    doesn't import oms) - its id and number are kept instead."""

    KIND_ORDER_EDITED = "order_edited"
    # The super admin editing, approving or rejecting the store's OMS
    # Courier request (integrations.oms_courier_service).
    KIND_COURIER_REQUEST = "oms_courier_request"
    KIND_CHOICES = [
        (KIND_ORDER_EDITED, "Order edited by FynkTech"),
        (KIND_COURIER_REQUEST, "OMS Courier request updated by FynkTech"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    title = models.CharField(max_length=255)
    message = models.CharField(max_length=1000, blank=True, default="")
    order_id = models.UUIDField(null=True, blank=True)
    order_number = models.CharField(max_length=100, blank=True, default="")
    # [{"field", "label", "old", "new"}] - every value as shown, before/after.
    changes = models.JSONField(default=list, blank=True)
    actor_email = models.CharField(max_length=255, blank=True, default="")
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"core"."notifications"'
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "-created_at"], name="core_notification_org_idx")]

    def __str__(self):
        return f"{self.kind} ({self.organization_id})"


class AdminRole(models.Model):
    """A super admin side role (core.admin_pages): which super admin pages
    it can open - {page key: "read" | "write"}; a page left out = no access.
    Platform-wide, not a store's."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80, unique=True)
    permissions = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"core"."admin_roles"'
        ordering = ["name"]

    def __str__(self):
        return self.name


class AdminStaff(models.Model):
    """A super admin login with limited access - FynkTech staff given some
    super admin pages by an owner (a super admin login with no row here,
    which can do everything). Access comes from `role`, or from its own
    `page_permissions` when it has no role. The login's app_metadata also
    says admin_staff=true, so a login whose row is gone gets nothing rather
    than full access (core.middleware)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.UUIDField(unique=True)
    email = models.CharField(max_length=255)
    name = models.CharField(max_length=150, blank=True, default="")
    role = models.ForeignKey(AdminRole, null=True, blank=True, on_delete=models.SET_NULL, related_name="staff")
    page_permissions = models.JSONField(null=True, blank=True)
    created_by = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"core"."admin_staff"'
        ordering = ["created_at"]

    def __str__(self):
        return self.email

    def permissions(self):
        from .admin_pages import clean_permissions

        raw = self.role.permissions if self.role_id else self.page_permissions
        return clean_permissions(raw)


class ScanSession(models.Model):
    """A phone paired as a laptop's scanner (core/scan_sessions.py): the login
    and store the laptop had when Scan was pressed, so the phone keeps scanning
    under them after the laptop sleeps or closes, and when its cross ended it.
    The phone's token only names this row - nothing it carries grants access.

    The identity is a snapshot of the laptop's sign-in (its JWT claims and, for
    a super admin, the store or Hub it was operating). A store member's role
    and modules are still re-read from Membership on every scan, as for any
    login (core/middleware.py). Platform plumbing, not tenant business data -
    plain Manager, same reasoning as Organization/Membership above."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.UUIDField()
    email = models.CharField(max_length=255, blank=True, default="")
    # From the JWT's app_metadata at the time - see TenantMiddleware.
    role = models.CharField(max_length=32, blank=True, default="")
    organization_id = models.UUIDField(null=True, blank=True)
    modules = models.JSONField(null=True, blank=True)
    # A super admin's X-Act-As-Organization / X-Dispatch-Hub at the time.
    act_as_organization_id = models.CharField(max_length=64, blank=True, default="")
    hub = models.CharField(max_length=16, blank=True, default="")
    # The JWT's app_metadata.admin_staff: a limited super admin login (see
    # AdminStaff) - so a phone of a staff login whose AdminStaff row is gone
    # gets nothing, never an owner's full access (core.middleware).
    admin_staff = models.BooleanField(default=False, db_default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # Set by the phone's cross. An ended session's tokens are refused everywhere.
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"core"."scan_sessions"'

    def __str__(self):
        return f"Scan session {self.id} ({self.user_id})"
