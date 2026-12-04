"""Integration fixtures + live tests for the M7 monitoring widgets.

Fixtures from t_99ed2160; extended by t_2fb38ccc with the MANIFEST §§1-4 /
``MANIFEST_CONTRACTS_M7.md`` update matrix: per-widget happy-path,
missing/optional-field, malformed-record and empty-payload tests publishing
realistic messages against the live ephemeral server, plus the dashboard
integration lane (buffers, filters, error capture).

(Original module docstring, t_99ed2160:)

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
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.visualization.dashboard import DashboardController  # noqa: E402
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


def _subscription_acked(widget: PubSubWidget, channels) -> bool:
    """True once *widget*'s live PubSub connection acked all *channels*."""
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


def _assert_iso_z(ts: str) -> None:
    """Contract shape check: ISO-8601 UTC string ending in ``Z``, ~now."""
    assert ts.endswith("Z")
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    assert dt.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - dt).total_seconds()) < 300


def _drain_until(drain: Callable[[], List[dict]],
                 predicate: Callable[[List[dict]], bool],
                 what: str, *, timeout: float = _WAIT_TIMEOUT_S) -> List[dict]:
    """Repeatedly *drain* a widget queue until *predicate* holds; return batch."""
    received: List[dict] = []

    def step() -> bool:
        received.extend(drain())
        return bool(predicate(received))

    _wait_until(step, timeout=timeout, what=what)
    return received


def _run_marked_slow_command(conn, marker: str) -> None:
    """Deterministic CPU-bound Lua busy loop recorded in SLOWLOG.

    Needs no DEBUG/SLEEP commands and lands well above a 500 µs threshold;
    the marker string identifies it inside the recorded EVAL argument.
    """
    conn.execute_command(
        "EVAL",
        f"-- {marker}\nlocal x = 0\nfor i = 1, 2e7 do x = x + i end\nreturn x",
        "0",
    )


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
        _wait_until(lambda: _subscription_acked(widget, channels),
                    what=f"subscription ack for {channels!r}")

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


# ===========================================================================
# MANIFEST §1 — Pub/Sub widget: live update contract
# (schema, rendered line, ignored packet types, empty/malformed payloads,
#  missing-field rendering, dynamic subscription changes)
# ===========================================================================

_MSG_SCHEMA_KEYS = {"timestamp", "channel", "data"}
_FORMATTED_MSG_RE = re.compile(r"^\[\d{4}-\d\d-\d\dT[\d:.]+Z\] \S+: .*$")


def test_pubsub_happy_path_multi_channel(monitoring_widgets, publish_message):
    """§1 happy path: realistic JSON payloads on two channels arrive with the
    full queue schema and render as ``[timestamp] channel: data`` lines."""
    widget = monitoring_widgets.pubsub_widget(["m7:alerts", "m7:metrics"])
    monitoring_widgets.wait_until_subscribed(widget, "m7:alerts", "m7:metrics")

    assert publish_message("m7:alerts", {"alert": "memory", "used_pct": 91}) == 1
    assert publish_message("m7:metrics", '{"qps": 123.4}') == 1

    msgs = _drain_until(widget.get_new_messages, lambda r: len(r) >= 2,
                        "both channel messages to arrive")
    by_channel = {m["channel"]: m for m in msgs}
    assert set(by_channel) == {"m7:alerts", "m7:metrics"}
    for m in msgs:
        assert set(m) == _MSG_SCHEMA_KEYS, "queue entry matches the M7 schema"
        assert isinstance(m["data"], str), "bytes payload decoded to str"
        _assert_iso_z(m["timestamp"])
    assert json.loads(by_channel["m7:alerts"]["data"]) == {
        "alert": "memory", "used_pct": 91
    }
    line = widget.format_message(by_channel["m7:metrics"])
    assert _FORMATTED_MSG_RE.match(line), line
    assert line.endswith("] m7:metrics: {\"qps\": 123.4}")


