"""Headless unit tests for :mod:`src.visualization.ui.theme_menu` (t_6c313544).

MANIFEST contract: §1 Tkinter GUI, §5 M9 dark/light theme toggle.

Everything runs without a display, without a Tk root and without a mainloop
(fake tkinter modules installed via ``monkeypatch``, mirroring the pattern in
:mod:`src.tests.test_theme_manager`).  Theme state/persistence is always an
explicit tmp-file :class:`~src.visualization.theme_manager.ThemeManager`, so
the repository-root ``settings.json`` is never touched and no test skips.

Coverage: delegation to the ThemeManager API (no duplicated persistence),
instant repaint on select/toggle, radio + toggle-command wiring through the
built menu, persisted-theme application at build/startup time, callback
behaviour, and invalid-input rejection.
"""

from __future__ import annotations

import json
import pathlib
import sys
import types
from unittest.mock import MagicMock

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.visualization import theme_manager as tm_api  # noqa: E402
from src.visualization.ui import theme_menu as tm_module  # noqa: E402
from src.visualization.ui.theme_menu import (  # noqa: E402
    VIEW_MENU_LABEL,
    ThemeMenu,
    build_theme_menu,
)

THEMES = tm_api.THEMES


# ---------------------------------------------------------------------------
# Fakes (no display needed; same spirit as test_theme_manager's helpers)
# ---------------------------------------------------------------------------


class FakeWidget:
    """Records ``configure`` calls and can masquerade as its own toplevel."""

    def __init__(self) -> None:
        self.configure_calls: list[dict] = []

    def configure(self, **kwargs) -> None:
        self.configure_calls.append(kwargs)

    config = configure  # Tk spells it both ways

    def cget(self, key: str) -> str:
        for call in reversed(self.configure_calls):
            if key in call:
                return str(call[key])
        return ""

    def winfo_toplevel(self) -> "FakeWidget":
        return self


class FakeVar:
    """Stand-in for ``tkinter.StringVar``."""

    def __init__(self, value: str = "") -> None:
        self._value = value

    def set(self, value: str) -> None:
        self._value = value

    def get(self) -> str:
        return self._value


class FakeMenu:
    """Records menu construction; mimics real tkinter ``Menu`` semantics.

    Real tkinter ``add_*`` return ``None`` and ``index("end")`` returns the
    last entry's index as a string — both quirks matter for ThemeMenu's
    label-refresh path, so the fake reproduces them.
    """

    instances: list["FakeMenu"] = []

    def __init__(self, master=None, **kwargs) -> None:
        self.master = master
        self.kwargs = kwargs
        self.entries: list[dict] = []
        FakeMenu.instances.append(self)

    def _add(self, kind: str, **kw) -> None:
        self.entries.append({"kind": kind, **kw})
        return None  # tkinter quirk: add_* has no return value

    def add_command(self, **kw) -> None:
        return self._add("command", **kw)

    def add_radiobutton(self, **kw) -> None:
        return self._add("radiobutton", **kw)

    def add_separator(self, **kw) -> None:
        return self._add("separator", **kw)

    def add_cascade(self, **kw) -> None:
        return self._add("cascade", **kw)

    def index(self, item) -> str:
        if item == "end":
            return str(len(self.entries) - 1)
        raise ValueError(f"unsupported index {item!r}")

    def entryconfig(self, index: int, **kw) -> None:
        self.entries[int(index)].update(kw)


class PlainRoot:
    """Widget-ish object with neither configure() nor winfo_toplevel()."""


def _install_fake_tkinter(monkeypatch, style_factory=None):
    """Register fake ``tkinter``/``tkinter.ttk`` modules for one test."""
    FakeMenu.instances = []
    tk_mod = types.ModuleType("tkinter")
    ttk_mod = types.ModuleType("tkinter.ttk")
    tk_mod.ttk = ttk_mod
    tk_mod.Menu = FakeMenu
    tk_mod.StringVar = lambda value="", **kw: FakeVar(value)
    ttk_mod.Style = style_factory if style_factory is not None else MagicMock()
    monkeypatch.setitem(sys.modules, "tkinter", tk_mod)
    monkeypatch.setitem(sys.modules, "tkinter.ttk", ttk_mod)


