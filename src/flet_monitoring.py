"""Flet monitoring pane — Pub/Sub monitor + slow-log viewer (t_c98a9790).

Port of the Tkinter M7 monitoring dashboard (``src/visualization/dashboard.py``)
to the Flet shell, reusing the M7 backend widgets unchanged in spirit:

* :class:`~src.visualization.pubsub_widget.PubSubWidget` drives the Pub/Sub
  side — channel subscribe/unsubscribe, background listener thread, ISO-Z
  message stamps, ``[timestamp] channel: data`` lines per
  ``MANIFEST_CONTRACTS_M7.md``.
* :class:`~src.visualization.slowlog_widget.SlowLogWidget` drives the slow-log
  side — ``SLOWLOG GET`` polling with ``min_duration`` /
  ``command_contains`` filters, rendering the contract's
  ``[timestamp] id=42 duration=15ms CMD: GET key`` lines.

The pane itself never blocks the UI thread: every widget call that can touch a
socket or join a worker thread (``start``/``stop``/``subscribe``/``set_filter``)
runs through :meth:`_run_deferred` (``asyncio.to_thread``), and new messages /
entries are pulled into the transcripts by one asyncio drain task — the Flet
equivalent of Tk's ``after()`` loop — cancelled on stop, disconnect and
:meth:`detach`.

* Profiles come from the one lazily shared ConnectionManager; Connect pings
  through the same TopologyConnectionManager path the other panes use, and the
  resolved profile's host/port/db/credentials are handed to the backend widget
  factories (passwords stay in memory only — never rendered, redacted on errors).
* Errors never open dialogs (MANIFEST §8): everything lands on the status bar.

Headless-safe: constructing and ``build()``-ing the pane touches no display,
no disk and no network::

    uv run python -c "import src.flet_monitoring as m; print(m.MonitoringPane().build().data)"
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

import flet as ft

from src.connection.profiles import ConnectionProfile, redact
from src.connection.ui.manager import ConnectionManager
from src.visualization.pubsub_widget import PubSubWidget
from src.visualization.slowlog_widget import SlowLogWidget

__all__ = ["MonitoringPane", "DEFAULT_POLL_SECONDS", "MAX_TRANSCRIPT_LINES"]

#: Seconds between queue drains into the transcripts (the UI refresh cadence;
#: the widget threads do their own polling independently).
DEFAULT_POLL_SECONDS = 0.25

#: Transcript lines kept per sub-monitor before the oldest are dropped.
MAX_TRANSCRIPT_LINES = 500

_MONO = "monospace"

_STATUS_COLORS = {
    "idle": ft.Colors.ON_SURFACE_VARIANT,
    "info": ft.Colors.PRIMARY,
    "success": ft.Colors.GREEN_ACCENT_400,
    "error": ft.Colors.RED_ACCENT_400,
}


def _status(text: str, kind: str = "idle") -> ft.Row:
    """Status bar row with a coloured dot (shared visual language)."""
    color = _STATUS_COLORS.get(kind, _STATUS_COLORS["idle"])
    return ft.Row(
        [
            ft.Icon(ft.Icons.CIRCLE, size=10, color=color),
            ft.Text(text, italic=True, color=color, size=12, selectable=True),
        ],
        spacing=6,
    )


def _default_pubsub_factory(**conn: Any) -> PubSubWidget:
    """Build the M7 Pub/Sub backend from a resolved profile's connection args."""
    return PubSubWidget(**conn)


def _default_slowlog_factory(**conn: Any) -> SlowLogWidget:
    """Build the M7 slow-log backend from a resolved profile's connection args."""
    return SlowLogWidget(**conn)


