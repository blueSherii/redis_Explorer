"""M9 theme switching: dark/light ttk theme manager with settings.json persistence.

MANIFEST contract
-----------------
* §1: Tkinter-based desktop GUI; themes are applied through ``ttk``.
* §5 M9: dark/light theme toggle across the UI.

API (kanban t_d76a5347)
-----------------------
``ThemeManager`` exposes a small, unit-testable surface, plus module-level
functions that delegate to a lazily created default manager:

* ``get_current_theme()``        -> ``"light"`` / ``"dark"`` (normalized).
* ``set_theme(theme)``           -> ``True`` if applied; invalid values leave
  state untouched and write nothing (returns ``False``).
* ``toggle_theme()``             -> persists the switch, returns new theme.
* ``apply_theme(widget=None)``   -> applies the ttk theme immediately when a
  widget or an existing Tk root is available; never starts a mainloop and
  never creates a Tk root on its own.

Settings persistence
--------------------
The selected theme lives under the ``"theme"`` key of a JSON settings file.
Path resolution order (first match wins):

1. constructor argument ``settings_path=...``,
2. module-level :data:`SETTINGS_PATH` override (read at call time, so tests
   can monkeypatch it),
3. repository-root ``settings.json``.

On startup the saved theme is loaded; a missing file, unreadable/corrupt
JSON, or an invalid value all fall back to ``"light"`` without raising.
Valid themes are persisted back on ``set_theme``/``toggle_theme``, preserving
any other keys already present in the settings file.

Theme values are normalized case-insensitively (``"Dark "`` -> ``"dark"``)
and only ``"light"`` and ``"dark"`` are accepted.

``tkinter``/``ttk`` are imported lazily *inside* :meth:`ThemeManager.apply_theme`,
so importing this module is safe in headless environments and starts no UI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = [
    "AVAILABLE_THEMES",
    "SETTINGS_PATH",
    "THEME_KEY",
    "THEMES",
    "ThemeManager",
    "apply_theme",
    "get_current_theme",
    "set_theme",
    "toggle_theme",
]

#: Palette per theme.  Keys are widget roles; values are hex colours.
#: Adopted verbatim from the M9 fixture contract (``src/tests/test_theme.py``)
#: so colour assertions transfer between fixture and product code.
THEMES: dict[str, dict[str, str]] = {
    "light": {
        "background": "#ffffff",
        "panel": "#f0f0f0",
        "button": "#e6e6e6",
        "menu": "#f5f5f5",
        "label": "#ffffff",
        "foreground": "#1a1a1a",
    },
    "dark": {
        "background": "#1e1e1e",
        "panel": "#2b2b2b",
        "button": "#333333",
        "menu": "#262626",
        "label": "#1e1e1e",
        "foreground": "#e8e8e8",
    },
}

#: Themes the toggle cycles through (order matters for ``toggle_theme``).
AVAILABLE_THEMES: tuple[str, ...] = ("light", "dark")

#: Key holding the selected theme inside the JSON settings file.
THEME_KEY = "theme"

#: Module-level settings-path override for tests; ``None`` means "use the
#: repository-root default".  Read on every access, so assigning (or
#: monkeypatching) it after import takes effect.
SETTINGS_PATH: str | Path | None = None

DEFAULT_THEME = "light"


def normalize_theme(value: Any) -> str | None:
    """Return *value* as a valid theme name, or ``None`` if not a theme.

    Normalization is case-insensitive with surrounding whitespace stripped;
    only ``"light"`` and ``"dark"`` are accepted.
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    return candidate if candidate in THEMES else None


def _resolve_settings_path(explicit: str | Path | None) -> Path:
    """Resolve the settings file path (constructor arg > module global > root)."""
    if explicit is not None:
        return Path(explicit)
    if SETTINGS_PATH is not None:
        return Path(SETTINGS_PATH)
    # src/visualization/theme_manager.py -> repository root is two levels up.
    return Path(__file__).resolve().parents[2] / "settings.json"


