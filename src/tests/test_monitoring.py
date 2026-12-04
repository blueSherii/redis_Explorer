"""Integration fixtures + smoke tests for the M7 monitoring widgets (t_99ed2160).

Unlike ``src/tests/test_monitoring_widgets.py`` — which drives the widgets
against an in-process scripted fake — this module exercises them against a
*real* isolated Redis: a temporary, per-test-session ``redis-server`` spawned
by the ``redis_test_server`` fixture (explicitly sanctioned by the task as "a
local ephemeral Redis test instance"). No production Redis, no external
network, and no new dependencies (fakeredis is not installed; if it ever is,
only the server *binary* is needed).

Fixture catalogue
-----------------
``redis_test_server``  session-scoped: spawns ``redis-server`` on a free
    localhost port with persistence disabled, waits for PING readiness, and
    guarantees the process is terminated (TERM then KILL) in teardown.
``redis_conn``         function-scoped client bound to that server, closed in
    teardown.
``publish_message``    publisher helper: ``n = publish_message(channel,
    payload)`` returns the delivery count from ``PUBLISH``.
``monitoring_widgets`` widget harness/factory: builds ``PubSubWidget`` /
    ``SlowLogWidget`` instances pre-wired to the test server with tight poll
    intervals, auto-stops every created widget in teardown, and asserts the
    worker threads actually died — deterministic cleanup between tests.

Cleanup contract enforced after *every* test: all harness widgets stopped,
subscriptions dropped, keyspace flushed (``FLUSHDB``), slow-log reset and
``slowlog-log-slower-than`` restored to the Redis default. No test is skipped,
renamed, or deselected; a missing server binary fails loudly with the probed
paths.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import socket
import subprocess
import sys
import time
from typing import Callable, List, Optional

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.visualization.pubsub_widget import PubSubWidget  # noqa: E402
from src.visualization.slowlog_widget import SlowLogWidget  # noqa: E402

# Redis default for ``slowlog-log-slower-than`` (microseconds), restored in
# teardown so slow-log spillover can never leak between tests.
_SLOWLOG_DEFAULT_THRESHOLD_US = 10_000

#: Generous upper bound for async effects to land on a healthy local server.
_WAIT_TIMEOUT_S = 5.0
_POLL_STEP_S = 0.02


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _wait_until(predicate: Callable[[], bool], *, timeout: float = _WAIT_TIMEOUT_S,
                what: str = "condition") -> None:
    """Poll *predicate* until true or fail with a clear message."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(_POLL_STEP_S)
    raise AssertionError(f"timed out after {timeout:.1f}s waiting for {what}")


