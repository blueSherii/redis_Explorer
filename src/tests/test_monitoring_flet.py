"""Tests for the Flet monitoring pane (t_c98a9790).

Maps the M7 contracts (MANIFEST_CONTRACTS_M7.md) and the card's done-when
criteria onto executable checks of :mod:`src.flet_monitoring` (headless, with
scripted widget fakes exposing the PubSubWidget/SlowLogWidget public surface):

* Pub/Sub monitor shows real-time messages: subscribe/start drives the widget,
  formatted ``[ts] channel: data`` lines are appended to the live transcript by
  the asyncio drain task (real task test), respecting the line cap.
* Slow-log viewer with filtering: saved + live ``set_filter(min_duration,
  command_contains)`` calls reach the widget (ordering checked: applied before
  start), invalid ms input rejected; entries render contract-formatted lines.
* No UI blocking: socket/thread-touching widget calls run through
  asyncio.to_thread; a real asyncio task drains both monitors and is cancelled
  on stop/disconnect/detach, and resume-on-reattach picks running widgets up.
* Start/stop everywhere: buttons disable per state (pre-connect, running,
  stopped); disconnect stops running widgets and closes the client.
* Shell wiring: lazy singleton pane bound to the shared manager, monitoring
  section renders it, navigation attaches/detaches it.
* Live private redis-server end-to-end: real PubSubWidget/SlowLogWidget feed
  transcripts through the drain loop, plus an exact slow-log filter assertion.

Every check runs headless (no display needed). Run with:
    uv run python -m pytest src/tests/test_monitoring_flet.py -q
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import types
from collections import deque

import pytest

import src.flet_monitoring as fmon
from src.connection.profiles import ConnectionProfile
from src.connection.ui.manager import ConnectionManager

ISO_Z = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z"


# --------------------------------------------------------------------------- #
# Helpers / fakes                                                              #
# --------------------------------------------------------------------------- #


def _line_texts(view) -> list[str]:
    return [getattr(c, "value", "") for c in view.controls]


class FakePage:
    """Stands in for flet.Page (update/append must not blow up headless)."""

    def __init__(self) -> None:
        self.updates = 0
        self.added: list = []

    def update(self) -> None:
        self.updates += 1

    def add(self, control) -> None:  # shell wiring test
        self.added.append(control)


class FakeClient:
    """Tracked stand-in for the connectivity-ping redis client."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class WidgetRecorder:
    """Shared scripted behaviour for the two backend fakes."""

    def __init__(self, **conn) -> None:
        self.conn = conn                # host/port/db/username/password kwargs
        self.events: list[str] = []
        self.channels: list[str] = []
        self.filter = "unset"           # (min_duration, command_contains) tuple
        self.started = False
        self.stopped = False
        self.start_error: Exception | None = None
        self.queues: deque[list[str]] = deque()

    # PubSub surface ------------------------------------------------------- #
    def subscribe(self, *names):
        for n in names:
            if n not in self.channels:
                self.channels.append(n)

    def unsubscribe(self, *names):
        for n in names:
            if n in self.channels:
                self.channels.remove(n)

    # SlowLog surface ------------------------------------------------------ #
    def set_filter(self, min_duration=None, command_contains=None) -> None:
        self.filter = (min_duration, command_contains)
        self.events.append("set_filter")

    # Shared ----------------------------------------------------------------- #
    def pending(self, lines: list[str]) -> None:
        """Script the next getter result (simulates queued widget output)."""
        self.queues.append(list(lines))

    def _drain_queue(self) -> list[str]:
        return self.queues.popleft() if self.queues else []

    def get_formatted_messages(self) -> list[str]:  # PubSub contract
        return self._drain_queue()

    def get_formatted_entries(self) -> list[str]:   # Slow-log contract
        return self._drain_queue()

    def start(self) -> None:
        self.events.append("start")
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    def stop(self) -> None:
        self.events.append("stop")
        self.started = False
        self.stopped = True


class FakePubSub(WidgetRecorder):
    def __init__(self, **conn) -> None:
        super().__init__(**conn)
        self.events.append("pubsub_init")


