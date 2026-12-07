"""End-to-end theme-switching tests: ThemeManager + ThemeMenu + settings.json.

Card ``t_c01fa437`` (MANIFEST §1–§4, §5 M9).  The unit suites
(:mod:`src.tests.test_theme_manager`, :mod:`src.tests.test_theme_menu`) cover
each building block in isolation; this module locks the *integrated* M9
behaviour the card requires, exercised through the View-menu layer with the
module-level **default manager** — the exact path ``src/main.py`` uses:

* default ``"light"`` when ``settings.json`` is missing, applied at menu
  build time, with the startup reflection writing no settings file;
* persistence after toggle: the menu command writes ``settings.json``
  immediately and a simulated app restart (fresh default manager) starts on
  the persisted theme;
* invalid/unknown theme fallback: a bad or corrupt ``settings.json`` value
  falls back to ``"light"`` through menu construction, and the first toggle
  replaces the invalid value while preserving sibling settings keys;
* toggling applies a ttk theme *immediately* (``ttk.Style.theme_use`` flips
  to ``redis_explorer_dark``/``redis_explorer_light`` on every toggle, both
  directions, with the root repainted — no restart, no mainloop).

Everything runs headless: fake ``tkinter``/``tkinter.ttk`` modules installed
via ``monkeypatch`` (same pattern as the unit suites), a tmp settings file
via the module-level ``SETTINGS_PATH`` override, and the default-manager
cache reset around every test so the repository-root ``settings.json`` is
never read for state or written.  No test is renamed, moved, skipped or
deselected.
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
from src.visualization.theme_manager import THEMES  # noqa: E402
from src.visualization.ui.theme_menu import ThemeMenu  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes (headless; same spirit as test_theme_menu's doubles)
# ---------------------------------------------------------------------------


class FakeWidget:
    """Records ``configure`` calls and masquerades as its own toplevel."""

    def __init__(self) -> None:
        self.configure_calls: list[dict] = []

    def configure(self, **kwargs) -> None:
        self.configure_calls.append(kwargs)

    config = configure  # Tk spells it both ways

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
    """Records menu construction; mimics real tkinter ``Menu`` quirks.

    Real ``add_*`` return ``None`` and ``index("end")`` returns a string —
    both matter for ThemeMenu's toggle-entry label refresh.
    """

    def __init__(self, master=None, **kwargs) -> None:
        self.master = master
        self.kwargs = kwargs
        self.entries: list[dict] = []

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


def _install_fake_tkinter(monkeypatch, style_factory=None):
    """Register fake ``tkinter``/``tkinter.ttk`` modules for one test."""
    tk_mod = types.ModuleType("tkinter")
    ttk_mod = types.ModuleType("tkinter.ttk")
    tk_mod.ttk = ttk_mod
    tk_mod.Menu = FakeMenu
    tk_mod.StringVar = lambda value="", **kw: FakeVar(value)
    ttk_mod.Style = style_factory if style_factory is not None else MagicMock()
    monkeypatch.setitem(sys.modules, "tkinter", tk_mod)
    monkeypatch.setitem(sys.modules, "tkinter.ttk", ttk_mod)


def _style_mock():
    """Mock ``ttk.Style`` factory -> style reporting a ``clam``-only registry."""
    style = MagicMock()
    style.theme_names.return_value = ["clam"]
    return MagicMock(return_value=style), style


def _settings_value(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _toggle_command(cascade: FakeMenu):
    return next(e for e in cascade.entries if e["kind"] == "command")["command"]


def _radio_command(cascade: FakeMenu, value: str):
    return next(e for e in cascade.entries if e["kind"] == "radiobutton" and e["value"] == value)[
        "command"
    ]


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / "settings.json"


@pytest.fixture(autouse=True)
def _isolate_default_manager(monkeypatch, settings_path):
    """Default manager always reads/writes the tmp settings file only."""
    monkeypatch.setattr(tm_api, "SETTINGS_PATH", settings_path)
    tm_api.set_default_manager(None)
    yield
    tm_api.set_default_manager(None)


# ---------------------------------------------------------------------------
# Scenario 1: default theme when settings.json is missing
# ---------------------------------------------------------------------------


def test_missing_settings_file_starts_light_through_menu(monkeypatch, settings_path):
    """No settings.json at all: the menu layer starts light and applies it."""
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    menu = ThemeMenu()  # default manager — the path src/main.py uses
    menu.build_menu(root)

    assert menu.current_theme() == "light"
    assert menu._theme_var.get() == "light"
    assert menu.toggle_label() == "Switch Theme (Light \u2192 Dark)"
    assert root.configure_calls[-1] == {
        "bg": THEMES["light"]["background"],
        "fg": THEMES["light"]["foreground"],
    }


def test_startup_reflection_does_not_write_settings_file(monkeypatch, settings_path):
    """Applying the persisted-at-startup theme must not create settings.json."""
    _install_fake_tkinter(monkeypatch)
    menu = ThemeMenu()
    menu.build_menu(FakeWidget())
    assert not settings_path.exists(), (
        "startup theme reflection persisted a settings file; only user "
        "changes may write settings.json"
    )


# ---------------------------------------------------------------------------
# Scenario 2: persistence after toggle (menu-driven, survives restart)
# ---------------------------------------------------------------------------


def test_menu_toggle_persists_immediately_and_survives_restart(monkeypatch, settings_path):
    """Toggle via the menu command persists at once; a restart starts on it."""
    _install_fake_tkinter(monkeypatch)
    menu = ThemeMenu()
    menu.build_menu(FakeWidget())
    assert menu.current_theme() == "light"

    _toggle_command(menu.menu)()  # user clicks "Switch Theme (Light → Dark)"

    assert menu.current_theme() == "dark"
    # Persisted immediately — no restart, no explicit save needed.
    assert _settings_value(settings_path) == {"theme": "dark"}

    # Simulated app restart: a fresh default manager loads settings.json.
    tm_api.set_default_manager(None)
    restarted = ThemeMenu()
    assert restarted.current_theme() == "dark"

    root2 = FakeWidget()
    restarted.build_menu(root2)  # startup reflects the persisted choice
    assert restarted._theme_var.get() == "dark"
    assert root2.configure_calls[-1]["bg"] == THEMES["dark"]["background"]


def test_menu_toggle_round_trip_persists_every_step(monkeypatch, settings_path):
    """Each toggle step lands in settings.json; both directions alternate."""
    _install_fake_tkinter(monkeypatch)
    menu = ThemeMenu()
    menu.build_menu(FakeWidget())

    assert menu.toggle() == "dark"
    assert _settings_value(settings_path)["theme"] == "dark"

    assert menu.toggle() == "light"
    assert _settings_value(settings_path)["theme"] == "light"

    assert menu.toggle() == "dark"
    assert _settings_value(settings_path)["theme"] == "dark"


# ---------------------------------------------------------------------------
# Scenario 3: invalid / unknown theme fallback
# ---------------------------------------------------------------------------


def test_invalid_theme_value_falls_back_to_light_through_menu(monkeypatch, settings_path):
    """An unknown theme value in settings.json falls back to light at startup."""
    settings_path.write_text(
        json.dumps({"theme": "purple"}), encoding="utf-8"
    )
    _install_fake_tkinter(monkeypatch)
    root = FakeWidget()
    menu = ThemeMenu()
    menu.build_menu(root)

    assert menu.current_theme() == "light"
    assert menu._theme_var.get() == "light"
    assert root.configure_calls[-1]["bg"] == THEMES["light"]["background"]


def test_corrupt_settings_file_falls_back_to_light_through_menu(monkeypatch, settings_path):
    """Corrupt JSON falls back to light; the first toggle writes a valid file."""
    settings_path.write_text("{not valid json!!", encoding="utf-8")
    _install_fake_tkinter(monkeypatch)
    menu = ThemeMenu()
    menu.build_menu(FakeWidget())

    assert menu.current_theme() == "light"
    assert menu.toggle() == "dark"
    assert _settings_value(settings_path) == {"theme": "dark"}


def test_first_toggle_replaces_invalid_value_keeping_sibling_keys(
    monkeypatch, settings_path
):
    """Recovering from an invalid value preserves the rest of settings.json."""
    settings_path.write_text(
        json.dumps({"theme": "neon", "host": "localhost", "port": 6379}),
        encoding="utf-8",
    )
    _install_fake_tkinter(monkeypatch)
    menu = ThemeMenu()
    menu.build_menu(FakeWidget())

    assert menu.current_theme() == "light"
    menu.toggle()  # -> dark, replacing the invalid value

    assert _settings_value(settings_path) == {
        "theme": "dark",
        "host": "localhost",
        "port": 6379,
    }


# ---------------------------------------------------------------------------
# Scenario 4: toggling applies a ttk theme immediately (both directions)
# ---------------------------------------------------------------------------


def test_toggle_applies_ttk_theme_immediately_in_both_directions(
    monkeypatch, settings_path
):
    """Every toggle flips ttk.Style.theme_use and repaints the root at once."""
    style_factory, style = _style_mock()
    _install_fake_tkinter(monkeypatch, style_factory=style_factory)
    root = FakeWidget()
    menu = ThemeMenu()
    menu.build_menu(root)
    style.theme_use.reset_mock()  # ignore the startup application

    menu.toggle()  # light -> dark
    style.theme_use.assert_called_with("redis_explorer_dark")
    assert root.configure_calls[-1]["bg"] == THEMES["dark"]["background"]
    assert root.configure_calls[-1]["fg"] == THEMES["dark"]["foreground"]

    menu.toggle()  # dark -> light, no restart in between
    style.theme_use.assert_called_with("redis_explorer_light")
    assert root.configure_calls[-1]["bg"] == THEMES["light"]["background"]
    assert root.configure_calls[-1]["fg"] == THEMES["light"]["foreground"]


def test_radio_selection_applies_ttk_theme_immediately(monkeypatch, settings_path):
    """Clicking a Light/Dark radio item switches the ttk theme at once."""
    style_factory, style = _style_mock()
    _install_fake_tkinter(monkeypatch, style_factory=style_factory)
    root = FakeWidget()
    menu = ThemeMenu()
    menu.build_menu(root)
    style.theme_use.reset_mock()

    _radio_command(menu.menu, "dark")()
    style.theme_use.assert_called_with("redis_explorer_dark")
    assert menu.current_theme() == "dark"
    assert root.configure_calls[-1]["bg"] == THEMES["dark"]["background"]
    assert _settings_value(settings_path)["theme"] == "dark"

    _radio_command(menu.menu, "light")()
    style.theme_use.assert_called_with("redis_explorer_light")
    assert menu.current_theme() == "light"
    assert root.configure_calls[-1]["bg"] == THEMES["light"]["background"]
    assert _settings_value(settings_path)["theme"] == "light"