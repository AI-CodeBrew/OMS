from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        import os

        from django.conf import settings

        from . import access_cache, realtime

        realtime.register()
        access_cache.connect_signals()

        # Same gate as the courier pollers (integrations/apps.py): not in
        # runserver's watcher process, nor in a `RUN_MAIN=false` shell.
        if settings.DB_POOL_MONITOR and not ("RUN_MAIN" in os.environ and os.environ.get("RUN_MAIN") != "true"):
            from . import pool_monitor

            pool_monitor.start()
