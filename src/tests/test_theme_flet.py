"""Tests for Flet dark/light theme switching (Tk→Flet, M9, t_cedaee86).

Maps the card's done-when criteria onto executable checks of
:mod:`src.flet_theme`, :mod:`src.flet_settings` and the shell wiring in
:mod:`src.flet_app`:

* **Toggle switches between dark and light** — ``FletThemeManager.toggle_theme``
  alternates and persists each step; the Settings pane's switch drives the
  manager and applies the new Material 3 scheme to the live page.
* **Preference persists across app restarts** — the theme is written to
  ``~/.redis_explorer/settings.json`` under the ``"theme"`` key (sibling
  settings preserved); a freshly constructed manager reloads it.  Invalid
  values are refused (state untouched, nothing written); corrupt/missing files
  fall back to ``"light"`` — the audited M9 contract of
  :mod:`src.visualization.theme_manager`, reused unchanged.
* **All UI components respect theme colors** — the panes render semantic
  Material 3 tokens (``ft.Colors.ON_SURFACE_VARIANT`` & co.) instead of
  light-only hex, and ``build_theme`` derives the scheme from the M9 palette.
* Headless-safe: every check runs without a display, a Flet session or the
  real settings file (temp-dir-backed managers throughout).

Run with:
    uv run python -m pytest src/tests/test_theme_flet.py -q
"""

from __future__ import annotations

import json
import pathlib

import flet as ft
import pytest

import src.flet_theme as ftheme
from src.flet_app import FletApp, NavSection
from src.flet_settings import SettingsPane
from src.flet_theme import (
    FletThemeManager,
    apply_theme_to_page,
    build_theme,
    default_settings_path,
    theme_mode_for,
)
from src.visualization.theme_manager import THEMES


# --------------------------------------------------------------------------- #
# Helpers / fakes                                                              #
# --------------------------------------------------------------------------- #


class FakePage:
    """Stands in for flet.Page (theme attributes + update must not blow up)."""

    def __init__(self) -> None:
        self.updates = 0
        self.added: list = []
        self.title: str | None = None
        self.padding = None
        self.theme_mode = None
        self.theme = None
        self.window = type("FakeWindow", (), {"width": 0, "height": 0})()

    def update(self) -> None:
        self.updates += 1

    def add(self, control) -> None:
        self.added.append(control)


class FakeSwitchEvent:
    """Minimal ``ft.Event[ft.Switch]`` stand-in for toggle handlers."""

    def __init__(self, control) -> None:
        self.control = control


@pytest.fixture()
def settings_file(tmp_path: pathlib.Path) -> pathlib.Path:
    """A temp-dir settings path that never touches the real home directory."""
    return tmp_path / "settings.json"


@pytest.fixture()
def manager(settings_file: pathlib.Path) -> FletThemeManager:
    return FletThemeManager(settings_path=settings_file)


def _saved_theme(path: pathlib.Path) -> str | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("theme") if isinstance(data, dict) else None


# --------------------------------------------------------------------------- #
# FletThemeManager — persistence contract (M9 semantics, Flet location)        #
# --------------------------------------------------------------------------- #


def test_default_theme_is_light_without_file(manager: FletThemeManager, settings_file):
    assert manager.get_current_theme() == "light"
    assert not settings_file.exists()  # reading never creates the file


def test_toggle_alternates_and_persists_each_step(manager, settings_file):
    assert manager.toggle_theme() == "dark"
    assert _saved_theme(settings_file) == "dark"
    assert manager.toggle_theme() == "light"
    assert _saved_theme(settings_file) == "light"


def test_preference_survives_restart(manager, settings_file):
    manager.set_theme("dark")
    reloaded = FletThemeManager(settings_path=settings_file)
    assert reloaded.get_current_theme() == "dark"


