import os

from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "integrations"

    def ready(self):
        from django.conf import settings

        # manage.py runserver's autoreloader runs ready() twice (the parent
        # watcher, then the reloaded child that sets RUN_MAIN) - only start
        # in the child so local dev doesn't end up with two poller threads.
        # Production runs a single `daphne` process directly (no runserver,
        # no autoreloader), where RUN_MAIN is simply never set. Checked
        # once, ahead of either poller below, so both are gated the same
        # way Smartlane's always was.
        if "RUN_MAIN" in os.environ and os.environ.get("RUN_MAIN") != "true":
            return

        if settings.SMARTLANE_AUTO_POLL:
            from . import poller

            poller.start_background_poller()

        # Independent flag/thread/module from Smartlane's poller just
        # above - see integrations/barqraftar/poller.py. Off unless
        # BARQRAFTAR_AUTO_POLL is set, same convention as Smartlane's own
        # flag (config/settings/base.py).
        if settings.BARQRAFTAR_AUTO_POLL:
            from .barqraftar import poller as barqraftar_poller

            barqraftar_poller.start_background_poller()

        # PostEx's own poller (integrations/postex/poller.py) - independent
        # flag/thread/module, same convention as the two above - the backup
        # behind PostEx's status webhook.
        if settings.POSTEX_AUTO_POLL:
            from .postex import poller as postex_poller

            postex_poller.start_background_poller()

        # Leopards' own poller (integrations/leopards/poller.py) - same
        # convention again - the backup behind Leopards' Push API webhook.
        if settings.LEOPARDS_AUTO_POLL:
            from .leopards import poller as leopards_poller

            leopards_poller.start_background_poller()

        # OMS's own order webhooks on the "Keep updating orders from
        # Shopify" stores (integrations/shopify_webhook_check.py).
        if settings.SHOPIFY_WEBHOOK_CHECK:
            from . import shopify_webhook_check

            shopify_webhook_check.start_background_check()

        # Keeps alive the refresh token of the stores whose 1-hour token OMS
        # renews itself (integrations/shopify_token.py).
        if settings.SHOPIFY_TOKEN_KEEPALIVE:
            from . import shopify_token

            shopify_token.start_background_keepalive()

        # The automatic order check on the Shopify test / app-review stores
        # (integrations/shopify_reconcile.py) - off unless SHOPIFY_RECONCILE
        # is dry_run / on.
        if settings.SHOPIFY_RECONCILE in ("dry_run", "on"):
            from . import shopify_reconcile

            shopify_reconcile.start_background_check()
