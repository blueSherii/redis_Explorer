"""Redis Slow-Log viewer widget.

Provides a non-blocking, reconnect-aware interface for periodically fetching the
Redis *slowlog* (``SLOWLOG GET``). The widget runs a background thread that
retrieves new entries, filters them according to user-specified criteria and
stores them in a thread-safe queue. Public methods are deliberately tiny – the
GUI layer (the Flet monitoring pane, ``src/flet_monitoring.py``; formerly
Tkinter) can poll ``get_new_entries`` or ``get_formatted_entries``
without blocking the main loop.

Typical usage::

    from src.visualization.slowlog_widget import SlowLogWidget
    widget = SlowLogWidget(host="localhost", port=6379, poll_interval=2.0)
    widget.set_filter(min_duration=5_000)   # only entries >= 5 ms
    widget.start()
    # In the UI loop …
    for line in widget.get_formatted_entries():
        print(line)
    widget.stop()

The implementation mirrors ``src.visualization.pubsub_widget.PubSubWidget``
in structure but uses the Redis ``slowlog_get`` API. Entries are represented
as ``dict`` objects with the keys ``id``, ``timestamp`` (ISO-8601 UTC),
``duration`` (int milliseconds) and ``command`` (list of strings).

Record shapes: redis-py's response type for ``SLOWLOG GET`` has varied across
releases. Modern redis-py (>= 8) returns dicts whose ``command`` field is a
single bytes/str blob and whose ``duration`` is reported in **microseconds**;
older releases returned ``(id, timestamp, duration, cmd_parts)`` sequences. The
widget normalizes both shapes into the schema above (duration converted to
milliseconds, command arguments decoded to UTF-8 strings). Records that cannot
be normalized are skipped; connection errors trigger reconnect logic and never
propagate to the UI thread.
"""

from __future__ import annotations

import threading
import queue
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    import redis  # type: ignore
    from redis.backoff import NoBackoff
    from redis.retry import Retry
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "redis-py is required for SlowLogWidget. Install with 'pip install redis'."
    ) from e

#: Redis reports slow-log durations in microseconds; the M7 contract exposes
#: integer milliseconds.
_US_PER_MS = 1000