class FakeSlowLog(WidgetRecorder):
    def __init__(self, **conn) -> None:
        super().__init__(**conn)
        self.events.append("slowlog_init")


def make_manager(tmp_path, profiles=()) -> ConnectionManager:
    """A manager bound to a temp connections file (never the real store)."""
    cm = ConnectionManager(path=tmp_path / "connections.json")
    for p in profiles:
        cm.save_profile(p)
    return cm


def build_pane(tmp_path, *, profiles=(), connect=None, poll_seconds=0.02):
    """Pane wired to scripted fakes; returns (pane, ps_made, sl_made)."""
    ps_made: list[FakePubSub] = []
    sl_made: list[FakeSlowLog] = []

    def ps(**kw):
        w = FakePubSub(**kw)
        ps_made.append(w)
        return w

    def sl(**kw):
        w = FakeSlowLog(**kw)
        sl_made.append(w)
        return w

    pane = fmon.MonitoringPane(
        connection_manager=make_manager(tmp_path, profiles),
        connect=connect or (lambda p: FakeClient()),
        pubsub_factory=ps,
        slowlog_factory=sl,
        poll_seconds=poll_seconds,
    )
    pane.build()
    return pane, ps_made, sl_made


PROFILE = ConnectionProfile(name="test", password="***")


async def _connect(pane) -> FakeClient:
    client = FakeClient()
    pane._connect = lambda p: client
    await pane._on_connect_click()
    return client


# --------------------------------------------------------------------------- #
# Headless construction + profile plumbing                                     #
# --------------------------------------------------------------------------- #


class TestHeadlessPane:
    def test_build_is_headless(self, tmp_path):
        pane, _, _ = build_pane(tmp_path)
        root = pane.build()
        import flet as ft

        assert isinstance(root, ft.Column)
        assert len(root.controls) == 3  # header, monitors row, status bar
        # Rebuild returns the same tree (built once).
        assert pane.build() is root

    def test_attach_loads_profiles_and_disables_connect_when_empty(self, tmp_path):
        pane, _, _ = build_pane(tmp_path)
        page = FakePage()
        pane.attach(page)
        assert pane._profiles.options == []
        assert pane._connect_btn.disabled
        # With a profile present, the dropdown offers it.
        pane2, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane2.attach(FakePage())
        assert [o.text for o in pane2._profiles.options] == ["test"]
        assert not pane2._connect_btn.disabled

    def test_start_buttons_disabled_until_connected(self, tmp_path):
        pane, _, _ = build_pane(tmp_path)
        assert pane._ps_start_btn.disabled and pane._sl_start_btn.disabled