class MonitoringPane:
    """Pub/Sub monitor + slow-log viewer bound to the shared connection store.

    Args:
        connection_manager: Profile store; one lazily built instance is
            shared with the other panes when omitted.
        connect: ``(profile) -> redis client`` factory used for the reach-
            ability ping on Connect (default: TopologyConnectionManager, same
            path as the visualization pane). Injected in tests.
        pubsub_factory / slowlog_factory: backend widget constructors called
            with ``host/port/db/username/password`` keywords from the
            resolved profile. Injected fakes must expose the same public
            surface as :class:`PubSubWidget` / :class:`SlowLogWidget`.
        poll_seconds: interval between transcript drains while a monitor runs.
        max_lines: per-transcript line cap (oldest lines are dropped).
    """

    def __init__(
        self,
        connection_manager: Optional[ConnectionManager] = None,
        *,
        connect: Optional[Callable[[ConnectionProfile], Any]] = None,
        pubsub_factory: Optional[Callable[..., Any]] = None,
        slowlog_factory: Optional[Callable[..., Any]] = None,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        max_lines: int = MAX_TRANSCRIPT_LINES,
    ) -> None:
        self._manager = (
            connection_manager if connection_manager is not None else ConnectionManager()
        )
        self._connect = connect if connect is not None else self._connect_profile
        self._pubsub_factory = pubsub_factory or _default_pubsub_factory
        self._slowlog_factory = slowlog_factory or _default_slowlog_factory
        self._poll_seconds = float(poll_seconds)
        self._max_lines = max(1, int(max_lines))

        # --- session state ------------------------------------------------ #
        self._page: Any = None
        self._client: Any = None
        self._topology_manager: Any = None
        self._profile: Optional[ConnectionProfile] = None
        self._busy_conn = False

        self._channels: list[str] = []          # ordered, de-duplicated
        self._pubsub: Any = None
        self._ps_lines: list[str] = []
        self._busy_ps = False

        self._filter_min_ms: Optional[int] = None
        self._filter_cmd: Optional[str] = None
        self._slowlog: Any = None
        self._sl_lines: list[str] = []
        self._busy_sl = False

        self._poll_task: Optional[asyncio.Task] = None

        # --- controls ------------------------------------------------------ #
        self._profiles: ft.Dropdown = ft.Dropdown(
            label="Profile",
            width=240,
            tooltip="Connection profile used for both monitors",
        )
        self._connect_btn: ft.Button = ft.Button(
            "Connect", icon=ft.Icons.LINK, on_click=self._on_connect_click
        )
        self._disconnect_btn: ft.Button = ft.Button(
            "Disconnect",
            icon=ft.Icons.LINK_OFF,
            disabled=True,
            on_click=self._on_disconnect_click,
        )
        self._connection_status: ft.Row = _status(
            "Not connected — start a monitor after Connect"
        )

        # Pub/Sub side
        self._channel_input: ft.TextField = ft.TextField(
            label="Channel",
            width=220,
            hint_text="news",
            on_submit=self._on_subscribe,
        )
        self._subscribe_btn: ft.Button = ft.Button(
            "Subscribe", icon=ft.Icons.SUBSCRIPTIONS, on_click=self._on_subscribe
        )
        self._unsubscribe_btn: ft.Button = ft.Button(
            "Unsubscribe", icon=ft.Icons.CLOSE, on_click=self._on_unsubscribe
        )
        self._channels_text: ft.Text = ft.Text(
            "Channels: none", size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            selectable=True,
        )
        self._ps_start_btn: ft.Button = ft.Button(
            "Start", icon=ft.Icons.PLAY_ARROW, disabled=True,
            on_click=self._on_pubsub_start,
        )
        self._ps_stop_btn: ft.Button = ft.Button(
            "Stop", icon=ft.Icons.STOP, disabled=True, on_click=self._on_pubsub_stop,
        )
        self._ps_count: ft.Text = ft.Text("Stopped", size=12, italic=True,
                                          color=ft.Colors.ON_SURFACE_VARIANT)
        self._ps_view: ft.ListView = ft.ListView(
            expand=True, spacing=0, auto_scroll=True, auto_scroll_animation=0, padding=8,
        )
        self._ps_view.controls = [
            ft.Text("No messages yet — start the monitor and publish to a "
                    "subscribed channel.", italic=True, size=12, data="_hint",
                    color=ft.Colors.ON_SURFACE_VARIANT)
        ]

        # Slow-log side
        self._min_dur_input: ft.TextField = ft.TextField(
            label="Min duration (ms)", width=150, hint_text="e.g. 10"
        )
        self._contains_input: ft.TextField = ft.TextField(
            label="Command contains", width=200, hint_text="e.g. KEYS", expand=True
        )
        self._apply_btn: ft.Button = ft.Button(
            "Apply filters", icon=ft.Icons.FILTER_ALT, on_click=self._on_apply_filters
        )
        self._sl_start_btn: ft.Button = ft.Button(
            "Start", icon=ft.Icons.PLAY_ARROW, disabled=True,
            on_click=self._on_slowlog_start,
        )
        self._sl_stop_btn: ft.Button = ft.Button(
            "Stop", icon=ft.Icons.STOP, disabled=True, on_click=self._on_slowlog_stop,
        )
        self._sl_count: ft.Text = ft.Text("Stopped", size=12, italic=True,
                                          color=ft.Colors.ON_SURFACE_VARIANT)
        self._sl_view: ft.ListView = ft.ListView(
            expand=True, spacing=0, auto_scroll=True, auto_scroll_animation=0, padding=8,
        )
        self._sl_view.controls = [
            ft.Text("No slow queries yet — start the viewer and run something "
                    "over the slow-log threshold.", italic=True, size=12, data="_hint",
                    color=ft.Colors.ON_SURFACE_VARIANT)
        ]

        self._status: ft.Row = _status(
            "Connect to a Redis server, then start a monitor."
        )
        self._root: Optional[ft.Column] = None

    # ------------------------------------------------------------------ #
    # Shell lifecycle                                                    #
    # ------------------------------------------------------------------ #

    def build(self) -> ft.Control:
        """Build the pane's control tree once (headless-safe)."""
        if self._root is None:
            self._root = ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Monitoring", size=20, weight=ft.FontWeight.BOLD),
                            ft.VerticalDivider(width=1),
                            self._connection_status,
                            ft.Container(expand=True),
                            self._profiles,
                            self._connect_btn,
                            self._disconnect_btn,
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Text("Pub/Sub Monitor", size=15,
                                            weight=ft.FontWeight.W_600),
                                    ft.Row(
                                        [
                                            self._channel_input,
                                            self._subscribe_btn,
                                            self._unsubscribe_btn,
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    self._channels_text,
                                    ft.Row(
                                        [
                                            self._ps_start_btn,
                                            self._ps_stop_btn,
                                            self._ps_count,
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Container(
                                        expand=True,
                                        content=self._ps_view,
                                        border_radius=6,
                                        border=ft.Border.all(1, ft.Colors.OUTLINE),
                                    ),
                                ],
                                width=680,
                                spacing=8,
                                expand=True,
                            ),
                            ft.VerticalDivider(width=1),
                            ft.Column(
                                [
                                    ft.Text("Slow Log Viewer", size=15,
                                            weight=ft.FontWeight.W_600),
                                    ft.Row(
                                        [
                                            self._min_dur_input,
                                            self._contains_input,
                                            self._apply_btn,
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Row(
                                        [
                                            self._sl_start_btn,
                                            self._sl_stop_btn,
                                            self._sl_count,
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Container(
                                        expand=True,
                                        content=self._sl_view,
                                        border_radius=6,
                                        border=ft.Border.all(1, ft.Colors.OUTLINE),
                                    ),
                                ],
                                width=560,
                                spacing=8,
                                expand=True,
                            ),
                        ],
                        expand=True,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                        spacing=16,
                    ),
                    self._status,
                ],
                expand=True,
                spacing=12,
            )
        return self._root

    def attach(self, page: ft.Page) -> None:
        """Bind to the live page; reload profiles and resume draining."""
        self._page = page
        self.refresh_profiles()
        # Running monitors keep queueing across section switches; re-attach
        # resumes the drain task so the backlog paints immediately.
        if self._client is not None and (self._pubsub or self._slowlog):
            self._start_poll_safely()
        self._safe_update()

    def detach(self) -> None:
        """Leaving the section: stop the drain task (widgets keep listening)."""
        self._cancel_poll()
        self._page = None

    def close(self) -> None:
        """Release the backend widgets (pane teardown, e.g. app shutdown).

        Synchronous by design — :meth:`stop` bounds its own join, so this is
        safe to call from the shell without an event loop.
        """
        self._cancel_poll()
        for widget in (self._pubsub, self._slowlog):
            if widget is not None:
                try:
                    widget.stop()
                except Exception:
                    pass
        self._pubsub = None
        self._slowlog = None

    def refresh_profiles(self) -> list[str]:
        """Reload profile names from the shared manager."""
        profiles = [p.name for p in self._manager.profiles()]
        self._profiles.options = [ft.dropdown.Option(key=p, text=p) for p in profiles]
        if self._profiles.value not in profiles:
            self._profiles.value = profiles[0] if profiles else None
        self._set_disabled_profiles(not profiles)
        return profiles

    def _set_disabled_profiles(self, disabled: bool) -> None:
        self._profiles.disabled = disabled
        self._connect_btn.disabled = disabled

    # ------------------------------------------------------------------ #
    # Connection (same topology path as the visualization pane)           #
    # ------------------------------------------------------------------ #

    def _connect_profile(self, profile: ConnectionProfile) -> Any:
        """Open a Redis client via TopologyConnectionManager and ping it."""
        from src.connection.topology import TopologyConnectionManager

        manager = TopologyConnectionManager(profile)
        try:
            client = manager.client()
            client.ping()  # fail fast before adopting the connection
        except Exception:
            manager.invalidate()
            raise
        self._topology_manager = manager
        return client

    @staticmethod
    async def _run_deferred(fn: Callable[[], Any]) -> Any:
        """Run blocking Redis/thread-joining widget work off the UI event loop."""
        return await asyncio.to_thread(fn)

    async def _on_connect_click(self, e: Any = None) -> None:
        if self._busy_conn or self._client is not None:
            return
        name = self._profiles.value
        if not name:
            self._connection_status = _status("No profile selected", "error")
            self._safe_update()
            return
        profile = next((p for p in self._manager.profiles() if p.name == name), None)
        if profile is None:
            self._connection_status = _status(f"Profile {name!r} not found", "error")
            self._safe_update()
            return

        self._busy_conn = True
        self._connect_btn.disabled = True
        self._profiles.disabled = True
        self._connection_status = _status(
            f"Connecting to {profile.host}:{profile.port} ...", "info"
        )
        self._safe_update()

        try:
            client = await self._run_deferred(lambda: self._connect(profile))
        except Exception as exc:
            self._busy_conn = False
            self._connect_btn.disabled = False
            self._profiles.disabled = False
            self._connection_status = _status(
                f"Connect failed — {redact(str(exc))}", "error"
            )
            self._safe_update()
            return

        self._client = client
        self._profile = profile
        self._busy_conn = False
        self._disconnect_btn.disabled = False
        for btn in (self._ps_start_btn, self._sl_start_btn):
            btn.disabled = False
        self._connection_status = _status(
            f"Connected to {profile.host}:{profile.port}/{profile.db}", "success"
        )
        self._safe_update()

    async def _on_disconnect_click(self, e: Any = None) -> None:
        if self._busy_conn or self._client is None:
            return
        self._cancel_poll()
        self._busy_conn = True
        self._disconnect_btn.disabled = True

        # Stop running monitors first so no widget thread outlives the session.
        for label, widget in (("Pub/Sub", self._pubsub), ("Slow log", self._slowlog)):
            if widget is not None:
                try:
                    await self._run_deferred(widget.stop)
                except Exception:
                    pass  # best effort — the socket goes away anyway
        self._pubsub = None
        self._slowlog = None

        client, manager = self._client, self._topology_manager
        self._client = None
        self._profile = None
        self._topology_manager = None

        def _close() -> None:
            if manager is not None:
                manager.invalidate()
                return
            try:
                client.close()  # injected clients in tests
            except Exception:
                pass

        await self._run_deferred(_close)
        self._busy_conn = False
        self._connect_btn.disabled = False
        self._profiles.disabled = False
        for btn in (self._ps_start_btn, self._sl_start_btn):
            btn.disabled = not self._profiles.options
        self._ps_stop_btn.disabled = True
        self._sl_stop_btn.disabled = True
        self._ps_count.value = "Stopped"
        self._sl_count.value = "Stopped"
        self._connection_status = _status("Disconnected")
        self._safe_update()

    # ------------------------------------------------------------------ #
    # Pub/Sub monitor                                                     #
    # ------------------------------------------------------------------ #

    async def _on_subscribe(self, e: Any = None) -> None:
        name = (self._channel_input.value or "").strip()
        if not name:
            self._status = _status("Type a channel name first", "error")
            self._safe_update()
            return
        if name in self._channels:
            self._status = _status(f"Already subscribed to {name!r}", "info")
            self._safe_update()
            return
        self._channels.append(name)
        widget = self._pubsub
        if widget is not None:
            try:
                await self._run_deferred(lambda: widget.subscribe(name))
            except Exception as exc:
                self._status = _status(
                    f"Subscribe failed — {redact(str(exc))}", "error"
                )
                self._safe_update()
                return
        self._channel_input.value = ""
        self._paint_channels()
        self._status = _status(f"Subscribed to {name!r}", "success")
        self._safe_update()

    async def _on_unsubscribe(self, e: Any = None) -> None:
        name = (self._channel_input.value or "").strip()
        if not name:
            self._status = _status("Type a channel name first", "error")
            self._safe_update()
            return
        if name not in self._channels:
            self._status = _status(f"Not subscribed to {name!r}", "info")
            self._safe_update()
            return
        self._channels.remove(name)
        widget = self._pubsub
        if widget is not None:
            try:
                await self._run_deferred(lambda: widget.unsubscribe(name))
            except Exception as exc:
                self._status = _status(
                    f"Unsubscribe failed — {redact(str(exc))}", "error"
                )
                self._safe_update()
                return
        self._channel_input.value = ""
        self._paint_channels()
        self._status = _status(f"Unsubscribed from {name!r}", "success")
        self._safe_update()

    def _paint_channels(self) -> None:
        self._channels_text.value = (
            "Channels: " + (", ".join(self._channels) if self._channels else "none")
        )

    async def _on_pubsub_start(self, e: Any = None) -> None:
        if self._busy_ps or self._pubsub is not None or self._client is None:
            return
        profile = self._profile
        assert profile is not None  # guarded by _client
        self._busy_ps = True
        self._ps_start_btn.disabled = True
        self._safe_update()

        try:
            widget = await self._run_deferred(
                lambda: self._pubsub_factory(
                    host=profile.host,
                    port=profile.port,
                    db=profile.db,
                    username=profile.username,
                    password=profile.password,
                )
            )
            if self._channels:
                widget.subscribe(*self._channels)  # queues for the listener thread
            await self._run_deferred(widget.start)
        except Exception as exc:
            self._busy_ps = False
            self._ps_start_btn.disabled = False
            self._status = _status(
                f"Pub/Sub start failed — {redact(str(exc))}", "error"
            )
            self._safe_update()
            return

        self._pubsub = widget
        self._busy_ps = False
        self._ps_stop_btn.disabled = False
        self._ps_count.value = f"Running · {len(self._channels)} channel(s)"
        channels = ", ".join(self._channels) if self._channels else "no channels yet"
        self._status = _status(f"Pub/Sub monitor started ({channels})", "success")
        self._ensure_poll()
        self._safe_update()

    async def _on_pubsub_stop(self, e: Any = None) -> None:
        if self._busy_ps or self._pubsub is None:
            return
        widget, self._pubsub = self._pubsub, None
        self._busy_ps = True
        self._ps_stop_btn.disabled = True
        self._ps_start_btn.disabled = True

        try:
            await self._run_deferred(widget.stop)
        except Exception as exc:  # pragma: no cover — stop swallows internally
            self._status = _status(
                f"Pub/Sub stop failed — {redact(str(exc))}", "error"
            )

        self._busy_ps = False
        self._ps_start_btn.disabled = self._client is None
        self._ps_count.value = f"Stopped · {len(self._ps_lines)} line(s)"
        self._status = _status("Pub/Sub monitor stopped")
        self._cancel_poll_if_idle()
        self._safe_update()

    # ------------------------------------------------------------------ #
    # Slow-log viewer                                                      #
    # ------------------------------------------------------------------ #

    def _parse_min_duration(self) -> Optional[int]:
        """Parse the ms filter field: blank → ``None``; invalid → ValueError."""
        raw = (self._min_dur_input.value or "").strip()
        if not raw:
            return None
        value = int(raw)  # ValueError bubbles to the caller
        if value < 0:
            raise ValueError("negative duration")
        return value

    async def _on_apply_filters(self, e: Any = None) -> None:
        try:
            min_ms = self._parse_min_duration()
        except ValueError:
            self._status = _status(
                "Min duration must be a non-negative integer number of milliseconds",
                "error",
            )
            self._safe_update()
            return
        contains = (self._contains_input.value or "").strip() or None
        self._filter_min_ms = min_ms
        self._filter_cmd = contains

        widget = self._slowlog
        if widget is not None:
            try:
                await self._run_deferred(
                    lambda: widget.set_filter(
                        min_duration=min_ms, command_contains=contains
                    )
                )
            except Exception as exc:
                self._status = _status(
                    f"Filter update failed — {redact(str(exc))}", "error"
                )
                self._safe_update()
                return
            parts = [
                f"≥{min_ms} ms" if min_ms is not None else "any duration",
                f"contains {contains!r}" if contains else "any command",
            ]
            self._status = _status(
                "Slow-log filters applied: " + " · ".join(parts), "success"
            )
        else:
            self._status = _status(
                "Filters saved — they apply when the slow log starts", "info"
            )
        self._safe_update()

    async def _on_slowlog_start(self, e: Any = None) -> None:
        if self._busy_sl or self._slowlog is not None or self._client is None:
            return
        profile = self._profile
        assert profile is not None  # guarded by _client
        self._busy_sl = True
        self._sl_start_btn.disabled = True
        self._safe_update()

        try:
            widget = await self._run_deferred(
                lambda: self._slowlog_factory(
                    host=profile.host,
                    port=profile.port,
                    db=profile.db,
                    username=profile.username,
                    password=profile.password,
                )
            )
            widget.set_filter(
                min_duration=self._filter_min_ms, command_contains=self._filter_cmd
            )
            await self._run_deferred(widget.start)
        except Exception as exc:
            self._busy_sl = False
            self._sl_start_btn.disabled = False
            self._status = _status(
                f"Slow-log start failed — {redact(str(exc))}", "error"
            )
            self._safe_update()
            return

        self._slowlog = widget
        self._busy_sl = False
        self._sl_stop_btn.disabled = False
        self._sl_count.value = self._slowlog_running_text()
        self._status = _status("Slow-log viewer started", "success")
        self._ensure_poll()
        self._safe_update()

    def _slowlog_running_text(self) -> str:
        filter_parts = []
        if self._filter_min_ms is not None:
            filter_parts.append(f"≥{self._filter_min_ms} ms")
        if self._filter_cmd:
            filter_parts.append(f"~{self._filter_cmd}")
        suffix = f" · filter: {' · '.join(filter_parts)}" if filter_parts else ""
        return f"Running{suffix}"

    async def _on_slowlog_stop(self, e: Any = None) -> None:
        if self._busy_sl or self._slowlog is None:
            return
        widget, self._slowlog = self._slowlog, None
        self._busy_sl = True
        self._sl_stop_btn.disabled = True
        self._sl_start_btn.disabled = True

        try:
            await self._run_deferred(widget.stop)
        except Exception as exc:  # pragma: no cover — stop swallows internally
            self._status = _status(
                f"Slow-log stop failed — {redact(str(exc))}", "error"
            )

        self._busy_sl = False
        self._sl_start_btn.disabled = self._client is None
        self._sl_count.value = f"Stopped · {len(self._sl_lines)} line(s)"
        self._status = _status("Slow-log viewer stopped")
        self._cancel_poll_if_idle()
        self._safe_update()

    # ------------------------------------------------------------------ #
    # Drain loop — the Flet equivalent of Tk's after() refresh             #
    # ------------------------------------------------------------------ #

    def _start_poll_safely(self) -> bool:
        """Resume draining only when an event loop is running (attach path)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False  # headless call — handlers/tests drive _drain_once
        self._ensure_poll()
        return True

    def _ensure_poll(self) -> None:
        """Spawn the drain task if a monitor runs and none is alive yet."""
        if self._pubsub is None and self._slowlog is None:
            return
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())

    def _cancel_poll(self) -> None:
        task = self._poll_task
        self._poll_task = None
        if task is not None and not task.done():
            task.cancel()

    def _cancel_poll_if_idle(self) -> None:
        if self._pubsub is None and self._slowlog is None:
            self._cancel_poll()

    async def _poll_loop(self) -> None:
        """Fixed-interval drain; lives until both monitors stop or detach."""
        try:
            while self._page is not None and (
                self._pubsub is not None or self._slowlog is not None
            ):
                await self._drain_once()
                await asyncio.sleep(self._poll_seconds)
        except asyncio.CancelledError:  # detach/stop — expected
            raise
        finally:
            if self._poll_task is asyncio.current_task():
                self._poll_task = None

    async def _drain_once(self) -> int:
        """Pull both widget queues once into the transcripts; return new lines.

        The widget getters only drain in-process queues, but they run through
        ``to_thread`` anyway so a wedged backend can never stall the UI loop.
        """
        added = 0
        if self._pubsub is not None:
            try:
                lines = await self._run_deferred(self._pubsub.get_formatted_messages)
            except Exception as exc:
                self._status = _status(
                    f"Pub/Sub drain failed — {redact(str(exc))}", "error"
                )
                lines = []
            if lines:
                self._append_lines(self._ps_view, self._ps_lines, lines)
                added += len(lines)
                self._ps_count.value = (
                    f"Running · {len(self._channels)} channel(s) · "
                    f"{len(self._ps_lines)} line(s)"
                )
        if self._slowlog is not None:
            try:
                lines = await self._run_deferred(self._slowlog.get_formatted_entries)
            except Exception as exc:
                self._status = _status(
                    f"Slow-log drain failed — {redact(str(exc))}", "error"
                )
                lines = []
            if lines:
                self._append_lines(self._sl_view, self._sl_lines, lines)
                added += len(lines)
                self._sl_count.value = (
                    f"{self._slowlog_running_text()} · {len(self._sl_lines)} line(s)"
                )
        if added:
            self._safe_update()
        return added

    def _append_lines(
        self, view: ft.ListView, lines: list[str], new: list[str]
    ) -> None:
        """Append contract-formatted lines, honouring the transcript cap."""
        if view.controls and getattr(view.controls[0], "data", "") == "_hint":
            view.controls = []  # drop the empty hint on first real line
        lines.extend(new)
        if len(lines) > self._max_lines:
            del lines[: -self._max_lines]
        fresh = [
            ft.Text(
                text,
                font_family=_MONO,
                size=12,
                selectable=True,
                no_wrap=True,
            )
            for text in new
        ]
        view.controls.extend(fresh)
        while len(view.controls) > self._max_lines:
            view.controls.pop(0)

    def _safe_update(self) -> None:
        if self._page is not None:
            try:
                self._page.update()
            except Exception:
                pass  # page gone mid-race (app closing)