def _style_mock():
    """Mock ``ttk.Style`` factory -> style reporting a ``clam``-only registry.

    ``theme_names()`` includes ``clam`` (so ``apply_theme`` uses it as base
    without probing live) and excludes the palette theme until created —
    matching the assertions of the ThemeManager suite's own ttk mock.
    """
    style = MagicMock()
    style.theme_names.return_value = ["clam"]
    return MagicMock(return_value=style), style


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / "settings.json"


@pytest.fixture
def manager(settings_path):
    """Product ThemeManager on an isolated tmp settings file (starts light)."""
    return tm_api.ThemeManager(settings_path=settings_path)


@pytest.fixture(autouse=True)
def _isolate_default_manager(monkeypatch, settings_path):
    """Never let the cached default manager leak or hit the repo root."""
    monkeypatch.setattr(tm_api, "SETTINGS_PATH", settings_path)
    yield
    tm_api.set_default_manager(None)


# ---------------------------------------------------------------------------
# Construction / delegation
# ---------------------------------------------------------------------------


def test_import_is_headless_and_exposes_api():
    """Module imports with no Tk; public surface present (contract check)."""
    import importlib

    module = importlib.import_module("src.visualization.ui.theme_menu")
    assert callable(module.build_theme_menu)
    assert hasattr(module.ThemeMenu, "build_menu")
    assert module.VIEW_MENU_LABEL == "View"


def test_default_manager_used_when_none_given():
    menu = ThemeMenu()
    assert menu.manager is tm_api.get_default_manager()
    assert menu.current_theme() == "light"


def test_explicit_manager_is_honoured_without_side_effects(manager, settings_path):
    menu = ThemeMenu(manager=manager)
    assert menu.current_theme() == "light"
    assert not settings_path.exists(), "constructing the menu must persist nothing"


# ---------------------------------------------------------------------------
# select()/toggle(): persistence delegated to ThemeManager, repaints instant
# ---------------------------------------------------------------------------


def test_select_valid_persists_through_manager(manager, settings_path):
    menu = ThemeMenu(manager=manager)
    assert menu.select("dark") is True
    assert menu.current_theme() == "dark"
    assert json.loads(settings_path.read_text(encoding="utf-8"))[tm_api.THEME_KEY] == "dark"


def test_select_invalid_rejected_without_writes_or_callback(manager, settings_path):
    seen = []
    menu = ThemeMenu(manager=manager, on_change=seen.append)
    assert menu.select("neon") is False
    assert menu.current_theme() == "light"
    assert not settings_path.exists()
    assert seen == [], "invalid selection must not fire the change callback"


def test_toggle_alternates_and_persists(manager, settings_path):
    menu = ThemeMenu(manager=manager)
    assert menu.toggle() == "dark"
    assert menu.toggle() == "light"
    assert json.loads(settings_path.read_text(encoding="utf-8"))[tm_api.THEME_KEY] == "light"


def test_toggle_repaints_attached_root_instantly(tmp_path):
    """No restart: the root widget gets the dark palette during toggle()."""
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    manager = tm_api.ThemeManager(settings_path=settings)  # persisted dark
    root = FakeWidget()
    menu = ThemeMenu(manager=manager, root=root)

    assert menu.toggle() == "light"
    assert root.configure_calls[-1] == {
        "bg": THEMES["light"]["background"],
        "fg": THEMES["light"]["foreground"],
    }


def test_apply_defaults_to_attached_root(manager):
    root = FakeWidget()
    menu = ThemeMenu(manager=manager, root=root)
    assert menu.apply() is True
    assert root.configure_calls[-1]["bg"] == THEMES["light"]["background"]


def test_apply_explicit_widget_argument(manager):
    widget = FakeWidget()
    menu = ThemeMenu(manager=manager)
    assert menu.apply(widget) is True
    assert widget.configure_calls[-1] == {
        "bg": THEMES["light"]["background"],
        "fg": THEMES["light"]["foreground"],
    }


