"""Django's own PostgreSQL backend, plus a time limit on every query.

Why (live outage, 2026-12-04): the backend's pool has 10 database
connections. A query that hangs - a network drop to Supabase, a lock that
never frees - kept its connection forever. Once all 10 were held, every
request waited 10 s for one and failed, and the site stayed down until the
machine was restarted.

With statement_timeout, Postgres itself cancels any single query that runs
longer than DATABASES["default"]["STATEMENT_TIMEOUT_MS"] (settings.base):
the query fails, its transaction rolls back (nothing is half-saved), and
the connection goes back to the pool. It's per query, not per request - a
long import made of many small queries is not affected.

It's set once per real connection, when the pool opens it (Django's
_configure_connection hook - the same place Django sets the time zone), so
it costs nothing per request. 0 turns it off; settings.base turns it off on
Supabase's transaction pooler (port 6543), where a session SET would stick
to a shared server connection - that's the port the `fly ssh` shell uses
for migrations and data fixes, which must be allowed to run long."""

from django.db.backends.postgresql import base


class DatabaseWrapper(base.DatabaseWrapper):
    def _configure_connection(self, connection):
        commit = super()._configure_connection(connection)
        timeout_ms = int(self.settings_dict.get("STATEMENT_TIMEOUT_MS") or 0)
        if timeout_ms > 0:
            with connection.cursor() as cursor:
                cursor.execute(f"SET statement_timeout = {timeout_ms}")
            commit = True
        return commit
