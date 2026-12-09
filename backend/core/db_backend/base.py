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
for migrations and data fixes, which must be allowed to run long.

Lost-connection guard (live outage, 2026-12-09): the pool counted all 10
connections as "in use" while the database had only one or two of them
open - the rest had been dropped by the code holding them (garbage
collected) without ever being handed back, and psycopg_pool never takes
such a connection back by itself. Every connection the pool hands out now
carries a weakref.finalize; giving it back (_close) removes it. If it fires,
the connection was lost: lost_count() goes up and a WARNING names the
thread and our code that took it, and core.pool_monitor rebuilds the pool
when the lost places leave it full."""

import logging
import os
import threading
import time
import traceback
import weakref

from django.db.backends.postgresql import base

logger = logging.getLogger(__name__)

_lost_lock = threading.Lock()
_lost = 0


def lost_count():
    """How many pooled connections were dropped without going back."""
    return _lost


def _taken_by():
    """Thread name + the last few frames of our own code that asked for the
    connection - enough to find the leaking code path in the log."""
    ours = [
        frame
        for frame in traceback.extract_stack(limit=60)[:-3]
        if "site-packages" not in frame.filename and os.sep + "lib" + os.sep + "python" not in frame.filename.lower()
    ]
    where = " < ".join(
        f"{os.path.basename(frame.filename)}:{frame.lineno} {frame.name}" for frame in reversed(ours[-5:])
    )
    return f"{threading.current_thread().name} | {where or 'no app frames'}"


def _on_lost(taken_by, taken_at):
    global _lost
    with _lost_lock:
        _lost += 1
        total = _lost
    logger.warning(
        "db pool: a connection was dropped without going back to the pool "
        "(held %ds, %d lost since start) - taken by %s",
        time.monotonic() - taken_at, total, taken_by,
    )


class DatabaseWrapper(base.DatabaseWrapper):
    _lost_guard = None

    def get_new_connection(self, conn_params):
        connection = super().get_new_connection(conn_params)
        if self.pool:
            guard = weakref.finalize(connection, _on_lost, _taken_by(), time.monotonic())
            guard.atexit = False  # still out at shutdown is normal, not a leak
            self._lost_guard = guard
        return connection

    def _close(self):
        # Detach first: handed to a pool that was rebuilt (closed), the
        # connection is closed and freed inside super()._close() - that's
        # not a loss.
        guard, self._lost_guard = self._lost_guard, None
        if guard is not None:
            guard.detach()
        return super()._close()

    def _configure_connection(self, connection):
        commit = super()._configure_connection(connection)
        timeout_ms = int(self.settings_dict.get("STATEMENT_TIMEOUT_MS") or 0)
        if timeout_ms > 0:
            with connection.cursor() as cursor:
                cursor.execute(f"SET statement_timeout = {timeout_ms}")
            commit = True
        return commit
