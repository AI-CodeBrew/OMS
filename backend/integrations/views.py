import base64
import hashlib
import hmac
import json
import logging
import threading
import uuid
from datetime import timedelta

from django.conf import settings
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from oms.models import Order
from rest_framework import status as http_status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.context import current_organization_id
from core.events import publish_event
from core.middleware import get_client_ip
from core.permissions import IsOrgAdmin
from core.platform_service import is_platform_organization
from core.rbac import write_audit_log
from oms import services as oms_services

from . import business_services
from . import shopify_client
from . import shopify_token
from . import services
from . import smartlane_client
from .models import ShopifyConnection, ShopifySyncJob, SmartlaneConnection, SmartlaneSyncJob
from .serializers import (
    ShopifyConnectionSerializer,
    ShopifySyncJobSerializer,
    SmartlaneConnectionSerializer,
    SmartlaneSyncJobSerializer,
)
from .services import upsert_order_from_shopify

logger = logging.getLogger(__name__)

# topic -> the url name of the view that handles it. Registered together
# whenever webhooks are turned on (see _register_shopify_webhooks below),
# so one toggle covers orders, product catalogue and stock-level changes
# rather than needing a separate switch per topic.
_SHOPIFY_WEBHOOK_TOPICS = (
    ("orders/create", "shopify-order-webhook"),
    ("orders/updated", "shopify-order-webhook"),
    ("products/create", "shopify-product-webhook"),
    ("products/update", "shopify-product-webhook"),
    ("inventory_levels/update", "shopify-inventory-webhook"),
)


def _register_shopify_webhooks(shop_domain, access_token):
    """Registers every topic in _SHOPIFY_WEBHOOK_TOPICS and returns
    (webhook_ids, warnings) - shared by connect (POST) and re-enabling
    webhooks after they were turned off (PATCH), which previously
    duplicated this loop with only the orders topics.

    Idempotent: checks Shopify's own webhook list first and reuses any
    (topic, address) pair that's already registered instead of trying to
    create it again. Without this, a retry after a partial failure (some
    topics registered, one didn't, so webhooks_active stayed False - see
    ShopifyConnectionView.patch) re-submitted every topic and Shopify 422'd
    the ones that already existed with "address ... has already been
    taken", which looked like every single topic failing.
    """
    try:
        existing = shopify_client.list_webhooks(
            shop_domain, access_token, settings.SHOPIFY_API_VERSION
        )
    except shopify_client.ShopifyAPIError:
        existing = []
    existing_ids = {(w.get("topic"), w.get("address")): w.get("id") for w in existing}

    ids = []
    warnings = []
    for topic, url_name in _SHOPIFY_WEBHOOK_TOPICS:
        address = f"{settings.PUBLIC_BACKEND_URL.rstrip('/')}{reverse(url_name)}"
        existing_id = existing_ids.get((topic, address))
        if existing_id:
            ids.append(existing_id)
            continue
        try:
            webhook = shopify_client.register_webhook(
                shop_domain, access_token, settings.SHOPIFY_API_VERSION, topic, address
            )
            ids.append(webhook["id"])
        except shopify_client.ShopifyAPIError as exc:
            warnings.append(str(exc))
    return ids, warnings


def _clean_shop_domain(raw):
    """'https://Abc-1.myshopify.com/admin' -> 'abc-1.myshopify.com'."""
    domain = (raw or "").strip().lower()
    for prefix in ("https://", "http://"):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    return domain.split("/", 1)[0].strip()


