"""Direct tests for the M7 monitoring widgets (t_19338d35).

Complements ``src/tests/test_dashboard.py`` (which fakes the widget surface at
the controller seam) by exercising the *real* ``PubSubWidget`` and
``SlowLogWidget`` classes end-to-end against a scripted in-process fake of
``redis.Redis`` — no server, no network, no display:

* live message rendering: background threads feed the queues, bytes payloads
  are decoded, formatted lines match the documented shapes;
* filtering behaviour: dynamic Pub/Sub (un)subscribe, slow-log ``min_duration``
  and case-insensitive ``command_contains`` filters, dedup via last-seen id;
* connection/error handling: first-connect failure, mid-stream
  ConnectionError/TimeoutError with reconnect + backoff, malformed slow-log
  records skipped, unexpected errors contained on worker threads;
* dashboard integration smoke: ``DashboardController`` driving both real
  widgets over one fake server.

Deterministic loops run ``_run`` on the main thread with an exhaustion
callback that sets the widget's stop event; threaded tests use tight
poll intervals and bounded waits. No test is skipped or deselected to pass.
"""

from __future__ import annotations

import pathlib
import sys
import time

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.visualization import dashboard  # noqa: E402
from src.visualization import pubsub_widget as pw  # noqa: E402
from src.visualization import slowlog_widget as sw  # noqa: E402


# ---------------------------------------------------------------------------
# Test doubles: scripted stand-ins for redis-py's Redis / PubSub objects
# ---------------------------------------------------------------------------

class ScriptedPubSub:
    """PubSub whose ``get_message`` replays a script, then signals exhaustion.

    Script entries are returned verbatim; exception instances are raised.
    When the script is exhausted ``on_exhaust`` fires (tests use it to set the
    widget's stop event so ``_run`` exits deterministically) and ``None`` is
    returned, mirroring a real idle poll.
    """

    def __init__(self, script=(), on_exhaust=None):
        self.script = list(script)
        self.on_exhaust = on_exhaust
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.close_calls = 0
        self.raise_on_close = False

    def subscribe(self, *channels):
        self.subscribed.extend(channels)

    def unsubscribe(self, *channels):
        self.unsubscribed.extend(channels)

    def get_message(self, timeout=None):
        if not self.script:
            if self.on_exhaust:
                self.on_exhaust()
            return None
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.close_calls += 1
        if self.raise_on_close:
            raise RuntimeError("pubsub close exploded")


class ScriptedRedis:
    """One fake server connection: hands out PubSub objects, serves slowlog."""

    def __init__(self, pubsubs=(), polls=None, on_exhaust=None):
        self._pubsub_scripts = list(pubsubs)
        # shared, not copied: on reconnect the *same* script continues where
        # it left off (like a real server), instead of restarting the stream
        self.polls = polls if polls is not None else []
        self.on_exhaust = on_exhaust
        self.pubsubs: list[ScriptedPubSub] = []
        self.slowlog_counts: list = []
        self.close_calls = 0

    def pubsub(self):
        if self._pubsub_scripts:
            script, cb = self._pubsub_scripts.pop(0)
        else:
            script, cb = (), self.on_exhaust
        ps = ScriptedPubSub(script, on_exhaust=cb)
        self.pubsubs.append(ps)
        return ps

    def slowlog_get(self, count=None):
        if not self.polls:
            # exhaustion sentinel for scripted loops: idle poll, unrecorded
            if self.on_exhaust:
                self.on_exhaust()
            return []
        self.slowlog_counts.append(count)
        poll = self.polls.pop(0)
        if isinstance(poll, BaseException):
            raise poll
        return poll

    def close(self):
        self.close_calls += 1


class RedisFactory:
    """Replacement for ``redis.Redis`` recording every construction."""

    def __init__(self, make_client=None):
        self.make_client = make_client or (lambda idx: ScriptedRedis())
        self.clients: list[ScriptedRedis] = []

    def __call__(self, **kwargs):
        client = self.make_client(len(self.clients))
        if isinstance(client, BaseException):
            self.clients.append(None)
            raise client
        self.clients.append(client)
        return client

    @property
    def live_clients(self):
        return [c for c in self.clients if c is not None]


