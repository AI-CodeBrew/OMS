"""Watches the database connection pool and writes it to the log.

Why (live outage, 2026-12-04): all 10 pool connections were taken, every
request waited 10 s and failed, and by the time anyone looked the log no
longer showed how it started. Now the log has:

- every DB_POOL_MONITOR_INTERVAL_SECONDS (60 s), one INFO line - connections
  in use, requests served, how many had to wait, how many gave up;
- within ~10 s of the pool being full or anyone waiting, a WARNING with the
  same numbers plus the running threads by name (pollers, workers,
  requests), so it shows what was busy at that moment.

Reads the pool's own counters only - it never takes a connection itself.
Started by core.apps when settings.DB_POOL_MONITOR is on (fly.toml)."""

import collections
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 10

_lock = threading.Lock()
_started = False


def start():
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="db-pool-monitor", daemon=True).start()
    logger.info("db pool monitor started")


def _pool():
    from django.db import connections

    return connections["default"].pool


def _threads_summary():
    """Running threads grouped by name - "barqraftar-poller", "Thread x12"..."""
    names = collections.Counter(
        re.sub(r"[-_ ]?\d+$", "", t.name or "thread") for t in threading.enumerate()
    )
    return ", ".join(f"{name} x{n}" if n > 1 else name for name, n in names.most_common())


def gauge_line(stats):
    size = stats.get("pool_size", 0)
    free = stats.get("pool_available", 0)
    return (
        f"in use {size - free}/{stats.get('pool_max', 0)} "
        f"(open {size}, free {free}, waiting now {stats.get('requests_waiting', 0)})"
    )


def summary_line(stats, seconds):
    """One minute in a line: the gauges plus the counters since last time."""
    return (
        f"db pool: {gauge_line(stats)} | last {seconds}s: "
        f"{stats.get('requests_num', 0)} requests, "
        f"{stats.get('requests_queued', 0)} waited ({stats.get('requests_wait_ms', 0)} ms in all), "
        f"{stats.get('requests_errors', 0)} timed out, "
        f"{stats.get('connections_num', 0)} new connections "
        f"({stats.get('connections_errors', 0)} failed, {stats.get('connections_lost', 0)} lost)"
    )


def is_trouble(stats):
    """Someone is waiting, or every connection is open and taken."""
    full = stats.get("pool_size", 0) >= stats.get("pool_max", 1) and stats.get("pool_available", 0) == 0
    return stats.get("requests_waiting", 0) > 0 or full


def _loop():
    from django.conf import settings

    interval = max(CHECK_EVERY_SECONDS, settings.DB_POOL_MONITOR_INTERVAL_SECONDS)
    last_summary = time.monotonic()
    while True:
        time.sleep(CHECK_EVERY_SECONDS)
        try:
            pool = _pool()
            if pool is None:
                logger.info("db pool monitor: no pool configured - stopping")
                return
            now = time.monotonic()
            if now - last_summary >= interval:
                # pop_stats: the counters start again from zero after this.
                stats = pool.pop_stats()
                line = summary_line(stats, round(now - last_summary))
                last_summary = now
                if is_trouble(stats) or stats.get("requests_errors", 0):
                    logger.warning("%s | threads: %s", line, _threads_summary())
                else:
                    logger.info(line)
            else:
                stats = pool.get_stats()
                if is_trouble(stats):
                    logger.warning("db pool FULL: %s | threads: %s", gauge_line(stats), _threads_summary())
        except Exception:  # noqa: BLE001 - the monitor must never die
            logger.exception("db pool monitor: check failed")
