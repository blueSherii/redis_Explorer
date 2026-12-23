"""Key browser data layer for Redis Explorer (MANIFEST M3, card t_9e68c32a).

Non-UI backend behind the key browser tree view: connect to a Redis instance,
list keys, search/filter by glob pattern or substring, describe a key
(type + TTL) and delete a single key. Everything here is import-safe and
headless — ``redis`` is imported lazily inside :meth:`KeyBrowser.connect`, no
connection happens at import time, and the class accepts an injected
redis-py-shaped client so the UI (card ``t_6f9e116a``) and the unit tests
drive it with fakes (no network required).

Contract for consumers (key browser UI + integration tests):

- :meth:`KeyBrowser.connect` is fail-fast: it PINGs before returning and
  raises :class:`KeyBrowserConnectionError` on any connection failure.
- Key listing/search always returns **plain ``str`` keys, de-duplicated and
  sorted**, so the tree view renders deterministically. Iteration uses
  ``SCAN`` (never ``KEYS``), safe against production instances.
- ``delete_key`` treats its argument as a **literal key, never a glob**: the
  only way this API removes anything. Returns ``True`` if a key was removed,
  ``False`` if it did not exist (idempotent delete).
- ``get_value`` returns a :class:`KeyValue` snapshot (type + TTL + decoded
  payload) for the value inspector; ``set_ttl`` / ``clear_ttl`` edit a key's
  expiry (``EXPIRE`` / ``PERSIST``). ``set_ttl`` rejects durations ``< 1`` —
  Redis would delete the key instead of expiring it.
- Argument misuse (empty/non-string key or pattern, bad mode, bad limit)
  raises :class:`InvalidKeyOperationError`; server/connection trouble during
  an operation raises :class:`KeyBrowserConnectionError`. Both derive from
  :class:`KeyBrowserError`, so ``except KeyBrowserError`` catches everything.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

__all__ = [
    "KeyBrowser",
    "KeyInfo",
    "KeyValue",
    "SearchMode",
    "KeyBrowserError",
    "KeyBrowserConnectionError",
    "InvalidKeyOperationError",
]

# redis-py exception types that mean "the connection is the problem".
# Resolved lazily on first use (keeps module import free of ``redis``).
_REDIS_CONN_ERRORS: "tuple[type[BaseException], ...] | None" = None


def _redis_conn_errors() -> "tuple[type[BaseException], ...]":
    """Return the redis-py connection-failure exception tuple (cached)."""
    global _REDIS_CONN_ERRORS
    if _REDIS_CONN_ERRORS is None:
        import redis.exceptions as _rx

        _REDIS_CONN_ERRORS = (_rx.ConnectionError, _rx.TimeoutError)
    return _REDIS_CONN_ERRORS


# ---------------------------------------------------------------------------
# Errors — same shape as src.connection.topology's hierarchy
# ---------------------------------------------------------------------------


class KeyBrowserError(Exception):
    """Base class for every key-browser failure."""


class KeyBrowserConnectionError(KeyBrowserError, ConnectionError):
    """The Redis server could not be reached or the link failed mid-call.

    Also a ``ConnectionError`` so generic connection-handling code (retry
    prompts in the UI, reconnect banners) catches it without knowing about
    this module.
    """


class InvalidKeyOperationError(KeyBrowserError, ValueError):
    """Invalid operation or argument: empty/non-string key, empty pattern,
    unknown search mode, out-of-range limit, missing key."""


# ---------------------------------------------------------------------------
# Value model
# ---------------------------------------------------------------------------


class SearchMode(str, Enum):
    """How :meth:`KeyBrowser.search_keys` interprets its query.

    ``SUBSTRING`` — case-insensitive substring match against the whole key.
    ``GLOB``      — Redis glob pattern (``user:1?*``, passed to ``SCAN MATCH``).
    """

    SUBSTRING = "substring"
    GLOB = "glob"

    @classmethod
    def parse(cls, value: "str | SearchMode") -> "SearchMode":
        """Coerce a string case-insensitively; raise on anything else."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value.strip().lower())
            except ValueError:
                pass
        raise InvalidKeyOperationError(
            f"search mode must be 'substring' or 'glob' (or a SearchMode), got {value!r}"
        )


