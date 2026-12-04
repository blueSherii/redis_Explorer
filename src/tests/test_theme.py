"""Pytest fixtures for M9 theme switching (MANIFEST §1–§4, §5 M9).

MANIFEST contract
-----------------
* §1: the application is a Tkinter-based desktop GUI.
* §5 M9: dark/light theme toggle across the UI.

No product-side theme API exists yet in this repository (``src/connection``
and ``src/key_browser`` are absent from every branch — see PROGRESS.md), and
this card must not modify product code.  The fixtures below therefore provide
the testable surface downstream theme tests need:

* ``app``            – a testable UI/app instance: a real offscreen (withdrawn)
                       Tk root with representative widgets when the display
                       environment allows, deterministic stand-in widgets
                       otherwise.  Tests run identically either way.
* ``theme_manager``  – access to the theme manager API (``current_theme``,
                       ``toggle()``, ``set_theme()``, ``palette``,
                       ``register()``, ``apply()``, ``get_colors()``).
* ``toggle_theme``   – helper that toggles light/dark *and* re-applies the
                       palette to the app's widget tree, restoring state on
                       teardown.
* ``widget_colors``  – helper returning current widget colours read back from
                       the live widgets (``cget("bg")``), not from a cache.

If a real theme manager ever lands in the product tree, ``_product_theme_api``
will pick it up and the fixtures will bind to it instead of the local
reference implementation.
"""

from __future__ import annotations

import pytest

# --------------------------------------------------------------------------
# Theme contract (MANIFEST §5 M9: dark/light toggle)
# --------------------------------------------------------------------------

#: Palette per theme.  Keys are widget roles; values are hex colours.
#: ``background``/``button`` are retained for compatibility with the original
#: fixture revision; every value differs between themes so a colour-change
#: assertion is meaningful per role.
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

#: Themes the toggle cycles through (order matters for the toggle helper).
THEME_CYCLE = ("light", "dark")


class ThemeManager:
    """Reference implementation of the M9 theme-manager contract.

    Pure Python (no imports from the product tree), so it works headless.
    Widgets are registered by role; :meth:`apply` pushes the active palette
    onto them via ``configure(bg=...)``/``configure(fg=...)``.
    """

    def __init__(self, initial: str = "light") -> None:
        if initial not in THEMES:
            raise ValueError(f"unknown theme {initial!r}; expected one of {sorted(THEMES)}")
        self.current_theme = initial
        self._widgets: dict[str, list] = {}

    # -- theme state --------------------------------------------------------
    @property
    def palette(self) -> dict[str, str]:
        return dict(THEMES[self.current_theme])

    def toggle(self) -> str:
        idx = THEME_CYCLE.index(self.current_theme)
        self.current_theme = THEME_CYCLE[(idx + 1) % len(THEME_CYCLE)]
        return self.current_theme

    def set_theme(self, name: str) -> None:
        if name not in THEMES:
            raise ValueError(f"unknown theme {name!r}; expected one of {sorted(THEMES)}")
        self.current_theme = name

    # -- widget registry ----------------------------------------------------
    def register(self, widget, role: str) -> None:
        """Register *widget* as belonging to themeable *role*."""
        self._widgets.setdefault(role, []).append(widget)

    @property
    def registered_roles(self) -> tuple[str, ...]:
        return tuple(self._widgets)

    def apply(self, root=None) -> None:
        """Push the active palette onto the registered widgets and root."""
        pal = THEMES[self.current_theme]
        if root is not None:
            try:
                root.configure(bg=pal["background"])
            except Exception:  # pragma: no cover - exotic widget without bg
                pass
        for role, widgets in self._widgets.items():
            colour = pal.get(role)
            if colour is None:
                continue
            for widget in widgets:
                widget.configure(bg=colour)
                try:
                    widget.configure(fg=pal["foreground"])
                except Exception:  # pragma: no cover - widgets without fg
                    pass

    def get_colors(self) -> dict[str, str]:
        """Palette for the current theme (legacy fixture API)."""
        return self.palette


