"""Flet dark/light theme manager and page application (Tk→Flet, M9, t_cedaee86).

This module is the Flet-lane counterpart of the Tkinter M9 theme manager
(:mod:`src.visualization.theme_manager`). It reuses that manager's audited
persistence and validation semantics — the ``"theme"`` key of a JSON settings
file, case-insensitive normalization, sibling-key preservation and the
``"light"`` fallback for missing/corrupt/invalid values — while changing two
things for the Flet app:

* **Settings location** — the card contract (and AGENTS.md "Agent
  Configuration") puts Flet application settings in
  ``~/.redis_explorer/settings.json`` instead of the Tkinter repository-root
  ``settings.json``. Resolution order (first match wins):

  1. constructor argument ``settings_path=...``,
  2. module-level :data:`SETTINGS_PATH` override (read at call time, so tests
     can monkeypatch it),
  3. :func:`default_settings_path` — ``~/.redis_explorer/settings.json``.

* **Application target** — instead of configuring ``ttk`` styles,
  :func:`apply_theme_to_page` sets ``page.theme_mode`` and ``page.theme``
  (a Material 3 :class:`flet.Theme` whose :class:`flet.ColorScheme` is built
  from the M9 palette roles), so every Flet control that references semantic
  color tokens re-renders in the new theme on ``page.update()``.

The M9 palette contract (``THEMES`` in :mod:`src.visualization.theme_manager`)
is the single source of truth for the surface/text/outline hex values:
``background``/``foreground`` map to the scheme's surface/on-surface roles,
``panel``/``button`` to the surface-container steps, and the accent roles
(primary/secondary/error) follow Material 3 light/dark conventions anchored on
the colours the panes already use (``#1A7F37`` success green, ``#B3261E``
destructive red).

Headless-safe by contract (MANIFEST §4/§6): importing this module, building
:class:`FletThemeManager` and calling :func:`build_theme` never touches a
display, a Flet session or the network::

    uv run python -c "from src.flet_theme import FletThemeManager; print(FletThemeManager)"

``tkinter`` is never imported here (the M9 manager imports it lazily inside
its ttk-only ``apply_theme``, which the Flet lane does not call).
"""

from __future__ import annotations

from pathlib import Path

import flet as ft

from src.visualization.theme_manager import (
    AVAILABLE_THEMES,
    THEMES,
    THEME_KEY,
    ThemeManager,
    normalize_theme,
)

__all__ = [
    "AVAILABLE_THEMES",
    "DEFAULT_THEME",
    "SETTINGS_PATH",
    "THEME_KEY",
    "THEMES",
    "FletThemeManager",
    "apply_theme_to_page",
    "build_theme",
    "default_settings_path",
    "theme_mode_for",
]

#: Theme used when the settings file is missing, unreadable or invalid.
DEFAULT_THEME = "light"

#: Module-level settings-path override for tests; ``None`` means "use
#: :func:`default_settings_path`".  Read on every access, so assigning (or
#: monkeypatching) it after import takes effect.
SETTINGS_PATH: str | Path | None = None


def default_settings_path() -> Path:
    """The Flet app's settings file: ``~/.redis_explorer/settings.json``."""
    return Path.home() / ".redis_explorer" / "settings.json"


class FletThemeManager(ThemeManager):
    """:class:`~src.visualization.theme_manager.ThemeManager` for the Flet app.

    Inherits the full M9 contract — ``get_current_theme`` / ``set_theme`` /
    ``toggle_theme`` / ``palette``, ``"theme"``-key persistence with sibling
    preservation, normalization and the ``"light"`` fallback — and only
    relocates the settings file (see the module docstring for the resolution
    order).

    Args:
        settings_path: Explicit settings file; overrides
            :data:`SETTINGS_PATH` and :func:`default_settings_path`.
        theme: Optional explicit initial theme (validated case-insensitively,
            as in the base class).  When omitted, the saved theme is loaded
            from the settings file.
    """

    def __init__(
        self,
        settings_path: str | Path | None = None,
        theme: str | None = None,
    ) -> None:
        # Stored before super().__init__ because the constructor loads the
        # saved theme through the overridden settings_path property below.
        self._explicit_settings_path = settings_path
        super().__init__(settings_path=None, theme=theme)

    @property
    def settings_path(self) -> Path:
        """Effective settings path (explicit arg > module override > home)."""
        if self._explicit_settings_path is not None:
            return Path(self._explicit_settings_path)
        if SETTINGS_PATH is not None:
            return Path(SETTINGS_PATH)
        return default_settings_path()


# ---------------------------------------------------------------------------
# Material 3 theme construction
# ---------------------------------------------------------------------------

