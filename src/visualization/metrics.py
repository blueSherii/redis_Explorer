"""Headless Redis metrics collection for the visualisation dashboards.

Pure data layer for the M5 visualisation surfaces (MANIFEST §1/§5): it turns
a live redis-py client into the exact shapes the chart components and the
server-info dashboard consume — no tkinter, no flet, no display, no pyplot:

* :func:`scan_keyspace` — bounded ``SCAN`` sample of the keyspace with each
  key's type and TTL, aggregated into per-type counts (key-distribution
  chart) and fixed TTL buckets (TTL-analysis chart).  The scan is capped
  (``max_keys``) so dashboards never block on a huge keyspace; the snapshot
  records that it was truncated.
* :func:`server_info_summary` — curated ``INFO`` rows for the server-info
  dashboard (version/uptime/clients/memory/ops/hit-rate), tolerant of
  missing fields and Redis versions.
* :func:`bucket_ttl` — single-key TTL → bucket-label mapping, the one place
  the bucket boundaries live.

TYPE/TTL lookups use a non-transactional pipeline when the client supports
one (fewer round-trips) and fall back to per-key calls otherwise, so odd or
older clients keep working.  Keys that expire between ``SCAN`` and ``TYPE``
simply drop out of the snapshot.

Typical use is through
:class:`src.visualization.live_dashboard.VisualizationController`; the
functions here are directly unit-testable with any redis-py-shaped fake.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

__all__ = [
    "TTL_BUCKETS",
    "KeyspaceSnapshot",
    "bucket_ttl",
    "format_uptime",
    "scan_keyspace",
    "server_info_summary",
]

#: ``SCAN`` COUNT hint per iteration (server-side hint, not a limit).
DEFAULT_SCAN_COUNT = 500
#: Hard cap on keys described per snapshot; protects the UI thread from a
#: six-figure keyspace (the snapshot flags ``truncated`` instead).
DEFAULT_MAX_KEYS = 2000

#: Bucket label for keys without an expiry (``TTL`` < 0: -1 persistent,
#: -2 already gone — both render as "no expiry").
NO_EXPIRY_BUCKET = "no expiry"

#: Fixed TTL histogram buckets, in display order.  Keeping the set fixed
#: means the chart's x-axis never shuffles between refreshes.
TTL_BUCKETS: tuple[str, ...] = (
    NO_EXPIRY_BUCKET,
    "<1 min",
    "1-10 min",
    "10-60 min",
    "1-24 h",
    ">24 h",
)

#: Canonical order for the key-type distribution; anything Redis knows but
#: this list (e.g. ``modules``) is appended alphabetically after it.
_CANONICAL_TYPES: tuple[str, ...] = ("string", "hash", "list", "set", "zset", "stream")


def bucket_ttl(seconds: Optional[float]) -> str:
    """Map a TTL in seconds to its :data:`TTL_BUCKETS` label.

    ``None`` and negative values (persistent or already-expired keys) fall
    into :data:`NO_EXPIRY_BUCKET`.
    """
    if seconds is None or seconds < 0:
        return NO_EXPIRY_BUCKET
    if seconds < 60:
        return "<1 min"
    if seconds < 600:
        return "1-10 min"
    if seconds < 3600:
        return "10-60 min"
    if seconds < 86400:
        return "1-24 h"
    return ">24 h"


@dataclass(frozen=True)
class KeyspaceSnapshot:
    """One point-in-time aggregate of the scanned keyspace.

    Attributes:
        type_counts: key-type -> count, only non-zero types, canonical type
            order first (see :data:`_CANONICAL_TYPES`).
        ttl_buckets: bucket label -> count; always all :data:`TTL_BUCKETS`
            keys in display order (zero counts included).
        dbsize: ``DBSIZE`` result, or ``None`` when the call failed or the
            client has no ``dbsize``.
        scanned: number of keys described (survived between SCAN and TYPE).
        truncated: True when the ``max_keys`` cap cut the scan short.
    """

    type_counts: dict[str, int] = field(default_factory=dict)
    ttl_buckets: dict[str, int] = field(default_factory=dict)
    dbsize: Optional[int] = None
    scanned: int = 0
    truncated: bool = False


def _as_text(value: Any) -> str:
    """Decode a Redis reply to ``str`` (bytes-tolerant)."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _iter_scan(
    client: Any,
    pattern: str,
    scan_count: int,
    max_keys: int,
) -> tuple[list[str], bool]:
    """Cursor loop over ``SCAN`` returning ``(keys, truncated)``.

    Mirrors the proven loop in :class:`src.key_browser.browser.KeyBrowser`
    (guard against a misbehaving client replaying a cursor) but caps the
    result at *max_keys* instead of collecting the whole keyspace.
    """
    collected: list[str] = []
    seen_cursors: set[int] = set()
    cursor = 0
    truncated = False
    while True:
        next_cursor, batch = client.scan(cursor=cursor, match=pattern, count=scan_count)
        for item in batch:
            if len(collected) >= max_keys:
                truncated = True
                break
            collected.append(_as_text(item))
        if truncated:
            return collected, True
        cursor = int(next_cursor)
        if cursor == 0 or cursor in seen_cursors:
            return collected, False
        seen_cursors.add(cursor)


