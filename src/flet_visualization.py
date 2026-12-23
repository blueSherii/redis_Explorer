"""Flet visualization pane — live charts + server-info dashboard (t_f30a2af9).

Port of the Tkinter M5 chart dashboard (``src/ui/chart_dashboard.py``) to
the Flet shell, fulfilling the MANIFEST §1 "charts refresh with real data"
intent without any Tk or canvas widget:

* Three live charts — memory usage (used/peak MB), key-type distribution
  and TTL-bucket analysis — owned by a headless
  :class:`~src.visualization.live_dashboard.VisualizationController`.  The
  controller's matplotlib Figures are encoded to PNG bytes (Agg) and shown
  through ``ft.Image(src=...)``, the direct equivalent of embedding the
  figure in a ``FigureCanvasTkAgg``.
* A server-info panel rendering the curated ``INFO`` rows (version, uptime,
  clients, memory, ops/sec, hit rate, keyspace).
* Data source is one shared lazily built ConnectionManager; the profile
  dropdown feeds the same TopologyConnectionManager path the key browser
  uses.  Connecting triggers an immediate refresh so charts show real data
  right away; Auto-refresh re-polls on a fixed interval (asyncio task, the
  Flet equivalent of Tk's ``after()`` loop) and stops on disconnect, toggle
  off, or leaving the section (:meth:`detach`).
* Errors never open dialogs (MANIFEST §8): connection and polling failures
  land on the status bar; a failed poll keeps the previous plots on screen
  (controller error contract).

Headless-safe: constructing and ``build()``-ing the pane touches no display
— flet controls are plain objects until the shell mounts them::

    uv run python -c "import src.flet_visualization as m; print(m.VisualizationPane().build().data)"
"""

from __future__ import annotations

import asyncio
import datetime as _dt
from typing import Any, Callable, Optional

import flet as ft

from src.connection.profiles import ConnectionProfile, redact
from src.connection.ui.manager import ConnectionManager
from src.visualization.live_dashboard import VisualizationController, render_figure_png

__all__ = ["VisualizationPane", "DEFAULT_REFRESH_SECONDS"]

#: Default auto-refresh period in seconds (the dashboard cadence).
DEFAULT_REFRESH_SECONDS = 5.0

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


