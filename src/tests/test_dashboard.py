"""Dashboard integration tests for the M7 monitoring widgets (t_2bb998b1).

Two layers, mirroring ``src/visualization/dashboard.py``:

* :class:`DashboardController` — pure Python; runs everywhere, including Tk-less
  interpreters (lifecycle wiring, idempotency, refresh draining, bounded
  buffers, filter/subscription passthrough, error isolation, rebuild).
* :class:`ServerDashboard` — real Tk widgets on an offscreen root (via the
  shared ``tk_root`` fixture from ``src.tests.test_theme``), driven
  programmatically without ``mainloop()``: pane construction, live tick
  rendering, filter application, start/stop toggle with ``after()``
  scheduling, and window-close teardown. Skipped where no display exists.

No test is skipped or deselected to reach green; Tk UI tests skip only when
the platform genuinely has no display (same convention as the M9 theme UI
suite).
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.visualization import dashboard  # noqa: E402


# ---------------------------------------------------------------------------
# Test doubles for the two M7 widgets
# ---------------------------------------------------------------------------

class FakePubSub:
    """Stand-in with the PubSubWidget surface the dashboard consumes."""

    def __init__(self, host="localhost", port=6379):
        self.host = host
        self.port = port
        self._channels = set()
        self.start_calls = 0
        self.stop_calls = 0
        self.pending: list[str] = []
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.raise_on_pull = False

    def start(self):
        self.start_calls += 1

    def stop(self):
        self.stop_calls += 1

    def subscribe(self, *channels):
        self.subscribed.extend(channels)

    def unsubscribe(self, *channels):
        self.unsubscribed.extend(channels)

    def get_formatted_messages(self):
        if self.raise_on_pull:
            raise RuntimeError("boom-pub")
        out, self.pending = self.pending, []
        return out


class FakeSlowLog:
    """Stand-in with the SlowLogWidget surface the dashboard consumes."""

    def __init__(self, host="localhost", port=6379):
        self.host = host
        self.port = port
        self.start_calls = 0
        self.stop_calls = 0
        self.pending: list[str] = []
        self.filters: dict = {}
        self.raise_on_pull = False

    def start(self):
        self.start_calls += 1

    def stop(self):
        self.stop_calls += 1

    def set_filter(self, *, min_duration=None, command_contains=None):
        self.filters = {
            "min_duration": min_duration,
            "command_contains": command_contains,
        }

    def get_formatted_entries(self):
        if self.raise_on_pull:
            raise RuntimeError("boom-slow")
        out, self.pending = self.pending, []
        return out


def make_controller(**kwargs):
    ps, sl = FakePubSub(), FakeSlowLog()
    ctrl = dashboard.DashboardController(ps, sl, **kwargs)
    return ctrl, ps, sl


# ---------------------------------------------------------------------------
# Controller: lifecycle wiring
# ---------------------------------------------------------------------------

def test_start_wires_both_widgets_and_flags_running():
    ctrl, ps, sl = make_controller()
    ctrl.start()
    assert (ps.start_calls, sl.start_calls) == (1, 1)
    assert ctrl.running is True


def test_start_is_idempotent_by_caller_contract():
    # start() twice simply restarts nothing: PubSubWidget/SlowLogWidget guard
    # internally; at the controller seam we still forward both calls.
    ctrl, ps, sl = make_controller()
    ctrl.start()
    ctrl.start()
    assert (ps.start_calls, sl.start_calls) == (2, 2)
    assert ctrl.running is True


def test_stop_stops_both_and_clears_running():
    ctrl, ps, sl = make_controller()
    ctrl.start()
    ctrl.stop()
    assert (ps.stop_calls, sl.stop_calls) == (1, 1)
    assert ctrl.running is False


def test_stop_before_start_is_safe():
    ctrl, ps, sl = make_controller()
    ctrl.stop()  # must not raise
    assert ctrl.running is False


# ---------------------------------------------------------------------------
# Controller: live refresh and shared state
# ---------------------------------------------------------------------------

def test_refresh_drains_widgets_once_and_buffers_lines():
    ctrl, ps, sl = make_controller()
    ps.pending = ["[t] alerts: hello"]
    sl.pending = ["[t] id=1 duration=5ms CMD: GET k"]

    new_pub, new_slow = ctrl.refresh()
    assert new_pub == ["[t] alerts: hello"]
    assert new_slow == ["[t] id=1 duration=5ms CMD: GET k"]
    assert list(ctrl.pubsub_lines) == new_pub
    assert list(ctrl.slowlog_lines) == new_slow

    # Drain-once semantics: second refresh delivers nothing.
    assert ctrl.refresh() == ([], [])


def test_refresh_buffers_are_bounded_live_tails():
    ctrl, _, _ = make_controller(max_lines=3)
    for i in range(5):
        ctrl.pubsub_lines.append(f"m{i}")
        ctrl.slowlog_lines.append(f"s{i}")
    assert list(ctrl.pubsub_lines) == ["m2", "m3", "m4"]
    assert list(ctrl.slowlog_lines) == ["s2", "s3", "s4"]


def test_widget_errors_are_isolated_into_last_error():
    ctrl, ps, sl = make_controller()
    ps.raise_on_pull = True
    sl.pending = ["[t] id=2 duration=9ms CMD: SLOWGET"]

    new_pub, new_slow = ctrl.refresh()
    assert new_pub == []
    assert new_slow  # the healthy widget still flows
    assert ctrl.last_error == "pubsub: boom-pub"

    ps.raise_on_pull = False
    ctrl.refresh()  # recovery leaves the error string as last-known state
    assert list(ctrl.pubsub_lines) == []


# ---------------------------------------------------------------------------
# Controller: shared controls
# ---------------------------------------------------------------------------

def test_slowlog_filter_forwards_to_widget():
    ctrl, _, sl = make_controller()
    ctrl.set_slowlog_filter(min_duration=10, command_contains="eval")
    assert sl.filters == {"min_duration": 10, "command_contains": "eval"}


def test_subscribe_unsubscribe_forward_to_pubsub():
    ctrl, ps, _ = make_controller()
    ctrl.subscribe("a", "b")
    ctrl.unsubscribe("a")
    assert ps.subscribed == ["a", "b"]
    assert ps.unsubscribed == ["a"]


def test_rebuild_creates_real_widgets_with_new_connection():
    ctrl, _, _ = make_controller()
    ctrl.rebuild(host="db.internal", port=6380, channels=["news"])
    assert isinstance(ctrl.pubsub, dashboard.PubSubWidget)
    assert isinstance(ctrl.slowlog, dashboard.SlowLogWidget)
    assert ctrl.pubsub.host == "db.internal"
    assert ctrl.pubsub.port == 6380
    assert ctrl.pubsub._channels == {"news"}


def test_default_controller_builds_real_widgets_without_connecting():
    # Construction must not open any socket (widgets connect on start()).
    ctrl = dashboard.DashboardController(host="127.0.0.1", port=6399)
    assert isinstance(ctrl.pubsub, dashboard.PubSubWidget)
    assert isinstance(ctrl.slowlog, dashboard.SlowLogWidget)


# ---------------------------------------------------------------------------
# Tk view (offscreen; skipped only where no display exists at all)
# ---------------------------------------------------------------------------

@pytest.fixture
def dash_view(tk_root):
    """A ServerDashboard in a fresh offscreen frame with injected fakes."""
    if tk_root is None:  # pragma: no cover - headless CI
        pytest.skip("no display available for Tk widgets")
    import tkinter as tk

    frame = tk.Frame(tk_root)
    ctrl, ps, sl = make_controller()
    view = dashboard.ServerDashboard(master=frame, controller=ctrl, refresh_ms=50)
    try:
        yield view, frame, ctrl, ps, sl
    finally:
        view._unschedule()
        try:
            view.controller.stop()
        except Exception:
            pass
        try:
            frame.destroy()
        except Exception:
            pass


def _pane_contents(view, text_widget):
    return text_widget.get("1.0", "end-1c")


def test_ui_layout_has_panes_and_starts_stopped(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    # Both M7 panes exist, each holding a disabled ScrolledText.
    assert view.pubsub_pane.winfo_exists() and view.slowlog_pane.winfo_exists()
    assert str(view.panes.winfo_children()[0]) != ""
    assert view.pubsub_text.cget("state") == "disabled"
    assert view.toggle_button.cget("text") == "Start"
    assert "stopped" in view.status_label.cget("text")


def test_toggle_start_stop_controls_both_widgets(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._on_start_stop()  # start
    assert (ps.start_calls, sl.start_calls) == (1, 1)
    assert ctrl.running is True
    assert view.toggle_button.cget("text") == "Stop"
    assert view._after_id is not None  # refresh loop scheduled

    view._on_start_stop()  # stop
    assert (ps.stop_calls, sl.stop_calls) == (1, 1)
    assert ctrl.running is False
    assert view.toggle_button.cget("text") == "Start"
    assert view._after_id is None  # tick unscheduled on stop


def test_start_rejects_invalid_port_without_running(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._port_var.set("not-a-port")
    view._on_start_stop()
    assert ctrl.running is False
    assert "invalid port" in view.status_label.cget("text")


def test_tick_once_renders_widget_output_into_panes(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    ps.pending = ["[2026-12-04T09:00:00Z] alerts: hi", "[..] alerts: there"]
    sl.pending = ["[2026-12-04T09:00:01Z] id=7 duration=15ms CMD: DEBUG SLEEP 0.02"]

    view.tick_once()
    assert _pane_contents(view, view.pubsub_text).splitlines() == [
        "[2026-12-04T09:00:00Z] alerts: hi",
        "[..] alerts: there",
    ]
    assert "id=7 duration=15ms" in _pane_contents(view, view.slowlog_text)
    status = view.status_label.cget("text")
    assert "2 pub/sub" in status and "1 slow-log" in status


def test_pane_trim_keeps_only_max_lines_tail(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    ctrl.max_lines = 3
    ps.pending = [f"m{i}" for i in range(7)]
    view.tick_once()
    lines = _pane_contents(view, view.pubsub_text).splitlines()
    assert lines == ["m4", "m5", "m6"]


def test_apply_filters_pushes_values_and_reports_bad_input(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._min_duration_var.set("10")
    view._contains_var.set("EVAL")
    view._apply_filters()
    assert sl.filters == {"min_duration": 10, "command_contains": "EVAL"}

    view._min_duration_var.set("")
    view._contains_var.set("")
    view._apply_filters()
    assert sl.filters == {"min_duration": None, "command_contains": None}

    view._min_duration_var.set("abc")
    view._apply_filters()
    assert "invalid min duration" in view.status_label.cget("text")


def test_connection_edits_rebuild_widgets_before_start(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    # The injected fakes stand in for owned widgets: editing the port and
    # starting must swap in fresh real widgets against the new endpoint. The
    # dead localhost port makes their connect fail fast (reconnect loops are
    # bounded); teardown stops them below.
    view._port_var.set("6399")
    view._channels_var.set("news, ops")
    view._on_start_stop()
    assert isinstance(ctrl.pubsub, dashboard.PubSubWidget)
    assert ctrl.pubsub.host == "localhost" and ctrl.pubsub.port == 6399
    assert ctrl.pubsub._channels == {"news", "ops"}
    # Clean up the real widgets the rebuild started in place of the fakes.
    ctrl.stop()


def test_channel_edits_subscribe_without_rebuild(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._channels_var.set("alerts, extra")
    view._on_start_stop()
    assert ps.subscribed == ["alerts", "extra"]  # existing subscribe path wins
    assert isinstance(ctrl.pubsub, FakePubSub)  # no rebuild happened
    view._on_start_stop()


def test_on_close_stops_widgets_and_destroys_panes(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._on_start_stop()  # running with scheduled tick
    view.on_close()
    assert (ps.stop_calls, sl.stop_calls) == (1, 1)
    assert view._after_id is None
    assert not view.pubsub_pane.winfo_exists()
    assert not view.slowlog_pane.winfo_exists()


def test_tick_after_manual_stop_is_a_noop(dash_view):
    view, frame, ctrl, ps, sl = dash_view
    view._on_start_stop()
    view.controller.stop()  # stopped underneath (e.g. external lifecycle)
    view._tick()  # must not re-schedule or render
    assert view._after_id is None


def test_module_is_importable_without_tk():
    """Headless guard: the controller path needs no tkinter whatsoever."""
    assert hasattr(dashboard, "TK_AVAILABLE")
    if dashboard.TK_AVAILABLE:
        return
    with pytest.raises(RuntimeError):  # pragma: no cover - Tk present locally
        dashboard.ServerDashboard()


# ---------------------------------------------------------------------------
# Headless behaviour tests: the dashboard's wiring (lifecycle toggle, live
# tick, filters, scheduling, close) exercised against widget stubs so it runs
# on Tk-less interpreters too — only _build_ui itself stays display-dependent.
# ---------------------------------------------------------------------------

class StubVar:
    def __init__(self, value=""):
        self._v = value

    def get(self):
        return self._v

    def set(self, value):
        self._v = value


class StubButton:
    def __init__(self):
        self.text = "Start"

    def configure(self, **kw):
        if "text" in kw:
            self.text = kw["text"]

    def cget(self, key):
        return self.text if key == "text" else ""


class StubLabel:
    def __init__(self):
        self.text = ""

    def configure(self, **kw):
        self.text = kw.get("text", self.text)

    def cget(self, key):
        return self.text if key == "text" else ""


class StubText:
    """Records inserted lines; models the row-count/trim contract."""

    def __init__(self):
        self.lines: list[str] = []
        self.state = "normal"

    def configure(self, **kw):
        if "state" in kw:
            self.state = kw["state"]

    def cget(self, key):
        return self.state if key == "state" else ""

    def insert(self, index, text):
        for line in text.splitlines():
            self.lines.append(line)

    def index(self, spec):
        return f"{len(self.lines) + 1}.0"  # Tk's end-1c row count

    def delete(self, start, end):
        rows = int(end.split(".")[0]) - 1  # drop the first `rows` lines
        self.lines = self.lines[rows:]

    def see(self, index):
        pass


class StubRoot:
    def __init__(self):
        self.after_calls = 0
        self.cancelled = 0
        self._id = 0

    def after(self, ms, fn):
        self.after_calls += 1
        self._id += 1
        return f"id{self._id}"

    def after_cancel(self, ident):
        self.cancelled += 1


def make_headless_view():
    """A ServerDashboard with stubbed Tk surfaces and injected fake widgets."""
    ctrl, ps, sl = make_controller()
    view = dashboard.ServerDashboard.__new__(dashboard.ServerDashboard)
    view.controller = ctrl
    view.refresh_ms = 50
    view._owns_root = False
    view.root = StubRoot()
    view._after_id = None
    view._host_var = StubVar("localhost")
    view._port_var = StubVar("6379")
    view._channels_var = StubVar("alerts")
    view._min_duration_var = StubVar("")
    view._contains_var = StubVar("")
    view.toggle_button = StubButton()
    view.status_label = StubLabel()
    view.pubsub_text = StubText()
    view.slowlog_text = StubText()
    view.pubsub_pane = view.slowlog_pane = None
    return view, ctrl, ps, sl


def test_headless_toggle_starts_stops_and_schedules():
    view, ctrl, ps, sl = make_headless_view()
    view._on_start_stop()
    assert (ps.start_calls, sl.start_calls) == (1, 1)
    assert view.toggle_button.cget("text") == "Stop"
    assert view._after_id is not None
    assert "running" in view.status_label.cget("text")

    view._on_start_stop()
    assert (ps.stop_calls, sl.stop_calls) == (1, 1)
    assert view.toggle_button.cget("text") == "Start"
    assert view._after_id is None
    assert view.root.after_calls == 1 and view.root.cancelled == 1


def test_headless_invalid_port_blocks_start():
    view, ctrl, ps, sl = make_headless_view()
    view._port_var.set("70000x")
    view._on_start_stop()
    assert ctrl.running is False
    assert "invalid port" in view.status_label.cget("text")


def test_headless_start_subscribes_channel_edits():
    view, ctrl, ps, sl = make_headless_view()
    view._channels_var.set("alerts, ops")
    view._on_start_stop()
    assert ps.subscribed == ["alerts", "ops"]
    assert isinstance(ctrl.pubsub, FakePubSub)  # same endpoint: no rebuild


def test_headless_tick_paints_trims_and_reports_status():
    view, ctrl, ps, sl = make_headless_view()
    ctrl.max_lines = 2
    ps.pending = ["p1", "p2", "p3"]
    sl.pending = ["s1"]
    new_pub, new_slow = view.tick_once()
    assert new_pub == ["p1", "p2", "p3"] and new_slow == ["s1"]
    assert view.pubsub_text.lines == ["p2", "p3"]  # trimmed to max_lines
    assert view.slowlog_text.lines == ["s1"]
    assert view.pubsub_text.state == "disabled"
    assert "3 pub/sub" in view.status_label.cget("text")

    # Error from a widget surfaces in the status line on the next tick.
    ps.raise_on_pull = True
    view.tick_once()
    assert "pubsub: boom-pub" in view.status_label.cget("text")


def test_headless_apply_filters_paths():
    view, ctrl, ps, sl = make_headless_view()
    view._min_duration_var.set("25")
    view._contains_var.set("keys")
    view._apply_filters()
    assert sl.filters == {"min_duration": 25, "command_contains": "keys"}

    view._min_duration_var.set("-bad-")
    view._apply_filters()
    assert "invalid min duration" in view.status_label.cget("text")


def test_headless_tick_stops_rescheduling_when_stopped():
    view, ctrl, ps, sl = make_headless_view()
    view._on_start_stop()
    ctrl.stop()  # external stop (e.g. controller lifecycle elsewhere)
    view._tick()
    assert view._after_id is None
    assert view.root.after_calls == 1  # no new tick scheduled


def test_headless_on_close_stops_and_unschedules():
    view, ctrl, ps, sl = make_headless_view()
    destroyed = []

    class P:
        def __init__(self, name):
            self.name = name

        def destroy(self):
            destroyed.append(self.name)

    view.pubsub_pane, view.slowlog_pane = P("pub"), P("slow")
    view._on_start_stop()
    view.on_close()
    assert (ps.stop_calls, sl.stop_calls) == (1, 1)
    assert view._after_id is None
    assert destroyed == ["pub", "slow"]  # borrowed master: panes, not root


# ---------------------------------------------------------------------------
# Widget loop integration tests — the live behaviour the dashboard composes.
# Scripted fake redis clients (no sockets): deterministic coverage of start/
# stop lifecycle, delivery, reconnect, filtering and record normalization.
# ---------------------------------------------------------------------------

import threading as _threading  # noqa: E402
import types as _types  # noqa: E402

import redis as _real_redis  # noqa: E402

from src.visualization import pubsub_widget as ps_mod  # noqa: E402
from src.visualization import slowlog_widget as sl_mod  # noqa: E402


class _Halt(Exception):
    """Ends PubSubWidget._run via its generic-except break."""


def _fake_redis_module(factory):
    """Namespace swap: widget modules see Redis=factory, real exception classes."""
    return _types.SimpleNamespace(
        Redis=factory,
        ConnectionError=_real_redis.ConnectionError,
        TimeoutError=_real_redis.TimeoutError,
    )


class ScriptedPubSub:
    def __init__(self, script):
        self.script = list(script)
        self.subscribed = []
        self.unsubscribed = []
        self.closed = False

    def subscribe(self, *channels):
        self.subscribed.extend(channels)

    def unsubscribe(self, *channels):
        self.unsubscribed.extend(channels)

    def get_message(self, timeout=None):
        if not self.script:
            raise _Halt()
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def close(self):
        self.closed = True


class ScriptedClient:
    def __init__(self, pubsub_script):
        self.pubsub_obj = ScriptedPubSub(pubsub_script)
        self.closed = False

    def pubsub(self):
        return self.pubsub_obj

    def close(self):
        self.closed = True


def install_fake_pubsub(monkeypatch, *pubsub_scripts):
    clients = [ScriptedClient(s) for s in pubsub_scripts]
    made = []

    def factory(**kwargs):
        client = clients[len(made)] if len(made) < len(clients) else clients[-1]
        made.append(client)
        return client

    monkeypatch.setattr(ps_mod, "redis", _fake_redis_module(factory))
    return clients


def test_pubsub_loop_delivers_decodes_and_skips_confirmations(monkeypatch):
    (client,) = install_fake_pubsub(
        monkeypatch,
        [
            {"type": "subscribe", "channel": b"alerts", "data": 1},  # ignored
            {"type": "message", "channel": b"alerts", "data": b"hi \xc3\xa9"},
            {"type": "message", "channel": b"ops", "data": "plain"},
            # empty script afterwards raises _Halt -> generic-except break
        ],
    )
    widget = ps_mod.PubSubWidget(channels=["alerts"])
    widget._run()  # driven synchronously; no real thread or socket

    msgs = widget.get_new_messages()
    assert [m["channel"] for m in msgs] == ["alerts", "ops"]
    assert msgs[0]["data"] == "hi é"  # bytes payload decoded UTF-8
    assert set(msgs[0]) == {"timestamp", "channel", "data"}
    assert client.pubsub_obj.subscribed == ["alerts"]
    assert client.closed is True  # closed on loop exit
    assert widget.get_formatted_messages() == []


def test_pubsub_loop_exits_immediately_when_stop_set():
    widget = ps_mod.PubSubWidget()
    widget._stop_event.set()
    widget._run()  # while-guard false: graceful close path, no connection


def test_pubsub_reconnect_after_connection_error_inline(monkeypatch):
    clients = install_fake_pubsub(
        monkeypatch,
        [_real_redis.ConnectionError("lost"),  # triggers close + backoff
         {"type": "message", "channel": b"c", "data": b"ok"}],
    )
    widget = ps_mod.PubSubWidget(host="h", port=1, reconnect_delay=0)
    widget._run()  # empty script after the message raises _Halt -> break
    msgs = widget.get_new_messages()
    assert len(msgs) == 1 and msgs[0]["data"] == "ok"
    # _close_client ran on the error (pubsub closed), then _ensure_connection
    # rebuilt from the factory (same scripted client hands back state).
    assert clients[0].pubsub_obj.closed is True


def test_pubsub_dynamic_subscribe_unsubscribe(monkeypatch):
    recorder = ScriptedPubSub([])
    widget = ps_mod.PubSubWidget(channels=["base"])
    widget._pubsub = recorder  # pretend the listener is live
    widget.subscribe("live", "base")       # base already known -> only 'live'
    assert recorder.subscribed == ["live"]
    widget.unsubscribe("live", "ghost")    # ghost not subscribed
    assert recorder.unsubscribed == ["live"]
    widget.unsubscribe("nothing")          # no-op early return
    assert recorder.unsubscribed == ["live"]


def test_pubsub_close_swallows_errors():
    class Boom:
        def close(self):
            raise RuntimeError("close boom")

    widget = ps_mod.PubSubWidget()
    widget._pubsub, widget._client = Boom(), Boom()
    widget._close_client()  # must not raise
    assert widget._pubsub is None and widget._client is None


def test_pubsub_context_manager_starts_and_stops(monkeypatch):
    install_fake_pubsub(monkeypatch, [])  # empty script -> thread exits at once
    with ps_mod.PubSubWidget() as widget:
        thread = widget._thread
        assert isinstance(thread, _threading.Thread)
    widget.stop()  # idempotent second stop


# ---- SlowLogWidget loop ----------------------------------------------------

class ScriptedSlowClient:
    def __init__(self, script, on_stop=None):
        self.script = list(script)
        self.calls = []  # count-arg of each SLOWLOG GET
        self.closed = False
        self._on_stop = on_stop  # callable invoked before the final return

    def slowlog_get(self, count=None):
        self.calls.append(count)
        if not self.script:
            if self._on_stop:
                self._on_stop()
            return []
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def close(self):
        self.closed = True


def install_fake_slowlog(monkeypatch, *scripts):
    clients = [ScriptedSlowClient(s) for s in scripts]
    made = []

    def factory(**kwargs):
        client = clients[len(made)] if len(made) < len(clients) else clients[-1]
        made.append(client)
        return client

    monkeypatch.setattr(sl_mod, "redis", _fake_redis_module(factory))
    return clients


def _drain(widget):
    return widget.get_new_entries()


def install_fake_slowlog_stopping(monkeypatch, widget, *scripts):
    """Like install_fake_slowlog, but the exhausted last client stops `widget`."""
    clients = install_fake_slowlog(monkeypatch, *scripts)
    clients[-1]._on_stop = widget._stop_event.set
    return clients


def test_slowlog_run_normalizes_and_delivers(monkeypatch):
    poll1 = [
        {"id": 5, "start_time": 1700000000, "duration": 15000,
         "command": b"DEBUG SLEEP 0.02"},            # dict, µs->ms, blob split
        [6, 1700000001, "3400", [b"A", "B"]],        # legacy tuple, str µs
        "junk-record",                               # malformed -> skipped
        {"nope": True},                              # missing fields -> skipped
    ]
    widget = sl_mod.SlowLogWidget(poll_interval=0.01, max_entries=7)
    clients = install_fake_slowlog_stopping(monkeypatch, widget, [poll1])
    widget._run()  # exits when the batches run out and _on_stop fires

    entries = _drain(widget)
    assert [e["id"] for e in entries] == [5, 6]  # queue order follows server order
    by_id = {e["id"]: e for e in entries}
    assert by_id[5]["duration"] == 15 and by_id[5]["command"] == ["DEBUG", "SLEEP", "0.02"]
    assert by_id[6]["duration"] == 3 and by_id[6]["command"] == ["A", "B"]
    assert by_id[5]["timestamp"].endswith("Z")
    assert widget._last_seen_id == 6
    assert clients[0].calls[0] == 7  # max_entries passed through


def test_slowlog_dedupe_and_filters_advance_last_seen(monkeypatch):
    poll1 = [{"id": 5, "start_time": 1, "duration": 15000, "command": "DEBUG X"}]
    poll2 = [
        {"id": 4, "start_time": 1, "duration": 99999, "command": "GET k"},   # stale id
        {"id": 9, "start_time": 1, "duration": 500, "command": "SMALL"},     # too fast
    ]
    widget = sl_mod.SlowLogWidget(poll_interval=0.01)
    widget.set_filter(min_duration=10, command_contains="debug")
    install_fake_slowlog_stopping(monkeypatch, widget, [poll1, poll2])
    widget._run()

    entries = _drain(widget)
    assert [e["id"] for e in entries] == [5]  # 6ms filtered, 4 stale, 9 too fast
    # Contract: last_seen advances past every well-formed id, even filtered ones.
    assert widget._last_seen_id == 9
    # Filter state is replaceable via set_filter(None) reset path:
    widget.set_filter()
    assert widget._min_duration is None and widget._command_substr is None


def test_slowlog_connection_error_then_recovery(monkeypatch):
    rec = {"id": 3, "start_time": 2, "duration": 1000, "command": "GET k"}
    widget = sl_mod.SlowLogWidget(poll_interval=0.01)
    clients = install_fake_slowlog_stopping(
        monkeypatch, widget,
        [_real_redis.ConnectionError("lost")],  # first poll: connection lost
        [[rec]],                                 # second client recovers
    )
    widget._run()
    assert [e["id"] for e in _drain(widget)] == [3]
    assert clients[0].closed is True  # error path closed the first client


def test_slowlog_generic_error_keeps_polling(monkeypatch):
    rec = {"id": 8, "start_time": 2, "duration": 2000, "command": "SET k v"}
    widget = sl_mod.SlowLogWidget(poll_interval=0.01)
    install_fake_slowlog_stopping(
        monkeypatch, widget,
        [ValueError("server hiccup")],  # generic except: close + backoff
        [[rec]],                          # next poll succeeds
    )
    widget._run()  # never propagates to the caller (M7 UI-thread contract)
    assert [e["id"] for e in _drain(widget)] == [8]


def test_slowlog_normalize_record_shapes():
    w = sl_mod.SlowLogWidget()
    # Capitalized legacy dict keys.
    e = w._normalize_record(
        {"Id": 1, "Timestamp": 1700000000, "Duration": 1234, "Command": "GET k"}
    )
    assert e["id"] == 1 and e["duration"] == 1 and e["command"] == ["GET", "k"]
    # Bytes-encoded numbers and list command parts.
    e = w._normalize_record([b"7", b"1700000000", b"4999", [b"A", "B", 3]])
    assert e["id"] == 7 and e["duration"] == 5 and e["command"] == ["A", "B", "3"]
    # Scalar command payloads.
    assert w._normalize_record((1, 0, 0, 42))["command"] == ["42"]
    assert w._normalize_record((1, 0, 0, None))["command"] == []
    # Unrecoverable records -> None (skipped).
    assert w._normalize_record("junk") is None
    assert w._normalize_record({"id": 1}) is None          # missing timestamp
    assert w._normalize_record((1, 2, 3)) is None          # wrong arity


def test_slowlog_context_manager_runs_one_poll(monkeypatch):
    widget = sl_mod.SlowLogWidget(poll_interval=0.01)
    clients = install_fake_slowlog_stopping(monkeypatch, widget, [])
    with widget as w:
        assert isinstance(w._thread, _threading.Thread)
    assert widget._thread is None or not widget._thread.is_alive()
    assert widget._client is None  # closed by stop()
    assert clients[0].calls == [None]  # max_entries=0 -> server default


# ---------------------------------------------------------------------------
# Residual coverage (t_eb3afde7, audit item P1-A): owned-root window wiring,
# the running-tick reschedule branch, and the module-level ``main()`` entry.
# ---------------------------------------------------------------------------


def test_headless_running_tick_paints_and_reschedules():
    view, ctrl, ps, sl = make_headless_view()
    view._on_start_stop()  # start: one after() scheduled
    assert view.root.after_calls == 1

    ps.pending = ["tick-msg"]
    view._tick()  # running branch: tick_once() then _schedule()
    assert view.pubsub_text.lines == ["tick-msg"]  # tick_once() executed
    assert view._after_id is not None  # rescheduled for the next tick
    assert view.root.after_calls == 2


def test_owned_root_binds_close_protocol_and_destroys(tk_root):
    if tk_root is None:  # pragma: no cover - headless CI
        pytest.skip("no display available for Tk widgets")
    import tkinter as tk

    ctrl, ps, sl = make_controller()
    view = dashboard.ServerDashboard(controller=ctrl, refresh_ms=50)
    try:
        assert view._owns_root is True  # master defaulted to tk.Tk()
        # WM_DELETE_WINDOW handler is bound to the owned root (init tail).
        # Tcl reports the registered command; its name embeds on_close across
        # Tk builds ("onevent..." or "<id>on_close" observed).
        assert "on_close" in view.root.protocol("WM_DELETE_WINDOW")

        view.on_close()
        with pytest.raises(tk.TclError):  # owned root destroyed by on_close
            view.root.winfo_exists()
    finally:
        try:
            view.root.destroy()
        except Exception:
            pass


@pytest.mark.skipif(
    not getattr(dashboard, "TK_AVAILABLE", False),
    reason="module main() requires the tkinter toolkit",
)
def test_module_main_opens_dashboard_and_returns_zero(monkeypatch):
    events = []

    class FakeRoot:
        def mainloop(self):
            events.append("mainloop")

    class FakeView:
        def __init__(self):  # no args: main() constructs with defaults
            self.root = FakeRoot()

    monkeypatch.setattr(dashboard, "ServerDashboard", FakeView)
    assert dashboard.main() == 0
    assert events == ["mainloop"]