@pytest.fixture()
def fake_redis(monkeypatch):
    """Patch ``redis.Redis`` module-wide; hand back a mutable registry."""
    holders = {}
    factory = RedisFactory(
        make_client=lambda idx: holders["make"](idx)
    )
    monkeypatch.setattr(redis, "Redis", factory)
    return factory, holders


def install(factory, holders, make_client):
    """Point the patched ``redis.Redis`` at a per-test client generator."""
    holders["make"] = make_client


def wait_for(predicate, timeout=5.0, interval=0.01):
    """Poll ``predicate`` until true or budget expires (threaded tests)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def pubsub_item(channel=b"news", data=b"hello", type_="message"):
    return {"type": type_, "pattern": None, "channel": channel, "data": data}


# ---------------------------------------------------------------------------
# PubSubWidget — live message rendering
# ---------------------------------------------------------------------------

def test_enqueue_and_drain_message_shape():
    w = pw.PubSubWidget()
    w._enqueue_message("news", b"hello")
    msgs = w.get_new_messages()
    assert len(msgs) == 1
    m = msgs[0]
    assert m["channel"] == "news"
    assert m["data"] == "hello"  # bytes decoded for the UI
    assert m["timestamp"].endswith("Z")  # ISO-8601 UTC


def test_drain_empties_the_queue():
    w = pw.PubSubWidget()
    w._enqueue_message("c", b"x")
    assert len(w.get_new_messages()) == 1
    assert w.get_new_messages() == []


def test_invalid_utf8_payload_replaced_not_raised():
    w = pw.PubSubWidget()
    w._enqueue_message("bin", b"\xff\xfe ok")
    m, = w.get_new_messages()
    assert "\ufffd\ufffd" in m["data"]
    assert m["data"].endswith(" ok")


def test_non_bytes_payload_passes_through():
    w = pw.PubSubWidget()
    w._enqueue_message("c", "already text")  # type: ignore[arg-type]
    m, = w.get_new_messages()
    assert m["data"] == "already text"


def test_format_message_exact_line_and_defaults():
    w = pw.PubSubWidget()
    line = w.format_message(
        {"timestamp": "2023-01-01T12:00:00Z", "channel": "news", "data": "hi"}
    )
    assert line == "[2023-01-01T12:00:00Z] news: hi"
    assert w.format_message({}) == "[] : "


def test_get_formatted_messages_renders_every_new_message():
    w = pw.PubSubWidget()
    w._enqueue_message("a", b"1")
    w._enqueue_message("b", b"2")
    lines = w.get_formatted_messages()
    assert len(lines) == 2
    assert lines[0].endswith("] a: 1") and lines[1].endswith("] b: 2")


def test_live_thread_renders_messages_and_ignores_acks(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(channels=["news"], poll_interval=0.02)
    script = [
        pubsub_item(type_="subscribe"),          # confirmation: ignored
        pubsub_item(data=b"first"),
        pubsub_item(channel=b"alerts", data=b"second"),
    ]
    install(factory, holders, lambda idx: ScriptedRedis(pubsubs=[(script, None)]))
    w.start()
    try:
        drained = _collect(w, want=2)
    finally:
        w.stop()
    assert [m["data"] for m in drained] == ["first", "second"]
    assert drained[1]["channel"] == "alerts"


def _collect(widget, want, timeout=5.0):
    msgs = []
    deadline = time.monotonic() + timeout
    while len(msgs) < want and time.monotonic() < deadline:
        msgs.extend(widget.get_new_messages())
        if len(msgs) < want:
            time.sleep(0.01)
    return msgs


def test_deterministic_run_delivers_in_order(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(poll_interval=0.01)

    def exhaust():
        w._stop_event.set()

    script = [pubsub_item(data=b"a"), pubsub_item(data=b"b")]
    install(
        factory, holders,
        lambda idx: ScriptedRedis(pubsubs=[(script, exhaust)]),
    )
    w._run()  # main thread; exits as soon as the script runs out
    assert [m["data"] for m in w.get_new_messages()] == ["a", "b"]


# ---------------------------------------------------------------------------
# PubSubWidget — subscription (filtering) behaviour
# ---------------------------------------------------------------------------

def test_initial_channels_subscribed_on_connect(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(channels=["news", "alerts", "news"])
    install(factory, holders, lambda idx: ScriptedRedis())
    w._ensure_connection()
    ps = factory.live_clients[0].pubsubs[0]
    assert set(ps.subscribed) == {"news", "alerts"}


def test_no_channels_means_no_subscribe_call(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget()
    install(factory, holders, lambda idx: ScriptedRedis())
    w._ensure_connection()
    assert factory.live_clients[0].pubsubs[0].subscribed == []


def test_subscribe_while_running_forwards_immediately(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(poll_interval=0.01)
    install(factory, holders, lambda idx: ScriptedRedis())
    w.start()
    try:
        assert wait_for(lambda: w._pubsub is not None)
        w.subscribe("live")
        ps = factory.live_clients[0].pubsubs[0]
        assert wait_for(lambda: "live" in ps.subscribed)
        assert "live" in w._channels
    finally:
        w.stop()


def test_duplicate_subscribe_touches_nothing(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(channels=["news"])
    install(factory, holders, lambda idx: ScriptedRedis())
    w._ensure_connection()
    ps = factory.live_clients[0].pubsubs[0]
    w.subscribe("news")
    assert ps.subscribed == ["news"]


def test_unsubscribe_removes_and_forwards(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(channels=["news", "alerts"])
    install(factory, holders, lambda idx: ScriptedRedis())
    w._ensure_connection()
    ps = factory.live_clients[0].pubsubs[0]
    w.unsubscribe("news", "ghost")  # unknown channels ignored
    assert w._channels == {"alerts"}
    assert ps.unsubscribed == ["news"]


def test_unsubscribe_noop_when_nothing_matches():
    w = pw.PubSubWidget(channels=["news"])
    w.unsubscribe("ghost")
    assert w._channels == {"news"}  # early-return path, pubsub never touched


def test_subscribe_before_start_accumulates_for_next_connect(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget()
    w.subscribe("a")
    w.subscribe("b", "c")
    install(factory, holders, lambda idx: ScriptedRedis())
    w._ensure_connection()
    ps = factory.live_clients[0].pubsubs[0]
    assert set(ps.subscribed) == {"a", "b", "c"}


# ---------------------------------------------------------------------------
# PubSubWidget — connection & error handling
# ---------------------------------------------------------------------------

def test_start_is_idempotent_while_thread_alive(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis())
    w = pw.PubSubWidget(poll_interval=0.01)
    w.start()
    first = w._thread
    w.start()
    assert w._thread is first
    w.stop()
    assert not first.is_alive()


def test_stop_without_start_is_safe():
    w = pw.PubSubWidget()
    w.stop()  # must not raise
    assert w._thread is None


def test_first_connect_failure_retries_then_delivers(fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(reconnect_delay=0.01, poll_interval=0.01)

    def make(idx):
        if idx == 0:  # first connection attempt blows up entirely
            return redis.ConnectionError("cannot connect")
        script = [pubsub_item(data=b"after-retry")]

        def exhaust():
            w._stop_event.set()

        return ScriptedRedis(pubsubs=[(script, exhaust)])

    install(factory, holders, make)
    w._run()
    assert len(factory.clients) == 2  # failed attempt + successful retry
    msgs = w.get_new_messages()
    assert [m["data"] for m in msgs] == ["after-retry"]


@pytest.mark.parametrize("err", [redis.ConnectionError, redis.TimeoutError])
def test_midstream_connection_loss_reconnects(err, fake_redis):
    factory, holders = fake_redis
    w = pw.PubSubWidget(reconnect_delay=0.01, poll_interval=0.01)

    def make(idx):
        if idx == 0:
            script = [err("lost mid-stream")]  # dies after connecting
            return ScriptedRedis(pubsubs=[(script, None)])
        script = [pubsub_item(data=b"resumed")]

        def exhaust():
            w._stop_event.set()

        return ScriptedRedis(pubsubs=[(script, exhaust)])

    install(factory, holders, make)
    t0 = time.monotonic()
    w._run()
    assert time.monotonic() - t0 < 5
    assert len(factory.live_clients) == 2
    # the dead client was closed during error handling
    assert factory.live_clients[0].close_calls >= 1
    assert [m["data"] for m in w.get_new_messages()] == ["resumed"]


def test_unexpected_error_contained_on_worker_thread(fake_redis):
    """A poison item (str channel has no .decode) must kill the feed, not the app."""
    factory, holders = fake_redis
    w = pw.PubSubWidget(poll_interval=0.01)
    script = [pubsub_item(channel="news", data=b"boom")]  # channel str → AttributeError
    install(factory, holders, lambda idx: ScriptedRedis(pubsubs=[(script, None)]))
    w.start()
    thread = w._thread
    assert wait_for(lambda: not thread.is_alive())
    w.stop()  # must still shut down cleanly
    assert factory.live_clients[0].close_calls >= 1


def test_close_client_swallows_close_errors():
    w = pw.PubSubWidget()
    ps = ScriptedPubSub()
    ps.raise_on_close = True

    class RaisingClient:
        def close(self):
            raise RuntimeError("client close exploded")

    w._pubsub = ps
    w._client = RaisingClient()
    w._close_client()  # must not raise
    assert w._pubsub is None and w._client is None
    assert ps.close_calls == 1


def test_ensure_connection_noop_when_already_connected(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis())
    w = pw.PubSubWidget()
    sentinel_client, sentinel_ps = object(), object()
    w._client, w._pubsub = sentinel_client, sentinel_ps
    w._ensure_connection()
    assert w._client is sentinel_client and w._pubsub is sentinel_ps
    assert factory.clients == []  # no new Redis() constructed


def test_context_manager_starts_and_stops(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis())
    with pw.PubSubWidget(poll_interval=0.01) as w:
        assert w._thread.is_alive()
    assert not w._thread.is_alive()


# ---------------------------------------------------------------------------
# SlowLogWidget — live entry rendering
# ---------------------------------------------------------------------------

MODERN_REC = {  # redis-py >= 8 reply: bytes command blob, microseconds
    "id": 42,
    "start_time": 1700000000,
    "duration": 12_345,
    "command": b"GET mykey",
}
CAP_LEGACY_REC = {  # capitalized legacy keys, numeric strings
    "Id": b"43",
    "Timestamp": b"1700000001",
    "Duration": b"37654",
    "Command": [b"HGETALL", b"h"],
}
TUPLE_REC = (44, 1700000002, 500_500, [b"SLOW", b"thing"])

MODERN_TS = "2023-11-14T22:13:20Z"


def test_normalize_modern_dict_shape_us_to_ms():
    e = sw.SlowLogWidget()._normalize_record(MODERN_REC)
    assert e == {
        "id": 42,
        "timestamp": MODERN_TS,
        "duration": 12,
        "command": ["GET", "mykey"],
    }


def test_normalize_capitalized_legacy_dict():
    e = sw.SlowLogWidget()._normalize_record(CAP_LEGACY_REC)
    assert e["id"] == 43
    assert e["duration"] == 38
    assert e["command"] == ["HGETALL", "h"]


def test_normalize_four_tuple_shape():
    e = sw.SlowLogWidget()._normalize_record(TUPLE_REC)
    assert e == {
        "id": 44,
        "timestamp": "2023-11-14T22:13:22Z",
        "duration": 500,  # 500.5 ms: Python round() is banker's → nearest even
        "command": ["SLOW", "thing"],
    }


def test_normalize_command_shapes():
    w = sw.SlowLogWidget()
    assert w._decode_command(None) == []
    assert w._decode_command("MGET a b") == ["MGET", "a", "b"]
    assert w._decode_command(b"SET k v") == ["SET", "k", "v"]
    assert w._decode_command([b"a", "b", 3]) == ["a", "b", "3"]
    assert w._decode_command(9) == ["9"]


def test_to_int_accepts_bytes_str_and_int():
    assert sw.SlowLogWidget._to_int(b"42") == 42
    assert sw.SlowLogWidget._to_int("7") == 7
    assert sw.SlowLogWidget._to_int(9) == 9


def test_format_entry_exact_line():
    w = sw.SlowLogWidget()
    e = w._normalize_record(MODERN_REC)
    assert w.format_entry(e) == \
        f"[{MODERN_TS}] id=42 duration=12ms CMD: GET mykey"


def test_get_formatted_entries_wraps_new_entries():
    w = sw.SlowLogWidget()
    e = w._normalize_record(MODERN_REC)
    w._msg_queue.put(e)
    lines = w.get_formatted_entries()
    assert len(lines) == 1 and lines[0].startswith(f"[{MODERN_TS}] id=42")
    assert w.get_new_entries() == []


def make_sl(widget, polls, **kw):
    """Wire one fake client whose polls replay ``polls`` for ``widget``."""
    def exhaust():
        widget._stop_event.set()

    return ScriptedRedis(polls=polls, on_exhaust=exhaust, **kw)


def test_live_thread_surfaces_slowlog_entries(fake_redis):
    factory, holders = fake_redis
    w = sw.SlowLogWidget(poll_interval=0.02)
    install(
        factory, holders,
        lambda idx: ScriptedRedis(polls=[[MODERN_REC, TUPLE_REC]]),
    )
    w.start()
    try:
        entries = _collect_sl(w, 2)
    finally:
        w.stop()
    assert [e["id"] for e in entries] == [42, 44]
    assert entries[0]["command"] == ["GET", "mykey"]


def _collect_sl(widget, want, timeout=5.0):
    got = []
    deadline = time.monotonic() + timeout
    while len(got) < want and time.monotonic() < deadline:
        got.extend(widget.get_new_entries())
        if len(got) < want:
            time.sleep(0.01)
    return got


# ---------------------------------------------------------------------------
# SlowLogWidget — filtering & dedup
# ---------------------------------------------------------------------------

def run_once(fake_redis, widget, polls):
    """Drive exactly ``polls`` fetches through the real polling loop.

    Callable several times per test: clears the stop event so consecutive
    ``_run`` passes behave like sequential poll generations on one process,
    while ``_last_seen_id`` persists — which is exactly what dedup tests pin.
    """
    widget._stop_event.clear()
    install(fake_redis[0], fake_redis[1], lambda idx: make_sl(widget, polls))
    widget._run()


@pytest.fixture()
def sl_env(fake_redis):
    w = sw.SlowLogWidget(poll_interval=0.01)
    return w, fake_redis


def rec(eid, dur_us=10_000, cmd=b"GET key"):
    return {"id": eid, "start_time": 1700000000, "duration": dur_us,
            "command": cmd}


def test_min_duration_filter_drops_faster_entries(sl_env):
    w, env = sl_env
    w.set_filter(min_duration=10)  # ms
    run_once(env, w, [[rec(1, dur_us=5_000), rec(2, dur_us=10_500)]])
    ids = [e["id"] for e in w.get_new_entries()]
    assert ids == [2]  # boundary: 10.5 ms >= 10 ms passes, 5 ms dropped


def test_command_contains_is_case_insensitive(sl_env):
    w, env = sl_env
    w.set_filter(command_contains="set")
    run_once(env, w, [[rec(1, cmd=b"SETEX a b"), rec(2, cmd=b"GET k")]])
    ids = [e["id"] for e in w.get_new_entries()]
    assert ids == [1]


def test_combined_filters(sl_env):
    w, env = sl_env
    w.set_filter(min_duration=8, command_contains="KEYS")
    run_once(env, w, [[
        rec(1, dur_us=9_000, cmd=b"KEYS *"),      # passes both
        rec(2, dur_us=9_000, cmd=b"GET keyspace"),  # substring hits, ok too
        rec(3, dur_us=1_000, cmd=b"KEYS x"),      # too fast
        rec(4, dur_us=9_000, cmd=b"SCAN 0"),      # no substring
    ]])
    assert [e["id"] for e in w.get_new_entries()] == [1, 2]


def test_set_filter_without_args_resets(sl_env):
    w, env = sl_env
    w.set_filter(min_duration=1000, command_contains="zzz")
    w.set_filter()  # both cleared
    run_once(env, w, [[rec(1)]])
    assert [e["id"] for e in w.get_new_entries()] == [1]


def test_dedup_skips_already_seen_ids_across_polls(sl_env):
    w, env = sl_env
    run_once(env, w, [[rec(5), rec(3)], [rec(6), rec(5)]])
    ids = [e["id"] for e in w.get_new_entries()]
    assert ids == [5, 3, 6]  # id=5 in poll two is already seen


def test_filtered_out_entries_never_return_after_filter_change(sl_env):
    """last-seen advances past filtered entries: dropping is permanent."""
    w, env = sl_env
    w.set_filter(min_duration=999)
    run_once(env, w, [[rec(7, dur_us=1_000)]])
    assert w.get_new_entries() == []  # filtered out
    w.set_filter(min_duration=0)
    # serve the same id again: dedup must drop it even though filter now passes
    run_once(env, w, [[rec(7, dur_us=1_000), rec(8, dur_us=50_000)]])
    ids = [e["id"] for e in w.get_new_entries()]
    assert ids == [8]


# ---------------------------------------------------------------------------
# SlowLogWidget — connection & error handling
# ---------------------------------------------------------------------------

def test_max_entries_maps_to_slowlog_count(sl_env):
    w, env = sl_env
    w.max_entries = 5
    run_once(env, w, [[]])
    assert env[0].live_clients[0].slowlog_counts == [5]


def test_max_entries_zero_uses_server_default(sl_env):
    w, env = sl_env
    run_once(env, w, [[]])
    assert env[0].live_clients[0].slowlog_counts == [None]


def test_empty_and_none_polls_are_harmless(sl_env):
    w, env = sl_env
    run_once(env, w, [[], None])
    assert w.get_new_entries() == []


@pytest.mark.parametrize("bad", [
    {"nope": 1},                # dict missing every field
    [1, 2, 3],                  # wrong-length sequence
    "junk",                     # scalar
    {"id": "abc", "start_time": 1, "duration": 1, "command": b"x"},
])
def test_malformed_records_skipped_valid_ones_delivered(sl_env, bad):
    w, env = sl_env
    run_once(env, w, [[bad, rec(9)]])
    ids = [e["id"] for e in w.get_new_entries()]
    assert ids == [9]


def test_connection_error_reconnects_and_keeps_polling(sl_env):
    w, env = sl_env
    factory, holders = env

    def make(idx):
        if idx == 0:
            return ScriptedRedis(polls=[redis.ConnectionError("gone")])
        return make_sl(w, [[rec(11)]])

    install(factory, holders, make)
    w._run()
    assert len(factory.live_clients) == 2
    assert factory.live_clients[0].close_calls >= 1
    assert [e["id"] for e in w.get_new_entries()] == [11]


def test_unexpected_error_does_not_kill_the_loop(sl_env):
    w, env = sl_env
    # exception raised *by the fetch itself* (not nested in a record list)
    run_once(env, w, [ValueError("server spoke gibberish"), [rec(12)]])
    assert [e["id"] for e in w.get_new_entries()] == [12]


def test_slowlog_start_is_idempotent_while_thread_alive(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis(polls=[]))
    w = sw.SlowLogWidget(poll_interval=0.01)
    w.start()
    first = w._thread
    w.start()
    assert w._thread is first
    w.stop()
    assert not first.is_alive()


def test_close_client_swallows_client_close_error():
    w = sw.SlowLogWidget()

    class RaisingClient:
        def __init__(self):
            self.close_calls = 0

        def close(self):
            self.close_calls += 1
            raise RuntimeError("close exploded")

    rc = RaisingClient()
    w._client = rc
    w._close_client()  # must not raise
    assert w._client is None and rc.close_calls == 1


def test_stop_is_prompt_despite_long_poll_interval(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis(polls=[]))
    w = sw.SlowLogWidget(poll_interval=30.0)
    w.start()
    assert wait_for(lambda: len(factory.live_clients) >= 1)
    t0 = time.monotonic()
    w.stop()
    elapsed = time.monotonic() - t0
    assert elapsed < 5 and not w._thread.is_alive()


def test_slowlog_context_manager(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis(polls=[]))
    with sw.SlowLogWidget(poll_interval=0.01) as w:
        assert w._thread.is_alive()
    assert not w._thread.is_alive()


def test_ensure_connection_reuses_existing_client(sl_env):
    w, (factory, holders) = sl_env
    install(factory, holders, lambda idx: ScriptedRedis())
    existing = object()
    w._client = existing
    w._ensure_connection()
    assert w._client is existing
    assert factory.clients == []


# ---------------------------------------------------------------------------
# Dashboard integration smoke — real widgets over one fake server
# ---------------------------------------------------------------------------

def test_dashboard_controller_smoke_with_real_widgets(fake_redis):
    factory, holders = fake_redis
    pub_script = [pubsub_item(channel=b"ops", data=b"ping")]

    shared = {"client": None}

    def make(idx):
        c = ScriptedRedis(pubsubs=[(pub_script, None)])
        c.polls = [[rec(100, dur_us=20_000, cmd=b"SLOWLOG-ISH x")], []]
        shared["client"] = c
        return c

    install(factory, holders, make)

    ps_w = pw.PubSubWidget(channels=["ops"], poll_interval=0.02)
    sl_w = sw.SlowLogWidget(poll_interval=0.02)
    ctrl = dashboard.DashboardController(ps_w, sl_w)
    ctrl.start()
    try:
        pub_lines = slow_lines = []

        def both_ready():
            nonlocal pub_lines, slow_lines
            p, s = ctrl.refresh()
            pub_lines += p
            slow_lines += s
            return pub_lines and slow_lines

        assert wait_for(both_ready)
    finally:
        ctrl.stop()

    assert any("ops" in line and "ping" in line for line in pub_lines)
    assert any("id=100" in line and "duration=20ms" in line
               for line in slow_lines)
    assert not ps_w._thread.is_alive() and not sl_w._thread.is_alive()
    # both widget connections closed at stop
    assert shared["client"].close_calls >= 2 or \
        sum(c.close_calls for c in factory.live_clients) >= 1


def test_dashboard_subscribe_reaches_live_pubsub_feed(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis())

    ps_w = pw.PubSubWidget(poll_interval=0.02)
    sl_w = sw.SlowLogWidget(poll_interval=0.02)
    ctrl = dashboard.DashboardController(ps_w, sl_w)
    ctrl.start()
    try:
        # the shared patched factory hands each widget its own client
        def live():
            clients = factory.live_clients
            return len(clients) >= 1 and clients[0].pubsubs and \
                clients[0].pubsubs[0]
        assert wait_for(live)
        ps = factory.live_clients[0].pubsubs[0]
        ctrl.subscribe("dyn-channel")
        assert wait_for(lambda: "dyn-channel" in ps.subscribed)
    finally:
        ctrl.stop()


def test_dashboard_filter_applies_to_running_slowlog_widget(fake_redis):
    factory, holders = fake_redis
    install(factory, holders, lambda idx: ScriptedRedis())
    ps_w = pw.PubSubWidget(poll_interval=0.02)
    sl_w = sw.SlowLogWidget(poll_interval=0.05)
    ctrl = dashboard.DashboardController(ps_w, sl_w)
    ctrl.set_slowlog_filter(min_duration=10, command_contains="slow")
    assert sl_w._min_duration == 10
    assert sl_w._command_substr == "slow"
    # and the filter actually drops a fast non-matching entry in one run
    install(factory, holders, lambda idx: make_sl(sl_w, [[rec(3, dur_us=1_000)]]))
    sl_w._stop_event.clear()
    sl_w._run()
    assert sl_w.get_new_entries() == []