class VisualizationPane:
    """Charts + server-info section bound to the shared connection state.

    Args:
        connection_manager: Profile store; one lazily built instance is
            shared with the other panes when omitted.
        connect: ``(profile) -> redis client`` factory (default builds a
            TopologyConnectionManager from *profile* — standalone, Sentinel
            or Cluster — and pings it once).  Injected in tests.
        controller: :class:`VisualizationController` override for tests;
            the default one reads ``self._client`` on every refresh.
        refresh_seconds: Auto-refresh interval when the checkbox is on.
    """

    def __init__(
        self,
        connection_manager: Optional[ConnectionManager] = None,
        *,
        connect: Optional[Callable[[ConnectionProfile], Any]] = None,
        controller: Optional[VisualizationController] = None,
        refresh_seconds: float = DEFAULT_REFRESH_SECONDS,
    ) -> None:
        self._manager = connection_manager if connection_manager is not None else ConnectionManager()
        self._connect = connect if connect is not None else self._connect_profile
        self._topology_manager: Any = None
        self._client: Any = None

        self._controller = controller if controller is not None else VisualizationController(
            get_client=lambda: self._client
        )
        self._refresh_seconds = float(refresh_seconds)

        self._page: Any = None
        self._busy = False
        self._auto_enabled = False
        self._auto_task: Optional[asyncio.Task] = None

        # --- controls ---------------------------------------------------- #
        self._profiles: ft.Dropdown = ft.Dropdown(
            label="Profile",
            width=240,
            tooltip="Connection profile used for the live sample",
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
        self._connection_status: ft.Row = _status("Not connected — charts fill in after Connect")

        self._refresh_btn: ft.Button = ft.Button(
            "Refresh", icon=ft.Icons.REFRESH, on_click=self._on_refresh_click
        )
        self._auto_checkbox: ft.Checkbox = ft.Checkbox(
            label=f"Auto-refresh ({self._refresh_seconds:g}s)",
            on_change=self._on_auto_toggled,
        )
        self._last_refresh_text: ft.Text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        # Chart holders swap between a placeholder Text and an ft.Image of
        # the controller's Figure (PNG bytes) on every paint.
        self._memory_holder: ft.Container = self._chart_holder("No data yet — connect to Redis")
        self._key_dist_holder: ft.Container = self._chart_holder("No data yet — connect to Redis")
        self._ttl_holder: ft.Container = self._chart_holder("No data yet — connect to Redis")

        self._info_rows: ft.Column = ft.Column(
            [ft.Text("Press Refresh after connecting.", size=12, italic=True,
                     color=ft.Colors.ON_SURFACE_VARIANT)],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

        self._status: ft.Row = _status("Connect to a Redis server, then press Refresh.")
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
                            ft.Text("Visualization", size=20, weight=ft.FontWeight.BOLD),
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
                            self._refresh_btn,
                            self._auto_checkbox,
                            ft.Container(expand=True),
                            self._last_refresh_text,
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            ft.Column(
                                [
                                    self._memory_holder,
                                    self._key_dist_holder,
                                    self._ttl_holder,
                                ],
                                width=760,
                                spacing=14,
                                scroll=ft.ScrollMode.AUTO,
                                expand=True,
                            ),
                            ft.VerticalDivider(width=1),
                            ft.Column(
                                [
                                    ft.Text("Server Info", size=15, weight=ft.FontWeight.W_600),
                                    ft.Divider(height=1),
                                    self._info_rows,
                                ],
                                width=420,
                                spacing=8,
                            ),
                        ],
                        expand=True,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    self._status,
                ],
                expand=True,
                spacing=12,
            )
        return self._root

    def attach(self, page: ft.Page) -> None:
        """Bind to the live page; repaint cached data and resume auto."""
        self._page = page
        self.refresh_profiles()
        self._paint()
        # Resuming with the checkbox still ticked keeps auto-refresh alive
        # across section switches (detach stopped the task, not the intent).
        if self._auto_enabled and self._client is not None:
            self._start_auto()

    def detach(self) -> None:
        """Leaving the section: stop the background poll (paint-free)."""
        self._cancel_auto()
        self._page = None

    def close(self) -> None:
        """Release the chart figures (pane teardown, e.g. app shutdown)."""
        self._cancel_auto()
        self._controller.close()

    def refresh_profiles(self) -> list[str]:
        """Reload profile names from the shared manager."""
        profiles = [p.name for p in self._manager.profiles()]
        self._profiles.options = [ft.dropdown.Option(p) for p in profiles]
        if self._profiles.value not in profiles:
            self._profiles.value = profiles[0] if profiles else None
        self._set_disabled_profiles(not profiles)
        return profiles

    def _set_disabled_profiles(self, disabled: bool) -> None:
        self._profiles.disabled = disabled
        self._connect_btn.disabled = disabled

    # ------------------------------------------------------------------ #
    # Connection (same topology path as the key browser pane)            #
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
        """Run blocking Redis/topology work off the UI event loop."""
        return await asyncio.to_thread(fn)

    async def _on_connect_click(self, e: Any = None) -> None:
        if self._busy or self._client is not None:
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

        self._busy = True
        self._connect_btn.disabled = True
        self._profiles.disabled = True
        self._connection_status = _status(f"Connecting to {profile.host}:{profile.port} ...", "info")
        self._safe_update()

        try:
            client = await self._run_deferred(lambda: self._connect(profile))
        except Exception as exc:
            self._busy = False
            self._connect_btn.disabled = False
            self._profiles.disabled = False
            self._connection_status = _status(
                f"Connect failed — {redact(str(exc))}", "error"
            )
            self._safe_update()
            return

        self._client = client
        self._busy = False
        self._disconnect_btn.disabled = False
        self._connection_status = _status(
            f"Connected to {profile.host}:{profile.port}/{profile.db}", "success"
        )
        self._safe_update()
        # First real sample immediately: charts render live data on connect.
        await self._do_refresh()
        if self._auto_enabled:
            self._start_auto()

    async def _on_disconnect_click(self, e: Any = None) -> None:
        if self._busy or self._client is None:
            return
        self._cancel_auto()
        self._busy = True
        self._disconnect_btn.disabled = True
        client, manager = self._client, self._topology_manager
        self._client = None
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
        self._controller.reset()
        self._busy = False
        self._connect_btn.disabled = False
        self._profiles.disabled = False
        self._disconnect_btn.disabled = True
        self._connection_status = _status("Disconnected")
        self._paint()

    # ------------------------------------------------------------------ #
    # Refresh plumbing                                                   #
    # ------------------------------------------------------------------ #

    async def _do_refresh(self) -> None:
        """One controller refresh off the loop, then repaint. Controller
        errors are contained (previous charts survive; status shows why)."""
        if self._busy:  # a connect/disconnect tick is mid-flight
            return
        self._busy = True
        self._refresh_btn.disabled = True
        try:
            result = await self._run_deferred(self._controller.refresh)
        finally:
            self._busy = False
            self._refresh_btn.disabled = False
        error = result.get("error") if isinstance(result, dict) else None
        if error:
            self._status = _status(error, "error")
        else:
            snapshot = self._controller.keyspace_snapshot
            scanned = f" · scanned {snapshot.scanned} keys" if snapshot else ""
            self._status = _status(
                f"Refreshed at {_dt.datetime.now():%H:%M:%S}"
                f" · {self._controller.refresh_count} refresh(es){scanned}",
                "success",
            )
        self._paint()

    async def _on_refresh_click(self, e: Any = None) -> None:
        await self._do_refresh()

    async def _on_auto_toggled(self, e: Any = None) -> None:
        # Read the checkbox control directly (not e.control) so the handler
        # is callable from tests as well as from flet events.
        self._auto_enabled = bool(self._auto_checkbox.value)
        if self._auto_enabled:
            if self._client is not None and self._page is not None:
                self._start_auto()
        else:
            await self._stop_auto()

    def _start_auto(self) -> None:
        """Spawn the poll task (must run on the page's event loop)."""
        if self._auto_task is not None and not self._auto_task.done():
            return
        self._auto_enabled = True
        self._auto_task = asyncio.get_running_loop().create_task(self._auto_loop())

    def _cancel_auto(self) -> None:
        task = self._auto_task
        self._auto_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _stop_auto(self) -> None:
        task, self._auto_task = self._auto_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _auto_loop(self) -> None:
        """Fixed-interval poll — the Flet equivalent of Tk's after() loop.
        Lives until toggled off, disconnected, or detached from the page."""
        try:
            while self._auto_enabled and self._client is not None and self._page is not None:
                await asyncio.sleep(self._refresh_seconds)
                if not (self._auto_enabled and self._client is not None and self._page is not None):
                    break
                await self._do_refresh()
        except asyncio.CancelledError:  # detach/toggle-off — expected
            raise
        finally:
            if self._auto_task is asyncio.current_task():
                self._auto_task = None

    # ------------------------------------------------------------------ #
    # Painting                                                           #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _chart_holder(placeholder: str) -> ft.Container:
        return ft.Container(
            content=ft.Text(placeholder, italic=True, color=ft.Colors.ON_SURFACE_VARIANT),
            alignment=ft.alignment.Alignment(0, 0),
            padding=10,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=8,
        )

    def _paint_charts(self) -> None:
        """Re-encode the controller Figures and swap them into holders.

        Called on every paint after data changes; with no successful
        refresh yet each holder keeps its placeholder text (no broken-image
        icon for empty bytes).
        """
        has_data = self._controller.refresh_count > 0
        targets = (
            (self._memory_holder, self._controller.memory_chart.fig),
            (self._key_dist_holder, self._controller.key_dist_chart.fig),
            (self._ttl_holder, self._controller.ttl_chart.fig),
        )
        for holder, fig in targets:
            if not has_data:
                continue  # keep placeholders until the first successful poll
            png = render_figure_png(fig)
            holder.content = ft.Image(src=png, fit=ft.BoxFit.CONTAIN)

    def _paint_info(self) -> None:
        rows = self._controller.server_rows
        if not rows:
            return  # keep placeholder until the first successful poll
        self._info_rows.controls = [
            ft.Row(
                [
                    ft.Text(label, width=190, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(value, size=12, weight=ft.FontWeight.W_500, selectable=True),
                ],
                spacing=8,
            )
            for label, value in rows
        ]
        snapshot = self._controller.keyspace_snapshot
        if snapshot is not None:
            extra = f"dbsize {snapshot.dbsize}" if snapshot.dbsize is not None else "dbsize n/a"
            if snapshot.truncated:
                extra += f" (distribution from capped scan of {snapshot.scanned} keys)"
            self._info_rows.controls.append(
                ft.Text(extra, size=11, italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
            )

    def _paint(self) -> None:
        """Repaint chart images + info rows from controller state."""
        if self._controller.refresh_count > 0 and not self._controller.last_error:
            ts = self._controller.last_refresh_at
            stamp = _dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else ""
            self._last_refresh_text.value = f"Last refresh {stamp}"
        elif self._controller.last_error and self._client is None:
            self._last_refresh_text.value = ""
        self._paint_charts()
        self._paint_info()
        self._safe_update()

    def _safe_update(self) -> None:
        if self._page is not None:
            try:
                self._page.update()
            except Exception:
                pass  # page gone mid-race (app closing)
