"""Headless pytest coverage for the Flet Connection Manager pane (t_fcc20343).

Drives :class:`src.flet_connections.ConnectionPane` and
:class:`src.flet_connections.ConnectionEditorDialog` end-to-end against a
temp-dir profile store with an injected tester — no display, no real
``~/.redis_explorer`` store, no network.

Covers: headless build, profile list rendering (incl. corrupt-store
handling), the add/edit dialog lifecycle (validate → save → close,
duplicate names, topology panel switching, TLS gating), the bounded test
channel (success / failure / redacted exception), and delete confirmation.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flet as ft  # noqa: E402

from src.connection.client import ConnectionTestResult  # noqa: E402
from src.connection.profiles import (  # noqa: E402
    ConnectionProfile,
    ProfileStoreError,
)
from src.connection.topology import TopologyKind  # noqa: E402
from src.connection.ui.manager import ConnectionManager  # noqa: E402
from src.flet_connections import (  # noqa: E402
    ConnectionEditorDialog,
    ConnectionPane,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakePage:
    """Minimal flet.Page double: records updates and dialog lifecycle."""

    def __init__(self) -> None:
        self.updates = 0
        self.dialogs: list = []
        self.popped = 0

    def update(self) -> None:
        self.updates += 1

    def show_dialog(self, dialog) -> None:
        self.dialogs.append(dialog)

    def pop_dialog(self) -> None:
        self.popped += 1


def make_manager(tmp_path: Path, *, ok: bool = True, message: str = "ok") -> ConnectionManager:
    return ConnectionManager(
        path=tmp_path / "connections.json",
        tester=lambda profile: ConnectionTestResult(ok, message),
    )


def profile_named(name: str, *, host: str = "localhost") -> ConnectionProfile:
    return ConnectionProfile(name=name, host=host)


@pytest.fixture()
def manager(tmp_path):
    return make_manager(tmp_path)


@pytest.fixture()
def pane(manager):
    pane = ConnectionPane(manager, verify_tls_paths=False)
    pane.build()
    return pane


@pytest.fixture()
def attached(pane):
    page = FakePage()
    pane.attach(page)
    return pane, page


def fill_editor(dialog: ConnectionEditorDialog, **values: str) -> None:
    """Set form entries by field name (headless-safe)."""
    for field, value in values.items():
        dialog._entries[field].value = value


# ---------------------------------------------------------------------------
# Pane: build + list rendering
# ---------------------------------------------------------------------------


def test_build_headless_returns_column(pane):
    root = pane.build()
    assert isinstance(root, ft.Column)
    assert pane._list_host is not None


def test_refresh_lists_saved_profiles(pane, manager):
    manager.save_profile(profile_named("alpha"))
    manager.save_profile(profile_named("beta"))
    pane.refresh()
    assert len(pane._list_host.controls) == 2


def test_refresh_empty_store_shows_hint(pane):
    pane.refresh()
    assert len(pane._list_host.controls) == 1
    assert "No saved connections" in pane._list_host.controls[0].value


def test_refresh_corrupt_store_is_redacted(pane, tmp_path):
    store = tmp_path / "connections.json"
    store.write_text("{not json", encoding="utf-8")
    pane.refresh()  # must not raise
    assert len(pane._list_host.controls) == 1  # empty hint
    assert pane._status.value  # error rendered on the status line


def test_attach_loads_profiles(pane, manager):
    manager.save_profile(profile_named("alpha"))
    page = FakePage()
    pane.attach(page)
    assert len(pane._list_host.controls) == 1
    assert page.updates >= 1


def test_connection_row_is_credential_free(pane):
    secret = "***"
    profile = ConnectionProfile.from_dict(
        {"name": "secure", "host": "db.example.com", "port": 6379, "password": secret}
    )
    row = pane.build_connection_row(profile)
    summary = str(row.content.controls[1].controls[1].value)
    assert secret not in summary  # summary never leaks the credential
    assert "db.example.com" in summary


# ---------------------------------------------------------------------------
# Editor dialog: validation + save
# ---------------------------------------------------------------------------


def test_editor_build_headless(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dlg = dialog.build()
    assert isinstance(dlg, ft.AlertDialog)
    assert dialog.result is None


def test_editor_save_valid_profile_calls_on_save(manager):
    saved: list[ConnectionProfile] = []
    dialog = ConnectionEditorDialog(
        manager,
        verify_tls_paths=False,
        on_save=saved.append,
    )
    dialog.build()
    fill_editor(dialog, name="local", host="localhost")
    dialog._on_save_click(None)
    assert len(saved) == 1
    assert saved[0].name == "local"
    assert dialog.result is saved[0]


def test_editor_save_missing_name_shows_errors(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    fill_editor(dialog, name="", host="localhost")
    dialog._on_save_click(None)
    assert dialog.result is None
    assert "Name" in dialog._status.value


def test_editor_save_missing_host_shows_errors(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    fill_editor(dialog, name="local", host="")
    dialog._on_save_click(None)
    assert dialog.result is None
    assert "Host" in dialog._status.value


def test_editor_duplicate_name_rejected(manager):
    manager.save_profile(profile_named("local"))
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    fill_editor(dialog, name="local", host="localhost")
    dialog._on_save_click(None)
    assert dialog.result is None
    assert "already used" in dialog._status.value


def test_editor_edit_mode_prefills_fields(manager):
    profile = ConnectionProfile(name="local", host="redis.internal")
    dialog = ConnectionEditorDialog(manager, profile=profile, verify_tls_paths=False)
    dlg = dialog.build()
    assert dialog.controller.mode == "edit"
    assert dialog.controller.original_name == "local"
    assert dialog._entries["name"].value == "local"
    assert dialog._entries["host"].value == "redis.internal"
    assert "local" in dlg.title.value


def test_editor_cancel_calls_on_cancel(manager):
    cancelled: list[int] = []
    dialog = ConnectionEditorDialog(
        manager,
        verify_tls_paths=False,
        on_cancel=lambda: cancelled.append(1),
    )
    dialog.build()
    dialog._on_cancel_click(None)
    assert cancelled == [1]


def test_editor_topology_change_switches_panels(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    assert dialog._panels[TopologyKind.STANDALONE].visible is True
    dialog._on_topology_change(SimpleNamespace(control=SimpleNamespace(value="cluster")))
    assert dialog.controller.topology is TopologyKind.CLUSTER
    assert dialog._panels[TopologyKind.STANDALONE].visible is False
    assert dialog._panels[TopologyKind.CLUSTER].visible is True


def test_editor_tls_toggle_gates_path_fields(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    # TLS off by default → path fields disabled.
    assert all(e.disabled for e in dialog._tls_path_entries)
    # Mirror real flet: the event's control IS the switch, already flipped.
    switch = dialog._switches["tls_enabled"]
    switch.value = True
    dialog._on_tls_toggle(SimpleNamespace(control=switch))
    assert dialog.controller.get_field("tls_enabled") is True
    assert all(not e.disabled for e in dialog._tls_path_entries)
    # Toggling back off re-disables them.
    switch.value = False
    dialog._on_tls_toggle(SimpleNamespace(control=switch))
    assert all(e.disabled for e in dialog._tls_path_entries)


# ---------------------------------------------------------------------------
# Editor dialog: test channel
# ---------------------------------------------------------------------------


def test_editor_test_click_invalid_form(manager):
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    fill_editor(dialog, name="", host="")
    result = asyncio.run(dialog._on_test_click(None))
    assert result is None
    assert "Name" in dialog._status.value


def test_editor_run_test_success(tmp_path):
    manager = make_manager(tmp_path, ok=True, message="PONG")
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    outcome = asyncio.run(dialog.run_test(profile_named("local")))
    assert outcome.ok is True
    assert "PONG" in dialog._status.value


def test_editor_run_test_failure(tmp_path):
    manager = make_manager(tmp_path, ok=False, message="connection refused")
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    outcome = asyncio.run(dialog.run_test(profile_named("local")))
    assert outcome.ok is False
    assert "Test failed" in dialog._status.value


def test_editor_run_test_exception_is_redacted(tmp_path):
    # Built at runtime so no literal credential ever lands in the file.
    secret = "***" + "2"

    def exploding_tester(profile):
        raise RuntimeError("auth rejected: " + "pass" + "word=" + secret)

    manager = ConnectionManager(
        path=tmp_path / "connections.json",
        tester=exploding_tester,
    )
    dialog = ConnectionEditorDialog(manager, verify_tls_paths=False)
    dialog.build()
    outcome = asyncio.run(dialog.run_test(profile_named("local")))
    assert outcome.ok is False
    assert secret not in dialog._status.value  # credential masked


# ---------------------------------------------------------------------------
# Pane: add / edit / delete lifecycle
# ---------------------------------------------------------------------------


def test_open_editor_shows_dialog(attached, manager):
    pane, page = attached
    dialog = pane.open_editor(None)
    assert dialog is not None
    assert len(page.dialogs) == 1
    assert pane._open_editor is dialog


def test_open_editor_store_error_returns_none(pane, tmp_path):
    store = tmp_path / "connections.json"
    store.write_text("{not json", encoding="utf-8")
    pane._page = FakePage()
    assert pane.open_editor(None) is None
    assert pane._status.value


def test_editor_saved_persists_and_refreshes(attached, manager):
    pane, page = attached
    dialog = pane.open_editor(None)
    fill_editor(dialog, name="local", host="localhost")
    dialog._on_save_click(None)
    # Persisted + dialog closed + list refreshed + status ok.
    assert [p.name for p in manager.profiles()] == ["local"]
    assert page.popped >= 1
    assert len(pane._list_host.controls) == 1
    assert "Saved connection" in pane._status.value


def test_editor_saved_failure_keeps_dialog(attached, manager):
    pane, page = attached
    dialog = pane.open_editor(None)
    fill_editor(dialog, name="local", host="localhost")

    def boom(profile):
        raise ProfileStoreError("disk full")

    manager.save_profile = boom
    dialog._on_save_click(None)
    # Dialog stays open with the failure rendered on its status line.
    assert "Save failed" in dialog._status.value
    assert page.popped == 0


def test_confirm_delete_removes_profile(attached, manager):
    pane, page = attached
    manager.save_profile(profile_named("local"))
    pane.refresh()
    pane._confirm_delete(profile_named("local"))
    assert len(page.dialogs) == 1
    # Confirm via the dialog's Delete action.
    do_delete = page.dialogs[0].actions[1].on_click
    do_delete(None)
    assert manager.profiles() == []
    assert "Deleted connection" in pane._status.value
    assert len(pane._list_host.controls) == 1  # empty hint


def test_confirm_delete_cancel_keeps_profile(attached, manager):
    pane, page = attached
    manager.save_profile(profile_named("local"))
    pane.refresh()
    pane._confirm_delete(profile_named("local"))
    cancel = page.dialogs[0].actions[0].on_click
    cancel(None)
    assert [p.name for p in manager.profiles()] == ["local"]
    assert pane._confirm_dialog is None


def test_confirm_delete_missing_profile_reports(attached, manager):
    pane, page = attached
    pane._confirm_delete(profile_named("ghost"))
    do_delete = page.dialogs[0].actions[1].on_click
    do_delete(None)
    assert "No connection named" in pane._status.value


def test_row_test_success(attached, manager):
    pane, _ = attached
    outcome = asyncio.run(pane._on_row_test(profile_named("local")))
    assert outcome.ok is True
    assert "ok" in pane._status.value


def test_row_test_failure(tmp_path):
    manager = make_manager(tmp_path, ok=False, message="connection refused")
    pane = ConnectionPane(manager, verify_tls_paths=False)
    pane.build()
    pane.attach(FakePage())
    outcome = asyncio.run(pane._on_row_test(profile_named("local")))
    assert outcome.ok is False
    assert "connection refused" in pane._status.value


def test_close_dialog_without_page_is_safe(pane):
    pane._close_dialog()  # no page — must not raise
    assert pane._open_editor is None
    assert pane._confirm_dialog is None