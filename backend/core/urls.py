from django.urls import include, path

from integrations import admin_views as integrations_admin_views

from . import admin_views, notification_views, team_views, views

urlpatterns = [
    path("health/", views.health, name="health"),
    # Fly's health check - no database (views.live).
    path("live/", views.live, name="live"),
    path("health/protected/", views.health_protected, name="health-protected"),
    path("team/", team_views.team_members, name="team-members"),
    path("team/<uuid:user_id>/", team_views.team_member_detail, name="team-member-detail"),
    path("audit-logs/", team_views.audit_logs, name="audit-logs"),
    path("order-logs/", team_views.order_logs, name="order-logs"),
    path("stores/", views.stores, name="stores"),
    path("scan-sessions/", views.scan_session, name="scan-session"),
    path("scan-sessions/end/", views.scan_session_end, name="scan-session-end"),
    path("notifications/", notification_views.notifications, name="notifications"),
    path("notifications/read/", notification_views.notifications_read, name="notifications-read"),
    path("stores/switch/", views.switch_store, name="stores-switch"),
    path("admin/organizations/", admin_views.organizations, name="admin-organizations"),
    # Super admin side Admin Team (owner only) and this login's own access.
    path("admin/me/", admin_views.admin_me, name="admin-me"),
    path("admin/team/", admin_views.admin_team, name="admin-team"),
    path("admin/team/<uuid:user_id>/", admin_views.admin_team_member, name="admin-team-member"),
    path("admin/roles/", admin_views.admin_roles, name="admin-roles"),
    path("admin/roles/<uuid:role_id>/", admin_views.admin_role_detail, name="admin-role-detail"),
    path(
        "admin/organizations/<uuid:organization_id>/",
        admin_views.organization_detail,
        name="admin-organization-detail",
    ),
    path(
        "admin/organizations/<uuid:organization_id>/stores/",
        admin_views.organization_stores,
        name="admin-organization-stores",
    ),
    path(
        "admin/users/<uuid:user_id>/",
        admin_views.update_member,
        name="admin-update-member",
    ),
    path(
        "admin/dispatch-hub/",
        admin_views.dispatch_hub_stores,
        name="admin-dispatch-hub-stores",
    ),
    path(
        "admin/dispatch-hub/<uuid:organization_id>/",
        admin_views.dispatch_hub_store_detail,
        name="admin-dispatch-hub-store-detail",
    ),
    path("admin/activity-logs/", admin_views.activity_logs, name="admin-activity-logs"),
    path("admin/order-logs/", admin_views.order_logs, name="admin-order-logs"),
    # Lives in the integrations app but is mounted here on purpose: the
    # /api/core/admin/ prefix is what AdminIPAllowlistMiddleware matches.
    path("admin/smartlane/", include("integrations.admin_urls")),
    # Same reason - every store's status across every integration.
    path(
        "admin/integrations/",
        integrations_admin_views.integrations_overview,
        name="admin-integrations",
    ),
    # Same reason - FynkTech's own courier accounts (OMS Courier tab).
    path(
        "admin/oms-courier/",
        integrations_admin_views.oms_courier,
        name="admin-oms-courier",
    ),
    path(
        "admin/oms-courier/requests/",
        integrations_admin_views.oms_courier_requests,
        name="admin-oms-courier-requests",
    ),
    path(
        "admin/oms-courier/requests/<uuid:request_id>/",
        integrations_admin_views.oms_courier_request_detail,
        name="admin-oms-courier-request-detail",
    ),
    path(
        "admin/oms-courier/requests/<uuid:request_id>/approve/",
        integrations_admin_views.oms_courier_request_approve,
        name="admin-oms-courier-request-approve",
    ),
    path(
        "admin/oms-courier/requests/<uuid:request_id>/reject/",
        integrations_admin_views.oms_courier_request_reject,
        name="admin-oms-courier-request-reject",
    ),
    # Same reason - lives in the oms app (Ticket FKs Order) but is mounted
    # here for the IP allowlist.
    path("admin/tickets/", include("oms.admin_urls")),
    path("admin/cities/", include("oms.city_admin_urls")),
    path("admin/customers/", include("oms.customer_admin_urls")),
    path("admin/inventory/", include("wms.inventory_admin_urls")),
    # Same reason - lives in the finance app but is mounted here for the
    # IP allowlist.
    path("admin/invoices/", include("finance.admin_urls")),
]
