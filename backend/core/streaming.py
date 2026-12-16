"""Downloads sent piece by piece, and memory handed back after them.

Live memory leak (2026-12-14/16): the Fly machine's memory went up in steps
of 30-130 MB, never down, until it ran out after 2-3 days ("Failed to fetch").
Most steps came at 00:15 / 06:15 / 12:15 / 18:15 PKT - the automatic
orders-report download (oms.export_api, limit=all) - and the rest from
Export CSV. User, 2026-12-16: "it is auto report downloading we want that
behaviour that memory leakage needs to be fixed".

Why a download grew the server:
- Under ASGI (daphne), Django can't stream a StreamingHttpResponse built on a
  plain (sync) iterator: it first collects the WHOLE file into a list in
  memory (django.http.response.StreamingHttpResponse.__aiter__), and only
  then sends it.
- The memory is freed afterwards, but glibc keeps it in that server thread's
  malloc arena instead of giving it back - the next big download lands on
  another thread and grows another one.

streaming_response() gives Django an async iterator instead, which pulls
BATCH parts at a time from the sync one on the request's own thread (so its
database connection is the request's, as before) - the file is never whole
in memory. When the download ends (finished, or the client went away), the
sync iterator is closed and the memory Python freed is handed back to the
machine (release_free_memory). fly.toml's MALLOC_ARENA_MAX=2 keeps the
number of arenas small too.
"""

import ctypes
import gc
import logging
import sys

from asgiref.sync import sync_to_async
from django.http import StreamingHttpResponse

logger = logging.getLogger(__name__)

# Parts (CSV rows, JSON pieces) per chunk sent.
BATCH = 200


def streaming_response(parts, **kwargs):
    """StreamingHttpResponse(parts, **kwargs) that really streams under
    ASGI. `parts` is any iterable of str / bytes - a str is sent as UTF-8,
    as Django does with its default charset."""
    return StreamingHttpResponse(_async_parts(parts), **kwargs)


def _async_parts(parts):
    iterator = iter(parts)

    def take():
        chunk = []
        for part in iterator:
            chunk.append(part.encode("utf-8") if isinstance(part, str) else bytes(part))
            if len(chunk) >= BATCH:
                break
        return b"".join(chunk) if chunk else None

    def finish():
        close = getattr(iterator, "close", None)
        if close is not None:
            close()
        release_free_memory()

    async def stream():
        try:
            while True:
                chunk = await sync_to_async(take, thread_sensitive=True)()
                if chunk is None:
                    return
                yield chunk
        finally:
            await sync_to_async(finish, thread_sensitive=True)()

    return stream()


_libc = None


def release_free_memory():
    """Hands the memory Python has freed back to the machine: a garbage
    collection, then glibc's malloc_trim (every arena). Linux only; a no-op
    anywhere else, and never raises."""
    global _libc
    try:
        gc.collect()
        if not sys.platform.startswith("linux"):
            return
        if _libc is None:
            _libc = ctypes.CDLL("libc.so.6")
        _libc.malloc_trim(0)
    except Exception:  # noqa: BLE001 - only ever an optimisation
        logger.debug("release_free_memory failed", exc_info=True)