def test_pubsub_ignores_non_message_packets(monitoring_widgets, publish_message):
    """§1 malformed behaviour: subscribe-confirmations (``type != 'message'``)
    never enter the queue — one PUBLISH yields exactly one schema dict."""
    widget = monitoring_widgets.pubsub_widget(["m7:confirms"])
    monitoring_widgets.wait_until_subscribed(widget, "m7:confirms")

    # Whatever drained post-ack must already be message-shaped (or nothing).
    pre = widget.get_new_messages()
    assert all(set(m) == _MSG_SCHEMA_KEYS for m in pre)

    assert publish_message("m7:confirms", "hello") == 1
    received = _drain_until(widget.get_new_messages, lambda r: len(r) >= 1,
                            "the single published message")
    time.sleep(0.25)  # grace for any stray confirmation to surface, if buggy
    received.extend(widget.get_new_messages())
    assert len(received) == 1, f"expected exactly 1 queued msg, got {received!r}"
    assert set(received[0]) == _MSG_SCHEMA_KEYS
    assert "type" not in received[0], "raw pubsub packet types must not leak"


def test_pubsub_empty_payload(monitoring_widgets, publish_message):
    """§1 empty payload: an empty-string publish still updates the widget
    with a valid schema entry and renders as ``[ts] channel: ``."""
    widget = monitoring_widgets.pubsub_widget(["m7:empty"])
    monitoring_widgets.wait_until_subscribed(widget, "m7:empty")

    assert publish_message("m7:empty", "") == 1
    msgs = _drain_until(widget.get_new_messages, lambda r: bool(r),
                        "the empty-payload message")
    assert len(msgs) == 1
    msg = msgs[0]
    assert set(msg) == _MSG_SCHEMA_KEYS
    assert msg["data"] == ""
    assert msg["channel"] == "m7:empty"
    line = widget.format_message(msg)
    assert line.endswith("] m7:empty: ")
    assert line.startswith("[") and "None" not in line


def test_pubsub_malformed_non_utf8_payload(monitoring_widgets, publish_message):
    """§1 malformed payload: invalid UTF-8 bytes decode via ``errors='replace'``
    (no exception), and the widget keeps delivering afterwards."""
    widget = monitoring_widgets.pubsub_widget(["m7:binary"])
    monitoring_widgets.wait_until_subscribed(widget, "m7:binary")

    assert publish_message("m7:binary", b"json-intended-but-\xff\xfe-binary") == 1
    msgs = _drain_until(widget.get_new_messages, lambda r: bool(r),
                        "the binary payload message")
    data = msgs[0]["data"]
    assert isinstance(data, str)
    assert "\ufffd" in data, "undecodable bytes replaced per contract"
    assert data.startswith("json-intended-but-") and data.endswith("-binary")

    # Widget remains healthy: a follow-up valid message still arrives.
    assert publish_message("m7:binary", {"recover": True}) == 1
    follow = _drain_until(widget.get_new_messages, lambda r: bool(r),
                          "the recovery message")
    assert json.loads(follow[0]["data"]) == {"recover": True}


def test_pubsub_missing_fields_render_empty(monitoring_widgets):
    """§1 missing-field behaviour: ``format_message`` defaults absent keys to
    empty strings rather than raising."""
    widget = monitoring_widgets.pubsub_widget([], start=False)
    assert widget.format_message({}) == "[] : "
    assert widget.format_message({"channel": "news"}) == "[] news: "
    assert widget.format_message({"timestamp": "T", "data": "d"}) == "[T] : d"


def test_pubsub_dynamic_subscribe_unsubscribe_live(
    monitoring_widgets, publish_message, redis_conn
):
    """§1 dynamic subscriptions while running: newly subscribed channels
    deliver immediately; unsubscribed ones go silent server-side."""
    widget = monitoring_widgets.pubsub_widget(["m7:live-a"])
    monitoring_widgets.wait_until_subscribed(widget, "m7:live-a")

    widget.subscribe("m7:live-b")
    monitoring_widgets.wait_until_subscribed(widget, "m7:live-a", "m7:live-b")
    assert publish_message("m7:live-b", {"stage": "b1"}) == 1
    got_b = _drain_until(widget.get_new_messages,
                         lambda r: any(m["channel"] == "m7:live-b" for m in r),
                         "delivery on the dynamically subscribed channel")
    assert json.loads(got_b[0]["data"]) == {"stage": "b1"}

    widget.unsubscribe("m7:live-a")

    def a_gone() -> bool:
        return b"m7:live-a" not in redis_conn.pubsub_channels()

    _wait_until(a_gone, what="server-side unsubscribe of m7:live-a")
    assert publish_message("m7:live-a", {"stage": "after-unsub"}) == 0
    assert publish_message("m7:live-b", {"stage": "b2"}) == 1

    msgs = _drain_until(widget.get_new_messages, lambda r: bool(r),
                        "the b2 message")
    assert all(m["channel"] == "m7:live-b" for m in msgs)
    assert json.loads(msgs[0]["data"]) == {"stage": "b2"}