def test_apply_without_any_target_is_safe_headless(monkeypatch, manager):
    """No root attached and no default Tk root -> False, no exception."""
    _install_fake_tkinter(monkeypatch)
    monkeypatch.setattr(sys.modules["tkinter"], "_default_root", None, raising=False)
    assert ThemeMenu(manager=manager).apply() is False


def test_apply_on_non_widget_root_is_noop(manager):
    assert ThemeMenu(manager=manager).apply(PlainRoot()) is False


# ---------------------------------------------------------------------------
# Callbacks and labels
# ---------------------------------------------------------------------------


def test_on_change_fires_with_new_theme_on_select_and_toggle(manager):
    seen = []
    menu = ThemeMenu(manager=manager, on_change=seen.append)
    menu.select("dark")
    menu.toggle()  # -> light
    assert seen == ["dark", "light"]


def test_callback_crash_never_breaks_the_switch(manager):
    def boom(theme):
        raise RuntimeError("host repaint failed")

    menu = ThemeMenu(manager=manager, on_change=boom)
    assert menu.toggle() == "dark"  # state change completed despite callback
    assert menu.current_theme() == "dark"


def test_toggle_label_tracks_current_theme(manager):
    menu = ThemeMenu(manager=manager)
    assert menu.toggle_label() == "Switch Theme (Light \u2192 Dark)"
    menu.select("dark")
    assert menu.toggle_label() == "Switch Theme (Dark \u2192 Light)"


# ---------------------------------------------------------------------------
# build_menu(): structure, startup application, live menu interaction
# ---------------------------------------------------------------------------


def test_build_menu_creates_expected_structure(monkeypatch, manager):
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    menu = ThemeMenu(manager=manager)
    cascade = menu.build_menu(root)

    # An auto-created menubar is attached to the root...
    menubars = [m for m in FakeMenu.instances if m is not cascade]
    assert menubars and {"menu": menubars[0]} in root.configure_calls
    # ...which cascades a tearoff-free "View" menu pointing at our items.
    assert menubars[0].entries == [{"kind": "cascade", "label": VIEW_MENU_LABEL, "menu": cascade}]

    kinds = [e["kind"] for e in cascade.entries]
    assert kinds == ["radiobutton", "radiobutton", "separator", "command"]
    light, dark = cascade.entries[0], cascade.entries[1]
    assert (light["label"], light["value"]) == ("Light", "light")
    assert (dark["label"], dark["value"]) == ("Dark", "dark")
    assert light["variable"] is dark["variable"] is menu._theme_var
    assert cascade.entries[3]["label"] == "Switch Theme (Light \u2192 Dark)"


def test_build_menu_with_supplied_menubar_does_not_override_it(monkeypatch, manager):
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    host_menubar = FakeMenu(root)
    ThemeMenu(manager=manager).build_menu(root, menubar=host_menubar)
    assert {"menu": host_menubar} not in root.configure_calls
    assert host_menubar.entries[-1]["kind"] == "cascade"


def test_build_menu_applies_persisted_theme_on_startup(monkeypatch, tmp_path):
    """The saved dark choice repaints + selects the ttk theme at build time."""
    style_factory, style = _style_mock()
    _install_fake_tkinter(monkeypatch, style_factory=style_factory)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    manager = tm_api.ThemeManager(settings_path=settings)

    root = FakeWidget()
    menu = ThemeMenu(manager=manager)
    cascade = menu.build_menu(root)

    style.theme_use.assert_called_once_with("redis_explorer_dark")
    assert root.configure_calls[-1] == {
        "bg": THEMES["dark"]["background"],
        "fg": THEMES["dark"]["foreground"],
    }
    # Radio variable reflects the persisted selection, toggle label too.
    assert menu._theme_var.get() == "dark"
    assert cascade.entries[3]["label"] == "Switch Theme (Dark \u2192 Light)"


def _entry(cascade, kind):
    return [e for e in cascade.entries if e["kind"] == kind]