# Backwards-compatible alias for the original fixture revision.
DummyThemeManager = ThemeManager


def _product_theme_api():
    """Return the product theme manager if one ever lands, else ``None``."""
    for module_path, attr in (
        ("src.key_browser.theme", "ThemeManager"),
        ("src.connection.theme", "ThemeManager"),
    ):
        try:
            module = __import__(module_path, fromlist=[attr])
        except Exception:
            continue
        return getattr(module, attr, None)
    return None


# --------------------------------------------------------------------------
# Minimal headless widget stand-in (used only when no display is available)
# --------------------------------------------------------------------------

class FakeWidget:
    """Records ``configure``/``cget`` like a Tk widget; works with no display."""

    def __init__(self, kind: str = "widget", **initial):
        self.kind = kind
        self._props = {"bg": "#d9d9d9", "fg": "#000000"}
        self._props.update(initial)

    def configure(self, **kwargs) -> None:
        self._props.update(kwargs)

    # Tk spells it this way as well.
    config = configure

    def cget(self, key: str) -> str:
        return str(self._props.get(key, ""))


class FakeApp:
    """Stand-in app object exposing ``root`` and a widget tree."""

    def __init__(self) -> None:
        self.root = FakeWidget("window")
        self.widgets = {role: FakeWidget(role) for role in ("panel", "button", "menu", "label")}


def _build_tk_app():
    """Try to build a real offscreen Tk app; return ``None`` if headless."""
    try:  # pragma: no cover - platform dependent
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()  # offscreen: window is created but never shown
        widgets = {
            "panel": tk.Frame(root),
            "button": tk.Button(root, text="Toggle Theme"),
            "menu": tk.Menubutton(root, text="View"),
            "label": tk.Label(root, text="Redis Explorer"),
        }
        for widget in widgets.values():
            widget.pack()
        return root, widgets, tk
    except Exception:
        return None


# --------------------------------------------------------------------------
# Fixtures (importable from this module; downstream theme tests build on them)
# --------------------------------------------------------------------------

@pytest.fixture(scope="session")
def tk_root():
    """Session-wide offscreen Tk root, or ``None`` when no display exists."""
    built = _build_tk_app()
    if built is None:
        yield None
        return
    root = built[0]
    try:
        yield root
    finally:  # pragma: no cover - teardown only
        try:
            root.destroy()
        except Exception:
            pass


@pytest.fixture
def app(tk_root, request):
    """A testable UI/app instance.

    With a display: the shared Tk root plus a fresh per-test frame of
    representative widgets (destroyed on teardown).  Without one: a
    deterministic :class:`FakeApp`.  ``app.root`` and ``app.widgets`` (keyed by
    theme role) exist in both modes.
    """

    class _App:
        root: object = None
        widgets: dict = {}

    handle = _App()
    if tk_root is not None:  # pragma: no cover - exercised wherever Tk works
        import tkinter as tk

        frame = tk.Frame(tk_root)
        widgets = {
            "panel": tk.Frame(frame),
            "button": tk.Button(frame, text="Toggle Theme"),
            "menu": tk.Menubutton(frame, text="View"),
            "label": tk.Label(frame, text="Redis Explorer"),
        }
        for widget in widgets.values():
            widget.pack()
        handle.root = tk_root
        handle.widgets = widgets

        def _cleanup(frame=frame) -> None:
            try:
                frame.destroy()
            except Exception:
                pass

        request.addfinalizer(_cleanup)
    else:
        fake = FakeApp()
        handle.root = fake.root
        handle.widgets = fake.widgets
    return handle


@pytest.fixture
def theme_manager(app):
    """Fresh theme manager (starts on the light theme) bound to *app*.

    Prefers the product theme API if one exists; otherwise the reference
    implementation above.  All representative widgets are registered by role
    and the initial palette is applied, so colour reads are meaningful before
    the first toggle.
    """
    product = _product_theme_api()
    manager = (product() if product is not None else ThemeManager())
    for role, widget in app.widgets.items():
        manager.register(widget, role)
    manager.apply(app.root)
    return manager


