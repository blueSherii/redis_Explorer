"""Redis Pub/Sub monitor widget.

Provides a non-blocking, reconnect-aware interface for subscribing to one or
more Redis channels and retrieving messages with timestamp and channel metadata.

Typical usage::

    from src.visualization.pubsub_widget import PubSubWidget
    widget = PubSubWidget(host='localhost', port=6379, channels=['news', 'alerts'])
    widget.start()
    # In the main loop periodically poll for new messages
    msgs = widget.get_new_messages()
    for m in msgs:
        print(f"[{m['timestamp']}] {m['channel']}: {m['data']}")
    # When shutting down
    widget.stop()

The implementation uses a background thread that runs the Redis ``PubSub`` client.
It automatically reconnects on connection loss, preserving subscriptions.
All public methods are thread-safe.
"""

import threading
import queue
from datetime import datetime, timezone
from typing import List, Dict, Iterable, Optional

try:
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry
except ImportError:  # pragma: no cover
    raise ImportError("redis-py is required for PubSubWidget. Install with 'pip install redis'.")


class PubSubWidget:
    """Non-blocking Pub/Sub listener.

    Parameters
    ----------
    host: str
        Redis server hostname.
    port: int, optional
        Redis server port (default 6379).
    channels: Iterable[str], optional
        Initial list of channels to subscribe to.
    reconnect_delay: float, optional
        Seconds to wait before attempting reconnection after a failure.
    poll_interval: float, optional
        Seconds between polls of the underlying PubSub connection. Bounds the
        shutdown latency of :meth:`stop` (default 0.2).
    db: int, optional
        Logical database to connect to (default 0). Channels are per-database.
    username: str, optional
        ACL username for AUTH (Redis 6+); ``None`` means no username.
    password: str, optional
        Password for AUTH. Held in memory only — never logged or serialised.
    """

    def __init__(self, host: str = "localhost", port: int = 6379,
                 channels: Optional[Iterable[str]] = None,
                 reconnect_delay: float = 2.0,
                 poll_interval: float = 0.2,
                 db: int = 0,
                 username: Optional[str] = None,
                 password: Optional[str] = None):
        self.host = host
        self.port = port
        self.db = db
        self.username = username
        self.password = password
        self._channels = set(channels or [])
        self._reconnect_delay = reconnect_delay
        self._poll_interval = poll_interval
        self._msg_queue: queue.Queue[Dict] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._client: Optional[redis.Redis] = None
        self._pubsub: Optional[redis.client.PubSub] = None

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def start(self) -> None:
        """Start the background listener thread.

        This method is idempotent – calling it multiple times has no effect
        after the first successful start.
        """
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="PubSubWidget", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Signal the listener to shut down and wait for the thread to exit.

        The listener re-checks the stop event every ``poll_interval`` seconds,
        so shutdown completes promptly (well within the 5-second join budget).
        """
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._close_client()

    def subscribe(self, *channels: str) -> None:
        """Add channels to the subscription list.

        If the listener is already running, the new channels are subscribed to
        immediately; otherwise they will be subscribed on the next start.
        """
        new = set(channels) - self._channels
        if not new:
            return
        self._channels.update(new)
        if self._pubsub:
            # ``subscribe`` is thread-safe on the PubSub object.
            self._pubsub.subscribe(*new)

    def unsubscribe(self, *channels: str) -> None:
        """Remove channels from the subscription list.

        Channels that are not currently subscribed are ignored.
        """
        to_remove = set(channels) & self._channels
        if not to_remove:
            return
        self._channels.difference_update(to_remove)
        if self._pubsub:
            self._pubsub.unsubscribe(*to_remove)

    def get_new_messages(self) -> List[Dict]:
        """Retrieve all messages that arrived since the last call.

        Returns
        -------
        List[Dict]
            Each dict contains ``timestamp`` (ISO-8601 string), ``channel`` and
            ``data`` (decoded UTF-8 string). The queue is emptied.
        """
        msgs: List[Dict] = []
        while True:
            try:
                msg = self._msg_queue.get_nowait()
                # Decode bytes payload to string for UI friendliness.
                if isinstance(msg.get("data"), (bytes, bytearray)):
                    msg["data"] = msg["data"].decode("utf-8", errors="replace")
                msgs.append(msg)
            except queue.Empty:
                break
        return msgs

    def format_message(self, msg: Dict) -> str:
        """Return a human-readable representation of a message.

        Example: "[2023-01-01T12:00:00Z] news: Hello world"
        """
        timestamp = msg.get("timestamp", "")
        channel = msg.get("channel", "")
        data = msg.get("data", "")
        return f"[{timestamp}] {channel}: {data}"

    def get_formatted_messages(self) -> List[str]:
        """Convenience wrapper returning formatted message strings.

        Internally calls :meth:`get_new_messages` and formats each entry.
        """
        return [self.format_message(m) for m in self.get_new_messages()]

    # ---------------------------------------------------------------------
    # Internal helpers
    # ---------------------------------------------------------------------
    def _run(self) -> None:
        """Background thread main loop.

        Handles (re)connection, subscription, and message forwarding.
        """
        while not self._stop_event.is_set():
            try:
                self._ensure_connection()
                # ``get_message`` with a short timeout instead of ``listen()``:
                # a blocking ``listen()`` read parks the thread for up to
                # ``socket_timeout`` seconds, so ``stop()`` could not join it.
                # Bounded polling re-checks the stop event every interval.
                while not self._stop_event.is_set():
                    item = self._pubsub.get_message(timeout=self._poll_interval)
                    if item is None:
                        continue
                    if item.get('type') != 'message':
                        # Subscription confirmations etc. are ignored.
                        continue
                    self._enqueue_message(item['channel'].decode('utf-8'),
                                          item['data'])
            except (redis.ConnectionError, redis.TimeoutError):
                # Connection lost – clean up and wait before retrying. The
                # stop event makes the backoff sleep interruptible, so stop()
                # is never delayed by reconnect handling.
                self._close_client()
                self._stop_event.wait(self._reconnect_delay)
                continue
            except Exception:  # pragma: no cover – unexpected errors
                # Unexpected error – break the loop to avoid busy-spinning.
                self._close_client()
                break
        # Graceful shutdown: ensure client is closed.
        self._close_client()

    def _ensure_connection(self) -> None:
        """Create ``redis.Redis`` and ``PubSub`` objects if missing.

        Subscribes to the current channel set.
        """
        if self._client and self._pubsub:
            return
        # Short connect timeout + no built-in retry: this widget owns its own
        # reconnect/backoff loop, and redis-py's internal connection retries
        # (default ~3 attempts, ~6s here) are the one thing stop() cannot
        # preempt from inside subscribe().
        self._client = redis.Redis(host=self.host, port=self.port,
                                   db=self.db, username=self.username,
                                   password=self.password,
                                   socket_timeout=5, socket_connect_timeout=2,
                                   retry=Retry(NoBackoff(), 0))
        self._pubsub = self._client.pubsub()
        if self._channels:
            self._pubsub.subscribe(*self._channels)

    def _close_client(self) -> None:
        if self._pubsub:
            try:
                self._pubsub.close()
            except Exception:
                pass
            self._pubsub = None
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _enqueue_message(self, channel: str, data: bytes) -> None:
        msg = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "channel": channel,
            "data": data,
        }
        # Use ``put`` with ``False`` timeout – the queue is unbounded for this
        # lightweight widget.
        self._msg_queue.put(msg)

    # ---------------------------------------------------------------------
    # Convenience dunder methods
    # ---------------------------------------------------------------------
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        # Do not suppress exceptions
        return False

    def __repr__(self) -> str:  # pragma: no cover
        return (f"PubSubWidget(host={self.host!r}, port={self.port}, "
                f"channels={sorted(self._channels)!r})")
