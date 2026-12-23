"""Redis Explorer — Flet application shell (Tk→Flet conversion, t_3acf5f3d).

This module is the entry point of the new Flet-based GUI. It builds the main
window with a navigation sidebar — Connection Manager, Key Browser, Command
Runner, Visualization, Monitoring, Settings — and a content area that shows a
placeholder pane per section. The individual features are converted from their
Tkinter implementations in later tasks of the ``flet-conversion`` lane; this
shell only defines the skeleton they plug into.

Contract notes (MANIFEST §4/§6):

* **Headless-safe** — importing this module, constructing :class:`FletApp` and
  building its controls never touches a display, a Flet session or the
  network, so the test suite can import it on headless interpreters::

      uv run python -c "from src.flet_app import FletApp"

* **Data layer untouched** — the redis-py data layer and the connection-profile
  persistence (:mod:`src.connection.profiles`, ``~/.redis_explorer/connections.json``)
  are *not* imported or modified here; the shell is pure presentation.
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
            "add, edit, test and connect — including TLS, ACL and topology "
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
            "Interactive Redis command console with history and syntax "
            "highlighting. Converts the Tkinter Console tab."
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
    """

    def __init__(
        self,
        title: str = "Redis Explorer",
        sections: Sequence[NavSection] = NAV_SECTIONS,
        window_width: int = 1100,
        window_height: int = 720,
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

    def build_shell(self) -> ft.Row:
        """Build the whole window body: sidebar | divider | content area.

        The content host is kept as :attr:`_content_host` so
        :meth:`_select` can swap panes without rebuilding the shell.
        """
        sidebar = self.build_sidebar()
        self._content_host = ft.Container(
            expand=True,
            padding=24,
            content=self.build_placeholder(self.sections[self._selected_index]),
        )
        return ft.Row(
            expand=True,
            spacing=0,
            controls=[
                sidebar,
                ft.VerticalDivider(width=1),
                self._content_host,
            ],
        )

    # ------------------------------------------------------------------
    # Runtime wiring (requires a live flet.Page)
    # ------------------------------------------------------------------

    def run(self, page: ft.Page) -> None:
        """Configure *page* and render the shell. This is the app entry.

        Performs no Redis I/O and starts no background work; closing the
        window simply ends the session.
        """
        self._page = page
        page.title = self.title
        page.padding = 0
        page.window.width = self.window_width
        page.window.height = self.window_height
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
            self._content_host.content = self.build_placeholder(
                self.sections[index]
            )
            self._page.update()


def main(page: ft.Page) -> None:
    """:func:`flet.run` entry point: build and run the :class:`FletApp` shell."""
    FletApp().run(page)


if __name__ == "__main__":
    ft.run(main)