#: Accent roles per theme (Material 3 conventions; surface/text/outline roles
#: are derived from the M9 palette in :func:`build_theme`).  ``secondary`` is
#: the app's success green and ``error`` the destructive red the panes already
#: use, so status rendering stays recognisable in both themes.
_ACCENTS: dict[str, dict[str, str]] = {
    "light": {
        "primary": "#1A73E8",
        "on_primary": "#FFFFFF",
        "primary_container": "#D3E3FD",
        "on_primary_container": "#041E49",
        "secondary": "#1A7F37",
        "on_secondary": "#FFFFFF",
        "secondary_container": "#C8E6C9",
        "on_secondary_container": "#0A3617",
        "error": "#B3261E",
        "on_error": "#FFFFFF",
        "error_container": "#F9DEDC",
        "on_error_container": "#410E0B",
        "tertiary": "#6750A4",
        "on_tertiary": "#FFFFFF",
        "tertiary_container": "#EADDFF",
        "on_tertiary_container": "#21005D",
    },
    "dark": {
        "primary": "#8AB4F8",
        "on_primary": "#062E6F",
        "primary_container": "#0842A0",
        "on_primary_container": "#D3E3FD",
        "secondary": "#6DD58C",
        "on_secondary": "#062B12",
        "secondary_container": "#1A7F37",
        "on_secondary_container": "#C8E6C9",
        "error": "#F2B8B5",
        "on_error": "#601410",
        "error_container": "#8C1D18",
        "on_error_container": "#F9DEDC",
        "tertiary": "#D0BCFF",
        "on_tertiary": "#381E72",
        "tertiary_container": "#4F378B",
        "on_tertiary_container": "#EADDFF",
    },
}

#: Surface/text/outline roles per theme, derived from the M9 palette
#: (``THEMES``: background/foreground/panel/button) plus the neutral grays
#: the Flet panes already render with.  Material 3 has no separate
#: ``background`` role (surface covers it), so the palette's ``background``
#: maps to ``surface``.  Every role is set explicitly so no Material 3 slot
#: falls back to an unpredictable default.
_SURFACES: dict[str, dict[str, str]] = {
    "light": {
        "surface": THEMES["light"]["background"],          # #ffffff
        "on_surface": THEMES["light"]["foreground"],       # #1a1a1a
        "on_surface_variant": "#555555",
        "surface_container_low": "#F8F9FA",
        "surface_container": THEMES["light"]["panel"],     # #f0f0f0
        "surface_container_high": THEMES["light"]["button"],  # #e6e6e6
        "surface_container_highest": "#DADCE0",
        "outline": "#D0D7DE",
        "outline_variant": "#E5E7EB",
        "scrim": "#000000",
        "inverse_surface": "#303030",
        "inverse_primary": "#8AB4F8",
    },
    "dark": {
        "surface": THEMES["dark"]["background"],           # #1e1e1e
        "on_surface": THEMES["dark"]["foreground"],        # #e8e8e8
        "on_surface_variant": "#B0B0B0",
        "surface_container_low": "#232323",
        "surface_container": THEMES["dark"]["panel"],      # #2b2b2b
        "surface_container_high": THEMES["dark"]["button"],  # #333333
        "surface_container_highest": "#3C3C3C",
        "outline": "#444444",
        "outline_variant": THEMES["dark"]["button"],       # #333333
        "scrim": "#000000",
        "inverse_surface": "#E8E8E8",
        "inverse_primary": "#1A73E8",
    },
}


def theme_mode_for(theme_name: str) -> ft.ThemeMode:
    """Map a normalized theme name to its :class:`flet.ThemeMode`."""
    normalized = normalize_theme(theme_name)
    if normalized is None:
        raise ValueError(f"unknown theme {theme_name!r}; expected one of {list(THEMES)}")
    return ft.ThemeMode.DARK if normalized == "dark" else ft.ThemeMode.LIGHT


def build_theme(theme_name: str) -> ft.Theme:
    """Build the Material 3 :class:`flet.Theme` for *theme_name*.

    Raises ``ValueError`` for invalid theme names (never silently defaults —
    callers resolve the theme through :class:`FletThemeManager`, which already
    normalizes and falls back).
    """
    normalized = normalize_theme(theme_name)
    if normalized is None:
        raise ValueError(f"unknown theme {theme_name!r}; expected one of {list(THEMES)}")
    scheme = ft.ColorScheme(**_ACCENTS[normalized], **_SURFACES[normalized])
    return ft.Theme(color_scheme=scheme)


def apply_theme_to_page(page: ft.Page, theme_name: str) -> None:
    """Apply *theme_name* to a live page (mode + scheme).

    Does **not** call ``page.update()`` — the caller decides when to repaint
    (the shell repaints after swapping panes; the settings pane repaints right
    after the toggle).  Setting ``page.theme_mode`` makes Flutter re-render
    every control that references semantic color tokens, which is what keeps
    all panes theme-consistent without rebuilding them.
    """
    page.theme_mode = theme_mode_for(theme_name)
    page.theme = build_theme(theme_name)


#: Lazily created default manager (see :func:`get_default_manager`).
_default_manager: FletThemeManager | None = None


def get_default_manager() -> FletThemeManager:
    """The lazily created default manager (path resolved dynamically)."""
    global _default_manager
    if _default_manager is None:
        _default_manager = FletThemeManager()
    return _default_manager


def set_default_manager(manager: FletThemeManager | None) -> None:
    """Install (or clear, with ``None``) the default manager — for tests."""
    global _default_manager
    _default_manager = manager