def _types_and_ttls(client: Any, keys: list[str]) -> list[tuple[str, Optional[int]]]:
    """TYPE + TTL for every key; pipeline first, per-key calls as fallback.

    Keys that vanished between ``SCAN`` and the lookup report type ``"none"``
    and are skipped by the caller.  A pipeline *execution* failure falls
    back to per-key calls (the pipeline is best-effort batching only).
    """
    try:
        pipe = client.pipeline(transaction=False)
        for key in keys:
            pipe.type(key)
            pipe.ttl(key)
        results = pipe.execute()
        return [
            (_as_text(results[2 * i]).lower(), int(results[2 * i + 1]))
            for i in range(len(keys))
        ]
    except AttributeError:
        pass  # client without pipeline support — plain calls below
    pairs: list[tuple[str, Optional[int]]] = []
    for key in keys:
        pairs.append(
            (
                _as_text(client.type(key)).lower(),
                int(client.ttl(key)),
            )
        )
    return pairs


def scan_keyspace(
    client: Any,
    *,
    pattern: str = "*",
    scan_count: int = DEFAULT_SCAN_COUNT,
    max_keys: int = DEFAULT_MAX_KEYS,
) -> KeyspaceSnapshot:
    """Aggregate per-type counts and TTL buckets from a bounded key sample.

    *client* is any redis-py-shaped client exposing ``scan``/``type``/``ttl``
    (``dbsize`` optional).  Raises whatever the client raises on command
    errors — it is the caller's contract to contain them (see
    :class:`~src.visualization.live_dashboard.VisualizationController`).
    """
    keys, truncated = _iter_scan(client, pattern, scan_count, max_keys)

    type_counts: dict[str, int] = {}
    ttl_buckets = {label: 0 for label in TTL_BUCKETS}
    scanned = 0
    for key_type, ttl in _types_and_ttls(client, keys):
        if key_type == "none":
            continue  # expired/vanished between SCAN and TYPE — not counted
        scanned += 1
        type_counts[key_type] = type_counts.get(key_type, 0) + 1
        ttl_buckets[bucket_ttl(ttl)] += 1

    known = [t for t in _CANONICAL_TYPES if t in type_counts]
    extra = sorted(t for t in type_counts if t not in _CANONICAL_TYPES)
    ordered_types = {t: type_counts[t] for t in known + extra}

    try:
        dbsize: Optional[int] = int(client.dbsize())
    except Exception:
        dbsize = None  # cosmetic extra — never fail a snapshot over it

    return KeyspaceSnapshot(
        type_counts=ordered_types,
        ttl_buckets=ttl_buckets,
        dbsize=dbsize,
        scanned=scanned,
        truncated=truncated,
    )


def format_uptime(seconds: Any) -> str:
    """Human uptime (``"3d 4h 5m"``) from ``uptime_in_seconds``; ``"n/a"``
    when unavailable/unparseable."""
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "n/a"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _str(info: dict, key: str) -> Optional[str]:
    value = info.get(key)
    return None if value is None else str(value)


def server_info_summary(info: dict) -> list[tuple[str, str]]:
    """Curated ``(label, value)`` rows for the server-info dashboard.

    *info* is a redis-py ``client.info()`` result (all sections; section
    dicts like ``keyspace`` are handled).  Missing fields render as
    ``"n/a"`` — the row set stays stable across Redis versions and section
    filters so the dashboard layout never jumps.
    """
    version = _str(info, "redis_version") or "n/a"
    mode = _str(info, "redis_mode")
    if mode and mode not in ("standalone",):
        version = f"{version} ({mode})"

    clients = _str(info, "connected_clients")
    maxclients = _str(info, "maxclients")
    clients_row = (
        f"{clients} / {maxclients}" if clients is not None and maxclients else clients or "n/a"
    )

    hits, misses = _num(info, "keyspace_hits"), _num(info, "keyspace_misses")
    if hits is not None and misses is not None and (hits + misses) > 0:
        hit_rate = f"{100.0 * hits / (hits + misses):.1f}%"
        hits_row = f"{int(hits)} / {int(misses)} ({hit_rate})"
    elif hits is not None:
        hits_row = f"{int(hits)} / {int(misses or 0)} (n/a)"
    else:
        hits_row = "n/a"

    maxmem = _num(info, "maxmemory")
    maxmem_human = _str(info, "maxmemory_human") or _str(info, "max_memory_human")
    if maxmem == 0:
        memory_limit = "no limit"
    else:
        memory_limit = maxmem_human or "n/a"

    keyspace = info.get("keyspace") or {}
    if isinstance(keyspace, dict) and keyspace:
        parts = []
        for db in sorted(keyspace):
            entry = keyspace[db]
            if isinstance(entry, dict):
                parts.append(
                    f"{db}: keys={entry.get('keys', '?')}"
                    f", expires={entry.get('expires', '?')}"
                )
            else:  # pragma: no cover - defensive for odd clients
                parts.append(f"{db}: {_as_text(entry)}")
        keyspace_row = "; ".join(parts)
    else:
        keyspace_row = "n/a"

    return [
        ("Redis version", version),
        ("Uptime", format_uptime(info.get("uptime_in_seconds"))),
        ("Connected clients", clients_row),
        ("Used memory", _str(info, "used_memory_human") or "n/a"),
        ("Peak memory", _str(info, "used_memory_peak_human") or "n/a"),
        ("Max memory", memory_limit),
        ("Ops/sec", _str(info, "instantaneous_ops_per_sec") or "n/a"),
        ("Hits / misses", hits_row),
        ("Evicted keys", _str(info, "evicted_keys") or "0"),
        ("Expired keys", _str(info, "expired_keys") or "0"),
        ("Total connections received", _str(info, "total_connections_received") or "0"),
        ("Keyspace", keyspace_row),
    ]


def _num(info: dict, key: str) -> Optional[float]:
    value = info.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
