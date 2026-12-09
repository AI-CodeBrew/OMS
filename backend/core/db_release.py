"""Give each request's database connection back to the pool from the thread
that used it.

Why this exists (live outage 2026-12-09, "Failed to load order counts"):
Django keeps a database connection per thread. Under ASGI (Daphne) each
request's sync code - middleware and view - runs in its own short-lived
thread, and normally Django hands that thread's connection back to the
psycopg pool only afterwards, when the ASGI handler fires request_finished
in that same thread. If Daphne kills the request before that (the client
went away and the request ran on for more than 10 s: "took too long to shut
down and was killed"), request_finished never runs there. The thread ends,
its connection is dropped without being given back, and the pool counts it
as "in use" forever. After ten of those the pool is full for good -
"couldn't get a connection after 10.00 sec" on every request - until the
machine restarts.

This middleware is the outermost one, so it runs in that same thread once
the view and every other middleware are done, and gives the connection back
right there, whatever happens on the async side afterwards. The later
request_finished close is then a harmless no-op. A streaming response that
reads the database while it streams just opens a fresh connection, which
request_finished closes as before.
"""

from django.db import close_old_connections


class ReleaseDbConnectionMiddleware:
    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.get_response(request)
        finally:
            close_old_connections()