class SlowLogWidget:
    """Non-blocking Redis slow-log monitor.

    Parameters
    ----------
    host: str
        Redis server hostname.
    port: int, optional
        Redis server port (default 6379).
    poll_interval: float, optional
        Seconds between successive ``SLOWLOG GET`` calls (default 2.0). Also
        bounds the shutdown latency of :meth:`stop` (waits are interruptible).
    max_entries: int, optional
        Maximum number of entries to request per poll. ``0`` (the default)
        uses the server default (10 most recent entries).
    db: int, optional
        Logical database to connect to (default 0). The slow log itself is
        server-wide; the database only selects the connection.
    username: str, optional
        ACL username for AUTH (Redis 6+); ``None`` means no username.
    password: str, optional
        Password for AUTH. Held in memory only — never logged or serialised.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        poll_interval: float = 2.0,
        max_entries: int = 0,
        db: int = 0,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.db = db
        self.username = username
        self.password = password
        self.poll_interval = poll_interval
        self.max_entries = max_entries
        self._msg_queue: queue.Queue[Dict] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._client: Optional[redis.Redis] = None
        self._last_seen_id: Optional[int] = None
        self._min_duration: Optional[int] = None
        self._command_substr: Optional[str] = None

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def start(self) -> None:
        """Start the background polling thread (idempotent)."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="SlowLogWidget", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Signal the thread to stop and wait for cleanup.

        The polling loop re-checks the stop event through interruptible
        waits, so shutdown completes promptly regardless of
        ``poll_interval``.
        """
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._close_client()

    def set_filter(
        self, *, min_duration: Optional[int] = None, command_contains: Optional[str] = None
    ) -> None:
        """Configure runtime filtering.

        ``min_duration`` – only entries with ``duration >= min_duration`` (ms).
        ``command_contains`` – case-insensitive substring match against the
        rendered command string.
        """
        self._min_duration = min_duration
        self._command_substr = command_contains.lower() if command_contains else None

    def get_new_entries(self) -> List[Dict]:
        """Return all queued entries and empty the internal buffer.

        Each entry is a ``dict`` with keys ``id``, ``timestamp`` (ISO-8601 UTC),
        ``duration`` (int, milliseconds) and ``command`` (list of strings).
        """
        entries: List[Dict] = []
        while True:
            try:
                entry = self._msg_queue.get_nowait()
                entries.append(entry)
            except queue.Empty:
                break
        return entries

    def format_entry(self, entry: Dict) -> str:
        """Return a human-readable line for *entry*.

        Example::
            [2023-01-01T12:00:00Z] id=42 duration=15ms CMD: GET key
        """
        ts = entry.get("timestamp", "")
        eid = entry.get("id", "")
        dur = entry.get("duration", "")
        cmd = " ".join(entry.get("command", []))
        return f"[{ts}] id={eid} duration={dur}ms CMD: {cmd}"

    def get_formatted_entries(self) -> List[str]:
        """Convenience wrapper returning formatted strings for new entries."""
        return [self.format_entry(e) for e in self.get_new_entries()]

    # ---------------------------------------------------------------------
    # Internal helpers
    # ---------------------------------------------------------------------
    def _run(self) -> None:
        """Background loop – fetch, normalize, filter, enqueue, sleep."""
        while not self._stop_event.is_set():
            try:
                self._ensure_connection()
                count = self.max_entries if self.max_entries > 0 else None
                raw = self._client.slowlog_get(count)  # type: ignore[union-attr]
                poll_max: Optional[int] = None
                for rec in raw or []:
                    entry = self._normalize_record(rec)
                    if entry is None:
                        continue  # malformed record – skipped per M7 contract
                    eid = entry["id"]
                    if poll_max is None or eid > poll_max:
                        poll_max = eid
                    if self._last_seen_id is not None and eid <= self._last_seen_id:
                        continue  # already delivered by an earlier poll
                    if self._min_duration is not None and entry["duration"] < self._min_duration:
                        continue
                    cmd_str = " ".join(entry["command"])
                    if self._command_substr and self._command_substr not in cmd_str.lower():
                        continue
                    self._msg_queue.put(entry)
                if poll_max is not None:
                    # Advance past every well-formed id seen – filtered-out
                    # entries are dropped, never re-considered later.
                    if self._last_seen_id is None or poll_max > self._last_seen_id:
                        self._last_seen_id = poll_max
            except (redis.ConnectionError, redis.TimeoutError):
                self._close_client()
                self._stop_event.wait(self.poll_interval)
                continue
            except Exception:
                # Never propagate to the UI thread; the M7 contract requires
                # reconnect-on-error, so keep polling after backing off.
                self._close_client()
                self._stop_event.wait(self.poll_interval)
                continue
            self._stop_event.wait(self.poll_interval)
        self._close_client()

    def _normalize_record(self, rec: Any) -> Optional[Dict]:
        """Coerce one raw ``SLOWLOG GET`` record into the M7 entry schema.

        Handles both shapes produced by redis-py in the wild: dicts (modern
        redis-py parses the reply; keys ``id``/``start_time``/``duration``/
        ``command``, or capitalized legacy variants) and 4-item sequences
        ``(id, timestamp, duration_us, cmd_parts)``. Duration is converted
        from microseconds to integer milliseconds; command payloads are
        decoded to a list of UTF-8 strings.

        Returns ``None`` if the record cannot be unpacked (malformed – the
        caller skips it).
        """
        try:
            if isinstance(rec, dict):
                eid = rec.get("id", rec.get("Id"))
                ts_sec = rec.get("start_time", rec.get("Timestamp"))
                duration_us = rec.get("duration", rec.get("Duration"))
                cmd = rec.get("command", rec.get("Command"))
            elif isinstance(rec, (list, tuple)) and len(rec) == 4:
                eid, ts_sec, duration_us, cmd = rec
            else:
                return None
            entry = {
                "id": self._to_int(eid),
                "timestamp": datetime.fromtimestamp(
                    self._to_int(ts_sec), tz=timezone.utc
                )
                .isoformat()
                .replace("+00:00", "Z"),
                "duration": int(round(self._to_int(duration_us) / _US_PER_MS)),
                "command": self._decode_command(cmd),
            }
        except Exception:
            return None
        return entry

    @staticmethod
    def _to_int(value: Any) -> int:
        """Int-coerce ints, numeric strings, or bytes-encoded numbers."""
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", errors="replace")
        return int(value)

    @staticmethod
    def _decode_command(cmd: Any) -> List[str]:
        """Normalize the command payload to a list of decoded strings.

        Modern redis-py returns the rendered command as one bytes/str blob;
        older shapes pass a list of argument parts. Blob payloads are split
        on whitespace.
        """
        if cmd is None:
            return []
        if isinstance(cmd, (bytes, bytearray)):
            return bytes(cmd).decode("utf-8", errors="replace").split()
        if isinstance(cmd, str):
            return cmd.split()
        if isinstance(cmd, (list, tuple)):
            return [
                bytes(part).decode("utf-8", errors="replace")
                if isinstance(part, (bytes, bytearray))
                else str(part)
                for part in cmd
            ]
        return [str(cmd)]

    def _ensure_connection(self) -> None:
        if self._client:
            return
        # Short connect timeout + no built-in retry: this widget owns its own
        # reconnect/backoff loop, so redis-py's internal retries (which stop()
        # cannot preempt) stay disabled. Mirrors PubSubWidget.
        self._client = redis.Redis(
            host=self.host,
            port=self.port,
            db=self.db,
            username=self.username,
            password=self.password,
            socket_timeout=5,
            socket_connect_timeout=2,
            retry=Retry(NoBackoff(), 0),
        )

    def _close_client(self) -> None:
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            finally:
                self._client = None

    # ---------------------------------------------------------------------
    # Context-manager helpers
    # ---------------------------------------------------------------------
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"SlowLogWidget(host={self.host!r}, port={self.port}, "
            f"poll_interval={self.poll_interval!r})"
        )