class TestConnectionLifecycle:
    def test_connect_enables_monitors(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            client = await _connect(pane)
            assert client.closed is False
            assert not pane._ps_start_btn.disabled
            assert not pane._sl_start_btn.disabled
            assert pane._disconnect_btn.disabled is False
            assert "Connected to localhost:6379" in pane._connection_status.controls[1].value

        asyncio.run(drive())

    def test_connect_failure_status_is_redacted(self, tmp_path):
        pane, _, _ = build_pane(
            tmp_path,
            profiles=(PROFILE,),
            connect=lambda p: (_ for _ in ()).throw(
                ConnectionError("AUTH failed (password=hunter2)")
            ),
        )
        pane.attach(FakePage())

        async def drive():
            await pane._on_connect_click()
            status = pane._connection_status.controls[1].value
            assert "Connect failed" in status and "AUTH failed" in status
            assert "hunter2" not in status          # redact() must mask it
            assert "password=***" in status
            assert not pane._connect_btn.disabled   # retry allowed
            assert pane._ps_start_btn.disabled

        asyncio.run(drive())

    def test_connect_without_profile_is_error_status(self, tmp_path):
        pane, _, _ = build_pane(tmp_path)  # no profiles
        pane.attach(FakePage())

        async def drive():
            await pane._on_connect_click()
            assert "No profile selected" in pane._connection_status.controls[1].value

        asyncio.run(drive())

    def test_disconnect_stops_widgets_and_closes_client(self, tmp_path):
        pane, ps_made, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            client = await _connect(pane)
            await pane._on_pubsub_start()
            await pane._on_slowlog_start()
            await pane._on_disconnect_click()
            assert ps_made[0].stopped and sl_made[0].stopped
            assert client.closed is True
            assert pane._client is None
            assert pane._poll_task is None or pane._poll_task.done()
            assert "Disconnected" in pane._connection_status.controls[1].value

        asyncio.run(drive())


# --------------------------------------------------------------------------- #
# Pub/Sub monitor                                                               #
# --------------------------------------------------------------------------- #


class TestPubSubMonitor:
    def test_start_passes_profile_and_pending_channels(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            assert pane._channels == ["news"]
            assert pane._channel_input.value == ""  # input cleared after add

            await pane._on_pubsub_start()
            w = ps_made[0]
            # Profile credentials handed to the backend (in-memory only).
            assert w.conn == {
                "host": "localhost", "port": 6379, "db": 0,
                "username": None, "password": "***",
            }
            # Channels queued before start; widget then running.
            assert w.events == ["pubsub_init", "start"]
            assert w.channels == ["news"]
            assert w.started
            assert pane._poll_task is not None and not pane._poll_task.done()
            assert "Pub/Sub monitor started (news)" in pane._status.controls[1].value

            await pane._on_pubsub_stop()
            assert w.stopped
            assert pane._poll_task is None  # idle → drain task cancelled
            assert "Pub/Sub monitor stopped" in pane._status.controls[1].value

        asyncio.run(drive())

    def test_start_requires_connection(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        asyncio.run(pane._on_pubsub_start())
        assert ps_made == []  # guarded: no widget without Connect

    def test_live_subscribe_and_unsubscribe_forward(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_pubsub_start()  # zero channels first
            w = ps_made[0]
            pane._channel_input.value = "alerts"
            await pane._on_subscribe()
            assert w.channels == ["alerts"]  # forwarded while running
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            assert sorted(pane._channels) == ["alerts", "news"]
            pane._channel_input.value = "alerts"
            await pane._on_unsubscribe()
            assert pane._channels == ["news"] and w.channels == ["news"]
            assert "Channels: news" in pane._channels_text.value

        asyncio.run(drive())

    def test_subscribe_input_validation(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            pane._channel_input.value = "   "
            await pane._on_subscribe()
            assert "Type a channel name" in pane._status.controls[1].value
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            pane._channel_input.value = "news"
            await pane._on_subscribe()  # duplicate
            assert "Already subscribed" in pane._status.controls[1].value
            pane._channel_input.value = "other"
            await pane._on_unsubscribe()
            assert "Not subscribed" in pane._status.controls[1].value
            assert pane._channels == ["news"]

        asyncio.run(drive())

    def test_drain_appends_contract_lines(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        page = FakePage()
        pane.attach(page)

        async def drive():
            await _connect(pane)
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            await pane._on_pubsub_start()
            w = ps_made[0]

            assert await pane._drain_once() == 0  # nothing yet, hint remains
            w.pending([f"[2026-12-23T17:00:00Z] news: hello"])
            assert await pane._drain_once() == 1
            texts = _line_texts(pane._ps_view)
            assert texts == ["[2026-12-23T17:00:00Z] news: hello"]
            hint = getattr(pane._ps_view.controls[0], "data", "")
            assert hint != "_hint"  # empty hint replaced by first real line
            assert await pane._drain_once() == 0  # idempotent when queue empty

        asyncio.run(drive())

    def test_transcript_cap_drops_oldest(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane._max_lines = 3
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_pubsub_start()
            ps_made[0].pending([f"[t{i}] news: m{i}" for i in range(5)])
            assert await pane._drain_once() == 5
            assert _line_texts(pane._ps_view) == ["[t2] news: m2", "[t3] news: m3", "[t4] news: m4"]

        asyncio.run(drive())

    def test_start_failure_reported_and_retryable(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            # First factory call raises; second succeeds (Start clicked again).
            def flaky(**kw):
                w = FakePubSub(**kw)
                ps_made.append(w)
                if len(ps_made) == 1:
                    w.start_error = ConnectionError("boom (password=hunter2)")
                return w

            pane._pubsub_factory = flaky
            await pane._on_pubsub_start()
            status = pane._status.controls[1].value
            assert "Pub/Sub start failed" in status and "boom" in status
            assert "hunter2" not in status           # credentials stay redacted
            assert not pane._ps_start_btn.disabled   # retry possible
            await pane._on_pubsub_start()
            assert ps_made[1].started

        asyncio.run(drive())


# --------------------------------------------------------------------------- #
# Slow-log viewer                                                               #
# --------------------------------------------------------------------------- #


class TestSlowLogViewer:
    def test_saved_filters_applied_before_start(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            pane._min_dur_input.value = "50"
            pane._contains_input.value = "KEYS"
            await pane._on_apply_filters()  # before start: saved, not pushed
            assert "Filters saved" in pane._status.controls[1].value

            await pane._on_slowlog_start()
            w = sl_made[0]
            assert w.filter == (50, "KEYS")
            assert w.events[:2] == ["slowlog_init", "set_filter"]  # before start
            assert w.events[2] == "start"
            assert "Running · filter: ≥50 ms · ~KEYS" in pane._sl_count.value

        asyncio.run(drive())

    def test_live_filter_update(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_slowlog_start()
            w = sl_made[0]
            assert w.filter == (None, None)  # started unfiltered
            pane._min_dur_input.value = "10"
            await pane._on_apply_filters()
            assert w.filter == (10, None)
            assert "Slow-log filters applied: ≥10 ms · any command" in (
                pane._status.controls[1].value
            )

        asyncio.run(drive())

    def test_invalid_min_duration_rejected(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            for bad in ("abc", "-5"):
                pane._min_dur_input.value = bad
                await pane._on_apply_filters()
                assert "non-negative integer" in pane._status.controls[1].value
            await pane._on_slowlog_start()
            assert sl_made[0].filter == (None, None)  # nothing saved stuck

        asyncio.run(drive())

    def test_drain_appends_contract_lines(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_slowlog_start()
            line = "[2026-12-23T17:00:00Z] id=42 duration=15ms CMD: GET key"
            sl_made[0].pending([line])
            assert await pane._drain_once() == 1
            assert _line_texts(pane._sl_view) == [line]
            assert "1 line(s)" in pane._sl_count.value

        asyncio.run(drive())

    def test_stop_disables_and_restarts(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_slowlog_start()
            await pane._on_slowlog_stop()
            assert sl_made[0].stopped
            assert pane._sl_stop_btn.disabled and not pane._sl_start_btn.disabled
            assert "Slow-log viewer stopped" in pane._status.controls[1].value
            await pane._on_slowlog_start()  # restart builds a fresh widget
            assert len(sl_made) == 2 and sl_made[1].started

        asyncio.run(drive())


# --------------------------------------------------------------------------- #
# Non-blocking lifecycle: real asyncio drain task                                #
# --------------------------------------------------------------------------- #


class TestNonBlockingLifecycle:
    def test_poll_task_delivers_messages_then_stops(self, tmp_path):
        pane, ps_made, _ = build_pane(tmp_path, profiles=(PROFILE,))
        page = FakePage()

        async def drive():
            pane.attach(page)
            await _connect(pane)
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            await pane._on_pubsub_start()
            task = pane._poll_task
            assert task is not None and not task.done()

            # Feed the widget while the task runs; the transcript fills by
            # itself — proof updates happen without blocking the UI loop.
            ps_made[0].pending(["[t] news: async!"])
            deadline = time.monotonic() + 2.0
            while not pane._ps_lines and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert pane._ps_lines == ["[t] news: async!"]

            await pane._on_pubsub_stop()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)  # settles; no stragglers
            assert task.done()

        asyncio.run(drive())

    def test_detach_cancels_poll_and_reattach_resumes(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))

        async def drive():
            page = FakePage()
            pane.attach(page)
            await _connect(pane)
            await pane._on_pubsub_start()
            task1 = pane._poll_task
            pane.detach()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task1, timeout=2.0)
            assert task1.cancelled()

            pane.attach(page)  # monitor still running → drain resumes
            assert pane._poll_task is not None and not pane._poll_task.done()
            await pane._on_pubsub_stop()

        asyncio.run(drive())

    def test_close_stops_all_widgets(self, tmp_path):
        pane, ps_made, sl_made = build_pane(tmp_path, profiles=(PROFILE,))

        async def drive():
            pane.attach(FakePage())
            await _connect(pane)
            await pane._on_pubsub_start()
            await pane._on_slowlog_start()
            pane.close()
            assert ps_made[0].stopped and sl_made[0].stopped

        asyncio.run(drive())


# --------------------------------------------------------------------------- #
# Shell wiring (src/flet_app.py)                                                #
# --------------------------------------------------------------------------- #


class TestShellWiring:
    def _app(self, tmp_path):
        from src.flet_app import FletApp

        return FletApp(connection_manager=make_manager(tmp_path, (PROFILE,)))

    def test_monitoring_section_renders_pane(self, tmp_path):
        app = self._app(tmp_path)
        section = next(s for s in app.sections if s.section_id == "monitoring")
        control = app.build_pane(section)
        import flet as ft

        assert isinstance(app.monitoring_pane, fmon.MonitoringPane)
        assert control is app.monitoring_pane.build()
        # Lazy singleton: second call returns the same instance.
        assert app._monitoring_pane() is app.monitoring_pane
        # And it shares the shell's connection manager instance.
        assert app.monitoring_pane._manager is app._shared_connection_manager()
        assert isinstance(control, ft.Control)

    def test_navigation_attaches_and_detaches_monitoring(self, tmp_path):
        app = self._app(tmp_path)
        page = FakePage()
        page.window = types.SimpleNamespace(width=0, height=0)
        app.run(page)  # headless: builds shell + mounts panes

        idx_mon = next(i for i, s in enumerate(app.sections) if s.section_id == "monitoring")
        app._select(idx_mon)
        pane = app.monitoring_pane
        assert pane is not None and pane._page is page  # attached on selection

        other = next(i for i, s in enumerate(app.sections) if s.section_id != "monitoring")
        app._select(other)
        assert pane._page is None  # detached when section hidden


# --------------------------------------------------------------------------- #
# MonitoringPane — edge branches (guards, failure paths, redaction)              #
# --------------------------------------------------------------------------- #


class ExplodingStop(WidgetRecorder):
    """Widget whose stop() raises — pane must swallow it."""

    def stop(self):
        self.events.append("stop")
        raise ConnectionError("socket gone (password=hunter2)")


class ExplodingSubscribe(WidgetRecorder):
    def subscribe(self, *names):
        raise ConnectionError("subscribe refused (password=hunter2)")


class ExplodingUnsubscribe(WidgetRecorder):
    def unsubscribe(self, *names):
        raise ConnectionError("unsubscribe refused (password=hunter2)")


class ExplodingSetFilter(WidgetRecorder):
    def set_filter(self, min_duration=None, command_contains=None):
        raise ConnectionError("filter refused (password=hunter2)")


class ExplodingGetter(WidgetRecorder):
    def get_formatted_messages(self):
        raise ConnectionError("drain refused (password=hunter2)")

    def get_formatted_entries(self):
        raise ConnectionError("drain refused (password=hunter2)")


class TestMonitoringEdgeBranches:
    def test_connect_guard_when_busy_or_connected(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            assert pane._client is not None
            # Already connected → second click is a no-op.
            def no_reconnect(p):  # pragma: no cover - must not run
                raise AssertionError("must not reconnect")

            pane._connect = no_reconnect
            await pane._on_connect_click()
            assert pane._client is not None
            # Busy guard.
            pane._busy_conn = True
            await pane._on_connect_click()  # returns without touching state

        asyncio.run(drive())

    def test_connect_unknown_profile(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            pane._profiles.value = "ghost"
            await pane._on_connect_click()
            assert "not found" in pane._connection_status.controls[1].value
            assert pane._client is None

        asyncio.run(drive())

    def test_default_connect_profile_failure_invalidates(self, tmp_path, monkeypatch):
        """The default factory goes through TopologyConnectionManager; a
        failing client() invalidates the manager and re-raises."""
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        pane._connect = pane._connect_profile  # force the default topology path

        invalidated = []

        class FakeTopologyManager:
            def __init__(self, profile):
                self.profile = profile

            def client(self):
                raise ConnectionError("no route (password=hunter2)")

            def invalidate(self):
                invalidated.append(True)

        import src.connection.topology as topology_mod

        monkeypatch.setattr(topology_mod, "TopologyConnectionManager", FakeTopologyManager)

        async def drive():
            await pane._on_connect_click()
            status = pane._connection_status.controls[1].value
            assert "Connect failed" in status
            assert "hunter2" not in status  # redacted
            assert invalidated == [True]

        asyncio.run(drive())

    def test_disconnect_guard_when_not_connected(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        asyncio.run(pane._on_disconnect_click())  # no-op, must not raise
        assert pane._client is None

    def test_disconnect_swallows_widget_stop_errors(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            # Inject exploding widgets directly (bypass the factories).
            ps = ExplodingSubscribe()
            pane._pubsub = ps
            pane._slowlog = ExplodingStop()
            await pane._on_disconnect_click()  # must not raise
            assert pane._client is None
            assert pane._pubsub is None and pane._slowlog is None

        asyncio.run(drive())

    def test_disconnect_via_topology_manager_invalidates(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            invalidated = []

            class FakeTopologyManager:
                def invalidate(self):
                    invalidated.append(True)

            pane._topology_manager = FakeTopologyManager()
            client = pane._client
            await pane._on_disconnect_click()
            assert invalidated == [True]
            assert client.closed is False  # raw client untouched on this path

        asyncio.run(drive())

    def test_disconnect_swallows_client_close_errors(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            client = await _connect(pane)

            def boom():
                raise RuntimeError("close failed")

            client.close = boom
            await pane._on_disconnect_click()  # must not raise
            assert pane._client is None

        asyncio.run(drive())

    def test_subscribe_failure_reported_redacted(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            pane._pubsub = ExplodingSubscribe()
            pane._channel_input.value = "news"
            await pane._on_subscribe()
            status = pane._status.controls[1].value
            assert "Subscribe failed" in status
            assert "hunter2" not in status  # redacted
            # The pane records the channel before the widget call (no rollback).
            assert pane._channels == ["news"]

        asyncio.run(drive())

    def test_unsubscribe_input_validation_edges(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_pubsub_start()
            pane._channel_input.value = "   "
            await pane._on_unsubscribe()
            assert "Type a channel name" in pane._status.controls[1].value
            pane._channel_input.value = "ghost"
            await pane._on_unsubscribe()
            assert "Not subscribed" in pane._status.controls[1].value

        asyncio.run(drive())

    def test_unsubscribe_failure_reported_redacted(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            ps = ExplodingUnsubscribe()
            ps.subscribe("news")
            pane._pubsub = ps
            pane._channels.append("news")
            pane._channel_input.value = "news"
            await pane._on_unsubscribe()
            status = pane._status.controls[1].value
            assert "Unsubscribe failed" in status
            assert "hunter2" not in status  # redacted
            # The pane removes the channel before the widget call (no rollback).
            assert pane._channels == []

        asyncio.run(drive())

    def test_pubsub_stop_guard_when_idle(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        asyncio.run(pane._on_pubsub_stop())  # no widget → no-op

    def test_parse_min_duration_negative_raises(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.build()
        pane._min_dur_input.value = "-5"
        with pytest.raises(ValueError):
            pane._parse_min_duration()
        pane._min_dur_input.value = "  "
        assert pane._parse_min_duration() is None
        pane._min_dur_input.value = "120"
        assert pane._parse_min_duration() == 120

    def test_live_filter_failure_reported_redacted(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            await pane._on_slowlog_start()
            pane._slowlog = ExplodingSetFilter()
            pane._min_dur_input.value = "10"
            await pane._on_apply_filters()
            status = pane._status.controls[1].value
            assert "Filter update failed" in status
            assert "hunter2" not in status  # redacted

        asyncio.run(drive())

    def test_slowlog_start_guard_when_busy(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            pane._busy_sl = True
            await pane._on_slowlog_start()  # guard: no widget built
            assert sl_made == []
            pane._busy_sl = False
            # Already-running guard.
            await pane._on_slowlog_start()
            task_count = len(sl_made)
            await pane._on_slowlog_start()
            assert len(sl_made) == task_count

        asyncio.run(drive())

    def test_slowlog_start_failure_reported_redacted(self, tmp_path):
        pane, _, sl_made = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)

            def flaky(**kw):
                w = FakeSlowLog(**kw)
                sl_made.append(w)
                w.start_error = ConnectionError("boom (password=hunter2)")
                return w

            pane._slowlog_factory = flaky
            await pane._on_slowlog_start()
            status = pane._status.controls[1].value
            assert "Slow-log start failed" in status
            assert "hunter2" not in status  # redacted
            assert pane._slowlog is None
            assert not pane._sl_start_btn.disabled  # retry possible

        asyncio.run(drive())

    def test_slowlog_stop_guard_when_idle(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        asyncio.run(pane._on_slowlog_stop())  # no widget → no-op

    def test_start_poll_safely_without_loop(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())
        # Headless call outside a running loop → reports False, no task.
        assert pane._start_poll_safely() is False

    def test_ensure_poll_without_monitors_is_noop(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))

        async def drive():
            pane.attach(FakePage())
            await _connect(pane)
            pane._ensure_poll()  # no pubsub/slowlog running → no task
            assert pane._poll_task is None

        asyncio.run(drive())

    def test_drain_failures_reported_redacted(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))
        pane.attach(FakePage())

        async def drive():
            await _connect(pane)
            pane._pubsub = ExplodingGetter()
            pane._slowlog = ExplodingGetter()
            await pane._drain_once()
            status = pane._status.controls[1].value
            assert "drain failed" in status
            assert "hunter2" not in status  # redacted

        asyncio.run(drive())

    def test_safe_update_swallows_page_errors(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))

        class ExplodingPage(FakePage):
            def update(self):
                raise RuntimeError("page gone")

        pane.attach(ExplodingPage())  # must not raise
        pane._safe_update()  # must not raise

    def test_close_swallows_widget_stop_errors(self, tmp_path):
        pane, _, _ = build_pane(tmp_path, profiles=(PROFILE,))

        async def drive():
            pane.attach(FakePage())
            await _connect(pane)
            pane._pubsub = ExplodingStop()
            pane._slowlog = ExplodingStop()
            pane.close()  # must not raise
            assert pane._pubsub is None and pane._slowlog is None

        asyncio.run(drive())


# --------------------------------------------------------------------------- #
# Live integration — real redis-server + the real M7 backend widgets            #
# --------------------------------------------------------------------------- #

try:
    import redis as _redis_mod
except Exception:  # pragma: no cover - env-dependent
    _redis_mod = None


def _server_binary():
    import shutil

    return shutil.which("redis-server")


@pytest.mark.skipif(_redis_mod is None or not _server_binary(), reason="redis-server binary required")
class TestLiveRedisIntegration:
    """End-to-end through the real PubSubWidget/SlowLogWidget + Flet pane.

    Uses a private redis-server on an ephemeral port with persistence off —
    exactly like test_visualization_flet.py; never touches a shared server.
    """

    @staticmethod
    def _free_port() -> int:
        import socket

        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
        finally:
            s.close()

    @staticmethod
    def _wait_ready(proc, client, timeout=8.0) -> None:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError(f"redis-server exited rc={proc.returncode}")
            try:
                client.ping()
                return
            except Exception as exc:
                last = exc
                time.sleep(0.05)
        raise AssertionError(f"redis-server not ready: {last}")

    @pytest.fixture()
    def live(self):
        import subprocess
        import tempfile

        port = self._free_port()
        tmpdir = tempfile.mkdtemp(prefix="fmon_it_")
        proc = subprocess.Popen(
            [_server_binary(), "--port", str(port), "--save", "",
             "--appendonly", "no", "--dir", tmpdir],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        client = _redis_mod.Redis(host="127.0.0.1", port=port, db=0)
        try:
            self._wait_ready(proc, client)
            yield proc, client, port
        finally:
            try:
                client.close()
            except Exception:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                proc.kill()

    async def _wait_for(self, pred, timeout=10.0, interval=0.05):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            await asyncio.sleep(interval)
        return pred()

    def test_live_pubsub_and_slowlog_flow_into_transcripts(self, tmp_path, live):
        proc, server, port = live

        profile = ConnectionProfile(name="live", host="127.0.0.1", port=port)
        pane = fmon.MonitoringPane(
            connection_manager=make_manager(tmp_path, (profile,)),
            poll_seconds=0.05,
        )
        pane.build()
        pub = _redis_mod.Redis(host="127.0.0.1", port=port, db=0)
        channel = "flet.m7.it"

        async def drive():
            page = FakePage()
            pane.attach(page)
            # Real TopologyConnectionManager connect path (not injected).
            await pane._on_connect_click()
            assert "Connected to 127.0.0.1:" in pane._connection_status.controls[1].value

            # ---- Pub/Sub: real widget thread → queue → drain task ---- #
            pane._channel_input.value = channel
            await pane._on_subscribe()
            await pane._on_pubsub_start()

            async def publish():  # repeat until the listener is live
                while not pane._ps_lines and time.monotonic() < start + 8:
                    await asyncio.to_thread(pub.publish, channel, "hello")
                    await asyncio.sleep(0.05)

            start = time.monotonic()
            await publish()
            assert pane._ps_lines, _line_texts(pane._ps_view)
            for line in pane._ps_lines:
                assert re.fullmatch(rf"\[{ISO_Z}\] {re.escape(channel)}: hello", line)

            # Unsubscribe takes effect live: no further messages for it.
            pane._channel_input.value = channel
            await pane._on_unsubscribe()
            await asyncio.to_thread(pub.publish, channel, "ignored")
            await asyncio.sleep(0.4)
            assert all("ignored" not in line for line in pane._ps_lines)

            # ---- Slow log: real threshold + busy EVAL → formatted entry --- #
            server.config_set("slowlog-log-slower-than", 1000)  # µs
            try:
                await pane._on_slowlog_start()
                await asyncio.to_thread(
                    server.eval, "local x=0 for i=1,3e6 do x=x+i end return x", 0
                )

                async def pump():  # drain task covers UI; widget polls at 2 s
                    return await self._wait_for(lambda: bool(pane._sl_lines), timeout=10)

                assert await pump(), _line_texts(pane._sl_view)
                line = pane._sl_lines[0]
                assert re.fullmatch(rf"\[{ISO_Z}\] id=\d+ duration=\d+ms CMD: .*", line)

                # Filtering live: a threshold above reality yields nothing new.
                pane._min_dur_input.value = "100000"  # 100 s in ms
                await pane._on_apply_filters()
                before_sl = len(pane._sl_lines)
                await asyncio.to_thread(
                    server.eval, "local x=0 for i=1,3e6 do x=x+i end return x", 0
                )
                await asyncio.sleep(2.5)  # longer than one widget poll
                assert len(pane._sl_lines) == before_sl
            finally:
                server.config_set("slowlog-log-slower-than", 10000)

        try:
            asyncio.run(drive())
        finally:
            pane.close()
            try:
                pub.close()
            except Exception:
                pass
            server.shutdown(now=True, save=False)

    @staticmethod
    def _line_texts_ok(view) -> bool:
        return any(getattr(c, "value", "").startswith("[") for c in view.controls)