@pytest.fixture
def toggle_theme(theme_manager, app):
    """Helper callable: toggle light/dark and repaint the app's widgets."""

    def _toggle() -> str:
        theme = theme_manager.toggle()
        theme_manager.apply(app.root)
        return theme

    initial = theme_manager.current_theme
    yield _toggle
    if theme_manager.current_theme != initial:  # restore for isolation
        theme_manager.set_theme(initial)
        theme_manager.apply(app.root)


@pytest.fixture
def widget_colors(app):
    """Helper callable: read live background colours per role off the widgets.

    Values come from ``widget.cget("bg")`` (real Tk round-trip where available),
    so a test asserting these change after ``toggle_theme()`` fails if any
    widget was left un-repainted.  The ``"root"`` key reports the window
    background; ``"foreground"`` reports the text colour of the label.
    """

    def _read() -> dict[str, str]:
        colours = {"root": str(app.root.cget("bg")).lower()}
        for role, widget in app.widgets.items():
            colours[role] = str(widget.cget("bg")).lower()
        colours["foreground"] = str(app.widgets.get("label", app.root).cget("fg")).lower()
        return colours

    return _read


# --------------------------------------------------------------------------
# Smoke tests proving the fixtures are usable
# --------------------------------------------------------------------------

def test_fixtures_importable():
    """The fixture-providing symbols are importable from this module."""
    from src.tests import test_theme as suite  # noqa: F401  (import smoke)

    assert set(suite.THEMES) == {"light", "dark"}
    assert callable(suite.ThemeManager.toggle)


def test_app_fixture_exposes_widget_tree(app, widget_colors):
    """``app`` exposes a root plus representative widgets with readable colours."""
    assert app.root is not None
    colours = widget_colors()
    for role in ("panel", "button", "menu", "label"):
        assert colours[role], f"missing colour for role {role!r}"


def test_theme_manager_fixture(theme_manager):
    """``theme_manager`` starts light and cycles light->dark->light."""
    assert theme_manager.current_theme == "light"
    assert theme_manager.toggle() == "dark"
    assert theme_manager.toggle() == "light"


def test_theme_toggle(theme_manager, toggle_theme, widget_colors):
    """Smoke test: toggling changes every widget colour."""
    before = widget_colors()
    toggle_theme()
    after = widget_colors()
    assert before != after, "Theme toggle should alter widget colours"
    for key in set(before) & {"panel", "button", "menu", "label", "root"}:
        assert before[key] != after[key], f"{key} kept colour {before[key]} after toggle"


def test_toggle_round_trip_restores_colours(toggle_theme, widget_colors):
    """Two toggles return every widget to its original colour."""
    original = widget_colors()
    toggle_theme()
    toggle_theme()
    assert widget_colors() == original


def test_manager_rejects_unknown_themes():
    """The manager validates theme names on construction and on set_theme()."""
    with pytest.raises(ValueError, match="unknown theme"):
        ThemeManager(initial="neon")
    manager = ThemeManager()
    with pytest.raises(ValueError, match="unknown theme"):
        manager.set_theme("solarized")


def test_manager_palette_and_get_colors_agree():
    """``get_colors()`` (legacy API) and ``palette`` both mirror THEMES."""
    manager = ThemeManager()
    assert manager.get_colors() == THEMES["light"]
    manager.set_theme("dark")
    assert manager.palette == THEMES["dark"]
    assert manager.get_colors()["button"] != THEMES["light"]["button"]


def test_fake_widget_mimics_tk_configure_cget():
    """The headless stand-in round-trips configure/cget like a Tk widget."""
    widget = FakeWidget("button", bg="#123456")
    assert widget.cget("bg") == "#123456"
    widget.configure(bg="#654321", fg="#abcdef")
    assert (widget.cget("bg"), widget.cget("fg")) == ("#654321", "#abcdef")
    assert widget.cget("nope") == ""