def _find_redis_server_binary() -> str:
    """Locate a ``redis-server`` binary; fail loudly, never skip."""
    candidates = []
    env_bin = __import__("os").environ.get("REDIS_SERVER_BIN")
    if env_bin:
        candidates.append(env_bin)
    found = shutil.which("redis-server")
    if found:
        candidates.append(found)
    candidates += ["/opt/homebrew/bin/redis-server", "/usr/local/bin/redis-server"]
    for path in candidates:
        if path and pathlib.Path(path).is_file():
            return path
    raise RuntimeError(
        "redis-server binary not found — needed by the ephemeral test-instance "
        f"fixtures. Probed: {candidates!r}. Install redis-server or set "
        "REDIS_SERVER_BIN=/path/to/redis-server."
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def redis_test_server(tmp_path_factory):
    """Session-scoped ephemeral ``redis-server`` on a private localhost port.

    Yields ``{"host": str, "port": int}``. Teardown always terminates the
    server process and drains it, so no stray ``redis-server`` survives pytest.
    """
    binary = _find_redis_server_binary()
    workdir = tmp_path_factory.mktemp("redis-test-server")

    proc: Optional[subprocess.Popen] = None
    # A few retries in case of a port race between bind(0) and spawn.
    last_error = ""
    for attempt in range(3):
        port = _free_port()
        log_path = workdir / f"server-{attempt}.log"
        log_file = log_path.open("wb")
        proc = subprocess.Popen(
            [
                binary,
                "--port", str(port),
                "--bind", "127.0.0.1",
                "--save", "",           # no RDB snapshots…
                "--appendonly", "no",   # …and no AOF: fully in-memory
                "--daemonize", "no",
                "--logfile", "",
            ],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            cwd=str(workdir),
        )
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    last_error = (
                        f"redis-server exited early (rc={proc.returncode}); "
                        f"log:\n{log_path.read_text(errors='replace')}"
                    )
                    break
                try:
                    probe = redis.Redis(host="127.0.0.1", port=port,
                                        socket_connect_timeout=0.5)
                    if probe.ping():
                        probe.close()
                        log_file.close()  # server holds its own fds now
                        yield {"host": "127.0.0.1", "port": port}
                        return
                except (redis.ConnectionError, redis.TimeoutError, OSError):
                    pass
                time.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:  # pragma: no cover - safety net
                    proc.kill()
                    proc.wait(timeout=5)
            else:
                last_error = last_error or (
                    f"redis-server log:\n{log_path.read_text(errors='replace')}"
                )
            try:
                log_file.close()
            except OSError:  # pragma: no cover - already closed
                pass

    raise RuntimeError(
        f"could not start an ephemeral redis-server on a free port: {last_error}"
    )


@pytest.fixture
def redis_conn(redis_test_server):
    """Function-scoped ``redis.Redis`` client for the ephemeral test server."""
    client = redis.Redis(
        host=redis_test_server["host"],
        port=redis_test_server["port"],
        socket_timeout=5,
        socket_connect_timeout=2,
    )
    assert client.ping(), "fixture must connect to the ephemeral Redis"
    try:
        yield client
    finally:
        try:
            client.close()
        except Exception:  # pragma: no cover - close is best effort
            pass


@pytest.fixture
def publish_message(redis_test_server):
    """Publisher helper for monitoring messages.

    ``count = publish_message(channel, payload)`` sends *payload* (a str is
    sent as UTF-8; anything else is JSON-encoded) and returns the number of
    subscribers that received it, exactly like raw ``PUBLISH``.
    """
    client = redis.Redis(host=redis_test_server["host"], port=redis_test_server["port"])

    def publish(channel: str, payload) -> int:
        body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
        return int(client.publish(channel, body))

    try:
        yield publish
    finally:
        client.close()


class _WidgetHarness:
    """Factory + lifecycle owner for monitoring widgets under test.

    Every widget created through the harness is wired to the ephemeral test
    server with a tight poll interval and is guaranteed stopped (and its
    worker thread proven dead) when the test ends.
    """

    def __init__(self, host: str, port: int) -> None:
        self._client = redis.Redis(host=host, port=port)
        self._widgets: List[object] = []

    # -- factories ---------------------------------------------------------
    def pubsub_widget(self, channels=(), *, start: bool = True, **kwargs) -> PubSubWidget:
        """Create (and by default start) a PubSubWidget on the test server."""
        kwargs.setdefault("poll_interval", 0.05)
        widget = PubSubWidget(host=self._client.connection_pool.connection_kwargs["host"],
                              port=self._client.connection_pool.connection_kwargs["port"],
                              channels=list(channels), **kwargs)
        self._widgets.append(widget)
        if start:
            widget.start()
        return widget

    def slowlog_widget(self, *, start: bool = True, **kwargs) -> SlowLogWidget:
        """Create (and by default start) a SlowLogWidget on the test server."""
        kwargs.setdefault("poll_interval", 0.05)
        widget = SlowLogWidget(host=self._client.connection_pool.connection_kwargs["host"],
                               port=self._client.connection_pool.connection_kwargs["port"],
                               **kwargs)
        self._widgets.append(widget)
        if start:
            widget.start()
        return widget

    # -- synchronisation helpers -------------------------------------------
    def wait_until_subscribed(self, widget: PubSubWidget, *channels: str) -> None:
        """Block until *widget*'s live PubSub connection acked all channels.

        Eliminates the publish-before-subscribe race without sleeps-as-waits.
        """
        def subscribed() -> bool:
            pubsub = getattr(widget, "_pubsub", None)
            if pubsub is None:
                return False
            # redis-py renamed the live-subscription dict across releases
            # (``channels`` in 8.x, ``subscribed_channels`` in some builds).
            live_map = getattr(pubsub, "subscribed_channels", None)
            if live_map is None:
                live_map = getattr(pubsub, "channels", {})
            live = {
                ch.decode("utf-8") if isinstance(ch, bytes) else ch
                for ch in live_map
            }
            return set(channels) <= live

        _wait_until(subscribed, what=f"subscription ack for {channels!r}")

    def stop_all(self) -> None:
        """Stop every created widget and prove its worker thread exited."""
        threads = []
        for widget in self._widgets:
            thread = getattr(widget, "_thread", None)
            widget.stop()
            if thread is not None:
                threads.append(thread)
        alive = [t.name for t in threads if t.is_alive()]
        if alive:  # pragma: no cover - only on a real lifecycle bug
            raise AssertionError(f"widget threads still alive after stop(): {alive}")

    # -- teardown -----------------------------------------------------------
    def shutdown(self) -> None:
        """Deterministic widget cleanup: every worker thread proven dead."""
        self.stop_all()
        try:
            self._client.close()
        except Exception:  # pragma: no cover - close is best effort
            pass


@pytest.fixture
def monitoring_widgets(redis_test_server):
    """Widget harness fixture: ``harness.pubsub_widget(...)`` /
    ``harness.slowlog_widget(...)``; teardown stops every created widget."""
    harness = _WidgetHarness(redis_test_server["host"], redis_test_server["port"])
    try:
        yield harness
    finally:
        harness.shutdown()


@pytest.fixture(autouse=True)
def _clean_ephemeral_state(redis_test_server):
    """Autouse deterministic cleanup after *every* test in this module:
    keyspace flushed, slow log reset, ``slowlog-log-slower-than`` restored.
    Runs regardless of which fixtures a test used, so nothing leaks between
    tests on the shared session-scoped server."""
    yield
    client = redis.Redis(host=redis_test_server["host"],
                         port=redis_test_server["port"])
    try:
        client.flushdb()
        client.execute_command("SLOWLOG", "RESET")
        client.config_set("slowlog-log-slower-than",
                          _SLOWLOG_DEFAULT_THRESHOLD_US)
    except (redis.ConnectionError, redis.TimeoutError):  # pragma: no cover
        pass  # server teardown owns the rest; never mask test results
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Smoke tests (task contract: connect → publish minimal message → clean
# teardown)
# ---------------------------------------------------------------------------

def test_fixture_connects_and_server_is_isolated(redis_conn):
    """The connection fixture reaches the ephemeral Redis and starts empty."""
    assert redis_conn.ping() is True
    assert redis_conn.dbsize() == 0, "ephemeral instance must start empty"


def test_smoke_publish_minimal_message_through_widget(
    monitoring_widgets, publish_message
):
    """End-to-end smoke: connect, publish one minimal valid monitoring
    message, receive it through the real PubSubWidget, tear down cleanly."""
    payload = json.dumps({"type": "monitor", "level": "info"})

    widget = monitoring_widgets.pubsub_widget(["test:monitoring"])
    monitoring_widgets.wait_until_subscribed(widget, "test:monitoring")

    delivered = publish_message("test:monitoring", payload)
    assert delivered == 1, "exactly the harness subscriber should receive it"

    lines: List[str] = []

    def arrived() -> bool:
        lines.extend(widget.get_formatted_messages())
        return bool(lines)

    _wait_until(arrived, what="the published message to reach the widget")
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("[") and "] test:monitoring: " in line
    # The widget decodes bytes → str: payload must round-trip intact.
    assert json.loads(line.split("] ", 1)[1].split(": ", 1)[1]) == {
        "type": "monitor", "level": "info"
    }

    # Explicit clean teardown: stop() joins the worker, double-stop is safe,
    # and the server stays healthy afterwards.
    widget.stop()
    widget.stop()
    thread = widget._thread
    assert thread is None or not thread.is_alive()
    assert redis.Redis(host=widget.host, port=widget.port).ping()


def test_harness_stops_every_widget_it_created(monitoring_widgets):
    """stop_all() joins every created widget's thread and is idempotent."""
    pub = monitoring_widgets.pubsub_widget(["a", "b"])
    slow = monitoring_widgets.slowlog_widget()
    monitoring_widgets.wait_until_subscribed(pub, "a", "b")

    monitoring_widgets.stop_all()
    for widget in (pub, slow):
        thread = widget._thread
        assert thread is None or not thread.is_alive()
    monitoring_widgets.stop_all()  # idempotent


def test_publisher_without_subscribers_returns_zero(publish_message):
    """PUBLISH semantics: a message to an unwatched channel delivers to 0."""
    assert publish_message("test:nobody-listening", {"ping": True}) == 0


def test_state_left_behind_by_a_test(redis_conn, redis_test_server, publish_message):
    """Deliberately dirty the instance (keys + a pubsub channel) so the very
    next test in file order can prove the per-test cleanup actually ran."""
    redis_conn.mset({"monitoring:leak:1": "x", "monitoring:leak:2": "y"})
    assert redis_conn.dbsize() == 2
    sub_client = redis.Redis(host=redis_test_server["host"],
                             port=redis_test_server["port"])
    pubsub = sub_client.pubsub()
    pubsub.subscribe("test:stale-subscriber")
    time.sleep(0.1)  # let the SUBSCRIBE land server-side
    pubsub.close()
    sub_client.close()


def test_previous_test_state_was_cleaned_up(redis_conn):
    """Deterministic-cleanup proof: runs after test_state_left_behind_by_a_test."""
    assert redis_conn.dbsize() == 0, "keyspace must be flushed between tests"

    def no_stray_subscribers() -> bool:
        return b"test:stale-subscriber" not in redis_conn.pubsub_channels()

    _wait_until(no_stray_subscribers, what="stale subscription to drop")


def test_slowlog_widget_captures_real_slow_command(redis_conn, monitoring_widgets):
    """SlowLogWidget sees a genuine slow command produced against the server."""
    redis_conn.config_set("slowlog-log-slower-than", 500)  # µs threshold
    # Deterministic CPU-bound Lua busy loop: needs no DEBUG/SLEEP commands
    # and lands in SLOWLOG well above the 500 µs threshold. The marker string
    # identifies it inside the recorded EVAL argument.
    redis_conn.execute_command(
        "EVAL",
        "-- SLOWTESTMARKER\nlocal x = 0\n"
        "for i = 1, 2e7 do x = x + i end\nreturn x",
        "0",
    )

    widget = monitoring_widgets.slowlog_widget()
    entries: List[dict] = []

    def slow_seen() -> bool:
        entries.extend(
            e for e in widget.get_new_entries()
            if "SLOWTESTMARKER" in " ".join(e["command"])
        )
        return bool(entries)

    _wait_until(slow_seen, what="the marked EVAL command to surface in the slow log")
    entry = entries[0]
    assert isinstance(entry["duration"], int) and entry["duration"] >= 1
    assert entry["timestamp"].endswith("Z")
    assert widget.format_entry(entry).startswith(f"[{entry['timestamp']}] id=")