# ===========================================================================
# MANIFEST §§2-3 — Slow-log widget: entry schema, normalization of malformed
# records, empty log, and live filtering
# ===========================================================================

_ENTRY_SCHEMA_KEYS = {"id", "timestamp", "duration", "command"}
_FORMATTED_ENTRY_RE = re.compile(
    r"^\[\d{4}-\d\d-\d\dT[\d:.]+Z\] id=\d+ duration=\d+ms CMD: .*$")


def test_slowlog_happy_path_schema_format_dedup(redis_conn, monitoring_widgets):
    """§2 happy path: a real slow command yields a schema entry with ms
    duration and the exact rendered line; nothing is re-delivered."""
    redis_conn.config_set("slowlog-log-slower-than", 500)  # µs threshold
    _run_marked_slow_command(redis_conn, "SLOWMARK-HAPPY")

    widget = monitoring_widgets.slowlog_widget()
    entries = _drain_until(
        widget.get_new_entries,
        lambda r: any("SLOWMARK-HAPPY" in " ".join(e["command"]) for e in r),
        "the marked slow command to surface")
    entry = next(e for e in entries
                 if "SLOWMARK-HAPPY" in " ".join(e["command"]))
    assert set(entry) == _ENTRY_SCHEMA_KEYS
    assert isinstance(entry["id"], int)
    assert isinstance(entry["duration"], int) and entry["duration"] >= 1, \
        "µs → ms integer conversion"
    _assert_iso_z(entry["timestamp"])
    assert isinstance(entry["command"], list)
    assert all(isinstance(part, str) for part in entry["command"])
    assert _FORMATTED_ENTRY_RE.match(widget.format_entry(entry))

    # Dedup: ``_last_seen_id`` advanced — later polls must not re-deliver.
    time.sleep(0.3)  # several poll intervals at 0.05 s
    assert widget.get_new_entries() == []


def test_slowlog_empty_log_produces_no_updates(redis_conn, monitoring_widgets):
    """§2 empty payload: with a reset slow log the widget polls cleanly and
    surfaces no entries and no errors."""
    redis_conn.execute_command("SLOWLOG", "RESET")
    widget = monitoring_widgets.slowlog_widget()
    time.sleep(0.3)  # ~6 poll intervals
    assert widget.get_new_entries() == []
    assert widget.get_formatted_entries() == []
    thread = widget._thread
    assert thread is not None and thread.is_alive(), "loop survived empty log"


def test_slowlog_skips_malformed_records(monitoring_widgets):
    """§3 malformed records: dicts missing required fields, wrong-length
    sequences and junk values normalize to None (skipped per contract)."""
    widget = monitoring_widgets.slowlog_widget(start=False)
    ok = {"id": 1, "start_time": 1_700_000_000, "duration": 1234,
          "command": b"GET x"}
    assert widget._normalize_record(ok) is not None  # sanity: base shape works
    missing_duration = {k: v for k, v in ok.items() if k != "duration"}
    missing_start = {k: v for k, v in ok.items() if k != "start_time"}
    missing_id = {k: v for k, v in ok.items() if k != "id"}
    junk_id = dict(ok, id="not-an-int")
    for rec in ({}, missing_duration, missing_start, missing_id, junk_id,
                ["only", "two"], 42, None, "just-a-string"):
        assert widget._normalize_record(rec) is None, f"{rec!r} must be skipped"


