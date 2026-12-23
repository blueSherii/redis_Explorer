"""Flet settings pane — theme switching (Tk→Flet, M9, t_cedaee86).

The Settings section of the :class:`~src.flet_app.FletApp` shell used to be a
placeholder; this pane replaces it with the first real settings content: the
**dark/light theme toggle** required by MANIFEST §5 M9.

Behaviour
---------
* A :class:`flet.Switch` ("Dark theme") reflects and drives the persisted
  theme.  Flipping it validates through
  :meth:`~src.flet_theme.FletThemeManager.set_theme` (which normalizes,
  persists to ``~/.redis_explorer/settings.json`` under the ``"theme"`` key
  and preserves sibling settings), applies the new Material 3 scheme to the
  live page via :func:`~src.flet_theme.apply_theme_to_page` and repaints.
* The pane shows the current theme and the settings-file path, so the user
  can see exactly where the preference persists.
* Invalid theme changes are refused (state untouched, nothing written) and
  reported in the pane's status line — the same contract as the Tkinter M9
  manager.

Design notes (MANIFEST §4/§6 contract):

* **Headless-safe** — importing this module, constructing :class:`SettingsPane`
  and calling :meth:`SettingsPane.build` never touches a display, a Flet
  session or the network::

      uv run python -c "from src.flet_settings import SettingsPane; print(SettingsPane())"

  The only disk access is the read-only settings load performed by the
  (injectable) :class:`~src.flet_theme.FletThemeManager`; writes happen only
  when the user toggles. Tests inject a temp-dir-backed manager and drive the
  whole pane without ever touching the real settings file.
* **No secrets** — the settings file holds only the theme name; Redis
  credentials live in the connection store and are never rendered here.
* Export/import of key snapshots (the rest of the Settings description, M8)
  remains a labelled placeholder — out of scope for this card.
"""

from __future__ import annotations

from typing import Callable

import flet as ft

from src.flet_theme import AVAILABLE_THEMES, FletThemeManager, apply_theme_to_page

__all__ = ["SettingsPane"]

#: Status-line colours. ``info`` stays ``None`` so the text renders in the
#: theme's default on-surface colour (adapts to dark/light automatically);
#: the error/ok hexes are the semantic red/green the other panes use.
_STATUS_COLORS = {"error": "#B3261E", "ok": "#1A7F37", "info": None}


class SettingsPane:
    """The Settings section: theme toggle + persistence transparency.

    Args:
        theme_manager: Theme manager used for validation/persistence.
            ``None`` builds the default one (real
            ``~/.redis_explorer/settings.json``) lazily on first use; tests
            inject a temp-dir-backed manager.
        on_theme_change: Optional callback invoked with the new theme name
            (``"light"``/``"dark"``) after a successful toggle — the shell
            uses it for page-level side effects; ``None`` keeps the pane
            self-contained.

    Headless-safe: :meth:`build` constructs the control tree without a page;
    :meth:`attach` binds the live page and syncs the switch to the persisted
    theme.
    """

    def __init__(
        self,
        theme_manager: FletThemeManager | None = None,
        on_theme_change: Callable[[str], None] | None = None,
    ) -> None:
        self._theme_manager = theme_manager
        self._on_theme_change = on_theme_change
        self._page: ft.Page | None = None

        # -- controls (built once, assembled in build()) ---------------------
        self._theme_switch = ft.Switch(
            label="Dark theme",
            value=False,
            on_change=self._on_theme_toggle,
        )
        self._theme_status = ft.Text("", size=12, color=_STATUS_COLORS["info"])
        self._settings_path_text = ft.Text("", size=12, italic=True)
        self._root: ft.Control | None = None

    # -- public surface --------------------------------------------------------

    @property
    def theme_manager(self) -> FletThemeManager:
        """The theme manager this pane drives (built lazily on first use)."""
        if self._theme_manager is None:
            self._theme_manager = FletThemeManager()
        return self._theme_manager

    def build(self) -> ft.Control:
        """Return the pane's root control (call once; the shell mounts it)."""
        theme_card = ft.Container(
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=16,
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("Appearance", size=15, weight=ft.FontWeight.BOLD),
                    self._theme_switch,
                    self._theme_status,
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    ft.Text("Theme preference (persisted)", size=13),
                    self._settings_path_text,
                ],
            ),
        )
        export_placeholder = ft.Container(
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=16,
            content=ft.Column(
                spacing=6,
                controls=[
                    ft.Text("Export / Import", size=15, weight=ft.FontWeight.BOLD),
                    ft.Text(
                        "Key-snapshot export/import lands here in a later "
                        "conversion task (M8).",
                        size=12,
                        italic=True,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
            ),
        )
        self._root = ft.Column(
            spacing=16,
            expand=True,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                ft.Text("Settings", size=18, weight=ft.FontWeight.BOLD),
                theme_card,
                export_placeholder,
            ],
        )
        self._sync_controls()
        return self._root

    def attach(self, page: ft.Page) -> None:
        """Bind the pane to a live page and sync the controls to the theme.

        Called by the app shell on every selection of the settings section
        (same lifecycle as the other panes' ``attach``).
        """
        self._page = page
        self._sync_controls()
        self._update()

    def set_theme(self, theme: str) -> bool:
        """Validate + persist *theme*, apply it to the page and repaint.

        Returns ``True`` when the theme was applied.  Invalid values are
        refused exactly like the Tkinter M9 contract: state stays unchanged,
        nothing is written, and the reason lands in the status line.
        """
        manager = self.theme_manager
        if not manager.set_theme(theme):
            self._set_status(
                f"Unknown theme {theme!r}; expected one of "
                f"{', '.join(AVAILABLE_THEMES)}.",
                kind="error",
            )
            return False
        applied = manager.get_current_theme()
        if self._page is not None:
            apply_theme_to_page(self._page, applied)
        self._sync_controls()
        self._set_status(f"Theme set to {applied}.", kind="ok")
        if self._on_theme_change is not None:
            self._on_theme_change(applied)
        return True

    # -- internals -------------------------------------------------------------

    def _on_theme_toggle(self, e: ft.Event[ft.Switch]) -> None:
        """Switch handler: persist + apply the flipped theme."""
        want = "dark" if bool(getattr(e.control, "value", False)) else "light"
        self.set_theme(want)

    def _sync_controls(self) -> None:
        """Refresh the switch/status/path controls from the manager state."""
        manager = self.theme_manager
        current = manager.get_current_theme()
        self._theme_switch.value = current == "dark"
        self._settings_path_text.value = str(manager.settings_path)
        self._set_status(f"Current theme: {current}.", kind="info")

    def _set_status(self, text: str, kind: str = "info") -> None:
        # Always assign (info -> None resets to the theme's default text
        # colour), so a previous error colour never leaks into later lines.
        self._theme_status.color = _STATUS_COLORS.get(kind)
        self._theme_status.value = text

    def _update(self) -> None:
        if self._page is not None:
            self._page.update()