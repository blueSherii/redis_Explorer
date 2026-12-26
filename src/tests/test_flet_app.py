"""Headless pytest coverage for the Flet application shell (t_fcc20343).

Drives :class:`src.flet_app.FletApp` — navigation, lazy pane construction,
shared-manager wiring, startup theme application, pane mount/detach
lifecycle — against a page double and temp-dir managers. No display, no
real ``~/.redis_explorer`` store, no network.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flet as ft  # noqa: E402

from src.connection.client import ConnectionTestResult  # noqa: E402
from src.connection.ui.manager import ConnectionManager  # noqa: E402
from src.flet_app import NAV_SECTIONS, FletApp, NavSection, main  # noqa: E402
from src.flet_command_runner import CommandRunnerPane  # noqa: E402
from src.flet_connections import ConnectionPane  # noqa: E402
from src.flet_key_browser import KeyBrowserPane  # noqa: E402
from src.flet_monitoring import MonitoringPane  # noqa: E402
from src.flet_settings import SettingsPane  # noqa: E402
from src.flet_theme import FletThemeManager  # noqa: E402
from src.flet_visualization import VisualizationPane  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakePage:
    """Minimal flet.Page double for the shell lifecycle."""

    def __init__(self) -> None:
        self.title: str = ""
        self.padding = None
        self.window = SimpleNamespace(width=0, height=0)
        self.theme_mode = None
        self.theme = None
        self.controls: list = []
        self.updates = 0
        self.on_keyboard_event = None

    def add(self, *controls) -> None:
        self.controls.extend(controls)

    def update(self) -> None:
        self.updates += 1


def make_manager(tmp_path: Path) -> ConnectionManager:
    return ConnectionManager(
        path=tmp_path / "connections.json",
        tester=lambda profile: ConnectionTestResult(True, "ok"),
    )


def make_theme_manager(tmp_path: Path, theme: str = "light") -> FletThemeManager:
    return FletThemeManager(settings_path=tmp_path / "settings.json", theme=theme)


@pytest.fixture()
def app(tmp_path):
    return FletApp(
        connection_manager=make_manager(tmp_path),
        theme_manager=make_theme_manager(tmp_path),
    )


@pytest.fixture()
def running(app, tmp_path):
    """App with run() executed against a page double."""
    page = FakePage()
    app.run(page)
    return app, page


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_init_requires_sections():
    with pytest.raises(ValueError):
        FletApp(sections=[])


def test_init_defaults(app):
    assert app.title == "Redis Explorer"
    assert app.sections == NAV_SECTIONS
    assert app.window_width == 1100
    assert app.window_height == 720
    assert app.connections_pane is None
    assert app.keys_pane is None
    assert app.console_pane is None


def test_custom_sections_and_window(app):
    custom = FletApp(
        title="Custom",
        sections=(NAV_SECTIONS[0],),
        window_width=800,
        window_height=600,
    )
    assert custom.title == "Custom"
    assert len(custom.sections) == 1
    assert custom.window_width == 800


# ---------------------------------------------------------------------------
# Control construction (headless-safe)
# ---------------------------------------------------------------------------


def test_build_destinations_one_per_section(app):
    destinations = app.build_destinations()
    assert len(destinations) == len(NAV_SECTIONS)
    assert all(isinstance(d, ft.NavigationRailDestination) for d in destinations)


def test_build_sidebar_wired(app):
    rail = app.build_sidebar()
    assert isinstance(rail, ft.NavigationRail)
    assert rail.on_change == app._on_nav_change
    assert app._rail is rail


def test_build_placeholder_content(app):
    section = NavSection(
        section_id="custom",
        label="Custom Section",
        icon=ft.Icons.STAR,
        selected_icon=ft.Icons.STAR,
        description="A custom description.",
    )
    pane = app.build_placeholder(section)
    texts = [c.value for c in pane.controls if isinstance(c, ft.Text)]
    assert "Custom Section" in texts
    assert "A custom description." in texts


def test_build_pane_dispatch(app):
    by_id = {s.section_id: s for s in NAV_SECTIONS}
    assert isinstance(app.build_pane(by_id["connections"]), ft.Column)
    assert app.connections_pane is not None
    assert isinstance(app.build_pane(by_id["keys"]), ft.Column)
    assert app.keys_pane is not None
    assert isinstance(app.build_pane(by_id["console"]), ft.Column)
    assert app.console_pane is not None
    assert isinstance(app.build_pane(by_id["visualization"]), ft.Column)
    assert app.visualization_pane is not None
    assert isinstance(app.build_pane(by_id["monitoring"]), ft.Column)
    assert app.monitoring_pane is not None
    assert isinstance(app.build_pane(by_id["settings"]), ft.Column)
    assert app.settings_pane is not None


def test_build_pane_unknown_section_is_placeholder(app):
    section = NavSection(
        section_id="export",
        label="Export",
        icon=ft.Icons.DOWNLOAD,
        selected_icon=ft.Icons.DOWNLOAD,
        description="Export/import.",
    )
    pane = app.build_pane(section)
    texts = [c.value for c in pane.controls if isinstance(c, ft.Text)]
    assert any("Placeholder" in t for t in texts)


def test_pane_builders_share_connection_manager(app, tmp_path):
    manager = app._shared_connection_manager()
    # First build pins the manager; subsequent calls reuse the pane.
    first = app._keys_pane()
    assert first is app._keys_pane()
    assert first._connection_manager is manager
    assert app._console_pane()._connection_manager is manager
    # Visualization/monitoring panes store the shared manager as _manager.
    assert app._visualization_pane()._manager is manager
    assert app._monitoring_pane()._manager is manager


def test_pane_builders_share_theme_manager(app):
    theme_manager = app._shared_theme_manager()
    pane = app._settings_pane()
    assert pane is app._settings_pane()
    assert pane._theme_manager is theme_manager


def test_build_shell_headless(app):
    shell = app.build_shell()
    assert isinstance(shell, ft.Row)
    assert len(shell.controls) == 3  # sidebar | divider | content host
    # No page yet → panes built but not attached.
    assert app.connections_pane is not None
    assert app.connections_pane._page is None


# ---------------------------------------------------------------------------
# run() + navigation
# ---------------------------------------------------------------------------


def test_run_configures_page(running):
    app, page = running
    assert page.title == "Redis Explorer"
    assert page.padding == 0
    assert page.window.width == 1100
    assert page.window.height == 720
    assert len(page.controls) == 1  # the shell


def test_run_applies_persisted_theme(tmp_path):
    theme_manager = make_theme_manager(tmp_path, theme="dark")
    app = FletApp(
        connection_manager=make_manager(tmp_path),
        theme_manager=theme_manager,
    )
    page = FakePage()
    app.run(page)
    # The persisted theme lands on the page before the first render.
    assert page.theme_mode == ft.ThemeMode.DARK


def test_run_attaches_first_pane(running):
    app, page = running
    # The connections pane (first section) loads profiles on attach.
    assert app.connections_pane._page is page
    assert page.updates >= 1


def test_on_nav_change_valid_index(app):
    app.build_shell()
    app._page = FakePage()
    app._content_host = ft.Container(content=ft.Text("x"))
    app._on_nav_change(SimpleNamespace(control=SimpleNamespace(selected_index=1)))
    assert app._selected_index == 1


def test_on_nav_change_invalid_ignored(app):
    app.build_shell()
    app._page = FakePage()
    app._content_host = ft.Container(content=ft.Text("x"))
    app._on_nav_change(SimpleNamespace(control=SimpleNamespace(selected_index=None)))
    assert app._selected_index == 0
    app._on_nav_change(SimpleNamespace(control=SimpleNamespace(selected_index=99)))
    assert app._selected_index == 0
    app._on_nav_change(SimpleNamespace(control=SimpleNamespace()))
    assert app._selected_index == 0


def test_select_swaps_content_and_syncs_rail(running):
    app, page = running
    app._select(1)
    assert app._selected_index == 1
    assert app._rail.selected_index == 1
    assert page.updates >= 1
    # Keys pane now attached (built during build_shell? no — built on select).
    assert app.keys_pane is not None
    assert app.keys_pane._page is page


def test_select_detaches_console_when_not_shown(running, tmp_path):
    app, page = running
    console = app._console_pane()
    console._history_path = tmp_path / "history.json"  # hermetic store
    console.attach(page)
    assert page.on_keyboard_event is console._key_handler
    # Leaving the console section unbinds the global keyboard handler.
    app._select(1)
    assert page.on_keyboard_event is None
    assert console._input_focused is False
    # Returning to the console rebinds it.
    app._select(2)
    assert page.on_keyboard_event is console._key_handler


def test_select_detaches_visualization_and_monitoring(running):
    app, page = running
    viz = app._visualization_pane()
    mon = app._monitoring_pane()
    viz.attach(page)
    mon.attach(page)
    app._select(0)  # connections — neither viz nor monitoring shown
    assert viz._page is None
    assert mon._page is None
    app._select(3)  # visualization shown again
    assert viz._page is page
    assert mon._page is None  # monitoring still detached


def test_select_settings_syncs_theme(running):
    app, page = running
    settings = app._settings_pane()
    app._select(5)
    assert settings._page is page
    # The switch reflects the persisted theme.
    assert settings._theme_switch.value is False  # light default


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def test_main_runs_app(monkeypatch, tmp_path):
    # Keep main() hermetic: temp-dir store + theme manager.
    monkeypatch.setattr(
        "src.flet_app.ConnectionManager",
        lambda *a, **k: ConnectionManager(
            path=tmp_path / "connections.json",
            tester=lambda p: ConnectionTestResult(True, "ok"),
        ),
    )
    monkeypatch.setattr(
        "src.flet_app.FletThemeManager",
        lambda *a, **k: FletThemeManager(settings_path=tmp_path / "settings.json"),
    )
    page = FakePage()
    main(page)
    assert page.title == "Redis Explorer"
    assert len(page.controls) == 1