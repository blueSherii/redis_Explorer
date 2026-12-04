"""Tests for the package-level command registry (src.command_runner.__init__).

Covers registration, dispatch, menu attachment, and the connection-provider
bridge. The dialog *flows* themselves are covered by ``test_export_import_ui``;
the shared ``FakeHost`` is reused from there.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src import command_runner  # noqa: E402
from src.command_runner.ui import export_import_ui as ui  # noqa: E402
from src.tests.test_export_import_ui import FakeHost  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes: a minimal redis-py-shaped client (decode_responses semantics)
# ---------------------------------------------------------------------------


class FakePipeline:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.ops: list[tuple[str, object]] = []

    def set(self, key: str, value: object) -> None:
        self.ops.append((key, value))

    def execute(self) -> list[bool]:
        for key, value in self.ops:
            self.client.store[key] = value
        return [True] * len(self.ops)


class FakeClient:
    """Just enough redis.Redis for the provider bridge."""

    def __init__(self, store: dict) -> None:
        self.store = dict(store)

    def scan_iter(self, pattern: str) -> iter:
        assert pattern == "*"
        return iter(sorted(self.store))

    def get(self, key: str) -> object:
        return self.store.get(key)

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)


@pytest.fixture(autouse=True)
def _clean_registry():
    command_runner.reset_registry()
    yield
    command_runner.reset_registry()


# ---------------------------------------------------------------------------
# Registration / listing
# ---------------------------------------------------------------------------


def test_install_registers_both_commands():
    installed = command_runner.install_export_import_commands(host=FakeHost())

    assert set(installed) == {command_runner.COMMAND_EXPORT, command_runner.COMMAND_IMPORT}
    ids = [spec.id for spec in command_runner.list_commands()]
    assert ids == ["export_keys", "import_snapshot"]  # sorted, stable for menus
    titles = [spec.title for spec in command_runner.list_commands()]
    assert any("Export" in t for t in titles) and any("Import" in t for t in titles)


def test_duplicate_registration_requires_force():
    command_runner.install_export_import_commands(host=FakeHost())
    with pytest.raises(ValueError, match="already registered"):
        command_runner.install_export_import_commands(host=FakeHost())
    command_runner.install_export_import_commands(  # must not raise
        host=FakeHost(), force=True
    )


def test_dispatch_unknown_id_is_actionable():
    with pytest.raises(KeyError, match=r"Unknown command 'nope'.*<none registered>"):
        command_runner.dispatch("nope")


# ---------------------------------------------------------------------------
# Dispatch: end-to-end through the registry
# ---------------------------------------------------------------------------


def test_dispatch_export_writes_snapshot(tmp_path):
    client = FakeClient({"a": "1", "b": {"x": 2}})
    out = tmp_path / "snap.json"
    host = FakeHost(select_result=["a"], export_path=str(out))
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.ok and result.key_count == 1
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    assert snapshot["data"] == {"a": "1"}
    assert snapshot["version"] == 1


def test_dispatch_import_round_trips_through_provider(tmp_path):
    client = FakeClient({"keep": "me"})
    src_store = {"user:1": {"n": 1}, "user:2": "two"}
    snap = tmp_path / "in.json"
    from src.command_runner import export_import as backend

    backend.export_selected_keys(
        sorted(src_store), str(snap), get_value_callable=src_store.__getitem__
    )

    host = FakeHost(import_path=str(snap))
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert result.ok and result.key_count == 2
    assert client.store["user:1"] == {"n": 1}
    assert client.store["user:2"] == "two"
    assert client.store["keep"] == "me"  # untouched


# ---------------------------------------------------------------------------
# Connection-provider bridge semantics
# ---------------------------------------------------------------------------


def test_disconnected_provider_reports_error_not_crash():
    host = FakeHost()
    command_runner.install_export_import_commands(lambda: None, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.status == "error"
    assert host.errors and "Connect first" in host.errors[0][1]


def test_provider_is_consulted_on_every_command():
    """(Re)connections are picked up without reinstalling commands."""
    holder = {"client": FakeClient({"only_a": "1"})}
    host = FakeHost(select_result=None)
    command_runner.install_export_import_commands(lambda: holder["client"], host=host)

    command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert host.available_seen == ["only_a"]

    holder["client"] = FakeClient({"fresh_1": "x", "fresh_2": "y"})
    command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert host.available_seen == ["fresh_1", "fresh_2"]


def test_install_without_provider_yields_connect_first_flows():
    host = FakeHost()
    command_runner.install_export_import_commands(host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert result.status == "error"
    assert host.errors and "No key source" in host.errors[0][1]


# ---------------------------------------------------------------------------
# Menu attachment
# ---------------------------------------------------------------------------


class FakeMenu:
    def __init__(self) -> None:
        self.items: list[tuple[str, object]] = []

    def add_command(self, *, label, command):
        self.items.append((label, command))


def test_attach_menus_before_install_fails_actionably():
    with pytest.raises(KeyError, match="install_export_import_commands"):
        command_runner.attach_menus(FakeMenu())


def test_attach_menus_uses_spec_titles_and_dispatches_lazily(tmp_path):
    client = FakeClient({"k": "v"})
    out = tmp_path / "m.json"
    host = FakeHost(select_result=["k"], export_path=str(out))
    command_runner.install_export_import_commands(lambda: client, host=host)

    menu = FakeMenu()
    added = command_runner.attach_menus(menu)

    assert added == [
        ("export_keys", "Export Keys\u2026"),
        ("import_snapshot", "Import Snapshot\u2026"),
    ]
    assert [label for label, _ in menu.items] == [t for _, t in added]

    # Invoking the recorded menu callback runs the live flow (late binding:
    # it dispatches through the registry at click time).
    export_cb = dict(menu.items)["Export Keys\u2026"]
    export_cb()
    assert out.exists()


def test_menu_callback_surfaces_error_status_without_raising(capsys):
    host = FakeHost()  # no selection script -> cancelled? no: no source -> error
    command_runner.install_export_import_commands(host=host)
    menu = FakeMenu()
    command_runner.attach_menus(menu)

    export_cb = dict(menu.items)["Export Keys\u2026"]
    export_cb()  # must not raise into the Tk mainloop

    captured = capsys.readouterr()
    assert "[export_keys] error:" in captured.out


def test_menu_callback_stays_quiet_on_cancellation(capsys):
    client = FakeClient({"k": "v"})
    host = FakeHost(select_result=None)  # user cancelled the picker
    command_runner.install_export_import_commands(lambda: client, host=host)
    menu = FakeMenu()
    command_runner.attach_menus(menu)

    dict(menu.items)["Export Keys\u2026"]()

    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# Default host resolution (GUI toolkit availability)
# ---------------------------------------------------------------------------


def test_default_host_requires_gui_toolkit(monkeypatch):
    monkeypatch.setattr(ui, "TK_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="tkinter is unavailable"):
        command_runner.install_export_import_commands()  # no explicit host


@pytest.mark.skipif(
    not getattr(ui, "TK_AVAILABLE", False), reason="needs tkinter to reach root check"
)
def test_default_host_requires_root_window():
    with pytest.raises(ValueError, match="No dialog backend"):
        command_runner.install_export_import_commands()  # toolkit ok, no root/host


# ---------------------------------------------------------------------------
# Registry lookup + successful default-host construction (t_eb3afde7, P1-B)
# ---------------------------------------------------------------------------


def test_get_command_returns_registered_spec_or_none():
    assert command_runner.get_command("export_keys") is None  # fresh registry

    command_runner.install_export_import_commands(host=FakeHost())
    spec = command_runner.get_command("export_keys")
    assert spec is not None and spec.id == "export_keys"
    assert spec is command_runner.get_command(command_runner.COMMAND_EXPORT)
    assert command_runner.get_command("no_such_command") is None


def test_default_host_builds_tk_dialog_host_with_given_root(monkeypatch):
    seen = {}

    class Recorder:  # stands in for ui.TkDialogHost (a thin Tk adapter)
        def __init__(self, root):
            seen["root"] = root

    monkeypatch.setattr(ui, "TK_AVAILABLE", True)
    monkeypatch.setattr(ui, "TkDialogHost", Recorder)
    host = command_runner._build_default_host("SENTINEL-ROOT")
    assert isinstance(host, Recorder)
    assert seen == {"root": "SENTINEL-ROOT"}  # root window passed through