class ShopifyConnectionView(APIView):
    permission_classes = [IsOrgAdmin]

    def get(self, request):
        connection = ShopifyConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).first()
        if not connection:
            return Response({"connected": False})
        data = ShopifyConnectionSerializer(connection).data
        data["connected"] = True
        data["synced_orders_count"] = Order.objects.filter(
            organization_id=request.organization_id, shopify_order_id__isnull=False
        ).count()
        return Response(data)

    def post(self, request):
        shop_domain = (request.data.get("shop_domain") or "").strip()
        access_token = (request.data.get("access_token") or "").strip()
        webhook_secret = (request.data.get("webhook_secret") or "").strip()
        client_id = (request.data.get("client_id") or "").strip()
        if client_id:
            # The store's own app (Dev Dashboard): 1-hour tokens OMS renews.
            return self._connect_own_app(
                request,
                shop_domain=shop_domain,
                client_id=client_id,
                client_secret=webhook_secret,
                access_token=access_token,
                refresh_token=(request.data.get("refresh_token") or "").strip(),
            )
        if not (shop_domain and access_token and webhook_secret):
            return Response(
                {"detail": "shop_domain, access_token and webhook_secret are all required"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        # A token pasted without the Client ID would stop OMS renewing a store
        # it renews (shopify_token: only its own last token is renewed) - and
        # that store's token runs out within the hour.
        current = ShopifyConnection.all_objects.filter(shop_domain=_clean_shop_domain(shop_domain)).first()
        if current and shopify_token.is_renewed_by_oms(current):
            return Response(
                {
                    "detail": "OMS renews this store's 1-hour token itself. To reconnect it, fill in its app's "
                    "Client ID too - a token pasted without it would stop the renewal, and the store would "
                    "stop working within the hour."
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        try:
            shop_info = shopify_client.fetch_shop_info(
                shop_domain, access_token, settings.SHOPIFY_API_VERSION
            )
        except shopify_client.ShopifyAPIError as exc:
            return Response({"detail": str(exc)}, status=http_status.HTTP_400_BAD_REQUEST)

        webhook_url = f"{settings.PUBLIC_BACKEND_URL.rstrip('/')}{reverse('shopify-order-webhook')}"
        webhook_ids, warnings = _register_shopify_webhooks(shop_domain, access_token)

        connection, _ = ShopifyConnection.objects.update_or_create(
            organization_id=request.organization_id,
            defaults={
                "shop_domain": shop_domain,
                "shop_name": shop_info.get("name", ""),
                "access_token": access_token,
                "webhook_secret": webhook_secret,
                "currency": shop_info.get("currency", ""),
                "is_connected": True,
                "webhooks_active": bool(webhook_ids) and not warnings,
                "webhook_ids": webhook_ids,
            },
        )

        write_audit_log(
            organization_id=request.organization_id,
            action="integrations.shopify.connect",
            summary=f"Connected Shopify shop {shop_domain}",
            actor_user_id=request.user_id,
            actor_email=getattr(request, "auth_email", "") or "",
            entity_type="shopify_connection",
            entity_id=str(connection.id),
            metadata={"shop_domain": shop_domain, "shop_name": connection.shop_name},
        )

        data = ShopifyConnectionSerializer(connection).data
        data["connected"] = True
        data["webhook_url"] = webhook_url
        if warnings:
            data["webhook_warnings"] = warnings
        return Response(data, status=http_status.HTTP_201_CREATED)

    def _connect_own_app(self, request, *, shop_domain, client_id, client_secret, access_token, refresh_token):
        """Connects a store through its OWN Shopify app (Dev Dashboard) -
        whose tokens last 1 hour - and hands the token to OMS to renew
        (integrations.shopify_token), as was done by hand for Saamano: the
        install token (shpat_) swapped once for a 1-hour access token + 90-day
        refresh token, or a given refresh token renewed once. User, 2026-12-21:
        "so we can connect a store manually from UI"."""

        def refuse(message):
            return Response({"detail": message}, status=http_status.HTTP_400_BAD_REQUEST)

        shop_domain = _clean_shop_domain(shop_domain)
        if not shop_domain.endswith(".myshopify.com"):
            return refuse("Use the store's .myshopify.com address (Shopify admin > Settings > Domains).")
        if not client_secret:
            return refuse("The app's Client secret is needed - OMS renews the token with it, and checks Shopify's webhooks with it.")
        if not (access_token or refresh_token):
            return refuse("Paste the app's access token (shpat_…), or its refresh token (shprt_…).")
        if refresh_token and not refresh_token.startswith("shprt_"):
            return refuse("That isn't a refresh token - a Shopify refresh token starts with shprt_.")
        if ShopifyConnection.all_objects.filter(shop_domain=shop_domain).exclude(
            organization_id=request.organization_id
        ).exists():
            return refuse("This Shopify store is already connected to another OMS store.")
        current = ShopifyConnection.all_objects.filter(organization_id=request.organization_id).first()
        if current and shopify_token.connector_owns(current):
            # The connector renews it with its own refresh token - and would
            # carry on doing so over anything written here.
            return refuse(
                "This OMS store is connected through the FynkTech AI app, which renews its token itself - "
                "left as it is."
            )

        try:
            tokens = shopify_token.get_expiring_tokens(
                shop_domain,
                client_id=client_id,
                client_secret=client_secret,
                access_token=access_token,
                refresh_token=refresh_token,
            )
        except shopify_token.TokenError as exc:
            return refuse(str(exc))

        # Shopify has now issued the store's only working refresh token (the
        # token it came from is used up) - saved before anything else can
        # fail. No ATOMIC_REQUESTS: this commits here.
        token = tokens["access_token"]
        connection, _ = ShopifyConnection.objects.update_or_create(
            organization_id=request.organization_id,
            defaults={
                "shop_domain": shop_domain,
                "access_token": token,
                "webhook_secret": client_secret,
                "is_connected": True,
            },
        )
        shopify_token.set_up(
            connection,
            client_id=client_id,
            access_token=token,
            refresh_token=tokens["refresh_token"],
            expires_at=tokens["expires_at"],
            refresh_expires_at=tokens["refresh_expires_at"],
        )

        warnings = []
        updates = {}
        try:
            shop_info = shopify_client.fetch_shop_info(shop_domain, token, settings.SHOPIFY_API_VERSION)
            updates.update(shop_name=shop_info.get("name", ""), currency=shop_info.get("currency", ""))
        except shopify_client.ShopifyAPIError as exc:
            warnings.append(f"Couldn't read the shop's name: {str(exc)[:200]}")
        webhook_ids, webhook_warnings = _register_shopify_webhooks(shop_domain, token)
        warnings += webhook_warnings
        updates.update(webhook_ids=webhook_ids, webhooks_active=bool(webhook_ids) and not webhook_warnings)
        ShopifyConnection.all_objects.filter(pk=connection.pk).update(**updates)
        connection.refresh_from_db()

        write_audit_log(
            organization_id=request.organization_id,
            action="integrations.shopify.connect",
            summary=f"Connected Shopify shop {shop_domain} with its own app - OMS renews its 1-hour token",
            actor_user_id=request.user_id,
            actor_email=getattr(request, "auth_email", "") or "",
            entity_type="shopify_connection",
            entity_id=str(connection.id),
            metadata={
                "shop_domain": shop_domain,
                "shop_name": connection.shop_name,
                "own_app": True,
                "client_id_starts": client_id[:8],
                "from": "refresh_token" if refresh_token else "token_exchange",
                "scope": tokens["scope"],
            },
        )

        data = ShopifyConnectionSerializer(connection).data
        data["connected"] = True
        data["webhook_url"] = f"{settings.PUBLIC_BACKEND_URL.rstrip('/')}{reverse('shopify-order-webhook')}"
        data["scope"] = tokens["scope"]
        if warnings:
            data["webhook_warnings"] = warnings
        return Response(data, status=http_status.HTTP_201_CREATED)

    def patch(self, request):
        connection = ShopifyConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).first()
        if not connection:
            return Response(
                {"detail": "Not connected to Shopify yet"}, status=http_status.HTTP_400_BAD_REQUEST
            )
        if "auto_sync_orders" in request.data:
            connection.auto_sync_orders = bool(request.data["auto_sync_orders"])
            connection.save(update_fields=["auto_sync_orders"])

        if "push_status_to_shopify" in request.data:
            connection.push_status_to_shopify = bool(request.data["push_status_to_shopify"])
            connection.save(update_fields=["push_status_to_shopify"])

        if "webhooks_active" in request.data:
            want_active = bool(request.data["webhooks_active"])
            if want_active and not connection.webhooks_active:
                ids, warnings = _register_shopify_webhooks(
                    connection.shop_domain, connection.access_token
                )
                connection.webhook_ids = ids
                connection.webhooks_active = bool(ids) and not warnings
                connection.save(update_fields=["webhook_ids", "webhooks_active"])
                if warnings:
                    return Response(
                        {**ShopifyConnectionSerializer(connection).data, "webhook_warnings": warnings}
                    )
            elif not want_active and connection.webhooks_active:
                for webhook_id in connection.webhook_ids:
                    try:
                        shopify_client.unregister_webhook(
                            connection.shop_domain,
                            connection.access_token,
                            settings.SHOPIFY_API_VERSION,
                            webhook_id,
                        )
                    except shopify_client.ShopifyAPIError:
                        pass  # best-effort - still turn it off locally either way
                connection.webhook_ids = []
                connection.webhooks_active = False
                connection.save(update_fields=["webhook_ids", "webhooks_active"])

        return Response(ShopifyConnectionSerializer(connection).data)

    def delete(self, request):
        # Soft-disconnect - keeps credentials/history so reconnecting is
        # instant, rather than deleting the row outright.
        connection = ShopifyConnection.objects.filter(organization_id=request.organization_id).first()
        if connection:
            shop_domain = connection.shop_domain
            connection.is_connected = False
            connection.save(update_fields=["is_connected"])
            write_audit_log(
                organization_id=request.organization_id,
                action="integrations.shopify.disconnect",
                summary=f"Disconnected Shopify shop {shop_domain}",
                actor_user_id=request.user_id,
                actor_email=getattr(request, "auth_email", "") or "",
                entity_type="shopify_connection",
                entity_id=str(connection.id),
                metadata={"shop_domain": shop_domain},
            )
        return Response(status=http_status.HTTP_204_NO_CONTENT)


class ShopifyTestConnectionView(APIView):
    """Checks a shop_domain/access_token pair against Shopify's API without
    saving anything - lets the UI validate credentials before committing to
    Connect/Update Credentials."""

    permission_classes = [IsOrgAdmin]

    def post(self, request):
        shop_domain = (request.data.get("shop_domain") or "").strip()
        access_token = (request.data.get("access_token") or "").strip()
        if not (shop_domain and access_token):
            return Response(
                {"detail": "shop_domain and access_token are required"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        try:
            shop_info = shopify_client.fetch_shop_info(
                shop_domain, access_token, settings.SHOPIFY_API_VERSION
            )
        except shopify_client.ShopifyAPIError as exc:
            return Response({"success": False, "detail": str(exc)}, status=http_status.HTTP_400_BAD_REQUEST)
        return Response(
            {"success": True, "shop_name": shop_info.get("name", ""), "currency": shop_info.get("currency", "")}
        )


def _own_smartlane(organization_id):
    """The org's own Smartlane account - the one the Smartlane page manages.
    OMS Courier's platform-managed account is a separate row (kind "oms")
    that nothing on that page may touch."""
    return SmartlaneConnection.objects.filter(
        organization_id=organization_id, kind=SmartlaneConnection.KIND_OWN
    )


class SmartlaneConnectionView(APIView):
    permission_classes = [IsOrgAdmin]

    def get(self, request):
        connection = _own_smartlane(request.organization_id).filter(is_connected=True).first()
        if not connection:
            return Response({"connected": False})
        data = SmartlaneConnectionSerializer(connection, context={"request": request}).data
        data["connected"] = True
        return Response(data)

    def post(self, request):
        api_key = (request.data.get("api_key") or "").strip()
        warehouse_code = (request.data.get("store_warehouse_code") or "").strip()
        existing = _own_smartlane(request.organization_id).first()
        if not api_key and not (existing and existing.api_key):
            return Response(
                {"detail": "api_key is required"}, status=http_status.HTTP_400_BAD_REQUEST
            )

        connection, _ = SmartlaneConnection.objects.update_or_create(
            organization_id=request.organization_id,
            kind=SmartlaneConnection.KIND_OWN,
            defaults={
                # Same fill-only rule as store_warehouse_code below: the form
                # never echoes the stored key back (it's write-only on the
                # serializer), so an empty box means "leave it alone", not
                # "erase it". Without this, re-saving the form to change the
                # warehouse code silently wiped the API key.
                **({"api_key": api_key} if api_key else {}),
                # Only overwrite if a value was actually sent, so re-saving
                # the api_key from the connect form doesn't blank out a
                # warehouse code set earlier via patch().
                **({"store_warehouse_code": warehouse_code} if warehouse_code else {}),
                "is_connected": True,
            },
        )
        write_audit_log(
            organization_id=request.organization_id,
            action="integrations.smartlane.connect",
            summary="Connected Smartlane",
            actor_user_id=request.user_id,
            actor_email=getattr(request, "auth_email", "") or "",
            entity_type="smartlane_connection",
            entity_id=str(connection.id),
            metadata={},
        )
        data = SmartlaneConnectionSerializer(connection, context={"request": request}).data
        data["connected"] = True
        return Response(data, status=http_status.HTTP_201_CREATED)

    def patch(self, request):
        connection = _own_smartlane(request.organization_id).filter(is_connected=True).first()
        if not connection:
            return Response({"detail": "Smartlane is not connected"}, status=http_status.HTTP_404_NOT_FOUND)
        if "store_warehouse_code" in request.data:
            connection.store_warehouse_code = (request.data.get("store_warehouse_code") or "").strip()
            connection.save(update_fields=["store_warehouse_code"])
        data = SmartlaneConnectionSerializer(connection, context={"request": request}).data
        data["connected"] = True
        return Response(data)

    def delete(self, request):
        connection = _own_smartlane(request.organization_id).first()
        if connection:
            connection.is_connected = False
            connection.webhooks_active = False
            connection.save(update_fields=["is_connected", "webhooks_active"])
            write_audit_log(
                organization_id=request.organization_id,
                action="integrations.smartlane.disconnect",
                summary="Disconnected Smartlane",
                actor_user_id=request.user_id,
                actor_email=getattr(request, "auth_email", "") or "",
                entity_type="smartlane_connection",
                entity_id=str(connection.id),
                metadata={},
            )
        return Response(status=http_status.HTTP_204_NO_CONTENT)


class SmartlaneWarehouseListView(APIView):
    """Lets the Smartlane integration page offer a picker for
    store_warehouse_code instead of the user copy-pasting it blind from
    the Smartlane portal."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        connection = _own_smartlane(request.organization_id).filter(is_connected=True).first()
        if not connection:
            return Response({"detail": "Smartlane is not connected"}, status=http_status.HTTP_404_NOT_FOUND)
        try:
            data = smartlane_client.fetch_warehouse_list(connection.api_key)
        except smartlane_client.SmartlaneAPIError as exc:
            return Response({"detail": str(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)
        return Response(data)


def _mark_stale_smartlane_job_failed(job):
    job.status = "failed"
    job.error_message = (
        f"Sync stalled after {job.checked_count} order(s) (likely a server restart) - "
        "click Sync to try again."
    )
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "error_message", "finished_at"])


class SmartlaneSyncView(APIView):
    """Kicks off a Smartlane status poll as a background thread and returns
    immediately - same reasoning and shape as ShopifySyncView above (a full
    poll can touch hundreds of orders, in chunks of 50 per Smartlane's own
    /track limit, which is too slow for one request/response cycle and used
    to block the whole tenant UI behind the global loading overlay for its
    entire duration). Poll GET for progress. See
    integrations/services.py's run_smartlane_sync for the actual work.

    The poll belongs on a schedule too (see integrations.poller, gated by
    SMARTLANE_AUTO_POLL) - this button remains the only way to trigger one
    on demand, e.g. right after fixing something on Smartlane's side rather
    than waiting for the next automatic cycle.
    """

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        job = SmartlaneSyncJob.objects.filter(organization_id=request.organization_id).first()
        if not job:
            return Response({"status": "idle"})
        if job.status in ("pending", "running"):
            age = (timezone.now() - job.updated_at).total_seconds()
            if age > STALE_JOB_SECONDS:
                _mark_stale_smartlane_job_failed(job)
        return Response(SmartlaneSyncJobSerializer(job).data)

    def delete(self, request):
        # Same convention as ShopifySyncView.delete - flips status to
        # "cancelled" immediately so the UI reacts instantly, covering both
        # a genuinely live thread (which cooperatively checks
        # cancel_requested between chunks, see services.poll_smartlane_statuses)
        # and one whose thread already died.
        job = SmartlaneSyncJob.objects.filter(
            organization_id=request.organization_id, status__in=["pending", "running"]
        ).first()
        if not job:
            return Response({"detail": "No sync in progress"}, status=http_status.HTTP_400_BAD_REQUEST)
        job.cancel_requested = True
        job.status = "cancelled"
        job.finished_at = timezone.now()
        job.save(update_fields=["cancel_requested", "status", "finished_at"])
        return Response(SmartlaneSyncJobSerializer(job).data)

    def post(self, request):
        # Either account will do - one sync covers every connected account
        # (see services.poll_smartlane_statuses), so the Smartlane and OMS
        # Courier pages' buttons start the same job.
        if not SmartlaneConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).exists():
            return Response({"detail": "Smartlane is not connected"}, status=http_status.HTTP_404_NOT_FOUND)

        existing = SmartlaneSyncJob.objects.filter(
            organization_id=request.organization_id, status__in=["pending", "running"]
        ).first()
        if existing:
            age = (timezone.now() - existing.updated_at).total_seconds()
            if age <= STALE_JOB_SECONDS:
                return Response(
                    {"detail": "A sync is already in progress"}, status=http_status.HTTP_409_CONFLICT
                )
            _mark_stale_smartlane_job_failed(existing)

        job = SmartlaneSyncJob.objects.create(organization_id=request.organization_id)
        thread = threading.Thread(
            target=services.run_smartlane_sync,
            args=(request.organization_id, job.id),
            daemon=True,
        )
        thread.start()
        return Response(SmartlaneSyncJobSerializer(job).data, status=http_status.HTTP_202_ACCEPTED)


class SmartlaneCityListView(APIView):
    permission_classes = [IsOrgAdmin]

    def get(self, request):
        # Smartlane's city list is the same whichever account asks.
        connected = SmartlaneConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        )
        connection = connected.filter(kind=SmartlaneConnection.KIND_OWN).first() or connected.first()
        if not connection:
            return Response({"detail": "Smartlane is not connected"}, status=http_status.HTTP_404_NOT_FOUND)
        try:
            data = smartlane_client.fetch_city_list(connection.api_key)
        except smartlane_client.SmartlaneAPIError as exc:
            return Response({"detail": str(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)
        return Response(data)


@csrf_exempt
@require_POST
def smartlane_shipment_webhook(request, token):
    """`token` (from the URL, see SmartlaneConnectionSerializer.
    get_webhook_url) is the only authentication here: it's an
    unguessable per-org UUID embedded in the callback URL itself, which
    is what actually stands in for "this request came from our Smartlane
    account" - the same shape Stripe/GitHub-style HMAC signatures serve,
    just carried in the URL instead of a header because Smartlane's own
    webhook builder (confirmed from a real screenshot of it) has no field
    to attach a custom header/signature."""
    logger.info("smartlane webhook received: token=%s bytes=%s from=%s",
                token, len(request.body or b""), get_client_ip(request) or "?")
    logger.debug("smartlane webhook raw body: %s", (request.body or b"")[:2000])

    try:
        connection = SmartlaneConnection.all_objects.get(webhook_token=token, is_connected=True)
    except SmartlaneConnection.DoesNotExist:
        logger.warning("smartlane webhook REJECTED: no connected account for token %s", token)
        return JsonResponse({"detail": "Unknown or disconnected account"}, status=404)

    try:
        payload = json.loads(request.body)
    except ValueError:
        logger.warning("smartlane webhook REJECTED for org %s: body was not JSON",
                       connection.organization_id)
        return JsonResponse({"detail": "Invalid JSON"}, status=400)

    logger.info("smartlane webhook payload keys=%s", sorted(payload) if isinstance(payload, dict) else type(payload).__name__)

    # Not in Smartlane's documented sample payload, but present on every real
    # delivery - and the only place a rejected booking would explain itself.
    if isinstance(payload, dict) and (payload.get("errors") or payload.get("code")):
        logger.warning("smartlane webhook reports code=%r errors=%r for order=%r",
                       payload.get("code"), payload.get("errors"),
                       payload.get("store_order_id"))

    # Smartlane's portal has TWO webhooks - "Consignment Status" and
    # "Shipper Advice" - and both are configured to POST to this one URL,
    # so they have to be told apart by payload shape. Shipper Advice is the
    # courier asking us to choose Reattempt or Return before `expiry`; it
    # carries available_actions/reason and NO courier_status or state, so
    # without this branch it fell through the status mapping below, matched
    # nothing, and was silently discarded.
    if isinstance(payload, dict) and payload.get("available_actions"):
        logger.warning(
            "smartlane SHIPPER ADVICE for order=%s cn=%s courier=%s reason=%r "
            "actions=%s expiry=%s - recorded only, nothing answers this yet",
            payload.get("store_order_id"), payload.get("consignment_number"),
            payload.get("courier"), payload.get("reason"),
            payload.get("available_actions"), payload.get("expiry"),
        )
        # Same order lookup as the status branch below.
        reference = str(payload.get("store_order_id") or "").strip()
        is_platform = is_platform_organization(connection.organization_id)
        context_token = current_organization_id.set(connection.organization_id)
        try:
            order = (
                services.find_platform_order(reference) if is_platform
                else services.find_order_by_smartlane_reference(reference)
            )
            if order and not services.is_booked_with_direct_courier(order):
                services.record_smartlane_advice(order, payload, account=connection.courier_name)
        except Exception:
            logger.exception("smartlane webhook: could not record shipper advice for %s", reference)
        finally:
            current_organization_id.reset(context_token)
        connection.events_received_count += 1
        connection.last_event_at = timezone.now()
        connection.save(update_fields=["events_received_count", "last_event_at"])
        return JsonResponse({"success": True, "handled": "shipper_advice"})

    # Shared with the poller (services.extract_smartlane_event) so a
    # webhook payload and a /track row are read identically - field names
    # confirmed against a real payload from Smartlane's own webhook test
    # tool: order_number is store_order_id, tracking_number is
    # consignment_number ("Not Assigned Yet" until the booking clears,
    # filtered out there), courier_status/state are both real fields.
    order_number, tracking_number, smartlane_status = services.extract_smartlane_event(payload)

    if order_number:
        # FynkTech's own account (OMS Couriers) reports on Dispatch Hub
        # bookings across many stores, by their store-coded reference - see
        # services.find_platform_order. The order's own store is the tenant
        # context for those.
        is_platform = is_platform_organization(connection.organization_id)
        platform_order = services.find_platform_order(order_number) if is_platform else None
        # This request carries no Supabase JWT, so TenantMiddleware never
        # set the tenant context - the oms.services transition helpers
        # below rely on it (via Order.objects' tenant-scoped manager), so
        # it has to be set explicitly here, scoped to just this block.
        context_token = current_organization_id.set(
            platform_order.organization_id if platform_order else connection.organization_id
        )
        try:
            order = (
                platform_order if is_platform
                else services.find_order_by_smartlane_reference(order_number)
            )
            logger.info(
                "smartlane webhook parsed: order=%s cn=%r status=%r -> %s",
                order_number, tracking_number, smartlane_status,
                f"matched order in status {order.status}" if order else "NO MATCHING ORDER",
            )
            if order and services.is_booked_with_direct_courier(order):
                # Booked with PostEx/BarqRaftar - same rule as the poller
                # (services._without_direct_courier_bookings): Smartlane
                # knowing the same order number must not move it.
                logger.warning(
                    "smartlane webhook: order %s is booked with PostEx/BarqRaftar - ignored",
                    order_number,
                )
                order = None
            if order:
                services.record_smartlane_raw_label(order, payload)
                services.record_smartlane_shipment_safely(
                    order, payload, account=connection.courier_name
                )
                if tracking_number and tracking_number != order.tracking_number:
                    order.tracking_number = tracking_number[:100]
                    order.save(update_fields=["tracking_number", "updated_at"])
                    # No status change here, but the row itself did change -
                    # without this, a consignment number arriving with no
                    # accompanying status move is invisible to core/realtime.py
                    # entirely (see order.status_changed's publish in
                    # oms.services._transition, which this bypasses).
                    publish_event(
                        "order.updated",
                        {
                            "organization_id": str(order.organization_id),
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "source": "smartlane",
                        },
                    )

                if order.status in services._ABSORBABLE_STATUSES and not is_platform:
                    # Order Smartlane knows about but this app never pushed
                    # there itself - most commonly booked directly on
                    # Smartlane's own portal. See
                    # services.absorb_untracked_smartlane_order.
                    try:
                        services.absorb_untracked_smartlane_order(
                            order, raw_status=smartlane_status, row=payload,
                            courier_name=connection.courier_name,
                        )
                    except Exception:
                        logger.exception(
                            "smartlane webhook: absorb failed for order %s", order_number
                        )
                    connection.events_received_count += 1
                    connection.last_event_at = timezone.now()
                    connection.save(update_fields=["events_received_count", "last_event_at"])
                    return JsonResponse({"success": True})

                if order.status == "booking_pending" and tracking_number:
                    # The consignment number arriving is what "booked"
                    # means here - same rule as the polling path.
                    try:
                        oms_services.advance_booking_confirmed(order)
                    except oms_services.InvalidTransition:
                        pass
                    logger.info("smartlane webhook: order %s booking confirmed, cn=%s",
                                order_number, tracking_number)
                    connection.events_received_count += 1
                    connection.last_event_at = timezone.now()
                    connection.save(update_fields=["events_received_count", "last_event_at"])
                    return JsonResponse({"success": True})

                # Shared with the poller (services.apply_smartlane_status) so
                # a status arriving by webhook and the same status seen by a
                # poll can never produce different outcomes. row=payload lets
                # it resolve from the confirmed-reliable stage timestamps
                # first, courier_status/state only as a fallback - so this
                # pre-check has to use the same resolver, not just the raw
                # string maps, or it would warn "no action taken" on events
                # the stage timestamps actually do act on.
                if not services._resolve_smartlane_target(smartlane_status, payload):
                    logger.warning(
                        "smartlane webhook: status %r for order %s resolved to no target - "
                        "no action taken",
                        smartlane_status, order_number,
                    )
                try:
                    services.apply_smartlane_status(
                        order,
                        smartlane_status,
                        tracking_number=tracking_number,
                        organization_id=order.organization_id,
                        row=payload,
                    )
                except oms_services.InvalidTransition as exc:
                    # Order is already past this point locally - the event is
                    # stale or arrived out of order. Skip rather than error;
                    # Smartlane shouldn't retry forever.
                    logger.info("smartlane webhook: order %s at %s, ignoring %r event (%s)",
                                order_number, order.status, smartlane_status, exc)
        finally:
            current_organization_id.reset(context_token)

    connection.events_received_count += 1
    connection.last_event_at = timezone.now()
    connection.save(update_fields=["events_received_count", "last_event_at"])

    return JsonResponse({"success": True})


# A job saves progress at least once per page (worst case ~250 orders *
# ~1s each), so anything "running"/"pending" that hasn't been touched in
# this long has no live thread behind it anymore - almost always a
# runserver auto-reload (or crash) that killed the background thread
# mid-sync, per the exact scenario this app hit in practice.
STALE_JOB_SECONDS = 180


def _mark_stale_job_failed(job):
    job.status = "failed"
    job.error_message = (
        f"Sync stalled after {job.total_fetched} orders (likely a server restart) - "
        "click Sync to resume from where it left off."
    )
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "error_message", "finished_at"])


class ShopifyPushStatusesView(APIView):
    """One batch of "Push all changes now" (services.push_statuses_to_
    shopify). The page posts {after: <the previous batch's next>} until next
    comes back null - batches small enough to finish inside one request,
    with no job left behind on the server to track or clean up."""

    permission_classes = [IsOrgAdmin]

    def post(self, request):
        connection = ShopifyConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).first()
        if not connection:
            return Response(
                {"detail": "Not connected to Shopify yet"}, status=http_status.HTTP_400_BAD_REQUEST
            )
        if not connection.push_status_to_shopify:
            return Response(
                {"detail": "Turn on Status Push to Shopify first."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        after = str(request.data.get("after") or "")
        try:
            after = str(uuid.UUID(after)) if after else ""
        except ValueError:
            return Response({"detail": "Bad 'after' cursor."}, status=http_status.HTTP_400_BAD_REQUEST)
        return Response(services.push_statuses_to_shopify(request.organization_id, after=after))


class ShopifyGapView(APIView):
    """Finds history windows where Shopify holds more orders than we do.

    Runs synchronously: it's one API call per calendar month (plus two
    setup calls), so a couple of years of history is well under the
    request timeout - unlike the sync itself, which is thousands of
    per-order database writes and has to be backgrounded.
    """

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        connection = ShopifyConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).first()
        if not connection:
            return Response(
                {"detail": "Not connected to Shopify yet"}, status=http_status.HTTP_400_BAD_REQUEST
            )
        try:
            return Response(services.find_order_gaps(request.organization_id))
        except shopify_client.ShopifyAPIError as exc:
            return Response({"detail": str(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)


class ShopifySyncView(APIView):
    """Kicks off an order sync as a background thread and returns
    immediately - a full historical pull can be tens of thousands of
    orders (verified against this exact store: 8,874), which takes far
    too long to run inside one HTTP request/response cycle. Poll GET for
    progress. See integrations/services.py's run_shopify_sync for the
    actual work and why it's structured as a plain thread rather than
    Celery (no broker available in this environment yet)."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        job = ShopifySyncJob.objects.filter(organization_id=request.organization_id).first()
        if not job:
            return Response({"status": "idle"})
        if job.status in ("pending", "running"):
            age = (timezone.now() - job.updated_at).total_seconds()
            if age > STALE_JOB_SECONDS:
                _mark_stale_job_failed(job)
        return Response(ShopifySyncJobSerializer(job).data)

    def delete(self, request):
        # Flips status to "cancelled" immediately - covers both a genuinely
        # live thread (which cooperatively checks cancel_requested and
        # stops itself after its current page, see services.run_shopify_sync)
        # and a job whose thread already died (e.g. a runserver auto-reload
        # mid-sync), which would otherwise stay stuck at "running" forever
        # with nothing left able to update it.
        job = ShopifySyncJob.objects.filter(
            organization_id=request.organization_id, status__in=["pending", "running"]
        ).first()
        if not job:
            return Response({"detail": "No sync in progress"}, status=http_status.HTTP_400_BAD_REQUEST)
        job.cancel_requested = True
        job.status = "cancelled"
        job.finished_at = timezone.now()
        job.save(update_fields=["cancel_requested", "status", "finished_at"])
        return Response(ShopifySyncJobSerializer(job).data)

    def post(self, request):
        connection = ShopifyConnection.objects.filter(
            organization_id=request.organization_id, is_connected=True
        ).first()
        if not connection:
            return Response(
                {"detail": "Not connected to Shopify yet"}, status=http_status.HTTP_400_BAD_REQUEST
            )
        if not connection.auto_sync_orders:
            return Response(
                {"detail": "Order syncing is turned off for this connection"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        existing = ShopifySyncJob.objects.filter(
            organization_id=request.organization_id, status__in=["pending", "running"]
        ).first()
        resume_from = None
        if existing:
            age = (timezone.now() - existing.updated_at).total_seconds()
            if age <= STALE_JOB_SECONDS:
                return Response(
                    {"detail": "A sync is already in progress"}, status=http_status.HTTP_409_CONFLICT
                )
            # Stale (its thread is dead, e.g. a runserver restart) - clear
            # it out of the way and, unless the user explicitly asked to
            # start over, pick up from wherever it left off rather than
            # re-fetching everything from page 1.
            resume_from = existing
            _mark_stale_job_failed(existing)
        else:
            # No pending/running job right now - but it may have already
            # been marked stale-failed by an earlier GET poll (the
            # frontend checks status every couple seconds while showing
            # "Syncing...", well before the user manually clicks Sync
            # again). Without this, that job would be invisible to the
            # check above and this would silently fall through to an
            # incremental sync below - meaning every retry after an
            # interruption quietly gives up on ever finishing the full
            # historical pull instead of resuming it.
            last_job = (
                ShopifySyncJob.objects.filter(organization_id=request.organization_id)
                .order_by("-created_at")
                .first()
            )
            if (
                last_job
                and last_job.status in ("failed", "cancelled")
                and last_job.mode in ("full", "custom")
                and last_job.resume_cursor
            ):
                resume_from = last_job

        date_from = request.data.get("date_from")
        date_to = request.data.get("date_to")
        force_full = bool(request.data.get("full"))
        # Gap backfill: several disconnected windows, fetched one after
        # another in this single job (see services._iter_windows).
        ranges = request.data.get("ranges") or []
        if ranges and not isinstance(ranges, list):
            return Response(
                {"detail": "ranges must be a list of {from, to} objects"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        if ranges:
            mode = "backfill"
            created_at_min = created_at_max = None
            date_from = ranges[0].get("from")
            date_to = ranges[-1].get("to")
        elif date_from or date_to:
            mode = "custom"
            created_at_min = date_from or None
            created_at_max = date_to or None
        elif force_full:
            mode = "full"
            created_at_min = created_at_max = None
        elif resume_from and resume_from.resume_cursor:
            # Continue the stalled run in place - same mode/range, just
            # picking up right after the last order it actually wrote.
            mode = resume_from.mode
            created_at_min = resume_from.resume_cursor.isoformat()
            created_at_max = resume_from.range_to.isoformat() if resume_from.range_to else None
            date_from = resume_from.range_from
            date_to = resume_from.range_to
        elif connection.last_synced_at:
            # Every sync after the first only asks Shopify for orders
            # created since the last one, whether it's this same button
            # clicked again or the "Sync New Orders" label - both hit this
            # branch automatically once last_synced_at is set.
            mode = "incremental"
            # A few days back too, so an order that slipped past the
            # bookmark is still found - run_shopify_sync then takes only the
            # ones OMS doesn't have (services.SHOPIFY_ORDER_CHECK_STORES note).
            since = connection.last_synced_at - timedelta(hours=settings.SHOPIFY_SYNC_OVERLAP_HOURS)
            created_at_min = since.isoformat()
            created_at_max = None
        else:
            mode = "full"
            created_at_min = created_at_max = None

        job = ShopifySyncJob.objects.create(
            organization_id=request.organization_id,
            mode=mode,
            range_from=date_from or None,
            range_to=date_to or None,
            ranges=[{"from": r.get("from"), "to": r.get("to")} for r in ranges],
        )
        thread = threading.Thread(
            target=services.run_shopify_sync,
            args=(request.organization_id, job.id),
            kwargs={
                "connection_id": connection.id,
                "created_at_min": created_at_min,
                "created_at_max": created_at_max,
            },
            daemon=True,
        )
        thread.start()

        return Response(ShopifySyncJobSerializer(job).data, status=http_status.HTTP_202_ACCEPTED)


def _verify_shopify_hmac(raw_body, secret, header_value):
    if not secret or not header_value:
        return False
    computed = base64.b64encode(
        hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    ).decode()
    return hmac.compare_digest(computed, header_value)


def _verify_shopify_webhook(request):
    """Shared HMAC + connection lookup for every Shopify webhook endpoint.
    No Supabase JWT on any of these - Shopify authenticates via HMAC
    signature instead, and the shop domain header tells us which org's
    webhook_secret to verify against. Returns (connection, None) on
    success or (None, error_response) on failure, so callers can do
    `connection, error = _verify_shopify_webhook(request); if error:
    return error`."""
    shop_domain = request.META.get("HTTP_X_SHOPIFY_SHOP_DOMAIN")
    hmac_header = request.META.get("HTTP_X_SHOPIFY_HMAC_SHA256")
    if not shop_domain:
        return None, JsonResponse({"detail": "Missing shop domain header"}, status=400)

    try:
        connection = ShopifyConnection.all_objects.get(shop_domain=shop_domain, is_connected=True)
    except ShopifyConnection.DoesNotExist:
        return None, JsonResponse({"detail": "Unknown or disconnected shop"}, status=404)

    if not _verify_shopify_hmac(request.body, connection.webhook_secret, hmac_header):
        return None, JsonResponse({"detail": "Invalid signature"}, status=401)

    return connection, None


@csrf_exempt
@require_POST
def shopify_order_webhook(request):
    connection, error = _verify_shopify_webhook(request)
    if error:
        return error

    try:
        payload = json.loads(request.body)
    except ValueError:
        return JsonResponse({"detail": "Invalid JSON"}, status=400)

    if connection.auto_sync_orders:
        upsert_order_from_shopify(
            connection.organization_id,
            payload,
            shop_label=connection.shop_name or connection.shop_domain,
        )
        # A webhook never moves the sync bookmark (last_synced_at) any more:
        # one for an old order moved it past orders that never arrived, and
        # "Sync New Orders" never looked back for them (services.
        # SHOPIFY_ORDER_CHECK_STORES note).

    return JsonResponse({"success": True})


@csrf_exempt
@require_POST
def shopify_product_webhook(request):
    """products/create + products/update - keeps WMS stock items in step
    with the catalogue in real time (name, sku, on-hand quantity) instead
    of waiting for the next manual Sync from Shopify click. Registered
    alongside the order webhooks (see _SHOPIFY_WEBHOOK_TOPICS), so no
    separate toggle - it's live whenever "Real-time Webhooks" is on."""
    connection, error = _verify_shopify_webhook(request)
    if error:
        return error

    try:
        payload = json.loads(request.body)
    except ValueError:
        return JsonResponse({"detail": "Invalid JSON"}, status=400)

    services.sync_stock_items_from_shopify_product_payload(connection.organization_id, payload)
    return JsonResponse({"success": True})


@csrf_exempt
@require_POST
def shopify_inventory_webhook(request):
    """inventory_levels/update - fires whenever stock moves at any
    location (a sale, a manual recount, a transfer). The payload only
    carries the new count at the one location that changed, so the
    handler re-fetches the item's total across every location rather
    than applying a partial delta (see
    services.sync_stock_item_from_shopify_inventory_item)."""
    connection, error = _verify_shopify_webhook(request)
    if error:
        return error

    try:
        payload = json.loads(request.body)
    except ValueError:
        return JsonResponse({"detail": "Invalid JSON"}, status=400)

    inventory_item_id = payload.get("inventory_item_id")
    if inventory_item_id:
        services.sync_stock_item_from_shopify_inventory_item(connection.organization_id, inventory_item_id)
    return JsonResponse({"success": True})


class OmsCourierOnboardingView(APIView):
    """Tenant-facing side of Smartlane business onboarding.

    Follows the tenant convention (plain DRF bodies, `detail` on error),
    not the {"success": ...} envelope the super-admin endpoints use - the
    two areas have different frontend request helpers and mixing them
    breaks error surfacing.
    """

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        return Response(business_services.get_org_onboarding(request.organization_id))

    def post(self, request):
        try:
            link = business_services.submit_org_onboarding(
                request.organization_id,
                request.data or {},
                actor_user_id=request.user_id,
            )
        except business_services.SmartlaneBusinessError as exc:
            return Response({"detail": exc.message}, status=exc.status_code)
        return Response(link)


class OmsCourierKycOptionsView(APIView):
    """The OMS Courier form's dropdown lists - Smartlane's own industries
    (the only values its KYC accepts), its cities as suggestions, and
    Pakistan's provinces. Cached for a day server-side (see
    business_services.kyc_options), so this doesn't hit Smartlane on every
    page view."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        return Response(business_services.kyc_options())


class SmartlaneRequestsView(APIView):
    """Tenant-facing webhook / warehouse-edit / finance-application
    requests. Same convention as OmsCourierOnboardingView: plain body,
    `detail` on error. Submitting only ever queues the request -
    core.SmartlaneRequest starts pending_approval and nothing reaches
    Smartlane until a super admin approves it from the admin console."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        requests = business_services.get_org_requests(
            request.organization_id, request_type=request.query_params.get("type") or None
        )
        return Response({"requests": requests})

    def post(self, request):
        body = request.data or {}
        try:
            req = business_services.submit_request(
                request.organization_id,
                body.get("request_type", ""),
                body.get("payload") or {},
                actor_user_id=request.user_id,
            )
        except business_services.SmartlaneBusinessError as exc:
            return Response({"detail": exc.message}, status=exc.status_code)
        return Response(req)


class SmartlaneWarehousesView(APIView):
    """Tenant-facing read of what's already provisioned for the caller's own
    store - what the "Warehouses" section's edit/revoke request form picks
    from. Provisioning a *new* warehouse stays admin-only/unchanged
    (business_services.provision_warehouse), this is read-only."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        try:
            warehouses = business_services.get_warehouses_for_org(request.organization_id)
        except business_services.SmartlaneBusinessError as exc:
            return Response({"detail": exc.message}, status=exc.status_code)
        return Response({"warehouses": warehouses})


class SmartlaneFinanceView(APIView):
    """Doc #10 - finance products available to the caller's own store.
    Read-only; applying is SmartlaneRequestsView with request_type=finance."""

    permission_classes = [IsOrgAdmin]

    def get(self, request):
        try:
            products = business_services.get_finance_products(request.organization_id)
        except business_services.SmartlaneBusinessError as exc:
            return Response({"detail": exc.message}, status=exc.status_code)
        return Response({"products": products})


_SHIPMENT_ACTIONS = {
    "consignment_create": lambda org_id, params: business_services.create_consignment_for_org(
        org_id, params.get("body") or {}
    ),
    "consignment_track": lambda org_id, params: business_services.track_consignment_for_org(
        org_id, params.get("store_order_ids") or []
    ),
    "consignment_cancel": lambda org_id, params: business_services.cancel_consignment_for_org(
        org_id, params.get("store_order_id", "")
    ),
    "airway_bill": lambda org_id, params: business_services.get_airway_bill_for_org(
        org_id, params.get("store_order_ids") or [], no_of_prints=params.get("no_of_prints", 1)
    ),
    "load_sheet": lambda org_id, params: business_services.get_load_sheet_for_org(
        org_id,
        courier=params.get("courier"),
        store_order_ids=params.get("store_order_ids"),
        start_date=params.get("start_date"),
        end_date=params.get("end_date"),
    ),
    "shipper_advice_get": lambda org_id, params: business_services.get_shipper_advice_for_org(org_id),
    "shipper_advice_update": lambda org_id, params: business_services.update_shipper_advice_for_org(
        org_id, params.get("body") or {}
    ),
}


class SmartlaneShipmentActionView(APIView):
    """Doc #12-#17 - a tenant-safe version of the admin API Explorer:
    whitelist-dispatched by `action`, but store_id is always resolved from
    the caller's own active store link (business_services._get_live_link_for_org),
    never taken from the request, so an org can only ever act on its own
    store. No approval gate - booking/tracking/cancelling a shipment is
    routine operation, not something to hold for manual review."""

    permission_classes = [IsOrgAdmin]

    def post(self, request):
        body = request.data or {}
        action = body.get("action", "")
        handler = _SHIPMENT_ACTIONS.get(action)
        if handler is None:
            return Response({"detail": f"Unknown action: {action!r}."}, status=400)
        try:
            result = handler(request.organization_id, body.get("params") or {})
        except business_services.SmartlaneBusinessError as exc:
            return Response({"detail": exc.message}, status=exc.status_code)
        return Response({"result": result})
