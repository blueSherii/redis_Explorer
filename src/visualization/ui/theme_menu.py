"""M9 theme switching: the dark/light toggle *menu* (kanban t_6c313544).

Pure menu plumbing for :mod:`src.visualization.theme_manager` (t_d76a5347).
This module owns **no** theme state and **no** persistence — every change
goes through the ``ThemeManager`` API (``get_current_theme`` / ``set_theme``
/ ``toggle_theme`` / ``apply_theme``), which alone loads and saves the
choice in ``settings.json``.

Menu shape produced by :meth:`ThemeMenu.build_menu`::

    View ▸  ◉ Light
            ○ Dark
            ────────────────────────────
            Switch Theme (light → dark)

* The radio pair shows (and lets you pick) the persisted theme explicitly.
* The command item toggles light ⇄ dark in one click.

Selecting either entry re-applies the ttk theme **immediately** via
``ThemeManager.apply_theme(root)`` — no restart, no mainloop juggling.
:meth:`build_menu` also applies the current (persisted-from-settings.json)
theme at build time, so a freshly launched app shows the saved choice.

Headless contract: this module imports cleanly with no Tk and starts no UI;
``tkinter`` is imported lazily inside :meth:`ThemeMenu.build_menu`, and all
control methods (:meth:`~ThemeMenu.select`, :meth:`~ThemeMenu.toggle`,
:meth:`~ThemeMenu.apply`) work against any object exposing ``configure`` /
``winfo_toplevel`` (see the fakes in ``src/tests/test_theme_menu.py``).
"""

from __future__ import annotations

import contextlib
from typing import Any, Callable

from src.visualization import theme_manager as _theme_manager

__all__ = ["VIEW_MENU_LABEL", "ThemeMenu", "build_theme_menu"]

#: Label of the menu cascade this module contributes to the menubar.
VIEW_MENU_LABEL = "View"

#: (settings value, display label) per theme — drives both radio items.
_THEME_ITEMS: tuple[tuple[str, str], ...] = (("light", "Light"), ("dark", "Dark"))


class ThemeMenu:
    """Controller for the View-menu dark/light theme switching entries.

    Parameters
    ----------
    manager:
        A :class:`~src.visualization.theme_manager.ThemeManager`; omit to use
        the module-level default manager (settings.json persistence included).
    root:
        Optional repaint target (any widget with ``configure`` /
        ``winfo_toplevel``).  :meth:`build_menu` sets it automatically.
    on_change:
        Optional callback invoked as ``on_change(theme)`` after every
        *successful* theme change, for hosts that repaint status areas etc.
    """

    def __init__(
        self,
        manager: Any | None = None,
        root: Any | None = None,
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        self._manager = manager
        self._root = root
        self._on_change = on_change
        #: The ``View`` cascade created by :meth:`build_menu` (``None`` until built).
        self.menu: Any | None = None
        self._toggle_index: int | None = None
        self._theme_var: Any | None = None  # radio StringVar once built

    # -- manager / state ------------------------------------------------------
    @property
    def manager(self) -> Any:
        """The backing ThemeManager (lazily the module-level default)."""
        if self._manager is None:
            self._manager = _theme_manager.get_default_manager()
        return self._manager

    def current_theme(self) -> str:
        """Current theme name (``"light"``/``"dark"``), straight from the manager."""
        return self.manager.get_current_theme()

    def toggle_label(self) -> str:
        """Menu label for the toggle command, e.g. ``Switch Theme (Light → Dark)``."""
        theme = self.current_theme()
        other = "Dark" if theme == "light" else "Light"
        return f"Switch Theme ({theme.capitalize()} \u2192 {other})"

    # -- actions ---------------------------------------------------------------
    def apply(self, widget: Any = None) -> bool:
        """Re-apply the current theme immediately (default target: attached root)."""
        target = widget if widget is not None else self._root
        return self.manager.apply_theme(target)

    def select(self, theme: str) -> bool:
        """Switch to *theme* (validate + persist via ThemeManager), repaint, notify.

        Returns ``False`` for invalid theme names, leaving state untouched.
        """
        applied = self.manager.set_theme(theme)
        if applied:
            self._after_change()
        return applied

    def toggle(self) -> str:
        """Flip light ⇄ dark (persisted by ThemeManager), repaint, notify.

        Returns the new theme name.
        """
        theme = self.manager.toggle_theme()
        self._after_change()
        return theme

    # -- Tk wiring ---------------------------------------------------------------
    def build_menu(
        self, root: Any, menubar: Any | None = None, menu_label: str = VIEW_MENU_LABEL
    ) -> Any:
        """Create the View cascade (Light/Dark radios + Switch command) in *root*.

        Requires a live Tk environment; ``tkinter`` is imported lazily here so
        importing/using the rest of this class never needs a display.  *root*
        becomes the repaint target and an auto-created menubar is attached to
        it when none is supplied.  The current (persisted) theme is applied
        before returning, reflecting the saved choice on startup.

        Returns the cascade menu so hosts can extend it with more View items.
        """
        import tkinter as tk  # lazy: keeps this module headless-importable

        self._root = root
        if menubar is None:
            menubar = tk.Menu(root)
            root.config(menu=menubar)

        cascade = tk.Menu(menubar, tearoff=False)
        self.menu = cascade
        self._theme_var = tk.StringVar(value=self.current_theme())
        for value, label in _THEME_ITEMS:
            cascade.add_radiobutton(
                label=label,
                variable=self._theme_var,
                value=value,
                command=_bind(self.select, value),
            )
        cascade.add_separator()
        cascade.add_command(label=self.toggle_label(), command=self.toggle)
        # tkinter's add_* return None — resolve the just-added entry index
        # via index("end") so entryconfig() can refresh the label later.
        self._toggle_index = int(cascade.index("end"))

        menubar.add_cascade(label=menu_label, menu=cascade)
        self.apply()  # reflect the persisted choice on startup
        return cascade

    # -- internals -------------------------------------------------------------
    def _after_change(self) -> None:
        """Repaint everything and sync the menu widgets with the new theme."""
        self.apply()
        if self._theme_var is not None:
            with contextlib.suppress(Exception):
                self._theme_var.set(self.current_theme())
        if self.menu is not None and self._toggle_index is not None:
            with contextlib.suppress(Exception):
                self.menu.entryconfig(self._toggle_index, label=self.toggle_label())
        if self._on_change is not None:
            with contextlib.suppress(Exception):
                self._on_change(self.current_theme())


def _bind(func: Callable[..., Any], value: str) -> Callable[[], Any]:
    """``lambda`` without the late-binding trap for loop variables."""
    return lambda: func(value)


def build_theme_menu(
    root: Any,
    menubar: Any | None = None,
    *,
    manager: Any | None = None,
    on_change: Callable[[str], None] | None = None,
    menu_label: str = VIEW_MENU_LABEL,
) -> ThemeMenu:
    """Convenience one-shot: construct a :class:`ThemeMenu` and build its View menu.

    Returns the controller (its :attr:`~ThemeMenu.menu` attribute is the
    cascade).  The host keeps using ``toggle()``/``select()`` to drive theme
    changes programmatically; persistence stays in ``ThemeManager``.
    """
    theme_menu = ThemeMenu(manager=manager, root=root, on_change=on_change)
    theme_menu.build_menu(root, menubar=menubar, menu_label=menu_label)
    return theme_menu