def test_radiobutton_selection_switches_theme_and_syncs_menu(monkeypatch, manager, settings_path):
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    menu = ThemeMenu(manager=manager, root=root)
    cascade = menu.build_menu(root)

    dark_entry = next(e for e in _entry(cascade, "radiobutton") if e["value"] == "dark")
    dark_entry["command"]()  # user clicks the "Dark" radio item

    assert menu.current_theme() == "dark"
    assert json.loads(settings_path.read_text(encoding="utf-8"))[tm_api.THEME_KEY] == "dark"
    assert menu._theme_var.get() == "dark"
    assert cascade.entries[3]["label"] == "Switch Theme (Dark \u2192 Light)"
    assert root.configure_calls[-1]["bg"] == THEMES["dark"]["background"]


def test_switch_theme_command_toggles_round_trip(monkeypatch, manager, settings_path):
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    menu = ThemeMenu(manager=manager, root=root)
    cascade = menu.build_menu(root)
    toggle_cmd = cascade.entries[3]["command"]

    toggle_cmd()  # light -> dark
    assert (menu.current_theme(), menu._theme_var.get()) == ("dark", "dark")
    assert root.configure_calls[-1]["bg"] == THEMES["dark"]["background"]

    toggle_cmd()  # dark -> light, no restart in between
    assert (menu.current_theme(), menu._theme_var.get()) == ("light", "light")
    assert root.configure_calls[-1]["bg"] == THEMES["light"]["background"]
    assert cascade.entries[3]["label"] == "Switch Theme (Light \u2192 Dark)"


def test_menu_toggle_select_style_via_ttk(monkeypatch, manager):
    """Menu-driven toggle flips the registered ttk theme immediately."""
    style_factory, style = _style_mock()
    _install_fake_tkinter(monkeypatch, style_factory=style_factory)
    root = FakeWidget()
    menu = ThemeMenu(manager=manager, root=root)
    cascade = menu.build_menu(root)

    style.theme_use.reset_mock()
    cascade.entries[3]["command"]()
    style.theme_use.assert_called_once_with("redis_explorer_dark")


# ---------------------------------------------------------------------------
# build_theme_menu() convenience + single-source-of-truth persistence
# ---------------------------------------------------------------------------


def test_build_theme_menu_returns_wired_controller(monkeypatch, manager):
    _install_fake_tkinter(monkeypatch)
    seen = []
    root = FakeWidget()
    menu = build_theme_menu(root, manager=manager, on_change=seen.append)

    assert isinstance(menu, ThemeMenu)
    assert menu.manager is manager
    assert isinstance(menu.menu, FakeMenu)
    assert menu.toggle() == "dark"  # controller fully functional after build
    assert seen == ["dark"]


def test_menu_module_never_writes_settings_itself(tmp_path, monkeypatch):
    """Persistence has exactly one source: the ThemeManager settings file."""
    _install_fake_tkinter(monkeypatch)
    probe = tmp_path / "probe.json"
    manager = tm_api.ThemeManager(settings_path=probe)
    menu = ThemeMenu(manager=manager, root=FakeWidget())

    assert not probe.exists()
    menu.select("dark")  # the *only* writer is ThemeManager._persist()
    assert json.loads(probe.read_text(encoding="utf-8")) == {"theme": "dark"}


def test_settings_file_written_by_manager_is_read_by_a_fresh_menu(tmp_path):
    """Startup reflection: manager persists -> fresh menu starts on it."""
    settings = tmp_path / "settings.json"
    writer = tm_api.ThemeManager(settings_path=settings)
    assert writer.set_theme("dark") is True

    reader = tm_api.ThemeManager(settings_path=settings)
    menu = ThemeMenu(manager=reader)
    assert menu.current_theme() == "dark"
    assert menu.toggle_label() == "Switch Theme (Dark \u2192 Light)"


def test_module_exposes_no_persistence_helpers():
    """theme_menu must not grow its own settings I/O (guard against drift)."""
    for name in ("json", "settings_path", "_persist", "_load", "save_settings"):
        assert not hasattr(tm_module, name), f"persistence leaked into theme_menu: {name}"
