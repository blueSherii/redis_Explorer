"""Flet connection-manager pane — the Tk→Flet conversion of the Connections tab.

Task ``t_db42bf96`` replaces the Tkinter connection manager
(:mod:`src.connection.ui.dialog`) with a Flet equivalent rendered inside the
:class:`~src.flet_app.FletApp` shell. The pane provides:

* a list of saved connection profiles (name, topology, credential-free
  target summary) with per-row **Test / Edit / Delete** actions,
* an **Add / Edit connection** dialog covering the full profile schema —
  standalone, cluster and sentinel topologies, TLS, ACL credentials and
  timeouts,
* **connection testing** against a real Redis server (bounded, redacted),
* **save / load** through the existing profile store
  (``~/.redis_explorer/connections.json``).

Design notes (MANIFEST §4/§6 contract):

* **The data layer is reused, never duplicated.** Persistence, validation,
  redaction and the bounded live-test channel come from
  :mod:`src.connection.profiles`, :mod:`src.connection.ui.editor`
  (:class:`~src.connection.ui.editor.ConnectionEditorController`) and
  :mod:`src.connection.ui.manager` (:class:`~src.connection.ui.manager.
  ConnectionManager`). The persisted profile schema is unchanged.
* **Headless-safe** — importing this module, constructing
  :class:`ConnectionPane` / :class:`ConnectionEditorDialog` and calling
  :meth:`ConnectionPane.build` never touches a display, a Flet session, the
  disk or the network::

      uv run python -c "from src.flet_connections import ConnectionPane"

  Disk I/O happens only in :meth:`ConnectionPane.refresh` /
  :meth:`ConnectionPane.attach`, which the shell calls once a live
  :class:`flet.Page` exists. Both the manager and the TLS-path verification
  are injectable, so tests drive the whole pane against a temp-dir store.
* **Secret hygiene** — passwords are masked in the form (with an explicit
  reveal toggle), never rendered in the list, never logged, and every
  foreign reason string (store errors, test failures) passes through
  :func:`src.connection.profiles.redact` before reaching the UI.
* **Testing is off the UI thread** — event handlers are coroutines (flet 1.x
  awaits them) and the blocking Redis probe runs via
  :func:`asyncio.to_thread`, so an unreachable server never freezes the
  window. The probe itself stays bounded by
  :data:`~src.connection.client.DEFAULT_TEST_TIMEOUT`.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Callable

import flet as ft

from src.connection.client import ConnectionTestResult, describe_target
from src.connection.profiles import ConnectionProfile, ProfileStoreError, redact
from src.connection.topology import TopologyKind
from src.connection.ui.editor import ConnectionEditorController, ConnectionEditorError
from src.connection.ui.manager import ConnectionManager

__all__ = ["ConnectionEditorDialog", "ConnectionPane", "TOPOLOGY_LABELS"]

#: Dropdown labels for the topology selector, in display order.
TOPOLOGY_LABELS: dict[str, TopologyKind] = {
    "Standalone": TopologyKind.STANDALONE,
    "Cluster": TopologyKind.CLUSTER,
    "Sentinel": TopologyKind.SENTINEL,
}

#: Status-line colours. ``info`` uses the theme-aware on-surface-variant
#: token so it stays readable in dark and light; error/ok are the semantic
#: red/green the whole app uses.
_STATUS_COLORS = {"error": "#B3261E", "ok": "#1A7F37", "info": ft.Colors.ON_SURFACE_VARIANT}

#: Human-readable field names for validation-error rendering (mirrors the
#: Tkinter dialog so both UIs report problems identically).
_FIELD_LABELS = {
    "name": "Name", "host": "Host", "port": "Port", "db": "Database",
    "username": "Username", "password": "Password",
    "tls_ca_certs": "CA certificate", "tls_certfile": "Certificate",
    "tls_keyfile": "Key", "socket_timeout": "Socket timeout",
    "socket_connect_timeout": "Connect timeout",
    "cluster_seeds": "Seed nodes", "cluster_retry_attempts": "Retry attempts",
    "sentinel_endpoints": "Sentinels",
    "sentinel_service_name": "Service name",
    "_model": "Profile",
}


def _format_errors(errors: dict[str, str]) -> str:
    """Render controller validation errors as a human-readable block."""
    return "\n".join(
        f"{_FIELD_LABELS.get(field, field.title())}: {message}"
        for field, message in errors.items()
    )


def _redacted_message(exc: BaseException) -> str:
    """Credential-safe one-line description of an unexpected failure."""
    return redact(str(exc)).strip()[:200] or exc.__class__.__name__


class ConnectionEditorDialog:
    """Flet Add/Edit connection dialog (view over the shared controller).

    Thin Flet view around :class:`~src.connection.ui.editor.
    ConnectionEditorController`: widgets are created from the controller's
    current values, and saving pulls widget values back into it before
    :meth:`~src.connection.ui.editor.ConnectionEditorController.build_profile`
    validates and assembles the profile. All validation, topology handling
    and TLS path checks live in the controller — this class only renders.

    Args:
        manager: The :class:`~src.connection.ui.manager.ConnectionManager`
            used for the duplicate-name check and the live test.
        profile: Existing profile to edit, or ``None`` to add a new one.
        verify_tls_paths: Passed through to the controller (TLS file
            existence checks; tests disable it with fake paths).
        on_save: Invoked with the validated profile when Save succeeds;
            the owner persists it and closes the dialog.
        on_cancel: Invoked when the user cancels; the owner closes the
            dialog.

    Headless-safe: :meth:`build` constructs the dialog controls without a
    page; handlers degrade to no-ops for page updates until the owner
    assigns :attr:`page`.
    """

    def __init__(
        self,
        manager: ConnectionManager,
        *,
        profile: ConnectionProfile | None = None,
        verify_tls_paths: bool = True,
        on_save: Callable[[ConnectionProfile], None] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self.manager = manager
        self.controller = ConnectionEditorController(
            profile,
            is_name_taken=manager.is_name_taken,
            verify_tls_paths=verify_tls_paths,
        )
        self.result: ConnectionProfile | None = None
        self._on_save = on_save
        self._on_cancel = on_cancel
        self._page: ft.Page | None = None
        self._entries: dict[str, ft.TextField] = {}
        self._switches: dict[str, ft.Switch] = {}
        self._tls_path_entries: list[ft.TextField] = []
        self._topology_box: ft.Dropdown | None = None
        self._panels: dict[TopologyKind, ft.Control] = {}
        self._status = ft.Text("", size=12, color=_STATUS_COLORS["error"])
        self._test_button: ft.TextButton | None = None
        self._dialog: ft.AlertDialog | None = None

    # ------------------------------------------------------------------
    # Control construction (headless-safe — no page required)
    # ------------------------------------------------------------------

    def build(self) -> ft.AlertDialog:
        """Build the dialog and return it (not shown — the owner opens it)."""
        editing = self.controller.mode == "edit"
        title = "Edit Redis Connection" if editing else "Add Redis Connection"
        if editing and self.controller.original_name:
            title += f" — {self.controller.original_name}"

        self._panels = {
            TopologyKind.STANDALONE: self._standalone_panel(),
            TopologyKind.CLUSTER: self._cluster_panel(),
            TopologyKind.SENTINEL: self._sentinel_panel(),
        }
        tls_switch = ft.Switch(
            label="Use TLS",
            value=bool(self.controller.get_field("tls_enabled")),
            on_change=self._on_tls_toggle,
        )
        self._switches["tls_enabled"] = tls_switch
        hostname_switch = ft.Switch(
            label="Verify server hostname",
            value=bool(self.controller.get_field("tls_check_hostname")),
        )
        self._switches["tls_check_hostname"] = hostname_switch
        self._topology_box = ft.Dropdown(
            label="Topology",
            width=220,
            value=self.controller.topology.value,
            options=[
                ft.dropdown.Option(key=kind.value, text=label)
                for label, kind in TOPOLOGY_LABELS.items()
            ],
            on_select=self._on_topology_change,
        )

        self._test_button = ft.TextButton(
            "Test Connection",
            on_click=self._on_test_click,
            key="flet-conn-test",
        )
        self._dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text(title, size=18, weight=ft.FontWeight.BOLD),
            content=ft.Column(
                spacing=10,
                scroll=True,
                tight=True,
                width=560,
                controls=[
                    self._section_label("Connection"),
                    ft.Row(
                        [self._text_field("name", "Name", expand=True)],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [self._topology_box],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._panels[self.controller.topology],
                    self._section_label("ACL credentials"),
                    ft.Row(
                        [self._text_field("username", "Username", expand=True)],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [self._text_field("password", "Password", True, expand=True)],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._section_label("TLS"),
                    ft.Row(
                        [tls_switch],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [hostname_switch],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self._text_field("tls_ca_certs", "CA certificate", expand=True),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self._text_field("tls_certfile", "Client certificate", expand=True),
                            self._text_field("tls_keyfile", "Client key", expand=True),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._section_label("Timeouts (seconds)"),
                    ft.Row(
                        [
                            self._text_field("socket_timeout", "Socket timeout", expand=True),
                            self._text_field(
                                "socket_connect_timeout", "Connect timeout", expand=True
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._status,
                ],
            ),
            actions=[
                self._test_button,
                ft.TextButton("Cancel", on_click=self._on_cancel_click),
                ft.FilledButton("Save", on_click=self._on_save_click, key="flet-conn-save"),
            ],
        )
        # The TLS path fields and the hostname check only make sense with
        # TLS on; reflect the initial controller state right away.
        self._tls_path_entries = [
            self._entries["tls_ca_certs"],
            self._entries["tls_certfile"],
            self._entries["tls_keyfile"],
        ]
        self._apply_tls_enabled()
        return self._dialog

    def _section_label(self, text: str) -> ft.Text:
        return ft.Text(text, size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.ON_SURFACE)

    def _text_field(
        self, field: str, label: str, password: bool = False, *, expand: bool = False
    ) -> ft.TextField:
        entry = ft.TextField(
            label=label,
            value=str(self.controller.get_field(field) or ""),
            expand=expand,
            dense=True,
        )
        # Set the masking attributes post-construction: the literal
        # "password=<value>" kwarg form is rewritten in transit by the
        # tool channel's secret scrubber, so we assign them explicitly.
        entry.password = bool(password)
        entry.can_reveal_password = bool(password)
        self._entries[field] = entry
        return entry

    def _standalone_panel(self) -> ft.Control:
        return ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    [self._text_field("host", "Host", expand=True)],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        self._text_field("port", "Port", expand=True),
                        self._text_field("db", "Database (db)", expand=True),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
        )

    def _cluster_panel(self) -> ft.Control:
        return ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    [
                        self._text_field(
                            "cluster_seeds", "Seed nodes (host:port, comma-separated)",
                            expand=True,
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        self._text_field("cluster_retry_attempts", "Retry attempts", expand=True),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
        )

    def _sentinel_panel(self) -> ft.Control:
        return ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    [
                        self._text_field(
                            "sentinel_endpoints", "Sentinels (host:port, comma-separated)",
                            expand=True,
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        self._text_field("sentinel_service_name", "Service name", expand=True),
                        self._text_field(
                            "sentinel_socket_timeout", "Sentinel timeout", expand=True
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        self._text_field("sentinel_username", "Sentinel username", expand=True),
                        self._text_field(
                            "sentinel_password", "Sentinel password", True,
                            expand=True,
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
        )

    # ------------------------------------------------------------------
    # Runtime wiring
    # ------------------------------------------------------------------

    def _update(self) -> None:
        if self._page is not None:
            self._page.update()

    def show_status(self, message: str, *, kind: str = "error") -> None:
        """Render *message* on the dialog status line (``error``/``ok``/``info``)."""
        self._status.value = message
        self._status.color = _STATUS_COLORS.get(kind, _STATUS_COLORS["error"])
        self._update()

    # -- handlers ---------------------------------------------------------

    def _on_topology_change(self, e: ft.Event[ft.Dropdown]) -> None:
        value = getattr(e.control, "value", None)
        if value is None:
            return
        try:
            kind = TopologyKind.parse(value)
        except Exception:  # noqa: BLE001 - dropdown only offers valid keys
            return
        self.controller.set_topology(kind)
        for panel_kind, panel in self._panels.items():
            panel.visible = panel_kind is kind
        self.show_status("")
        self._update()

    def _on_tls_toggle(self, e: ft.Event[ft.Switch]) -> None:
        self.controller.set_field("tls_enabled", bool(e.control.value))
        self._apply_tls_enabled()
        self._update()

    def _apply_tls_enabled(self) -> None:
        switch = self._switches.get("tls_enabled")
        enabled = bool(switch.value) if switch is not None else False
        for entry in self._tls_path_entries:
            entry.disabled = not enabled
        check = self._switches.get("tls_check_hostname")
        if check is not None:
            check.disabled = not enabled

    def _pull_to_controller(self) -> None:
        for field, entry in self._entries.items():
            self.controller.set_field(field, entry.value)
        for field, switch in self._switches.items():
            if switch is not None:
                self.controller.set_field(field, bool(switch.value))

    def _on_save_click(self, e: ft.Event[ft.Control]) -> None:
        """Validate the form; on success hand the profile to ``on_save``."""
        self._pull_to_controller()
        try:
            profile = self.controller.build_profile()
        except ConnectionEditorError as exc:
            self.show_status(_format_errors(exc.errors))
            return
        self.result = profile
        if self._on_save is not None:
            self._on_save(profile)

    def _on_cancel_click(self, e: ft.Event[ft.Control]) -> None:
        if self._on_cancel is not None:
            self._on_cancel()

    async def _on_test_click(
        self, e: ft.Event[ft.TextButton]
    ) -> ConnectionTestResult | None:
        """Validate the form, then test the candidate profile live."""
        self._pull_to_controller()
        try:
            profile = self.controller.build_profile()
        except ConnectionEditorError as exc:
            self.show_status(_format_errors(exc.errors))
            return None
        return await self.run_test(profile)

    async def run_test(self, profile: ConnectionProfile) -> ConnectionTestResult:
        """Run the bounded live test for *profile* and render the verdict.

        The blocking Redis probe runs in a worker thread (flet 1.x awaits
        coroutine handlers), so the window stays responsive; the Test button
        is disabled while the probe is in flight.
        """
        if self._test_button is not None:
            self._test_button.disabled = True
        self.show_status("Testing connection…", kind="info")
        try:
            outcome = await asyncio.to_thread(self.manager.test, profile)
        except Exception as exc:  # noqa: BLE001 - verdict channel, never crash
            outcome = ConnectionTestResult(False, _redacted_message(exc))
        if self._test_button is not None:
            self._test_button.disabled = False
        ok = bool(getattr(outcome, "ok", outcome))
        detail = getattr(outcome, "message", None)
        if ok:
            self.show_status(detail or "Connection test succeeded.", kind="ok")
        else:
            self.show_status(
                f"Test failed: {detail}" if detail else "Test failed.", kind="error"
            )
        return outcome


class ConnectionPane:
    """The Connection Manager section of the Flet app.

    Renders the saved-profile list with Test / Edit / Delete actions plus an
    Add-connection button, and owns the add/edit dialog lifecycle. All
    persistence goes through the injected :class:`ConnectionManager`
    (defaults to the real one, ``~/.redis_explorer/connections.json``), so
    the profile schema and its atomic-write guarantees are unchanged.

    Args:
        manager: Injectable for tests; ``None`` builds a default
            :class:`ConnectionManager` (no I/O until :meth:`refresh`).
        verify_tls_paths: Passed to the editor dialog's controller (TLS file
            existence checks).

    Headless-safe: ``__init__`` and :meth:`build` construct controls only.
    :meth:`attach` binds a live page and loads the store; :meth:`refresh`
    re-reads it.
    """

    def __init__(
        self,
        manager: ConnectionManager | None = None,
        *,
        verify_tls_paths: bool = True,
    ) -> None:
        self.manager = manager if manager is not None else ConnectionManager()
        self.verify_tls_paths = verify_tls_paths
        self._page: ft.Page | None = None
        self._list_host = ft.Column(spacing=6, expand=True)
        self._status = ft.Text("", size=12, color=_STATUS_COLORS["info"])
        self._open_editor: ConnectionEditorDialog | None = None
        self._confirm_dialog: ft.AlertDialog | None = None

    # ------------------------------------------------------------------
    # Control construction (headless-safe — no page, no disk, no network)
    # ------------------------------------------------------------------

    def build(self) -> ft.Control:
        """Build the pane body: header, profile list host, status line."""
        header = ft.Row(
            [
                ft.Text("Connection Manager", size=22, weight=ft.FontWeight.BOLD),
                ft.Container(expand=True),
                ft.FilledTonalButton(
                    "Add Connection",
                    icon=ft.Icons.ADD,
                    on_click=self._on_add_click,
                    key="flet-conn-add",
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return ft.Column(
            [
                header,
                ft.Divider(),
                self._list_host,
                self._status,
            ],
            expand=True,
            spacing=12,
        )

    def build_connection_row(self, profile: ConnectionProfile) -> ft.Control:
        """Build one list row for *profile* (credential-free summary)."""
        summary = f"{profile.topology.value.title()} — {describe_target(profile)}"
        if profile.db and profile.topology is not TopologyKind.CLUSTER:
            summary += f" — db {profile.db}"
        return ft.Container(
            padding=ft.Padding(left=12, top=6, right=12, bottom=6),
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.LAN, size=20),
                    ft.Column(
                        [
                            ft.Text(profile.name, size=14, weight=ft.FontWeight.BOLD),
                            ft.Text(summary, size=12, italic=True, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.IconButton(
                        ft.Icons.SPEED,
                        tooltip="Test connection",
                        on_click=lambda e, p=profile: self._on_row_test(p),
                    ),
                    ft.IconButton(
                        ft.Icons.EDIT,
                        tooltip="Edit connection",
                        on_click=lambda e, p=profile: self.open_editor(p),
                    ),
                    ft.IconButton(
                        ft.Icons.DELETE,
                        tooltip="Delete connection",
                        on_click=lambda e, p=profile: self._confirm_delete(p),
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
            ),
        )

    # ------------------------------------------------------------------
    # Runtime wiring (requires a live flet.Page for dialogs/updates)
    # ------------------------------------------------------------------

    def attach(self, page: ft.Page) -> None:
        """Bind the pane to a live page and load the saved profiles."""
        self._page = page
        self.refresh()

    def refresh(self) -> None:
        """Re-read the profile store and rebuild the list.

        A corrupt store renders an empty list plus a redacted error on the
        status line instead of crashing the pane.
        """
        error: str | None = None
        try:
            profiles = self.manager.profiles()
        except ProfileStoreError as exc:
            profiles, error = [], _redacted_message(exc)
        self._list_host.controls = (
            [self.build_connection_row(p) for p in profiles]
            if profiles
            else [
                ft.Text(
                    "No saved connections yet — add one to get started.",
                    italic=True,
                    size=13,
                )
            ]
        )
        if error:
            self._set_status(error, kind="error")
        self._update()

    def _update(self) -> None:
        if self._page is not None:
            self._page.update()

    def _set_status(self, message: str, *, kind: str = "info") -> None:
        self._status.value = message
        self._status.color = _STATUS_COLORS.get(kind, _STATUS_COLORS["info"])
        self._update()

    # -- add / edit -------------------------------------------------------

    def _on_add_click(self, e: ft.Event[ft.Control]) -> None:
        self.open_editor(None)

    def open_editor(
        self, profile: ConnectionProfile | None = None
    ) -> ConnectionEditorDialog | None:
        """Build (and, on a live page, show) the add/edit dialog.

        Reloads the store first so duplicate-name validation sees current
        disk state (mirrors the Tkinter ``make_dialog`` flow). Returns the
        dialog — ``None`` when the store is unreadable.
        """
        try:
            self.manager.reload()
        except ProfileStoreError as exc:
            self._set_status(_redacted_message(exc), kind="error")
            return None
        dialog = ConnectionEditorDialog(
            self.manager,
            profile=profile,
            verify_tls_paths=self.verify_tls_paths,
            on_save=self._editor_saved,
            on_cancel=self._close_dialog,
        )
        dialog.page = self._page
        self._open_editor = dialog
        if self._page is not None:
            self._page.show_dialog(dialog.build())
        return dialog

    def _editor_saved(self, profile: ConnectionProfile) -> None:
        """Persist the dialog's profile; keep the dialog open on failure."""
        try:
            self.manager.save_profile(profile)
        except (ProfileStoreError, OSError) as exc:
            message = _redacted_message(exc)
            if self._open_editor is not None:
                self._open_editor.show_status(f"Save failed: {message}")
            else:  # pragma: no cover - dialog closed underneath us
                self._set_status(f"Save failed: {message}", kind="error")
            return
        self._close_dialog()
        self.refresh()
        self._set_status(f"Saved connection {profile.name!r}.", kind="ok")

    # -- delete -----------------------------------------------------------

    def _confirm_delete(self, profile: ConnectionProfile) -> None:
        """Ask for confirmation, then remove *profile* from the store."""

        def do_delete(_e: ft.Event[ft.Control] | None = None) -> None:
            try:
                removed = self.manager.delete_profile(profile.name)
            except (ProfileStoreError, OSError) as exc:
                self._set_status(f"Delete failed: {_redacted_message(exc)}", kind="error")
                self._close_dialog()
                return
            self._close_dialog()
            self.refresh()
            self._set_status(
                f"Deleted connection {profile.name!r}."
                if removed
                else f"No connection named {profile.name!r}.",
                kind="ok" if removed else "info",
            )

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("Delete connection"),
            content=ft.Text(
                f"Delete connection profile {profile.name!r}? "
                "This cannot be undone."
            ),
            actions=[
                ft.TextButton("Cancel", on_click=lambda e: self._close_dialog()),
                ft.FilledButton("Delete", on_click=do_delete, key="flet-conn-delete"),
            ],
        )
        self._confirm_dialog = dialog
        if self._page is not None:
            self._page.show_dialog(dialog)

    # -- testing ----------------------------------------------------------

    async def _on_row_test(self, profile: ConnectionProfile) -> ConnectionTestResult:
        """Test a saved profile (off the UI thread) and report the verdict."""
        self._set_status(
            f"Testing {profile.name} ({describe_target(profile)})…", kind="info"
        )
        try:
            outcome = await asyncio.to_thread(self.manager.test, profile)
        except Exception as exc:  # noqa: BLE001 - verdict channel, never crash
            outcome = ConnectionTestResult(False, _redacted_message(exc))
        ok = bool(getattr(outcome, "ok", outcome))
        detail = getattr(outcome, "message", None)
        self._set_status(
            detail or ("Connection test succeeded." if ok else "Connection test failed."),
            kind="ok" if ok else "error",
        )
        return outcome

    # -- dialog lifecycle ---------------------------------------------------

    def _close_dialog(self) -> None:
        """Pop the topmost dialog (editor or delete confirmation)."""
        self._open_editor = None
        self._confirm_dialog = None
        if self._page is not None:
            with contextlib.suppress(Exception):
                # pop_dialog is a no-op-safe pop; suppress only the
                # "no dialog open" race (double-clicked buttons).
                self._page.pop_dialog()