def test_slowlog_normalizes_legacy_and_numeric_shapes(monitoring_widgets):
    """§3 record shapes: legacy 4-item sequences, capitalized legacy dicts and
    numeric-string fields all normalize to the canonical entry schema."""
    widget = monitoring_widgets.slowlog_widget(start=False)

    legacy_seq = widget._normalize_record(
        (7, 1_700_000_000, 15_234, (b"GET", b"k")))
    assert legacy_seq == {"id": 7, "timestamp": "2023-11-14T22:13:20Z",
                          "duration": 15, "command": ["GET", "k"]}

    modern_blob = widget._normalize_record(
        {"id": "9", "start_time": 1_700_000_000, "duration": "5500",
         "command": b"SET k v"})
    assert modern_blob == {"id": 9, "timestamp": "2023-11-14T22:13:20Z",
                           "duration": 6, "command": ["SET", "k", "v"]}

    legacy_dict = widget._normalize_record(
        {"Id": 3, "Timestamp": 1_700_000_000, "Duration": 2000,
         "Command": "GET x"})
    assert legacy_dict == {"id": 3, "timestamp": "2023-11-14T22:13:20Z",
                           "duration": 2, "command": ["GET", "x"]}

    # Missing/None command decodes to an empty list, not a crash.
    no_cmd = widget._normalize_record(
        {"id": 11, "start_time": 1_700_000_000, "duration": 1000})
    assert no_cmd is not None and no_cmd["command"] == []


def test_slowlog_command_contains_filter_live(redis_conn, monitoring_widgets):
    """§2 filters (live): ``command_contains`` is case-insensitive and
    silently drops non-matching slow-log entries on ingest."""
    redis_conn.config_set("slowlog-log-slower-than", 1)  # log everything
    _run_marked_slow_command(redis_conn, "SLOWFILTERA")
    _run_marked_slow_command(redis_conn, "SLOWFILTERB")

    widget = monitoring_widgets.slowlog_widget(start=False)
    widget.set_filter(command_contains="slowfilterb")  # lowercase on purpose
    widget.start()

    received = _drain_until(
        widget.get_new_entries,
        lambda r: any("SLOWFILTERB" in " ".join(e["command"]) for e in r),
        "the matching slow command")
    time.sleep(0.25)  # grace for A to leak in, if filtering were broken
    received.extend(widget.get_new_entries())
    assert all("SLOWFILTERA" not in " ".join(e["command"]) for e in received), \
        f"non-matching entry leaked: {received!r}"


def test_slowlog_min_duration_filter_drops_fast_entries(
    redis_conn, monitoring_widgets
):
    """§2 filters (live): a ``min_duration`` above the real entry duration
    keeps the widget silent for that entry."""
    redis_conn.config_set("slowlog-log-slower-than", 1)
    _run_marked_slow_command(redis_conn, "SLOWFILTERFAST")

    widget = monitoring_widgets.slowlog_widget(start=False)
    widget.set_filter(min_duration=10_000_000)  # 10 000 s — nothing qualifies
    widget.start()
    time.sleep(0.4)  # ~8 poll intervals over an already-populated slow log
    received = widget.get_new_entries()
    assert all("SLOWFILTERFAST" not in " ".join(e["command"])
               for e in received), f"filtered entry leaked: {received!r}"


# ===========================================================================
# MANIFEST §4 — Dashboard integration: shared buffers, live updates, filter
# passthrough and error capture ("no exception propagates to the UI")
# ===========================================================================

class _BrokenPubsub:
    def get_formatted_messages(self):
        raise RuntimeError("boom-pubsub")


class _BrokenSlowlog:
    def get_formatted_entries(self):
        raise RuntimeError("boom-slowlog")


class _QuietWidget:
    """Stands in for a healthy widget that currently has nothing queued."""

    def get_formatted_messages(self):
        return []

    def get_formatted_entries(self):
        return []