def test_set_theme_persists_and_preserves_sibling_keys(manager, settings_file):
    settings_file.write_text(json.dumps({"autosave": True}), encoding="utf-8")
    assert manager.set_theme("DARK") is True  # case-insensitive normalization
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    assert data == {"autosave": True, "theme": "dark"}


def test_invalid_theme_refused_without_write(manager, settings_file):
    assert manager.set_theme("neon") is False
    assert manager.get_current_theme() == "light"
    assert not settings_file.exists()


def test_corrupt_file_falls_back_to_light(manager, settings_file):
    settings_file.write_text("{not json", encoding="utf-8")
    assert manager.get_current_theme() == "light"


def test_settings_path_resolution_explicit_wins(settings_file, tmp_path, monkeypatch):
    mgr = FletThemeManager(settings_path=settings_file)
    assert mgr.settings_path == settings_file
    # module override loses to the explicit constructor argument
    monkeypatch.setattr(ftheme, "SETTINGS_PATH", str(tmp_path / "module.json"))
    assert mgr.settings_path == settings_file


def test_settings_path_module_override(tmp_path, monkeypatch):
    override = tmp_path / "module.json"
    monkeypatch.setattr(ftheme, "SETTINGS_PATH", str(override))
    mgr = FletThemeManager()
    assert mgr.settings_path == override
    mgr.set_theme("dark")
    assert _saved_theme(override) == "dark"


def test_settings_path_default_is_redis_explorer_home(monkeypatch):
    fake_home = pathlib.Path("/tmp/fake-home")
    monkeypatch.setattr(ftheme, "SETTINGS_PATH", None)
    monkeypatch.setattr(ftheme, "default_settings_path", lambda: fake_home / ".redis_explorer" / "settings.json")
    mgr = FletThemeManager()
    assert mgr.settings_path == fake_home / ".redis_explorer" / "settings.json"


def test_default_settings_path_points_at_redis_explorer():
    path = default_settings_path()
    assert path.name == "settings.json"
    assert path.parent.name == ".redis_explorer"
    assert path.parent.parent == pathlib.Path.home()


# --------------------------------------------------------------------------- #
# Theme construction — Material 3 scheme from the M9 palette                   #
# --------------------------------------------------------------------------- #


def test_theme_mode_mapping():
    assert theme_mode_for("dark") is ft.ThemeMode.DARK
    assert theme_mode_for("light") is ft.ThemeMode.LIGHT
    assert theme_mode_for("DARK") is ft.ThemeMode.DARK  # normalized


def test_build_theme_rejects_invalid_names():
    with pytest.raises(ValueError):
        build_theme("neon")


def test_scheme_roles_derive_from_m9_palette():
    dark = build_theme("dark").color_scheme
    light = build_theme("light").color_scheme
    assert dark.surface == THEMES["dark"]["background"]
    assert dark.on_surface == THEMES["dark"]["foreground"]
    assert dark.surface_container == THEMES["dark"]["panel"]
    assert light.surface == THEMES["light"]["background"]
    assert light.on_surface == THEMES["light"]["foreground"]
    assert light.surface_container == THEMES["light"]["panel"]


def test_scheme_roles_are_distinct_between_themes():
    dark = build_theme("dark").color_scheme
    light = build_theme("light").color_scheme
    assert dark.surface != light.surface
    assert dark.on_surface != light.on_surface


def test_apply_theme_to_page_sets_mode_and_scheme():
    page = FakePage()
    apply_theme_to_page(page, "dark")
    assert page.theme_mode is ft.ThemeMode.DARK
    assert isinstance(page.theme, ft.Theme)
    assert page.theme.color_scheme.surface == THEMES["dark"]["background"]
    apply_theme_to_page(page, "light")
    assert page.theme_mode is ft.ThemeMode.LIGHT


# --------------------------------------------------------------------------- #
# SettingsPane — toggle UI, persistence transparency, headless safety          #
# --------------------------------------------------------------------------- #