@dataclass(frozen=True)
class KeyInfo:
    """Snapshot of one key for tree-node rendering.

    ``key_type`` is the lower-cased Redis type name (``string``, ``hash``,
    ``list``, ``set``, ``zset``, ``stream``, …). ``ttl`` is remaining seconds,
    or ``None`` for a persistent key (no expiry set).
    """

    name: str
    key_type: str
    ttl: "int | None"


@dataclass(frozen=True)
class KeyValue:
    """Snapshot of one key's *value* for the value inspector (card t_bf19d6e6).

    ``value`` is the type-dependent payload decoded as text:

    ============ ==============================================
    ``key_type`` ``value``
    ============ ==============================================
    ``string``   ``str`` (``None`` if the key vanished mid-call)
    ``hash``     ``dict[str, str]``
    ``list``     ``list[str]``
    ``set``      ``list[str]`` (sorted — deterministic)
    ``zset``     ``list[tuple[str, float]]`` (ascending score, ZRANGE order)
    ``stream``   ``int`` (entry count via ``XLEN``)
    other        ``None`` (no reader for exotic types)
    ============ ==============================================

    ``ttl`` follows the same rule as :class:`KeyInfo` (``None`` = persistent).
    """

    name: str
    key_type: str
    ttl: "int | None"
    value: Any


# ---------------------------------------------------------------------------
# The browser
# ---------------------------------------------------------------------------