def test_dashboard_captures_widget_errors_without_raising():
    """§4 error contract: widget exceptions are captured into ``last_error``
    and never propagate; buffers stay untouched."""
    ctrl = DashboardController(
        pubsub=_BrokenPubsub(),   # type: ignore[arg-type]
        slowlog=_QuietWidget(),   # type: ignore[arg-type]
    )
    new_pub, new_slow = ctrl.refresh()
    assert (new_pub, new_slow) == ([], [])
    assert ctrl.last_error == "pubsub: boom-pubsub"
    assert list(ctrl.pubsub_lines) == [] and list(ctrl.slowlog_lines) == []

    ctrl2 = DashboardController(
        pubsub=_QuietWidget(),    # type: ignore[arg-type]
        slowlog=_BrokenSlowlog(),  # type: ignore[arg-type]
    )
    ctrl2.refresh()
    assert ctrl2.last_error == "slowlog: boom-slowlog"
    assert list(ctrl2.slowlog_lines) == []


def test_dashboard_live_updates_both_panes(
    redis_conn, redis_test_server, publish_message
):
    """§4 end-to-end: one controller drives both real widgets against the
    live server; publishing and a slow command update both buffers."""
    ctrl = DashboardController(host=redis_test_server["host"],
                               port=redis_test_server["port"],
                               channels=("m7:dash",), poll_interval=0.05)
    try:
        ctrl.start()
        assert ctrl.running is True
        _wait_until(lambda: _subscription_acked(ctrl.pubsub, ["m7:dash"]),
                    what="dashboard pub/sub subscription ack")

        payload = {"alert": "cpu", "pct": 93}
        assert publish_message("m7:dash", payload) == 1
        pub_lines: List[str] = []

        def got_pub() -> bool:
            new_pub, _ = ctrl.refresh()
            pub_lines.extend(new_pub)
            return bool(pub_lines)

        _wait_until(got_pub, what="dashboard pub/sub pane update")
        line = pub_lines[0]
        assert _FORMATTED_MSG_RE.match(line), line
        assert json.loads(line.split("] ", 1)[1].split(": ", 1)[1]) == payload

        redis_conn.config_set("slowlog-log-slower-than", 500)
        _run_marked_slow_command(redis_conn, "SLOWMARK-DASH")
        slow_lines: List[str] = []

        def got_slow() -> bool:
            _, new_slow = ctrl.refresh()
            slow_lines.extend(new_slow)
            return any("SLOWMARK-DASH" in ln for ln in slow_lines)

        _wait_until(got_slow, what="dashboard slow-log pane update")
        marked = next(ln for ln in slow_lines if "SLOWMARK-DASH" in ln)
        assert _FORMATTED_ENTRY_RE.match(marked), marked

        # Shared buffers the UI renders from mirror exactly what refresh saw.
        assert list(ctrl.pubsub_lines) == pub_lines
        assert "SLOWMARK-DASH" in " ".join(ctrl.slowlog_lines)
    finally:
        ctrl.stop()
    assert ctrl.running is False
    for widget in (ctrl.pubsub, ctrl.slowlog):
        thread = getattr(widget, "_thread", None)
        assert thread is None or not thread.is_alive()


def test_dashboard_filter_passthrough_live(
    redis_conn, redis_test_server
):
    """§4 filters: ``set_slowlog_filter`` forwards to the live widget — the
    dashboard buffer only ever receives matching slow-log lines."""
    ctrl = DashboardController(host=redis_test_server["host"],
                               port=redis_test_server["port"],
                               channels=(), poll_interval=0.05)
    try:
        ctrl.set_slowlog_filter(command_contains="slowmark-dashb")
        ctrl.start()

        redis_conn.config_set("slowlog-log-slower-than", 1)
        _run_marked_slow_command(redis_conn, "SLOWMARK-DASHA")
        _run_marked_slow_command(redis_conn, "SLOWMARK-DASHB")

        slow_lines: List[str] = []

        def got_b() -> bool:
            _, new_slow = ctrl.refresh()
            slow_lines.extend(new_slow)
            return any("SLOWMARK-DASHB" in ln for ln in slow_lines)

        _wait_until(got_b, what="the matching slow entry in the dashboard pane")
        time.sleep(0.25)
        _, late = ctrl.refresh()
        slow_lines.extend(late)
        assert any("SLOWMARK-DASHB" in ln for ln in slow_lines)
        assert all("SLOWMARK-DASHA" not in ln for ln in slow_lines), \
            f"non-matching entry reached the dashboard: {slow_lines!r}"
    finally:
        ctrl.stop()