def test_settings_pane_builds_headless(manager):
    pane = SettingsPane(theme_manager=manager)
    root = pane.build()  # no page, no display, no real settings file
    assert isinstance(root, ft.Control)
    assert pane._theme_switch.value is False  # light default


def test_settings_pane_switch_reflects_persisted_theme(settings_file):
    FletThemeManager(settings_path=settings_file).set_theme("dark")
    pane = SettingsPane(theme_manager=FletThemeManager(settings_path=settings_file))
    pane.build()
    assert pane._theme_switch.value is True


def test_settings_pane_set_theme_persists_applies_and_notifies(manager, settings_file):
    seen: list[str] = []
    pane = SettingsPane(theme_manager=manager, on_theme_change=seen.append)
    page = FakePage()
    pane.build()
    pane.attach(page)

    assert pane.set_theme("dark") is True
    assert manager.get_current_theme() == "dark"
    assert _saved_theme(settings_file) == "dark"
    assert page.theme_mode is ft.ThemeMode.DARK
    assert seen == ["dark"]
    assert pane._theme_switch.value is True
    assert page.updates >= 1


def test_settings_pane_invalid_theme_refused(manager, settings_file):
    pane = SettingsPane(theme_manager=manager)
    page = FakePage()
    pane.build()
    pane.attach(page)

    assert pane.set_theme("neon") is False
    assert manager.get_current_theme() == "light"
    assert not settings_file.exists()
    assert "Unknown theme" in pane._theme_status.value


def test_settings_pane_switch_toggle_flips_both_ways(manager, settings_file):
    pane = SettingsPane(theme_manager=manager)
    page = FakePage()
    pane.build()
    pane.attach(page)

    pane._on_theme_toggle(FakeSwitchEvent(pane._theme_switch))  # value still False -> light
    # force the control state the way flet would before firing on_change
    pane._theme_switch.value = True
    pane._on_theme_toggle(FakeSwitchEvent(pane._theme_switch))
    assert manager.get_current_theme() == "dark"
    assert page.theme_mode is ft.ThemeMode.DARK

    pane._theme_switch.value = False
    pane._on_theme_toggle(FakeSwitchEvent(pane._theme_switch))
    assert manager.get_current_theme() == "light"
    assert page.theme_mode is ft.ThemeMode.LIGHT


def test_settings_pane_shows_settings_path(manager, settings_file):
    pane = SettingsPane(theme_manager=manager)
    pane.build()
    assert pane._settings_path_text.value == str(settings_file)


def test_settings_pane_attach_syncs_and_updates(manager, settings_file):
    FletThemeManager(settings_path=settings_file).set_theme("dark")
    pane = SettingsPane(theme_manager=FletThemeManager(settings_path=settings_file))
    pane.build()
    page = FakePage()
    pane.attach(page)
    assert pane._theme_switch.value is True
    assert page.updates >= 1


# --------------------------------------------------------------------------- #
# Shell wiring — startup theme + settings section mount                        #
# --------------------------------------------------------------------------- #


def test_shell_run_applies_persisted_theme(settings_file):
    FletThemeManager(settings_path=settings_file).set_theme("dark")
    app = FletApp(theme_manager=FletThemeManager(settings_path=settings_file))
    page = FakePage()
    app.run(page)
    assert page.theme_mode is ft.ThemeMode.DARK
    assert page.theme is not None
    assert page.added  # shell rendered


def test_shell_run_defaults_to_light(settings_file):
    app = FletApp(theme_manager=FletThemeManager(settings_path=settings_file))
    page = FakePage()
    app.run(page)
    assert page.theme_mode is ft.ThemeMode.LIGHT


def test_shell_settings_section_mounts_pane_with_shared_manager(manager):
    app = FletApp(theme_manager=manager)
    page = FakePage()
    app.run(page)
    idx = [s.section_id for s in app.sections].index("settings")
    app._select(idx)
    assert app.settings_pane is not None
    assert app.settings_pane.theme_manager is manager