class KeyBrowser:
    """UI-facing, deterministic facade over the key-level Redis operations.

    Construction is dependency-injected::

        browser = KeyBrowser(redis_client)          # any redis-py-shaped client
        browser = KeyBrowser.connect(host="localhost", port=6379)  # real client, fail-fast

    All read paths return sorted, de-duplicated ``str`` keys collected via
    ``SCAN``. The instance is a context manager that closes the underlying
    client on exit.
    """

    def __init__(self, client: Any, *, scan_count: int = 100) -> None:
        if client is None:
            raise InvalidKeyOperationError(
                "a Redis client is required — use KeyBrowser(client=...) or KeyBrowser.connect(...)"
            )
        if not isinstance(scan_count, int) or isinstance(scan_count, bool) or scan_count < 1:
            raise InvalidKeyOperationError(
                f"scan_count must be a positive integer, got {scan_count!r}"
            )
        self._client = client
        self._scan_count = scan_count
        self._closed = False

    # -- construction / teardown -------------------------------------------

    @classmethod
    def connect(
        cls,
        host: str = "localhost",
        port: int = 6379,
        *,
        db: int = 0,
        username: "str | None" = None,
        password: "str | None" = None,
        socket_connect_timeout: float = 5.0,
        scan_count: int = 100,
    ) -> "KeyBrowser":
        """Create a client for a real Redis instance and PING it (fail-fast).

        Raises :class:`InvalidKeyOperationError` for bad arguments before any
        socket is opened, and :class:`KeyBrowserConnectionError` when the
        server is unreachable/auth refuses. Keys come back decoded as ``str``.
        """
        if not isinstance(host, str) or not host.strip():
            raise InvalidKeyOperationError(f"host must be a non-empty string, got {host!r}")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise InvalidKeyOperationError(
                f"port must be an integer in 1..65535, got {port!r}"
            )
        if not isinstance(db, int) or isinstance(db, bool) or db < 0:
            raise InvalidKeyOperationError(f"db must be an integer >= 0, got {db!r}")

        import redis

        client = redis.Redis(
            host=host,
            port=port,
            db=db,
            username=username,
            password=password,
            socket_connect_timeout=socket_connect_timeout,
            decode_responses=True,
        )
        try:
            client.ping()
        except _redis_conn_errors() as exc:
            try:
                client.close()
            except Exception:  # pragma: no cover - teardown best-effort
                pass
            raise KeyBrowserConnectionError(
                f"cannot connect to Redis at {host}:{port} (db={db}): {exc}"
            ) from exc
        return cls(client, scan_count=scan_count)

    def close(self) -> None:
        """Close the underlying client. Idempotent; never raises."""
        if self._closed:
            return
        self._closed = True
        try:
            self._client.close()
        except Exception:  # pragma: no cover - teardown must not raise
            pass

    def __enter__(self) -> "KeyBrowser":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- read paths ----------------------------------------------------------

    def list_keys(self, pattern: str = "*") -> "list[str]":
        """All keys matching the Redis glob *pattern* (default ``"*"``).

        Returns de-duplicated ``str`` keys, **sorted** — deterministic for
        both tree rendering and assertions. Uses ``SCAN`` with a cursor loop.
        """
        self._check_open()
        pattern = self._require_text(pattern, "pattern")
        return sorted(self._scan(pattern))

    def search_keys(
        self,
        query: str,
        mode: "str | SearchMode" = SearchMode.SUBSTRING,
        *,
        limit: "int | None" = None,
    ) -> "list[str]":
        """Search keys by ``SUBSTRING`` (case-insensitive) or ``GLOB`` match.

        Results are sorted and de-duplicated exactly like :meth:`list_keys`;
        ``limit`` (a positive int) keeps the first *limit* of the sorted
        results, making top-N output deterministic.
        """
        self._check_open()
        query = self._require_text(query, "query", reject_blank=True)
        search_mode = SearchMode.parse(mode)
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 1
        ):
            raise InvalidKeyOperationError(
                f"limit must be a positive integer or None, got {limit!r}"
            )

        if search_mode is SearchMode.GLOB:
            matches = self._scan(query)
        else:
            needle = query.lower()
            matches = [key for key in self._scan("*") if needle in key.lower()]

        matches.sort()
        return matches[:limit] if limit is not None else matches

    def describe_key(self, key: str) -> KeyInfo:
        """Type and TTL snapshot of *key*; raise on a missing key."""
        self._check_open()
        key = self._require_text(key, "key")
        raw_type = self._call_client(lambda c: c.type(key), f"TYPE {key}")
        key_type = self._as_text(raw_type).lower()
        if key_type == "none":
            raise InvalidKeyOperationError(f"key does not exist: {key!r}")
        raw_ttl = self._call_client(lambda c: c.ttl(key), f"TTL {key}")
        ttl_seconds = int(raw_ttl)
        return KeyInfo(name=key, key_type=key_type, ttl=None if ttl_seconds < 0 else ttl_seconds)

    def get_value(self, key: str) -> KeyValue:
        """Type + TTL + decoded value of *key* for the value inspector.

        Raises :class:`InvalidKeyOperationError` on a missing key (same rule
        as :meth:`describe_key`). The payload depends on the Redis type — see
        :class:`KeyValue` for the exact mapping; exotic types yield
        ``value=None`` (no reader) rather than an error, so the inspector can
        still show type and TTL.
        """
        self._check_open()
        key = self._require_text(key, "key")
        raw_type = self._call_client(lambda c: c.type(key), f"TYPE {key}")
        key_type = self._as_text(raw_type).lower()
        if key_type == "none":
            raise InvalidKeyOperationError(f"key does not exist: {key!r}")
        value = self._read_value(key, key_type)
        raw_ttl = self._call_client(lambda c: c.ttl(key), f"TTL {key}")
        ttl_seconds = int(raw_ttl)
        return KeyValue(
            name=key,
            key_type=key_type,
            ttl=None if ttl_seconds < 0 else ttl_seconds,
            value=value,
        )

    # -- write paths -----------------------------------------------------------

    def delete_key(self, key: str) -> bool:
        """Delete the literal *key*. ``True`` if removed, ``False`` if absent.

        The argument is never treated as a glob pattern — this method can
        only ever target one exact key — and a missing key is a ``False``
        result, not an error (idempotent delete for UI refresh flows).
        """
        self._check_open()
        key = self._require_text(key, "key")
        removed = self._call_client(lambda c: c.delete(key), f"DEL {key}")
        return int(removed) > 0

    def set_ttl(self, key: str, seconds: int) -> bool:
        """Set an expiry on *key* (``EXPIRE``). ``True`` if applied.

        *seconds* must be an integer ``>= 1``: Redis treats ``EXPIRE`` with a
        non-positive duration as an immediate *delete*, and the TTL editor
        must never destroy data by accident — use :meth:`delete_key` for
        that. ``False`` means the key does not exist (idempotent, like
        :meth:`delete_key`).
        """
        self._check_open()
        key = self._require_text(key, "key")
        if not isinstance(seconds, int) or isinstance(seconds, bool):
            raise InvalidKeyOperationError(
                f"seconds must be an integer, got {seconds!r}"
            )
        if seconds < 1:
            raise InvalidKeyOperationError(
                "seconds must be >= 1 — a TTL of 0 or less would delete the "
                f"key (use delete_key instead); got {seconds!r}"
            )
        applied = self._call_client(lambda c: c.expire(key, seconds), f"EXPIRE {key}")
        return int(applied) > 0

    def clear_ttl(self, key: str) -> bool:
        """Remove the expiry from *key* (``PERSIST``). ``True`` if removed.

        ``False`` when the key does not exist *or* had no TTL to begin with
        (both are no-ops server-side, so the result is indistinguishable —
        and that is fine for the TTL editor's "make persistent" action).
        """
        self._check_open()
        key = self._require_text(key, "key")
        removed = self._call_client(lambda c: c.persist(key), f"PERSIST {key}")
        return int(removed) > 0

    # -- internals -----------------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise KeyBrowserConnectionError(
                "this key browser is closed — create a new connection to continue"
            )

    @staticmethod
    def _require_text(value: Any, what: str, *, reject_blank: bool = False) -> str:
        if not isinstance(value, str) or not value:
            raise InvalidKeyOperationError(f"{what} must be a non-empty string, got {value!r}")
        if reject_blank and not value.strip():
            raise InvalidKeyOperationError(f"{what} must not be only whitespace, got {value!r}")
        return value

    def _scan(self, pattern: str) -> "list[str]":
        """Collect unique keys matching *pattern* via a SCAN cursor loop."""
        collected: set[str] = set()
        seen_cursors: set[int] = set()
        cursor = 0
        while True:
            next_cursor, batch = self._call_client(
                lambda c, cur=cursor: c.scan(cursor=cur, match=pattern, count=self._scan_count),
                f"SCAN match={pattern!r}",
            )
            collected.update(self._as_text(item) for item in batch)
            cursor = int(next_cursor)
            if cursor == 0 or cursor in seen_cursors:
                # loop complete — or a misbehaving client repeated a cursor;
                # stop rather than spin forever.
                return list(collected)
            seen_cursors.add(cursor)

    def _read_value(self, key: str, key_type: str) -> Any:
        """Fetch *key*'s payload for its (already known) type, as text.

        Unknown types return ``None`` (the inspector renders type + TTL only)
        instead of raising — an exotic type must not break the inspector.
        """
        if key_type == "string":
            raw = self._call_client(lambda c: c.get(key), f"GET {key}")
            # A key that expired between TYPE and GET reads as None — treat
            # that as "empty", not as a protocol violation.
            return None if raw is None else self._as_text(raw)
        if key_type == "hash":
            raw = self._call_client(lambda c: c.hgetall(key), f"HGETALL {key}")
            return {self._as_text(k): self._as_text(v) for k, v in dict(raw).items()}
        if key_type == "list":
            batch = self._call_client(lambda c: c.lrange(key, 0, -1), f"LRANGE {key}")
            return [self._as_text(item) for item in batch]
        if key_type == "set":
            members = self._call_client(lambda c: c.smembers(key), f"SMEMBERS {key}")
            return sorted(self._as_text(item) for item in members)
        if key_type == "zset":
            pairs = self._call_client(
                lambda c: c.zrange(key, 0, -1, withscores=True), f"ZRANGE {key}"
            )
            return [(self._as_text(member), float(score)) for member, score in pairs]
        if key_type == "stream":
            length = self._call_client(lambda c: c.xlen(key), f"XLEN {key}")
            return int(length)
        return None

    def _call_client(self, op: "Callable[[Any], Any]", what: str) -> Any:
        """Run *op* against the client, translating failures to our errors."""
        try:
            return op(self._client)
        except KeyBrowserError:
            raise
        except _redis_conn_errors() as exc:
            raise KeyBrowserConnectionError(f"{what} failed — Redis connection error: {exc}") from exc

    @staticmethod
    def _as_text(value: Any) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        if isinstance(value, str):
            return value
        raise InvalidKeyOperationError(f"unexpected non-text value from Redis: {value!r}")
