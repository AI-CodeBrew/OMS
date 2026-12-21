from rest_framework import serializers

from .models import (
    ShopifyConnection,
    ShopifySyncJob,
    SmartlaneConnection,
    SmartlaneShipment,
    SmartlaneSyncJob,
)


class ShopifyConnectionSerializer(serializers.ModelSerializer):
    # A store whose 1-hour token OMS renews (integrations.shopify_token):
    # how it stands - never a token. Null for every other store.
    token_renewal = serializers.SerializerMethodField()

    class Meta:
        model = ShopifyConnection
        # access_token / webhook_secret are write-only inputs on connect
        # (see ShopifyConnectionView.post) - never echoed back.
        fields = [
            "shop_domain",
            "shop_name",
            "currency",
            "is_connected",
            "auto_sync_orders",
            "push_status_to_shopify",
            "webhooks_active",
            "last_synced_at",
            "created_at",
            "token_renewal",
        ]

    def get_token_renewal(self, connection):
        from .shopify_token import status

        state = status(connection)
        if not state["written_down"]:
            return None
        return {
            key: state[key]
            for key in ("renewed_by_oms", "token_expires_at", "refresh_expires_at", "renewed_at", "error", "error_at")
        }


class SmartlaneConnectionSerializer(serializers.ModelSerializer):
    webhook_url = serializers.SerializerMethodField()
    # Smartlane has no self-service webhook-registration API (unlike
    # Shopify's register_webhook/unregister_webhook), so there is nothing
    # to verify a registration against - the only honest signal that the
    # webhook is actually live is that Smartlane has called it at least
    # once. Overrides the stored model field, which used to be hardcoded
    # true on connect regardless of whether the URL was ever pasted
    # anywhere.
    webhooks_active = serializers.SerializerMethodField()

    class Meta:
        model = SmartlaneConnection
        # api_key / webhook_secret are write-only inputs on connect (see
        # SmartlaneConnectionView.post) - never echoed back.
        fields = [
            "is_connected",
            "webhooks_active",
            "webhook_url",
            "store_warehouse_code",
            "last_event_at",
            "events_received_count",
            "created_at",
        ]

    def get_webhook_url(self, connection):
        request = self.context.get("request")
        path = connection.webhook_path
        return request.build_absolute_uri(path) if request else path

    def get_webhooks_active(self, connection):
        return bool(connection.events_received_count)


class SmartlaneSyncJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = SmartlaneSyncJob
        fields = [
            "id",
            "status",
            "checked_count",
            "updated_count",
            "total_available",
            "error_message",
            "started_at",
            "finished_at",
            "created_at",
        ]


class ShopifySyncJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopifySyncJob
        fields = [
            "id",
            "status",
            "mode",
            "range_from",
            "range_to",
            "pages_fetched",
            "total_fetched",
            "total_available",
            "created_count",
            "updated_count",
            "skipped_count",
            "error_message",
            "started_at",
            "finished_at",
            "created_at",
        ]


class SmartlaneShipmentSerializer(serializers.ModelSerializer):
    """The order detail's Tracking tab - everything Smartlane reported, minus
    the raw payloads it was read from."""

    class Meta:
        model = SmartlaneShipment
        exclude = ["organization", "order", "last_payload", "last_advice_payload"]
