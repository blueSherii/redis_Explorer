"""Headless unit tests for src/visualization/theme_manager.py (t_a7056ccc).

Covers the M9 ThemeManager contract from kanban t_d76a5347:

* default ``"light"`` when the settings file is missing;
* default ``"light"`` when the settings file holds invalid or unreadable
  values (corrupt JSON, non-object JSON, invalid theme value, unreadable
  file, invalid UTF-8);
* ``get_current_theme`` returns normalized (case/whitespace-insensitive)
  valid values;
* ``set_theme`` persists valid ``"dark"``/``"light"`` values to a temporary
  settings file (normalizing, preserving sibling keys, creating parents);
* invalid ``set_theme`` leaves state untouched and writes nothing;
* ``toggle_theme`` alternates light<->dark and persists every result;
* ``apply_theme`` is exercisable without a Tk mainloop — via dummy widgets
  and a fake ``tkinter``/``ttk`` module with a mocked ``ttk.Style`` — and
  never constructs a Tk root on its own.

Every test uses ``tmp_path``/``monkeypatch`` so the real repository
``settings.json`` is never read for state or written.  No test is renamed,
moved, skipped or deselected; the ttk tests install fake tkinter modules via
``sys.modules`` so they run identically on display-less CI workers.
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

from src.visualization import theme_manager  # noqa: E402
from src.visualization.theme_manager import (  # noqa: E402
    THEMES,
    ThemeManager,
)


# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------

class DummyWidget:
    """Widget stand-in exposing only ``configure`` (no Tk, no display)."""

    def __init__(self) -> None:
        self.configure_calls: list[dict] = []

    def configure(self, **kwargs) -> None:
        self.configure_calls.append(kwargs)


class BrokenWinfoWidget:
    """Widget whose ``winfo_toplevel`` fails (simulates a dead display)."""

    def __init__(self) -> None:
        self.configure_calls: list[dict] = []

    def winfo_toplevel(self):
        raise RuntimeError("no display")

    def configure(self, **kwargs) -> None:
        self.configure_calls.append(kwargs)


def _install_fake_tkinter(monkeypatch, *, default_root=None, style=None):
    """Replace ``sys.modules['tkinter']`` with a headless fake.

    ``apply_theme`` imports tkinter lazily, so patching ``sys.modules``
    exercises the full ttk.Style code path without a display.  The fake
    ``Tk`` raises if constructed — ``apply_theme`` must never create a root.
    """
    fake_tk = types.ModuleType("tkinter")
    fake_tk._default_root = default_root

    class _ForbiddenTk:
        def __init__(self, *args, **kwargs):
            raise AssertionError("apply_theme must not construct a Tk root")

    fake_tk.Tk = _ForbiddenTk
    fake_ttk = types.ModuleType("tkinter.ttk")
    fake_ttk.Style = style if style is not None else MagicMock()
    fake_tk.ttk = fake_ttk
    monkeypatch.setitem(sys.modules, "tkinter", fake_tk)
    monkeypatch.setitem(sys.modules, "tkinter.ttk", fake_ttk)
    return fake_ttk


def _make_style_mock() -> MagicMock:
    style = MagicMock()
    style.theme_names.return_value = ["clam", "default"]
    style.theme_use.return_value = "default"
    return style


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Point the module-level override at a temp file; reset default manager."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(theme_manager, "SETTINGS_PATH", path)
    theme_manager.set_default_manager(None)
    yield path
    theme_manager.set_default_manager(None)


# ---------------------------------------------------------------------------
# Defaults: missing / invalid / unreadable settings -> "light"
# ---------------------------------------------------------------------------

def test_missing_settings_file_defaults_to_light(tmp_path):
    manager = ThemeManager(settings_path=tmp_path / "does_not_exist.json")
    assert manager.get_current_theme() == "light"


def test_corrupt_json_defaults_to_light(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not valid json!!", encoding="utf-8")
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


@pytest.mark.parametrize("payload", ['[1, 2, 3]', '"light"', "42", "null", "true"])
def test_non_dict_json_defaults_to_light(tmp_path, payload):
    path = tmp_path / "settings.json"
    path.write_text(payload, encoding="utf-8")
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


@pytest.mark.parametrize(
    "value",
    ["purple", "", "   ", "dark mode", 42, None, True, ["dark"], {"theme": "dark"}],
)
def test_invalid_theme_value_defaults_to_light(tmp_path, value):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({theme_manager.THEME_KEY: value}), encoding="utf-8")
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


def test_missing_theme_key_defaults_to_light(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"host": "localhost"}), encoding="utf-8")
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


def test_unreadable_file_defaults_to_light(tmp_path):
    # A directory at the settings path makes read_text raise OSError
    # (IsADirectoryError) regardless of user permissions.
    path = tmp_path / "settings.json"
    path.mkdir()
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


def test_invalid_utf8_file_defaults_to_light(tmp_path):
    path = tmp_path / "settings.json"
    path.write_bytes(b"\xff\xfe\x00invalid utf-8 \xc3")
    assert ThemeManager(settings_path=path).get_current_theme() == "light"


def test_saved_theme_is_loaded(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({theme_manager.THEME_KEY: "dark"}), encoding="utf-8")
    assert ThemeManager(settings_path=path).get_current_theme() == "dark"


# ---------------------------------------------------------------------------
# get_current_theme: normalization of valid values
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("light", "light"),
        ("LIGHT", "light"),
        ("  Light  ", "light"),
        ("dark", "dark"),
        ("DaRk", "dark"),
        ("\tdark\n", "dark"),
    ],
)
def test_get_current_theme_normalizes_saved_values(tmp_path, raw, expected):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({theme_manager.THEME_KEY: raw}), encoding="utf-8")
    manager = ThemeManager(settings_path=path)
    assert manager.get_current_theme() == expected
    assert manager.get_current_theme() in THEMES


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("dark", "dark"), (" DARK ", "dark"), ("Light", "light")],
)
def test_constructor_theme_arg_is_normalized(tmp_path, raw, expected):
    manager = ThemeManager(settings_path=tmp_path / "settings.json", theme=raw)
    assert manager.get_current_theme() == expected


@pytest.mark.parametrize("bad", ["purple", "", 42, "dark-mode"])
def test_invalid_constructor_theme_raises(tmp_path, bad):
    # ``None`` is the "not specified" sentinel (load from settings), not an
    # invalid theme — only non-None, non-theme values are rejected.
    with pytest.raises(ValueError):
        ThemeManager(settings_path=tmp_path / "settings.json", theme=bad)


# ---------------------------------------------------------------------------
# set_theme: persistence of valid values
# ---------------------------------------------------------------------------

def test_set_theme_dark_persists_to_file(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("dark") is True
    assert manager.get_current_theme() == "dark"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_set_theme_light_persists_to_file(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path, theme="dark")
    assert manager.set_theme("light") is True
    assert manager.get_current_theme() == "light"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "light"


def test_set_theme_normalizes_and_persists_canonical(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("  DaRk  ") is True
    assert manager.get_current_theme() == "dark"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_set_theme_preserves_other_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"host": "localhost", "port": 6379}), encoding="utf-8")
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("dark") is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"host": "localhost", "port": 6379, theme_manager.THEME_KEY: "dark"}


def test_set_theme_creates_missing_parent_dirs(tmp_path):
    path = tmp_path / "nested" / "deeper" / "settings.json"
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("dark") is True
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_set_theme_same_value_reaffirms_file(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path, theme="light")
    assert manager.set_theme("light") is True
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "light"


def test_set_theme_replaces_corrupt_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{corrupt!!", encoding="utf-8")
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("dark") is True
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_roundtrip_new_manager_reads_persisted_theme(tmp_path):
    path = tmp_path / "settings.json"
    ThemeManager(settings_path=path).set_theme("dark")
    assert ThemeManager(settings_path=path).get_current_theme() == "dark"


# ---------------------------------------------------------------------------
# set_theme: invalid values change nothing and write nothing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["purple", "", "   ", "dark mode", 42, None, True, ["dark"]])
def test_invalid_set_theme_returns_false_and_keeps_state(tmp_path, bad):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({theme_manager.THEME_KEY: "dark"}), encoding="utf-8")
    manager = ThemeManager(settings_path=path)
    assert manager.get_current_theme() == "dark"

    assert manager.set_theme(bad) is False
    assert manager.get_current_theme() == "dark"
    # File untouched: still exactly what the test wrote.
    assert json.loads(path.read_text(encoding="utf-8")) == {theme_manager.THEME_KEY: "dark"}


def test_invalid_set_theme_does_not_create_file(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path)
    assert manager.set_theme("nope") is False
    assert not path.exists()


# ---------------------------------------------------------------------------
# toggle_theme: alternation + persistence
# ---------------------------------------------------------------------------

def test_toggle_theme_alternates_and_persists(tmp_path):
    path = tmp_path / "settings.json"
    manager = ThemeManager(settings_path=path)
    assert manager.get_current_theme() == "light"

    assert manager.toggle_theme() == "dark"
    assert manager.get_current_theme() == "dark"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"

    assert manager.toggle_theme() == "light"
    assert manager.get_current_theme() == "light"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "light"

    assert manager.toggle_theme() == "dark"
    assert json.loads(path.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_toggle_from_loaded_dark_starts_with_light(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({theme_manager.THEME_KEY: "dark"}), encoding="utf-8")
    manager = ThemeManager(settings_path=path)
    assert manager.toggle_theme() == "light"
    assert manager.get_current_theme() == "light"


def test_toggle_persists_for_fresh_manager_each_step(tmp_path):
    path = tmp_path / "settings.json"
    ThemeManager(settings_path=path).toggle_theme()  # light -> dark
    assert ThemeManager(settings_path=path).toggle_theme() == "light"  # dark -> light
    assert ThemeManager(settings_path=path).toggle_theme() == "dark"


# ---------------------------------------------------------------------------
# apply_theme: headless exercise (no Tk mainloop, no real root)
# ---------------------------------------------------------------------------

def test_apply_theme_configures_dummy_widget(tmp_path):
    manager = ThemeManager(settings_path=tmp_path / "settings.json")
    widget = DummyWidget()
    assert manager.apply_theme(widget) is True
    assert widget.configure_calls == [
        {"bg": THEMES["light"]["background"], "fg": THEMES["light"]["foreground"]}
    ]


def test_apply_theme_uses_dark_palette(tmp_path):
    manager = ThemeManager(settings_path=tmp_path / "settings.json", theme="dark")
    widget = DummyWidget()
    assert manager.apply_theme(widget) is True
    assert widget.configure_calls == [
        {"bg": THEMES["dark"]["background"], "fg": THEMES["dark"]["foreground"]}
    ]


def test_apply_theme_broken_winfo_still_configures_widget(tmp_path):
    manager = ThemeManager(settings_path=tmp_path / "settings.json")
    widget = BrokenWinfoWidget()
    assert manager.apply_theme(widget) is True
    assert len(widget.configure_calls) == 1


def test_apply_theme_no_root_available_returns_false(monkeypatch, tmp_path):
    _install_fake_tkinter(monkeypatch, default_root=None)
    manager = ThemeManager(settings_path=tmp_path / "settings.json")
    assert manager.apply_theme() is False


def test_apply_theme_applies_ttk_style_via_mock(monkeypatch, tmp_path):
    fake_root = object()
    style = _make_style_mock()
    style_factory = MagicMock(return_value=style)  # ttk.Style(root) -> style
    _install_fake_tkinter(monkeypatch, default_root=fake_root, style=style_factory)
    manager = ThemeManager(settings_path=tmp_path / "settings.json", theme="dark")

    assert manager.apply_theme() is True

    style_factory.assert_called_once_with(fake_root)
    style.theme_create.assert_called_once_with("redis_explorer_dark", "clam")
    style.theme_use.assert_called_once_with("redis_explorer_dark")
    style.configure.assert_any_call(
        ".",
        background=THEMES["dark"]["background"],
        foreground=THEMES["dark"]["foreground"],
    )
    # Every palette role got configured on its ttk class(es).
    configured_classes = {call.args[0] for call in style.configure.call_args_list}
    assert {"TFrame", "TButton", "TMenubutton", "TMenu", "TLabel"} <= configured_classes


def test_apply_theme_skips_theme_create_when_registered(monkeypatch, tmp_path):
    fake_root = object()
    style = _make_style_mock()
    style.theme_names.return_value = ["clam", "redis_explorer_light"]
    style_factory = MagicMock(return_value=style)
    _install_fake_tkinter(monkeypatch, default_root=fake_root, style=style_factory)
    manager = ThemeManager(settings_path=tmp_path / "settings.json")  # light

    assert manager.apply_theme() is True
    style.theme_create.assert_not_called()
    style.theme_use.assert_called_once_with("redis_explorer_light")


def test_apply_theme_widget_toplevel_uses_style(monkeypatch, tmp_path):
    fake_root = object()
    style = _make_style_mock()
    style_factory = MagicMock(return_value=style)
    _install_fake_tkinter(monkeypatch, style=style_factory)

    class Widget:
        def winfo_toplevel(self):
            return fake_root

    manager = ThemeManager(settings_path=tmp_path / "settings.json", theme="dark")
    assert manager.apply_theme(Widget()) is True
    style_factory.assert_called_once_with(fake_root)
    style.theme_use.assert_called_once_with("redis_explorer_dark")


def test_apply_theme_never_constructs_tk_root(monkeypatch, tmp_path):
    # The fake Tk class raises on construction; the dummy-widget path must
    # succeed without ever touching it (no root creation, no mainloop).
    _install_fake_tkinter(monkeypatch, default_root=None)
    manager = ThemeManager(settings_path=tmp_path / "settings.json")
    widget = DummyWidget()
    assert manager.apply_theme(widget) is True


# ---------------------------------------------------------------------------
# Module-level convenience API (default manager)
# ---------------------------------------------------------------------------

def test_module_get_current_theme_defaults_to_light(sandbox):
    assert theme_manager.get_current_theme() == "light"


def test_module_set_theme_persists(sandbox):
    assert theme_manager.set_theme("dark") is True
    assert theme_manager.get_current_theme() == "dark"
    assert json.loads(sandbox.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "dark"


def test_module_invalid_set_theme_writes_nothing(sandbox):
    assert theme_manager.set_theme("nope") is False
    assert theme_manager.get_current_theme() == "light"
    assert not sandbox.exists()


def test_module_toggle_theme_persists(sandbox):
    assert theme_manager.toggle_theme() == "dark"
    assert theme_manager.toggle_theme() == "light"
    assert json.loads(sandbox.read_text(encoding="utf-8"))[theme_manager.THEME_KEY] == "light"


def test_module_apply_theme_with_dummy_widget(sandbox):
    widget = DummyWidget()
    assert theme_manager.apply_theme(widget) is True
    assert widget.configure_calls


# ---------------------------------------------------------------------------
# Settings-path resolution order
# ---------------------------------------------------------------------------

def test_explicit_path_wins_over_module_override(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit.json"
    monkeypatch.setattr(theme_manager, "SETTINGS_PATH", tmp_path / "override.json")
    manager = ThemeManager(settings_path=explicit)
    assert manager.settings_path == explicit


def test_module_override_used_when_no_explicit_path(tmp_path, monkeypatch):
    override = tmp_path / "override.json"
    monkeypatch.setattr(theme_manager, "SETTINGS_PATH", override)
    assert ThemeManager().settings_path == override


def test_repo_root_fallback_when_no_override():
    # SETTINGS_PATH is None by default; the fallback is repo-root settings.json.
    # Only the resolved path is inspected — the file itself is never touched.
    assert theme_manager.SETTINGS_PATH is None
    expected = pathlib.Path(theme_manager.__file__).resolve().parents[2] / "settings.json"
    assert ThemeManager().settings_path == expected