class ThemeManager:
    """Loads, validates, persists and applies the dark/light theme.

    Parameters
    ----------
    settings_path:
        Optional explicit settings file, overriding :data:`SETTINGS_PATH`
        and the repository-root default.  ``None`` keeps resolution dynamic
        so tests can monkeypatch the module-level override instead.
    theme:
        Optional explicit initial theme; must be valid (case-insensitive).
        When omitted, the saved theme is loaded from settings on startup and
        defaults to ``"light"`` if missing/unreadable/invalid.
    """

    def __init__(self, settings_path: str | Path | None = None, theme: str | None = None) -> None:
        self._settings_path = settings_path
        if theme is not None:
            normalized = normalize_theme(theme)
            if normalized is None:
                raise ValueError(f"unknown theme {theme!r}; expected one of {list(THEMES)}")
            self._theme = normalized
        else:
            self._theme = self._load()

    # -- settings I/O ---------------------------------------------------------
    @property
    def settings_path(self) -> Path:
        """Effective settings path for this manager."""
        return _resolve_settings_path(self._settings_path)

    def _load(self) -> str:
        """Read the saved theme; missing/unreadable/invalid all -> 'light'."""
        try:
            raw = self.settings_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return DEFAULT_THEME
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return DEFAULT_THEME
        if not isinstance(data, dict):
            return DEFAULT_THEME
        return normalize_theme(data.get(THEME_KEY)) or DEFAULT_THEME

    def _persist(self, theme: str) -> None:
        """Write *theme* under :data:`THEME_KEY`, preserving other settings.

        A corrupt/unreadable existing file is replaced by a fresh object
        (its contents cannot be preserved without risking data loss);
        parent directories are created as needed.
        """
        path = self.settings_path
        data: dict[str, Any] = {}
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data = existing
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            data = {}
        data[THEME_KEY] = theme
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # -- theme state ----------------------------------------------------------
    def get_current_theme(self) -> str:
        """Return the current theme name (always ``"light"`` or ``"dark"``)."""
        return self._theme

    @property
    def palette(self) -> dict[str, str]:
        """Colour palette (role -> hex) for the current theme."""
        return dict(THEMES[self._theme])

    def set_theme(self, theme: str) -> bool:
        """Validate, persist and switch to *theme*.

        Returns ``True`` when a valid theme was applied.  Invalid values are
        rejected: state stays unchanged and nothing is written (``False``).
        """
        normalized = normalize_theme(theme)
        if normalized is None:
            return False
        if normalized != self._theme:
            self._persist(normalized)
            self._theme = normalized
        else:
            # Re-affirm the current choice so a fresh manager starts from an
            # explicit settings file even on a no-op switch.
            self._persist(normalized)
        return True

    def toggle_theme(self) -> str:
        """Switch light<->dark, persist the result, return the new theme."""
        idx = AVAILABLE_THEMES.index(self._theme)
        nxt = AVAILABLE_THEMES[(idx + 1) % len(AVAILABLE_THEMES)]
        self._persist(nxt)
        self._theme = nxt
        return nxt

    # -- ttk application ------------------------------------------------------
    def apply_theme(self, widget: Any = None) -> bool:
        """Apply the current ttk theme immediately; never start a mainloop.

        ``tkinter``/``ttk`` are imported lazily here, so this module imports
        headlessly.  Resolution of the Tk root:

        * *widget* given -> ``widget.winfo_toplevel()`` when available;
        * otherwise the existing default root (``tkinter._default_root``) is
          reused if one was already created — a new root is **never** created.

        When a real root is found, a palette-backed ttk theme is registered
        (on top of ``clam`` where available) and selected via
        ``Style.theme_use``.  Additionally, when *widget* itself supports
        ``configure``, its ``bg``/``fg`` are set from the palette directly —
        this keeps the method exercisable with dummy/fake widgets even
        without a display.

        Returns ``True`` if a ttk theme was applied to a live root or the
        widget was configured; ``False`` when nothing UI-side was reachable.
        """
        palette = self.palette
        applied = False
        root = None
        tk_root_available = False
        try:  # lazy import: keeps module import headless (no UI at import time)
            import tkinter as _tk
            from tkinter import ttk as _ttk

            if widget is not None:
                winfo = getattr(widget, "winfo_toplevel", None)
                if callable(winfo):
                    try:
                        root = winfo()
                        tk_root_available = True
                    except Exception:
                        root = None
            else:
                root = getattr(_tk, "_default_root", None)
                tk_root_available = root is not None
        except Exception:
            _ttk = None  # type: ignore[assignment]

        if _ttk is not None and tk_root_available and root is not None:
            try:
                style = _ttk.Style(root)
                base = "clam" if "clam" in style.theme_names() else style.theme_use()
                name = f"redis_explorer_{self._theme}"
                if name not in style.theme_names():
                    try:
                        style.theme_create(name, base)
                    except Exception:
                        pass
                style.configure(".", background=palette["background"], foreground=palette["foreground"])
                for role in ("panel", "button", "menu", "label"):
                    ttk_class = {
                        "panel": "TFrame",
                        "button": ("TButton", "TMenubutton"),
                        "menu": "TMenu",
                        "label": "TLabel",
                    }[role]
                    targets = ttk_class if isinstance(ttk_class, tuple) else (ttk_class,)
                    for cls in targets:
                        style.configure(cls, background=palette[role], foreground=palette["foreground"])
                style.theme_use(name)
                applied = True
            except Exception:
                # Style machinery unavailable (e.g. fake root); fall through
                # to direct widget configuration below.
                pass

        configure = getattr(widget, "configure", None)
        if callable(configure):
            try:
                configure(bg=palette["background"], fg=palette["foreground"])
                applied = True
            except Exception:
                pass
        return applied


# ---------------------------------------------------------------------------
# Module-level default manager + convenience API
# ---------------------------------------------------------------------------

_default_manager: ThemeManager | None = None


def get_default_manager() -> ThemeManager:
    """Return the lazily created default manager (path resolved dynamically)."""
    global _default_manager
    if _default_manager is None:
        _default_manager = ThemeManager()
    return _default_manager


def set_default_manager(manager: ThemeManager | None) -> None:
    """Install (or clear, with ``None``) the default manager — for tests."""
    global _default_manager
    _default_manager = manager


def get_current_theme() -> str:
    """Current theme of the default manager."""
    return get_default_manager().get_current_theme()


def set_theme(theme: str) -> bool:
    """Validate + persist *theme* on the default manager. See :meth:`ThemeManager.set_theme`."""
    return get_default_manager().set_theme(theme)


def toggle_theme() -> str:
    """Toggle light<->dark on the default manager; returns the new theme."""
    return get_default_manager().toggle_theme()


def apply_theme(widget: Any = None) -> bool:
    """Apply the default manager's theme. See :meth:`ThemeManager.apply_theme`."""
    return get_default_manager().apply_theme(widget)
