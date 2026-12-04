"""Redis Slow-Log viewer widget.

Provides a non-blocking, reconnect-aware interface for periodically fetching the
Redis *slowlog* (``SLOWLOG GET``). The widget runs a background thread that
retrieves new entries, filters them according to user-specified criteria and
stores them in a thread-safe queue. Public methods are deliberately tiny – the
GUI layer (Tkinter) can poll ``get_new_entries`` or ``get_formatted_entries``
without blocking the main loop.

Typical usage::

    from src.visualization.slowlog_widget import SlowLogWidget
    widget = SlowLogWidget(host="localhost", port=6379, poll_interval=2.0)
    widget.set_filter(min_duration=5_000)   # only entries >5 ms
    widget.start()
    # In the UI loop …
    for line in widget.get_formatted_entries():
        print(line)
    widget.stop()

The implementation mirrors ``src.visualization.pubsub_widget.PubSubWidget``
in structure but uses the Redis ``slowlog_get`` API. Entries are represented
as ``dict`` objects with the keys ``id``, ``timestamp`` (ISO-8601 UTC),
``duration`` (int ms) and ``command`` (list of strings). Filtering works on
``duration`` and on a substring match against the rendered command string.
"""

from __future__ import annotations

import threading
import time
import queue
from datetime import datetime, timezone
from typing import List, Dict, Optional

try:
    import redis  # type: ignore
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "redis-py is required for SlowLogWidget. Install with 'pip install redis'."
    ) from e


class SlowLogWidget:
    """Non-blocking Redis slow-log monitor.

    Parameters
    ----------
    host: str
        Redis server hostname.
    port: int, optional
        Redis server port (default 6379).
    poll_interval: float, optional
        Seconds between successive ``SLOWLOG GET`` calls (default 2.0).
    max_entries: int, optional
        Maximum number of entries to request per poll – Redis defaults to 10.
        ``0`` means use the server default.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        poll_interval: float = 2.0,
        max_entries: int = 0,
    ) -> None:
        self.host = host
        self.port = port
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
        """Signal the thread to stop and wait for cleanup."""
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
        """Background loop – fetch, filter, enqueue, sleep."""
        while not self._stop_event.is_set():
            try:
                self._ensure_connection()
                raw = self._client.slowlog_get(self.max_entries)  # type: ignore[attr-defined]
                for rec in raw:
                    try:
                        eid, ts_sec, dur, cmd = rec
                    except Exception:
                        continue
                    if self._last_seen_id is not None and eid <= self._last_seen_id:
                        break
                    if self._min_duration is not None and dur < self._min_duration:
                        continue
                    cmd_str = " ".join(map(str, cmd))
                    if self._command_substr and self._command_substr not in cmd_str.lower():
                        continue
                    entry = {
                        "id": eid,
                        "timestamp": datetime.fromtimestamp(ts_sec, tz=timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        "duration": dur,
                        "command": list(map(str, cmd)),
                    }
                    self._msg_queue.put(entry)
                if raw:
                    self._last_seen_id = max(eid for eid, *_ in raw)
            except (redis.ConnectionError, redis.TimeoutError):  # pragma: no cover
                self._close_client()
                time.sleep(self.poll_interval)
                continue
            except Exception:  # pragma: no cover
                self._close_client()
                break
            time.sleep(self.poll_interval)
        self._close_client()

    def _ensure_connection(self) -> None:
        if self._client:
            return
        self._client = redis.Redis(host=self.host, port=self.port, socket_timeout=5)

    def _close_client(self) -> None:
        if self._client:
            try:
                self._client.close()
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