def test_shell_toggle_via_settings_pane_rethemes_page(manager, settings_file):
    app = FletApp(theme_manager=manager)
    page = FakePage()
    app.run(page)
    idx = [s.section_id for s in app.sections].index("settings")
    app._select(idx)
    pane = app.settings_pane
    assert pane.set_theme("dark") is True
    assert page.theme_mode is ft.ThemeMode.DARK
    assert _saved_theme(settings_file) == "dark"


def test_shell_settings_pane_is_lazy_and_shared(manager):
    app = FletApp(theme_manager=manager)
    assert app.settings_pane is None
    pane_a = app._settings_pane()
    pane_b = app._settings_pane()
    assert pane_a is pane_b
    assert pane_a.theme_manager is manager


def test_shell_custom_sections_still_supported():
    # The settings section is part of NAV_SECTIONS; a custom section list
    # without it must keep working (placeholder path).
    app = FletApp(sections=(NavSection("only", "Only", "icon", "icon", "desc"),))
    page = FakePage()
    app.run(page)
    assert app.settings_pane is None


# --------------------------------------------------------------------------- #
# Pane theme-token regression — no light-only hex in the converted panes       #
# --------------------------------------------------------------------------- #


def test_key_browser_status_info_is_theme_token():
    import src.flet_key_browser as fkb

    assert fkb._STATUS_COLORS["info"] is ft.Colors.ON_SURFACE_VARIANT


def test_connections_status_info_is_theme_token():
    import src.flet_connections as fconn

    assert fconn._STATUS_COLORS["info"] is ft.Colors.ON_SURFACE_VARIANT


def test_command_runner_kind_styles_are_theme_tokens():
    import src.flet_command_runner as fcr

    for style in fcr._KIND_STYLES.values():
        assert not str(style["color"]).startswith("#")
    assert not str(fcr._DEFAULT_KIND_STYLE["color"]).startswith("#")


def test_visualization_and_monitoring_already_use_tokens():
    import src.flet_monitoring as fmon
    import src.flet_visualization as fvis

    assert fvis._STATUS_COLORS["idle"] is ft.Colors.ON_SURFACE_VARIANT
    assert fmon._STATUS_COLORS["idle"] is ft.Colors.ON_SURFACE_VARIANT


# --------------------------------------------------------------------------- #
# Theme-mode mapping + default-manager lifecycle                                #
# --------------------------------------------------------------------------- #


def test_theme_mode_for_unknown_theme_raises():
    with pytest.raises(ValueError, match="unknown theme"):
        theme_mode_for("chartreuse")
    # Known themes map cleanly (case-insensitive).
    assert theme_mode_for("DARK") is ft.ThemeMode.DARK
    assert theme_mode_for("Light") is ft.ThemeMode.LIGHT


def test_get_default_manager_lazy_and_settable(tmp_path, monkeypatch):
    # Hermetic: point the module override at a temp-dir settings file so the
    # lazily built manager never touches the real ~/.redis_explorer.
    monkeypatch.setattr(ftheme, "SETTINGS_PATH", tmp_path / "settings.json")
    previous = ftheme._default_manager
    try:
        ftheme.set_default_manager(None)
        assert ftheme._default_manager is None
        manager = ftheme.get_default_manager()
        assert isinstance(manager, FletThemeManager)
        assert manager.settings_path == tmp_path / "settings.json"
        # Second call returns the same lazily created instance.
        assert ftheme.get_default_manager() is manager
        # An explicit manager replaces it; None clears it again.
        custom = FletThemeManager(settings_path=tmp_path / "other.json")
        ftheme.set_default_manager(custom)
        assert ftheme.get_default_manager() is custom
        ftheme.set_default_manager(None)
        assert ftheme._default_manager is None
    finally:
        ftheme.set_default_manager(previous)