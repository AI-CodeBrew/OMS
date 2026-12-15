"""Hands a store's 1-hour Shopify token to OMS to renew by itself
(integrations.shopify_token), shows how it stands, or stops it.

    python manage.py shopify_token_renewal <shop>.myshopify.com                     # how it stands
    python manage.py shopify_token_renewal <shop>.myshopify.com --token-file F.json # hand it over
    python manage.py shopify_token_renewal <shop>.myshopify.com --renew-now         # renew once now
    python manage.py shopify_token_renewal <shop>.myshopify.com --stop              # OMS stops renewing

--token-file is the JSON written by Shopify's token exchange (client_id,
access_token, refresh_token, access_token_expires_at_utc,
refresh_token_expires_at_utc). Once handed over, OMS owns that refresh token:
renewing it anywhere else breaks OMS's chain (each renewal replaces it).

A store the FynkTech AI connector looks after (its refresh_token column
isn't empty) is refused - the connector renews those itself. No token is
ever printed.
"""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection as db
from django.utils.dateparse import parse_datetime

from integrations import shopify_client, shopify_token
from integrations.models import ShopifyConnection


def _connector_refresh_token(conn):
    """True when the connector's own refresh_token column (not in the
    model - live only; a local test DB has no such column) holds a token."""
    with db.cursor() as cur:
        cur.execute(
            "select 1 from information_schema.columns where table_schema = 'integrations' "
            "and table_name = 'shopify_connections' and column_name = 'refresh_token'"
        )
        if not cur.fetchone():
            return False
        cur.execute(
            "select coalesce(refresh_token, '') from integrations.shopify_connections where id = %s", [conn.pk]
        )
        return bool(cur.fetchone()[0])


class Command(BaseCommand):
    help = "Hand a store's 1-hour Shopify token to OMS to renew itself, show how it stands, or stop it."

    def add_arguments(self, parser):
        parser.add_argument("shop_domain")
        parser.add_argument("--token-file", help="JSON from Shopify's token exchange")
        parser.add_argument("--renew-now", action="store_true")
        parser.add_argument("--stop", action="store_true")

    def handle(self, shop_domain, token_file=None, renew_now=False, stop=False, **options):
        conn = ShopifyConnection.all_objects.filter(shop_domain=shop_domain).first()
        if conn is None:
            raise CommandError(f"No Shopify connection for {shop_domain}")

        if stop:
            shopify_token.stop(conn)
            self.stdout.write(f"{shop_domain}: OMS no longer renews its token")
            return

        if token_file:
            if _connector_refresh_token(conn):
                raise CommandError(
                    f"{shop_domain} is looked after by the FynkTech AI connector app (it has the "
                    "connector's refresh token) - left alone"
                )
            data = json.load(open(token_file, encoding="utf-8"))
            if data.get("shop") and data["shop"] != shop_domain:
                raise CommandError(f"The token file is for {data['shop']}, not {shop_domain}")
            missing = [k for k in ("client_id", "access_token", "refresh_token", "access_token_expires_at_utc") if not data.get(k)]
            if missing:
                raise CommandError(f"The token file has no {', '.join(missing)}")
            if data["refresh_token"] == data["access_token"] or not data["refresh_token"].startswith("shprt_"):
                raise CommandError("The token file's refresh_token isn't a Shopify refresh token (shprt_...)")
            shopify_token.set_up(
                conn,
                client_id=data["client_id"],
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                expires_at=parse_datetime(data["access_token_expires_at_utc"]),
                refresh_expires_at=parse_datetime(data.get("refresh_token_expires_at_utc") or ""),
            )
            self.stdout.write(
                f"{shop_domain}: handed to OMS to renew. Don't renew this refresh token anywhere else now."
            )

        conn.refresh_from_db()
        if renew_now:
            token = shopify_token.renew(shop_domain, used=conn.access_token, force=True)
            self.stdout.write(f"{shop_domain}: renew now - {'done' if token else 'failed'}")
            conn.refresh_from_db()

        if token_file or renew_now:
            # One real call - renews first if the token has run out.
            try:
                shop = shopify_client.fetch_shop_info(shop_domain, conn.access_token, settings.SHOPIFY_API_VERSION)
                self.stdout.write(f"{shop_domain}: Shopify answers - shop {shop.get('name')}")
            except shopify_client.ShopifyAPIError as exc:
                self.stdout.write(f"{shop_domain}: Shopify refused - {str(exc)[:200]}")
            conn.refresh_from_db()

        for key, value in shopify_token.status(conn).items():
            self.stdout.write(f"  {key}: {value}")
