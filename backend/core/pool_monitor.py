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
Started by core.apps when settings.DB_POOL_MONITOR is on (fly.toml).

Self-heal (live outage, 2026-12-09 - same as 12-04, fixed both times only by
a manual restart): when the pool is full with requests waiting, it

- first lets Python free dropped connections (gc.collect) so the
  lost-connection guard in core.db_backend can count them, then
- rebuilds the pool (Django's close_pool; the next request opens a fresh
  one) if lost connections fill those places, or if the pool has stayed
  full with waiters for DB_POOL_STUCK_SECONDS whatever the cause.

Connections already out keep working; given back, the closed old pool just
closes them. Requests waiting at that moment fail once (they were timing
out anyway). DB_POOL_SELF_HEAL=false turns it off."""

import collections
import gc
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


def is_starved(stats):
    """Every connection out and someone waiting for one."""
    return (
        stats.get("pool_size", 0) >= stats.get("pool_max", 1)
        and stats.get("pool_available", 0) == 0
        and stats.get("requests_waiting", 0) > 0
    )


def rebuild_pool(reason):
    """Drop the pool; Django opens a fresh one on the next request."""
    from django.db import connections

    wrapper = connections["default"]
    pool = wrapper.pool
    if pool is None:
        return
    logger.error(
        "db pool SELF-HEAL: rebuilding the pool - %s | %s | threads: %s",
        reason, gauge_line(pool.get_stats()), _threads_summary(),
    )
    wrapper.close_pool()


class Healer:
    """Decides, one check at a time, when the pool needs rebuilding."""

    def __init__(self, stuck_seconds, lost_count):
        self.stuck_seconds = stuck_seconds
        self.lost_count = lost_count  # callable: connections lost so far
        self.starved_since = None
        self.lost_seen = lost_count()

    def check(self, stats, now):
        """Return the reason to rebuild now, or None."""
        if not is_starved(stats):
            self.starved_since = None
            return None
        if self.starved_since is None:
            self.starved_since = now
        gc.collect()  # dropped-but-not-yet-freed connections show up as lost
        lost = self.lost_count() - self.lost_seen
        if lost > 0:
            return self._fire(f"{lost} connection(s) were dropped without going back to the pool")
        if now - self.starved_since >= self.stuck_seconds:
            return self._fire(f"full with requests waiting for {round(now - self.starved_since)}s")
        return None

    def _fire(self, reason):
        self.starved_since = None
        self.lost_seen = self.lost_count()
        return reason


def _loop():
    from django.conf import settings

    from .db_backend.base import lost_count

    interval = max(CHECK_EVERY_SECONDS, settings.DB_POOL_MONITOR_INTERVAL_SECONDS)
    healer = Healer(settings.DB_POOL_STUCK_SECONDS, lost_count) if settings.DB_POOL_SELF_HEAL else None
    last_summary = time.monotonic()
    while True:
        time.sleep(CHECK_EVERY_SECONDS)
        try:
            pool = _pool()
            if pool is None:
                logger.info("db pool monitor: no pool configured - stopping")
                return
            if healer is not None:
                reason = healer.check(pool.get_stats(), time.monotonic())
                if reason:
                    rebuild_pool(reason)
                    continue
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
