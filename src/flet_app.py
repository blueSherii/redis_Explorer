"""Redis Explorer — Flet application shell (Tk→Flet conversion, t_3acf5f3d).

This module is the entry point of the new Flet-based GUI. It builds the main
window with a navigation sidebar — Connection Manager, Key Browser, Command
Runner, Visualization, Monitoring, Settings — and a content area that shows a
placeholder pane per section. The individual features are converted from their
Tkinter implementations in later tasks of the ``flet-conversion`` lane; this
shell only defines the skeleton they plug into. The Connection Manager section
is the first converted pane (:mod:`src.flet_connections`, t_db42bf96), the Key
Browser the second (:mod:`src.flet_key_browser`, t_bf19d6e6), the Command
Runner the third (:mod:`src.flet_command_runner`, t_0e8524a3),
Visualization the fourth (:mod:`src.flet_visualization`, t_f30a2af9),
Monitoring the fifth (:mod:`src.flet_monitoring`, t_c98a9790) and Settings
the sixth (:mod:`src.flet_settings`, t_cedaee86 — dark/light theme
switching); export/import still renders a placeholder.

Contract notes (MANIFEST §4/§6):

* **Headless-safe** — importing this module, constructing :class:`FletApp` and
  building its controls never touches a display, a Flet session or the
  network, so the test suite can import it on headless interpreters::

      uv run python -c "from src.flet_app import FletApp"

* **Data layer untouched** — the redis-py data layer is not imported here;
  the connection pane reuses the audited profile persistence
  (:mod:`src.connection.profiles`, ``~/.redis_explorer/connections.json``)
  without modifying it. The shell itself remains pure presentation: panes are
  built lazily and only touch the disk once a live :class:`flet.Page` exists.
* **Entry point** — ``main(page)`` is the handler :func:`flet.run` expects;
  running the file directly launches the desktop window::

      uv run python src/flet_app.py        # or: uv run python -m src.flet_app

  Closing the window ends the session and the process exits cleanly (no
  ``on_close`` overrides, no background threads, no Redis I/O at any point).

Navigation mechanics: the sidebar is a :class:`flet.NavigationRail` (extended,
labels always visible). Its ``on_change`` handler reads the selected index from
``e.control.selected_index`` — the documented flet 1.x pattern — and swaps the
content pane accordingly.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import flet as ft

# When executed as a script (``python src/flet_app.py``) the repo root is not
# on sys.path; add it so ``from src...`` imports resolve exactly as they do
# under ``python -m src.flet_app`` or the pytest suite. No-op for package
# imports and tests.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.connection.ui.manager import ConnectionManager
from src.flet_command_runner import CommandRunnerPane
from src.flet_connections import ConnectionPane
from src.flet_key_browser import KeyBrowserPane
from src.flet_monitoring import MonitoringPane
from src.flet_settings import SettingsPane
from src.flet_theme import FletThemeManager, apply_theme_to_page
from src.flet_visualization import VisualizationPane


@dataclass(frozen=True)
class NavSection:
    """One navigation-sidebar entry.

    Attributes:
        section_id: Stable identifier used by later conversion tasks to
            address the pane (e.g. ``"connections"``).
        label: Human-readable sidebar/content title.
        icon: Material icon shown when the section is not selected.
        selected_icon: Material icon shown when the section is selected.
        description: One-line summary of what the section will contain,
            shown in the placeholder pane.
    """

    section_id: str
    label: str
    icon: ft.IconData
    selected_icon: ft.IconData
    description: str


#: The six sidebar sections required by t_3acf5f3d, in display order.
NAV_SECTIONS: tuple[NavSection, ...] = (
    NavSection(
        section_id="connections",
        label="Connection Manager",
        icon=ft.Icons.LAN_OUTLINED,
        selected_icon=ft.Icons.LAN,
        description=(
            "Saved connection profiles (~/.redis_explorer/connections.json): "
            "add, edit, delete and test — including TLS, ACL and topology "
            "support. Converts the Tkinter Connections tab."
        ),
    ),
    NavSection(
        section_id="keys",
        label="Key Browser",
        icon=ft.Icons.FOLDER_OUTLINED,
        selected_icon=ft.Icons.FOLDER,
        description=(
            "Browse, search, inspect and delete keys, with TTL editing and "
            "value inspection. Converts the Tkinter Keys tab."
        ),
    ),
    NavSection(
        section_id="console",
        label="Command Runner",
        icon=ft.Icons.TERMINAL_OUTLINED,
        selected_icon=ft.Icons.TERMINAL,
        description=(
            "Interactive Redis command console with history, auto-completion "
            "and colour-coded output. Converts the Tkinter Console tab."
        ),
    ),
    NavSection(
        section_id="visualization",
        label="Visualization",
        icon=ft.Icons.INSERT_CHART_OUTLINED,
        selected_icon=ft.Icons.INSERT_CHART,
        description=(
            "Memory usage, key distribution and TTL charts, plus the server "
            "info dashboard. Converts the Tkinter Charts dashboard."
        ),
    ),
    NavSection(
        section_id="monitoring",
        label="Monitoring",
        icon=ft.Icons.MONITOR_HEART_OUTLINED,
        selected_icon=ft.Icons.MONITOR_HEART,
        description=(
            "Real-time Pub/Sub monitor and slow-log viewer. Converts the "
            "Tkinter Monitoring tab."
        ),
    ),
    NavSection(
        section_id="settings",
        label="Settings",
        icon=ft.Icons.SETTINGS_OUTLINED,
        selected_icon=ft.Icons.SETTINGS,
        description=(
            "Application settings, theme switching and export/import of key "
            "snapshots. Converts the Tkinter View/Settings menus."
        ),
    ),
)


class FletApp:
    """The Redis Explorer application shell.

    Builds the main window: a :class:`flet.NavigationRail` sidebar over the
    sections in :data:`NAV_SECTIONS` plus a content area that renders one
    placeholder pane per section.

    Headless-safe by contract: ``__init__`` and the ``build_*`` methods only
    construct control definitions — no display, session or network needed.
    Only :meth:`run` touches a live :class:`flet.Page`.

    Args:
        title: Window/page title.
        sections: Sidebar sections to render (defaults to
            :data:`NAV_SECTIONS`); overridable for tests.
        window_width / window_height: Initial desktop window size in logical
            pixels, applied in :meth:`run`.
        connection_manager: Injectable :class:`~src.connection.ui.manager.
            ConnectionManager` for the Connection Manager pane (t_db42bf96);
            ``None`` builds the default one on first use. Tests pass a
            temp-dir-backed manager to stay off the real profile store.
        theme_manager: Injectable :class:`~src.flet_theme.FletThemeManager`
            for the Settings pane and the startup theme (t_cedaee86);
            ``None`` builds the default one (real
            ``~/.redis_explorer/settings.json``) on first use. Tests pass a
            temp-dir-backed manager to stay off the real settings file.
    """

    def __init__(
        self,
        title: str = "Redis Explorer",
        sections: Sequence[NavSection] = NAV_SECTIONS,
        window_width: int = 1100,
        window_height: int = 720,
        connection_manager: ConnectionManager | None = None,
        theme_manager: FletThemeManager | None = None,
    ) -> None:
        if not sections:
            raise ValueError("FletApp requires at least one navigation section")
        self.title = title
        self.sections: tuple[NavSection, ...] = tuple(sections)
        self.window_width = window_width
        self.window_height = window_height
        self._selected_index = 0
        self._page: ft.Page | None = None
        self._rail: ft.NavigationRail | None = None
        self._content_host: ft.Container | None = None
        self._connection_manager = connection_manager
        self._theme_manager = theme_manager
        #: The Connection Manager pane, built lazily on first use (None
        #: until the shell renders the connections section).
        self.connections_pane: ConnectionPane | None = None
        #: The Key Browser pane, built lazily on first use (None until the
        #: shell renders the keys section). Shares the connection manager
        #: with the connections pane so profile edits are visible to both.
        self.keys_pane: KeyBrowserPane | None = None
        #: The Command Runner pane, built lazily on first use (None until
        #: the shell renders the console section). Shares the connection
        #: manager with the other panes (t_0e8524a3).
        self.console_pane: CommandRunnerPane | None = None
        #: The Visualization pane, built lazily on first use (None until
        #: the shell renders the visualization section). Shares the
        #: connection manager with the other panes (t_f30a2af9).
        self.visualization_pane: VisualizationPane | None = None
        #: The Monitoring pane, built lazily on first use (None until the
        #: shell renders the monitoring section). Shares the connection
        #: manager with the other panes (t_c98a9790).
        self.monitoring_pane: MonitoringPane | None = None
        #: The Settings pane, built lazily on first use (None until the
        #: shell renders the settings section). Drives the theme manager
        #: (t_cedaee86).
        self.settings_pane: SettingsPane | None = None

    def _shared_connection_manager(self) -> ConnectionManager:
        """The manager shared by the connection, key-browser and console
        panes.

        Built once on first use (no I/O in the constructor), so an injected
        manager (tests, live probes) is reused and the default store is only
        touched when a pane actually loads profiles.
        """
        if self._connection_manager is None:
            self._connection_manager = ConnectionManager()
        return self._connection_manager

    def _shared_theme_manager(self) -> FletThemeManager:
        """The theme manager shared by the shell and the Settings pane.

        Built once on first use (no I/O in the constructor), so an injected
        manager (tests) is reused and the real settings file is only touched
        when the theme is actually loaded or changed.
        """
        if self._theme_manager is None:
            self._theme_manager = FletThemeManager()
        return self._theme_manager

    # ------------------------------------------------------------------
    # Control construction (headless-safe — no page required)
    # ------------------------------------------------------------------

    def build_destinations(self) -> list[ft.NavigationRailDestination]:
        """Return one :class:`flet.NavigationRailDestination` per section."""
        return [
            ft.NavigationRailDestination(
                icon=section.icon,
                selected_icon=section.selected_icon,
                label=section.label,
            )
            for section in self.sections
        ]

    def build_sidebar(self) -> ft.NavigationRail:
        """Build the navigation rail wired to :meth:`_on_nav_change`."""
        self._rail = ft.NavigationRail(
            selected_index=self._selected_index,
            extended=True,
            label_type=ft.NavigationRailLabelType.ALL,
            min_width=72,
            min_extended_width=230,
            destinations=self.build_destinations(),
            on_change=self._on_nav_change,
        )
        return self._rail

    def build_placeholder(self, section: NavSection) -> ft.Control:
        """Build the placeholder pane shown for *section*."""
        return ft.Column(
            expand=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=12,
            controls=[
                ft.Icon(section.icon, size=64),
                ft.Text(section.label, size=24, weight=ft.FontWeight.BOLD),
                ft.Text(
                    section.description,
                    size=14,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "Placeholder — the Tkinter feature lands here in a "
                    "later conversion task.",
                    size=12,
                    italic=True,
                ),
            ],
        )

    def build_pane(self, section: NavSection) -> ft.Control:
        """Build the content pane for *section*.

        Converted panes render their real UI (Connection Manager, t_db42bf96;
        Key Browser, t_bf19d6e6; Command Runner, t_0e8524a3; Visualization,
        t_f30a2af9; Monitoring, t_c98a9790; Settings theme switching,
        t_cedaee86); export/import inside Settings still shows
        :meth:`build_placeholder` until its own conversion task.
        """
        if section.section_id == "connections":
            return self._connections_pane().build()
        if section.section_id == "keys":
            return self._keys_pane().build()
        if section.section_id == "console":
            return self._console_pane().build()
        if section.section_id == "visualization":
            return self._visualization_pane().build()
        if section.section_id == "monitoring":
            return self._monitoring_pane().build()
        if section.section_id == "settings":
            return self._settings_pane().build()
        return self.build_placeholder(section)

    def _connections_pane(self) -> ConnectionPane:
        """Return the Connection Manager pane, building it on first use."""
        if self.connections_pane is None:
            self.connections_pane = ConnectionPane(self._shared_connection_manager())
        return self.connections_pane

    def _keys_pane(self) -> KeyBrowserPane:
        """Return the Key Browser pane, building it on first use."""
        if self.keys_pane is None:
            self.keys_pane = KeyBrowserPane(
                connection_manager=self._shared_connection_manager()
            )
        return self.keys_pane

    def _console_pane(self) -> CommandRunnerPane:
        """Return the Command Runner pane, building it on first use."""
        if self.console_pane is None:
            self.console_pane = CommandRunnerPane(
                connection_manager=self._shared_connection_manager()
            )
        return self.console_pane

    def _visualization_pane(self) -> VisualizationPane:
        """Return the Visualization pane, building it on first use."""
        if self.visualization_pane is None:
            self.visualization_pane = VisualizationPane(
                connection_manager=self._shared_connection_manager()
            )
        return self.visualization_pane

    def _monitoring_pane(self) -> MonitoringPane:
        """Return the Monitoring pane, building it on first use.

        The Tk monitoring dashboard's replacement (t_c98a9790): real-time
        Pub/Sub monitor and slow-log viewer with filtering, driving the M7
        backend widgets from :mod:`src.visualization` through one asyncio
        drain task so updates never block the UI thread.
        """
        if self.monitoring_pane is None:
            self.monitoring_pane = MonitoringPane(
                connection_manager=self._shared_connection_manager()
            )
        return self.monitoring_pane

    def _settings_pane(self) -> SettingsPane:
        """Return the Settings pane, building it on first use.

        The M9 theme-switching pane (t_cedaee86): drives the shell's theme
        manager, so a toggle here is immediately visible to the whole app
        (``page.theme_mode`` + scheme) and persists to
        ``~/.redis_explorer/settings.json``.
        """
        if self.settings_pane is None:
            self.settings_pane = SettingsPane(
                theme_manager=self._shared_theme_manager()
            )
        return self.settings_pane

    def build_shell(self) -> ft.Row:
        """Build the whole window body: sidebar | divider | content area.

        The content host is kept as :attr:`_content_host` so
        :meth:`_select` can swap panes without rebuilding the shell.
        """
        sidebar = self.build_sidebar()
        self._content_host = ft.Container(
            expand=True,
            padding=24,
            content=self.build_pane(self.sections[self._selected_index]),
        )
        self._mount_connection_pane()
        self._mount_keys_pane()
        self._mount_console_pane()
        self._mount_visualization_pane()
        self._mount_monitoring_pane()
        self._mount_settings_pane()
        return ft.Row(
            expand=True,
            spacing=0,
            controls=[
                sidebar,
                ft.VerticalDivider(width=1),
                self._content_host,
            ],
        )

    def _mount_connection_pane(self) -> None:
        """Hand the live page to the Connection Manager pane, if present.

        Only called once :attr:`_page` exists, so headless control
        construction never reads the profile store; the pane loads the
        saved connections on attach (and on every later re-selection).
        """
        if self.connections_pane is not None and self._page is not None:
            self.connections_pane.attach(self._page)

    def _mount_keys_pane(self) -> None:
        """Hand the live page to the Key Browser pane, if present.

        Same lifecycle as :meth:`_mount_connection_pane`: attach on every
        selection of the keys section (profile list refresh + repaint); the
        pane's session state (connection, filter, selection) survives
        re-selection, so switching sections does not drop the user's place.
        """
        if self.keys_pane is not None and self._page is not None:
            self.keys_pane.attach(self._page)

    def _mount_console_pane(self) -> None:
        """Hand the live page to the Command Runner pane, if present.

        Same lifecycle as :meth:`_mount_keys_pane`: attach on every
        selection of the console section (profile list refresh + repaint +
        keyboard-handler registration); the pane's session state (history
        recall position, transcript, connection) survives re-selection.
        """
        if self.console_pane is not None and self._page is not None:
            self.console_pane.attach(self._page)

    def _mount_visualization_pane(self) -> None:
        """Hand the live page to the Visualization pane, if present.

        Same lifecycle as :meth:`_mount_console_pane`: attach on every
        selection (profile list refresh + repaint of the cached charts +
        resume of an enabled auto-refresh); the pane's controller state
        (rolling memory window, plots, server-info rows) survives
        re-selection, so leaving the section does not drop the data.
        """
        if self.visualization_pane is not None and self._page is not None:
            self.visualization_pane.attach(self._page)

    def _mount_monitoring_pane(self) -> None:
        """Hand the live page to the Monitoring pane, if present.

        Same lifecycle as :meth:`_mount_visualization_pane`: attach on every
        selection (profile list refresh + resume of the drain task for any
        running monitor); transcripts and channel sets survive re-selection,
        and the backend widgets keep listening while the section is hidden.
        """
        if self.monitoring_pane is not None and self._page is not None:
            self.monitoring_pane.attach(self._page)

    def _mount_settings_pane(self) -> None:
        """Hand the live page to the Settings pane, if present.

        Same lifecycle as :meth:`_mount_monitoring_pane`: attach on every
        selection of the settings section, which re-syncs the theme switch
        and status line to the persisted theme (t_cedaee86).
        """
        if self.settings_pane is not None and self._page is not None:
            self.settings_pane.attach(self._page)

    # ------------------------------------------------------------------
    # Runtime wiring (requires a live flet.Page)
    # ------------------------------------------------------------------

    def run(self, page: ft.Page) -> None:
        """Configure *page* and render the shell. This is the app entry.

        Applies the persisted theme (M9, t_cedaee86) before building the
        shell, so the very first render is already dark or light as saved.
        Performs no Redis I/O and starts no background work; closing the
        window simply ends the session.
        """
        self._page = page
        page.title = self.title
        page.padding = 0
        page.window.width = self.window_width
        page.window.height = self.window_height
        apply_theme_to_page(page, self._shared_theme_manager().get_current_theme())
        page.add(self.build_shell())

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------

    def _on_nav_change(self, e: ft.Event[ft.NavigationRail]) -> None:
        """Swap the content pane when the sidebar selection changes.

        Reads the index from ``e.control.selected_index`` (the documented
        flet 1.x pattern for NavigationRail); a missing or out-of-range
        index is ignored rather than crashing the session.
        """
        index = getattr(e.control, "selected_index", None)
        if index is None or not 0 <= index < len(self.sections):
            return
        self._select(index)

    def _select(self, index: int) -> None:
        """Show the pane for section *index* and sync the rail selection."""
        self._selected_index = index
        if self._rail is not None:
            self._rail.selected_index = index
        if self._content_host is not None and self._page is not None:
            self._content_host.content = self.build_pane(self.sections[index])
            self._mount_connection_pane()
            self._mount_keys_pane()
            self._mount_console_pane()
            # The visualization pane reloads its profile list on every
            # selection (its attach() is cheap: refresh + repaint only);
            # without this the dropdown stayed empty after navigation
            # because only build_shell attached it.
            self._mount_visualization_pane()
            self._mount_monitoring_pane()
            self._mount_settings_pane()
            # The console pane owns the page's global keyboard handler;
            # unbind it whenever the console section is not the one shown,
            # so ↑/↓/Tab in other sections never drive the console.
            if (
                self.console_pane is not None
                and self.sections[index].section_id != "console"
            ):
                self.console_pane.detach()
            # The visualization pane owns a background poll task; stop it
            # whenever its section is not shown (the data survives; the
            # task restarts on re-attach if auto-refresh is still ticked).
            if (
                self.visualization_pane is not None
                and self.sections[index].section_id != "visualization"
            ):
                self.visualization_pane.detach()
            # Same for the monitoring drain task: running Pub/Sub/slow-log
            # widgets keep listening while the section is hidden, but no
            # UI updates are emitted until it is re-attached (t_c98a9790).
            if (
                self.monitoring_pane is not None
                and self.sections[index].section_id != "monitoring"
            ):
                self.monitoring_pane.detach()
            self._page.update()


def main(page: ft.Page) -> None:
    """:func:`flet.run` entry point: build and run the :class:`FletApp` shell."""
    FletApp().run(page)


if __name__ == "__main__":
    ft.run(main)