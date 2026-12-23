"""Flet key-browser pane — the Tk→Flet conversion of the Keys tab (card t_bf19d6e6).

Replaces :class:`src.key_browser.ui.tree_view.KeyBrowserTreeView` (the Tk M3
surface) with the same guarantees on a Flet page:

* **Tree view for key navigation** — Flet 1.1 has no TreeView control, so the
  tree is rendered from :func:`src.key_browser.ui.tree_model.flatten` as a
  ``ListView`` of indented rows: folders carry a chevron and toggle collapse
  state (kept across re-renders, like the Tk view's ``_collapsed`` set), keys
  select. The tree model and the session are reused verbatim — no forked
  listing/filtering logic.
* **Search / filter** — query field + substring/glob mode delegate to
  ``KeyBrowserSession.search`` (the backend's SCAN-based search), pruning
  semantics identical to the Tk view.
* **Value inspector** — selecting a key loads a ``KeyValue`` snapshot
  (``KeyBrowser.get_value``) and renders it per type: strings as selectable
  text, hashes/lists/sets/zsets as item rows (display-capped), streams as an
  entry count.
* **Delete + TTL edit** — delete goes through the session with an optional
  modal confirmation; the TTL editor sets (``EXPIRE``, ``>= 1`` only — a
  non-positive TTL would *delete* the key) or clears (``PERSIST``) the
  selected key's expiry.
* **Observer-driven repaint** — the pane subscribes to
  ``KeyBrowserSession`` observers exactly like the Tk view; blocking Redis
  work runs off the UI thread via ``asyncio.to_thread`` with observer repaint
  deferred until the handler finishes (same pattern as
  :mod:`src.flet_connections`).

Headless-safe: importing this module, constructing the pane and calling
``build()`` touch no display, no Flet session, no disk and no network
(``uv run python -c "from src.flet_key_browser import KeyBrowserPane"``).
The pane is a thin painter over the headless session controller — the whole
listing → search → inspect → TTL → delete loop is testable without a display.

Entry point for the app shell: ``src.flet_app.FletApp`` builds the pane for
the "keys" navigation section and calls :meth:`KeyBrowserPane.attach` on
selection, mirroring the connection pane.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Callable

import flet as ft

from src.connection.profiles import ConnectionProfile, ProfileStoreError, redact
from src.connection.ui.manager import ConnectionManager
from src.key_browser import KeyBrowser, KeyBrowserError, KeyValue
from src.key_browser.ui.session import KeyBrowserSession
from src.key_browser.ui.tree_model import FlatRow, flatten

__all__ = ["KeyBrowserPane"]

#: Status-line colours. ``info`` uses the theme-aware on-surface-variant
#: token so it stays readable in dark and light; error/ok are the semantic
#: red/green the whole app uses.
_STATUS_COLORS = {"error": "#B3261E", "ok": "#1A7F37", "info": ft.Colors.ON_SURFACE_VARIANT}

#: Maximum number of value items rendered in the inspector. Huge collections
#: stay intact in Redis; the display is capped so the UI never freezes.
MAX_VALUE_ITEMS = 500

#: Search modes offered in the toolbar (values match ``SearchMode.value``).
_SEARCH_MODES = ("substring", "glob")


class KeyBrowserPane:
    """Flet equivalent of the Tkinter key browser (MANIFEST §5 M3).

    Parameters
    ----------
    session:
        The :class:`KeyBrowserSession` to paint. A fresh one is created when
        omitted; pass one in to share state with other views or to drive the
        pane from tests.
    connection_manager:
        Supplies the connection-profile dropdown (the pane never talks to the
        store itself beyond ``profiles()``). A default manager is created when
        omitted — no I/O until :meth:`refresh_profiles` / connect.
    connect:
        Injectable ``profile -> KeyBrowser`` factory (tests and live probes
        inject fakes). The default builds a real client through
        ``TopologyConnectionManager`` and fails fast on an unreachable server.
    confirm_deletion:
        Show a modal confirmation before deleting (default ``True``; the Tk
        view's ``messagebox.askyesno`` equivalent). ``False`` deletes
        immediately — handy for automation.
    """

    def __init__(
        self,
        session: KeyBrowserSession | None = None,
        *,
        connection_manager: ConnectionManager | None = None,
        connect: Callable[[ConnectionProfile], KeyBrowser] | None = None,
        confirm_deletion: bool = True,
    ) -> None:
        self._session = session if session is not None else KeyBrowserSession()
        self._connection_manager = (
            connection_manager
            if connection_manager is not None
            else ConnectionManager()
        )
        self._connect = connect if connect is not None else self._connect_profile
        self._confirm_deletion = confirm_deletion

        self._page: ft.Page | None = None
        self._browser: KeyBrowser | None = None
        self._topology_manager: Any | None = None
        self._profiles: list[ConnectionProfile] = []
        self._collapsed: set[str] = set()
        self._selected_path: str | None = None
        self._snapshot: KeyValue | None = None
        self._dialog: ft.AlertDialog | None = None
        #: Set while a blocking session op runs in a worker thread: the
        #: observer skips its repaint (the handler repaints after the await),
        #: so control-tree mutation stays on the event-loop thread.
        self._deferred = False
        #: Root control returned by :meth:`build` (cached so the shell and
        #: tests can verify what is mounted without rebuilding).
        self._root: ft.Control | None = None

        # -- controls (built once, assembled in build()) ---------------------
        self._profile_dropdown = ft.Dropdown(label="Profile", width=220, options=[])
        self._connect_button = ft.FilledButton("Connect", on_click=self._on_connect_click)
        self._disconnect_button = ft.OutlinedButton(
            "Disconnect", on_click=self._on_disconnect_click
        )
        self._conn_status = ft.Text("Not connected", size=12, color=_STATUS_COLORS["info"])
        self._search_field = ft.TextField(
            label="Search keys…", expand=True, on_submit=self._on_apply_search
        )
        self._mode_dropdown = ft.Dropdown(
            label="Mode",
            width=130,
            value=_SEARCH_MODES[0],
            options=[ft.dropdown.Option(m) for m in _SEARCH_MODES],
        )
        self._tree_list = ft.ListView(expand=True, spacing=0, auto_scroll=False)
        self._ttl_field = ft.TextField(
            label="TTL (seconds)", width=150, keyboard_type=ft.KeyboardType.NUMBER
        )
        self._inspector_host = ft.Column(expand=True, spacing=8, scroll=ft.ScrollMode.AUTO)
        self._status_text = ft.Text(
            self._session.status, size=12, color=_STATUS_COLORS["info"]
        )

    # -- public surface --------------------------------------------------------

    @property
    def session(self) -> KeyBrowserSession:
        """The session controller this pane paints (tests inspect it)."""
        return self._session

    def attach(self, page: ft.Page) -> None:
        """Bind to *page*, subscribe to session updates, load profiles.

        Called by the app shell on every selection of this section (same
        lifecycle as :meth:`src.flet_connections.ConnectionPane.attach`).
        Never raises for store problems — they land in the status line.
        """
        self._page = page
        self._session.add_observer(self._on_session_update)
        self.refresh_profiles()
        self._repaint()

    def refresh_profiles(self) -> None:
        """Reload the profile dropdown from the connection store."""
        error: str | None = None
        try:
            profiles = self._connection_manager.profiles()
        except ProfileStoreError as exc:
            profiles, error = [], redact(str(exc))
        self._profiles = profiles
        names = [p.name for p in profiles]
        self._profile_dropdown.options = [ft.dropdown.Option(n) for n in names]
        if self._profile_dropdown.value not in names:
            self._profile_dropdown.value = names[0] if names else None
        if error is not None:
            self._set_status(f"Could not load profiles: {error}", kind="error")
        self._update()

    def build(self) -> ft.Control:
        """Return the pane's root control (call once; the shell mounts it)."""
        header = ft.Row(
            [
                ft.Text("Key Browser", size=18, weight=ft.FontWeight.BOLD),
                ft.Container(expand=True),
                self._conn_status,
                self._profile_dropdown,
                self._connect_button,
                self._disconnect_button,
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        )
        toolbar = ft.Row(
            [
                self._search_field,
                self._mode_dropdown,
                ft.FilledButton("Apply", on_click=self._on_apply_search),
                ft.OutlinedButton("Clear", on_click=self._on_clear_search_click),
                ft.OutlinedButton("Refresh", on_click=self._on_refresh_click),
                ft.FilledButton(
                    "Delete Selected",
                    on_click=self._on_delete_click,
                    style=ft.ButtonStyle(bgcolor="#B3261E", color="#FFFFFF"),
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
        )
        body = ft.Row(
            [
                ft.Container(
                    expand=3,
                    padding=ft.Padding(left=4, top=4, right=4, bottom=4),
                    content=self._tree_list,
                ),
                ft.VerticalDivider(width=1),
                ft.Container(
                    expand=2,
                    padding=ft.Padding(left=12, top=8, right=12, bottom=8),
                    content=self._inspector_host,
                ),
            ],
            expand=True,
            spacing=0,
        )
        self._root = ft.Column(
            [header, ft.Divider(height=1), toolbar, body, self._status_text],
            expand=True,
            spacing=8,
        )
        return self._root

    # -- connection ------------------------------------------------------------

    def _connect_profile(self, profile: ConnectionProfile) -> KeyBrowser:
        """Default connect: profile → live, pinged :class:`KeyBrowser`."""
        from src.connection.topology import TopologyConnectionManager

        manager = TopologyConnectionManager(profile)
        try:
            client = manager.client()
            client.ping()  # fail fast — a dead server must not open a pane
        except Exception:
            manager.invalidate()
            raise
        self._topology_manager = manager
        return KeyBrowser(client)

    async def _on_connect_click(self, e: Any = None) -> None:
        profile = self._selected_profile()
        if profile is None:
            self._set_status("Select a connection profile first.", kind="error")
            return
        self._connect_button.disabled = True
        self._set_conn_status(f"Connecting to {profile.name}…", kind="info")
        self._update()
        try:
            browser = await self._run_deferred(self._connect, profile)
        except Exception as exc:
            self._connect_button.disabled = False
            self._set_conn_status("Not connected", kind="info")
            self._set_status(f"Connect failed: {redact(str(exc))}", kind="error")
            return
        self._browser = browser
        try:
            await self._run_deferred(self._session.attach, browser)
        finally:
            self._connect_button.disabled = False
        self._set_conn_status(
            f"Connected — {profile.name} ({profile.host}:{profile.port})", kind="ok"
        )
        self._repaint()

    def _on_disconnect_click(self, e: Any = None) -> None:
        browser, self._browser = self._browser, None
        if browser is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - best effort
                browser.close()
        if self._topology_manager is not None:
            self._topology_manager.invalidate()
            self._topology_manager = None
        self._session.attach(None)  # no I/O while disconnected
        self._selected_path = None
        self._snapshot = None
        self._set_conn_status("Not connected", kind="info")
        self._repaint()

    def _selected_profile(self) -> ConnectionProfile | None:
        name = self._profile_dropdown.value
        if not name:
            return None
        for profile in self._profiles:
            if profile.name == name:
                return profile
        return None

    # -- search / filter / refresh ----------------------------------------------

    async def _on_apply_search(self, e: Any = None) -> None:
        if not self._session.connected:
            self._set_status("Connect to Redis first.", kind="error")
            return
        query = self._search_field.value or ""
        mode = self._mode_dropdown.value or _SEARCH_MODES[0]
        await self._run_deferred(self._session.search, query, mode)
        self._repaint()

    async def _on_clear_search_click(self, e: Any = None) -> None:
        await self._run_deferred(self._session.clear_filter)
        self._repaint()

    async def _on_refresh_click(self, e: Any = None) -> None:
        if not self._session.connected:
            self._set_status("Connect to Redis first.", kind="error")
            return
        await self._run_deferred(self._session.refresh)
        self._repaint()

    # -- selection / value inspector ---------------------------------------------

    def _toggle_folder(self, path: str) -> None:
        """Collapse/expand a folder; state survives re-renders (Tk parity)."""
        if path in self._collapsed:
            self._collapsed.discard(path)
        else:
            self._collapsed.add(path)
        self._render_tree()
        self._update()

    async def _on_key_click(self, path: str) -> None:
        self._selected_path = path
        self._session.select(path)
        self._snapshot = None
        self._repaint()
        snapshot = await self._run_deferred(self._session.inspect, path)
        if self._selected_path == path:  # selection may have moved on
            self._snapshot = snapshot
            if snapshot is not None:
                self._ttl_field.value = (
                    "" if snapshot.ttl is None else str(snapshot.ttl)
                )
            self._render_inspector()
            self._render_status()
            self._update()

    def _render_inspector(self) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            self._inspector_host.controls = [
                ft.Text(
                    "Select a key to inspect its value.",
                    italic=True,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            ]
            return
        ttl_text = "persistent" if snapshot.ttl is None else f"{snapshot.ttl}s"
        header = ft.Row(
            [
                ft.Text(
                    snapshot.name,
                    size=14,
                    weight=ft.FontWeight.BOLD,
                    expand=True,
                ),
                ft.Text(f"{snapshot.key_type} · TTL {ttl_text}", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        ttl_row = ft.Row(
            [
                self._ttl_field,
                ft.FilledButton("Set TTL", on_click=self._on_set_ttl_click),
                ft.OutlinedButton("Clear TTL", on_click=self._on_clear_ttl_click),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
        )
        self._inspector_host.controls = [
            header,
            ft.Divider(height=1),
            self._build_value_body(snapshot),
            ft.Divider(height=1),
            ttl_row,
        ]

    def _build_value_body(self, snapshot: KeyValue) -> ft.Control:
        """Render the value payload for its type (display-capped)."""
        value = snapshot.value
        if snapshot.key_type == "string":
            if value is None:
                return ft.Text("(empty)", italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
            return ft.Text(value, size=13, selectable=True)
        if snapshot.key_type == "hash":
            return self._build_item_list([f"{k} = {v}" for k, v in sorted(value.items())])
        if snapshot.key_type in ("list", "set"):
            return self._build_item_list(list(value))
        if snapshot.key_type == "zset":
            return self._build_item_list([f"{m} — {s:g}" for m, s in value])
        if snapshot.key_type == "stream":
            return ft.Text(f"stream with {value} entries", size=13)
        return ft.Text(
            f"(no value reader for type {snapshot.key_type!r})",
            italic=True,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

    @staticmethod
    def _build_item_list(items: list[str]) -> ft.Control:
        total = len(items)
        shown = items[:MAX_VALUE_ITEMS]
        rows: list[ft.Control] = [
            ft.Text(item, size=12, selectable=True) for item in shown
        ]
        if total > MAX_VALUE_ITEMS:
            rows.append(
                ft.Text(
                    f"… {total - MAX_VALUE_ITEMS} more (capped for display)",
                    italic=True,
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )
        if not rows:
            rows.append(ft.Text("(empty)", italic=True, color=ft.Colors.ON_SURFACE_VARIANT))
        return ft.Column(rows, scroll=ft.ScrollMode.AUTO, spacing=2, expand=True)

    # -- TTL editing --------------------------------------------------------------

    async def _on_set_ttl_click(self, e: Any = None) -> None:
        key = self._session.selected_key
        if key is None:
            self._set_status("Select a key to edit its TTL first.", kind="error")
            return
        raw = (self._ttl_field.value or "").strip()
        try:
            seconds = int(raw)
        except ValueError:
            self._set_status(
                f"TTL must be a whole number of seconds, got {raw!r}", kind="error"
            )
            return
        changed = await self._run_deferred(self._session.edit_ttl, key, seconds)
        if changed:
            await self._refresh_snapshot(key)
        self._repaint()

    async def _on_clear_ttl_click(self, e: Any = None) -> None:
        key = self._session.selected_key
        if key is None:
            self._set_status("Select a key to edit its TTL first.", kind="error")
            return
        changed = await self._run_deferred(self._session.edit_ttl, key, None)
        if changed:
            await self._refresh_snapshot(key)
        self._repaint()

    async def _refresh_snapshot(self, key: str) -> None:
        """Re-read the value after a TTL edit so the display stays truthful."""
        snapshot = await self._run_deferred(self._session.inspect, key)
        if self._selected_path == key:
            self._snapshot = snapshot
            if snapshot is not None:
                self._ttl_field.value = "" if snapshot.ttl is None else str(snapshot.ttl)

    # -- delete -------------------------------------------------------------------

    async def _on_delete_click(self, e: Any = None) -> None:
        key = self._session.selected_key
        if key is None:
            # The session records the "select a key first" hint (Tk parity).
            self._session.delete_selected()
            self._render_status()
            self._update()
            return
        if self._confirm_deletion and self._page is not None:
            self._show_delete_dialog(key)
            return
        await self._delete_key(key)

    def _show_delete_dialog(self, key: str) -> None:
        async def _confirm(_e: Any = None) -> None:
            self._close_dialog()
            await self._delete_key(key)

        def _cancel(_e: Any = None) -> None:
            self._close_dialog()

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("Delete key"),
            content=ft.Text(f"Delete {key!r} from Redis? This cannot be undone."),
            actions=[
                ft.TextButton("Cancel", on_click=_cancel),
                ft.FilledButton(
                    "Delete",
                    on_click=_confirm,
                    style=ft.ButtonStyle(bgcolor="#B3261E", color="#FFFFFF"),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._dialog = dialog
        self._page.show_dialog(dialog)

    def _close_dialog(self) -> None:
        dialog, self._dialog = self._dialog, None
        if dialog is None or self._page is None:
            return
        with contextlib.suppress(Exception):  # pragma: no cover - page may be gone
            dialog.open = False
            self._page.update()

    async def _delete_key(self, key: str) -> None:
        await self._run_deferred(self._session.delete_key, key)
        if self._selected_path == key:
            self._selected_path = None
            self._snapshot = None
        self._repaint()

    # -- rendering ------------------------------------------------------------------

    def _on_session_update(self, session: KeyBrowserSession) -> None:
        """Observer callback — repaint on every session state change."""
        if self._deferred:
            return  # handler repaints after its to_thread op completes
        self._repaint()

    def _repaint(self) -> None:
        """Single repaint entry point: tree + inspector + status."""
        if self._session.selected_key is None:
            self._selected_path = None
            self._snapshot = None
        self._render_tree()
        self._render_inspector()
        self._render_status()
        self._update()

    def _render_tree(self) -> None:
        rows = flatten(self._session.tree, collapsed=self._collapsed)
        controls: list[ft.Control] = []
        if not rows:
            controls.append(
                ft.Text(self._empty_text(), italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
            )
        for row in rows:
            controls.append(self._build_row(row))
        self._tree_list.controls = controls

    def _build_row(self, row: FlatRow) -> ft.Control:
        node = row.node
        if node.is_key:
            icon = ft.Icons.VPN_KEY
            label = node.label
            on_click = lambda e, p=node.path: self._on_key_click(p)
        else:
            icon = ft.Icons.EXPAND_MORE if row.expanded else ft.Icons.CHEVRON_RIGHT
            label = f"{node.label}/ ({node.key_count})"
            on_click = lambda e, p=node.path: self._toggle_folder(p)
        info = self._session.key_info.get(node.path)
        info_text = ""
        if info is not None:
            ttl_text = "persistent" if info.ttl is None else f"{info.ttl}s"
            info_text = f"{info.key_type} · {ttl_text}"
        selected = node.is_key and node.path == self._selected_path
        return ft.Container(
            on_click=on_click,
            ink=True,
            border_radius=4,
            padding=ft.Padding(left=6 + row.depth * 18, top=3, right=8, bottom=3),
            bgcolor="#2A1A7F37" if selected else None,
            content=ft.Row(
                [
                    ft.Icon(icon, size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(
                        label,
                        size=13,
                        weight=ft.FontWeight.BOLD if selected else ft.FontWeight.NORMAL,
                        expand=True,
                    ),
                    ft.Text(info_text, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _empty_text(self) -> str:
        if not self._session.connected:
            return "Not connected — choose a profile and press Connect."
        return "(no keys)"

    def _render_status(self) -> None:
        text = self._session.status
        lowered = text.lower()
        kind = "error" if ("failed" in lowered or "cannot" in lowered) else "info"
        self._set_status(text, kind=kind)

    def _set_status(self, text: str, kind: str = "info") -> None:
        self._status_text.value = text
        self._status_text.color = _STATUS_COLORS.get(kind, _STATUS_COLORS["info"])

    def _set_conn_status(self, text: str, kind: str = "info") -> None:
        self._conn_status.value = text
        self._conn_status.color = _STATUS_COLORS.get(kind, _STATUS_COLORS["info"])

    # -- plumbing --------------------------------------------------------------------

    async def _run_deferred(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run a blocking session op off the UI thread, deferring repaints.

        The session notifies observers from inside *fn* (worker thread); the
        ``_deferred`` flag makes those notifications skip their repaint — the
        calling handler repaints once, on the event-loop thread, after the
        await. Same threading contract as :mod:`src.flet_connections`.
        """
        self._deferred = True
        try:
            return await asyncio.to_thread(fn, *args)
        finally:
            self._deferred = False

    def _update(self) -> None:
        if self._page is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - page may be gone
                self._page.update()