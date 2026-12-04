"""Tests for the export/import UI layer (MANIFEST §1 Export/Import, §5 M8 UI).

Strategy (mirrors the ``test_theme`` conventions): all *decisions* live in
display-independent pieces — :class:`SnapshotService` (backend adapter),
:class:`KeySelectionModel`, :class:`ExportImportFlows` (orchestration behind a
fake :class:`DialogHost`), and the command registry — and are fully exercised
headless.  The Tk glue in :class:`TkDialogHost` is covered by monkeypatching
the ``filedialog``/``messagebox`` entry points (no window needed), and
``KeySelectionDialog`` itself runs end-to-end wherever Tk can open a window,
on the session ``tk_root`` fixture shared with the M9 suite.

Every flow assertion checks three things: returned :class:`FlowResult` status,
what the user was told (info/error dialogs), and what actually hit disk or the
value sink — cancellation must produce *no* side effects at all.
"""

from __future__ import annotations

import json
import pathlib
import sys
from datetime import datetime, timezone

import pytest

# Make ``src`` importable no matter how pytest was invoked (see CI note).
_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner import export_import  # noqa: E402
from src.command_runner.ui import export_import_ui as ui  # noqa: E402

# The session-scoped ``tk_root`` fixture is registered suite-wide by the
# top-level conftest (pytest_plugins), no import needed.


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeHost(ui.DialogHost):
    """Scriptable DialogHost: canned answers + full call recording."""

    def __init__(
        self,
        *,
        select_result=None,
        export_path=None,
        import_path=None,
        confirm_answer=True,
    ) -> None:
        self.select_result = select_result  # list | None (None = cancelled)
        self.export_path = export_path
        self.import_path = import_path
        self.confirm_answer = confirm_answer
        self.calls: list[str] = []
        self.infos: list[tuple[str, str]] = []
        self.errors: list[tuple[str, str]] = []
        self.confirms: list[tuple[str, str]] = []

    def select_keys(self, available):
        self.calls.append("select_keys")
        self.available_seen = list(available)
        return self.select_result

    def choose_export_path(self, suggested_name):
        self.calls.append("choose_export_path")
        self.suggested_name = suggested_name
        return self.export_path

    def choose_import_path(self):
        self.calls.append("choose_import_path")
        return self.import_path

    def show_info(self, title, message):
        self.infos.append((title, message))

    def show_error(self, title, message):
        self.errors.append((title, message))

    def confirm(self, title, message):
        self.confirms.append((title, message))
        return self.confirm_answer


def make_store() -> dict:
    return {
        "user:1": {"name": "ada", "score": 42},
        "user:2": "bob",
        "counter": 7,
        "flag": True,
    }


def make_service(store=None, *, apply_values="default"):
    """Real SnapshotService wired to a dict-backed fake Redis."""
    store = make_store() if store is None else store
    sink = {}

    def _apply(values):
        sink.update(values)
        store.update(values)

    writer = _apply if apply_values == "default" else apply_values
    service = ui.SnapshotService(
        list_keys=lambda: sorted(store),
        get_value=store.__getitem__,
        apply_values=writer if callable(writer) else None,
    )
    return service, store, sink


# ---------------------------------------------------------------------------
# DialogHost port contract
# ---------------------------------------------------------------------------


def test_dialog_host_port_requires_implementation():
    """The base port is abstract-by-convention: every service raises."""
    host = ui.DialogHost()
    with pytest.raises(NotImplementedError):
        host.select_keys(["a"])
    with pytest.raises(NotImplementedError):
        host.choose_export_path("x.json")
    with pytest.raises(NotImplementedError):
        host.choose_import_path()
    with pytest.raises(NotImplementedError):
        host.show_info("t", "m")
    with pytest.raises(NotImplementedError):
        host.show_error("t", "m")
    with pytest.raises(NotImplementedError):
        host.confirm("t", "m")


# ---------------------------------------------------------------------------
# Default filename
# ---------------------------------------------------------------------------


def test_default_export_name_is_timestamped_json():
    name = ui.default_export_name(datetime(2026, 12, 4, 8, 30, 5, tzinfo=timezone.utc))
    assert name == "redis-snapshot-20261204T083005Z.json"
    assert " " not in ui.default_export_name()
    assert ui.default_export_name().endswith(".json")


# ---------------------------------------------------------------------------
# KeySelectionModel (the dialog's decision logic)
# ---------------------------------------------------------------------------


def test_model_sorts_available_and_drops_stale_selection():
    model = ui.KeySelectionModel(available=["b", "a", "c"], selected={"b", "gone"})
    assert model.available == ["a", "b", "c"]
    assert model.selected == {"b"}  # 'gone' never existed


def test_model_filter_is_case_insensitive_substring():
    model = ui.KeySelectionModel(available=["User:1", "user:2", "config"])
    model.query = "USER"
    assert model.matched == ["User:1", "user:2"]
    model.query = "   "  # blank query shows everything
    assert model.matched == ["User:1", "config", "user:2"]


def test_model_toggle_and_select_all_respect_filter():
    model = ui.KeySelectionModel(available=["k1", "k2", "other"])
    model.toggle("k1")
    assert model.selected == {"k1"}
    model.toggle("k1")
    assert model.selected == set()

    model.query = "k"
    model.set_all_matching(True)
    assert model.selected == {"k1", "k2"}  # 'other' excluded by filter
    model.query = ""
    model.set_all_matching(False)
    assert model.selected == set()
    assert model.selected_sorted == []


# ---------------------------------------------------------------------------
# SnapshotService (adapter over the real backend)
# ---------------------------------------------------------------------------


def test_available_keys_without_source_or_empty_source(tmp_path):
    with pytest.raises(ValueError, match="No key source"):
        ui.SnapshotService().available_keys()

    empty = ui.SnapshotService(list_keys=lambda: [])
    with pytest.raises(ValueError, match="no keys"):
        empty.available_keys()


def test_export_without_value_reader_is_an_actionable_error(tmp_path):
    service = ui.SnapshotService(list_keys=lambda: ["a"])
    with pytest.raises(ValueError, match="value reader"):
        service.export(["a"], str(tmp_path / "snap.json"))


def test_export_happy_path_then_preview(tmp_path):
    service, store, _ = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:1", "counter"], str(path))

    written = json.loads(path.read_text())
    assert set(written["data"]) == {"user:1", "counter"}

    preview = service.preview(str(path))
    assert preview.key_count == 2
    assert preview.exported_at == written["metadata"]["exported_at"]
    assert "overwritten" in preview.summary_text().lower()


def test_export_wraps_oserror(tmp_path):
    service, _, _ = make_service()
    with pytest.raises(ValueError, match="Could not write snapshot"):
        service.export(["user:1"], str(tmp_path))  # a directory is not writable as a file


@pytest.mark.parametrize("kind", ["missing", "malformed", "tampered"])
def test_preview_surfaces_backend_validation_errors(tmp_path, kind):
    service, _, _ = make_service()
    if kind == "missing":
        target = tmp_path / "nope.json"
    elif kind == "malformed":
        target = tmp_path / "bad.json"
        target.write_text("{not json")
    else:  # tampered: valid structure, broken integrity hash
        good = tmp_path / "good.json"
        service.export(["user:1"], str(good))
        snapshot = json.loads(good.read_text())
        snapshot["data"]["user:1"] = "mutated"
        target = tmp_path / "tampered.json"
        target.write_text(json.dumps(snapshot))

    with pytest.raises(ValueError):
        service.preview(str(target))


def test_apply_without_writer_and_sink_round_trip(tmp_path):
    no_writer = ui.SnapshotService(apply_values=None)
    with pytest.raises(ValueError, match="key writer"):
        no_writer.apply(str(tmp_path / "x.json"))

    service, store, sink = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:2", "flag"], str(path))
    # Change the source, then import back through a fresh store.
    fresh = {"user:2": "OLD", "flag": False}
    service2, store2, sink2 = make_service(fresh)
    assert service2.apply(str(path)) == 2
    assert store2["user:2"] == "bob"
    assert store2["flag"] is True
    assert set(sink2) == {"user:2", "flag"}


def test_apply_wraps_writer_failures(tmp_path):
    def boom(values):
        raise RuntimeError("READONLY replica")

    service, _, _ = make_service(apply_values=boom)
    path = tmp_path / "snap.json"
    ui.SnapshotService(list_keys=lambda: ["a"], get_value=lambda k: 1).export(["a"], str(path))
    with pytest.raises(ValueError, match="Failed while writing"):
        service.apply(str(path))


# ---------------------------------------------------------------------------
# Export flow
# ---------------------------------------------------------------------------


def test_export_cancelled_at_key_selection_has_no_side_effects(tmp_path):
    service, _, _ = make_service()
    host = FakeHost(select_result=None)
    result = ui.ExportImportFlows(host, service).run_export()
    assert result.cancelled and not result.ok
    assert host.calls == ["select_keys"]
    assert not host.infos and not host.errors
    assert list(tmp_path.iterdir()) == []


def test_export_without_connection_reports_error_before_dialogs():
    host = FakeHost()
    result = ui.ExportImportFlows(host, ui.SnapshotService()).run_export()
    assert result.status == ui.STATUS_ERROR
    assert host.calls == []  # never opened a chooser
    assert host.errors and host.errors[0][0] == "Export failed"


def test_export_empty_selection_is_reported_as_nothing_to_do():
    service, _, _ = make_service()
    host = FakeHost(select_result=[])
    result = ui.ExportImportFlows(host, service).run_export()
    assert result.cancelled
    assert host.infos and host.infos[0][0] == "Nothing to export"


def test_export_cancelled_at_path_choice_writes_nothing(tmp_path):
    service, _, _ = make_service()
    host = FakeHost(select_result=["user:1"], export_path=None)
    result = ui.ExportImportFlows(host, service).run_export()
    assert result.cancelled
    assert host.calls == ["select_keys", "choose_export_path"]
    assert host.suggested_name.endswith(".json")  # suggested default honoured
    assert list(tmp_path.iterdir()) == []


def test_export_happy_path_through_flows(tmp_path):
    service, _, _ = make_service()
    target = tmp_path / "out" / "snapshot.json"
    host = FakeHost(select_result=["user:1", "counter"], export_path=str(target))
    result = ui.ExportImportFlows(host, service).run_export()

    assert result.ok and result.status == ui.STATUS_EXPORTED
    assert result.key_count == 2
    assert target.is_file()
    # Round-trips through the backend untouched:
    assert export_import.import_snapshot(str(target)) == {
        "user:1": {"name": "ada", "score": 42},
        "counter": 7,
    }
    assert host.infos and host.infos[0][0] == "Export complete"


def test_export_backend_failure_surfaces_error_not_crash(tmp_path, monkeypatch):
    service, _, _ = make_service()
    monkeypatch.setattr(
        service, "export", lambda keys, path: (_ for _ in ()).throw(ValueError("disk on fire"))
    )
    host = FakeHost(select_result=["user:1"], export_path=str(tmp_path / "s.json"))
    result = ui.ExportImportFlows(host, service).run_export()
    assert result.status == ui.STATUS_ERROR and not result.ok
    assert host.errors == [("Export failed", "disk on fire")]


def test_export_unexpected_failure_surfaces_error(tmp_path, monkeypatch):
    service, _, _ = make_service()

    def boom(keys, path):
        raise RuntimeError("exploded")

    monkeypatch.setattr(service, "export", boom)
    host = FakeHost(select_result=["user:1"], export_path=str(tmp_path / "s.json"))
    result = ui.ExportImportFlows(host, service).run_export()
    assert result.status == ui.STATUS_ERROR
    assert "Unexpected export error" in host.errors[0][1]


# ---------------------------------------------------------------------------
# Import flow
# ---------------------------------------------------------------------------


def test_import_cancelled_at_file_picker(tmp_path):
    service, _, _ = make_service()
    host = FakeHost(import_path=None)
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.cancelled
    assert host.calls == ["choose_import_path"]
    assert not host.infos and not host.errors and not host.confirms


def test_import_invalid_snapshot_shows_validation_error_and_never_confirms(tmp_path):
    service, _, _ = make_service()
    bad = tmp_path / "bad.json"
    bad.write_text("this is not json")
    host = FakeHost(import_path=str(bad))
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.status == ui.STATUS_ERROR
    assert host.errors and host.errors[0][0] == "Invalid snapshot"
    assert host.confirms == []  # preview failure must not offer to apply


def test_import_rejects_tampered_snapshot(tmp_path):
    service, _, _ = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:1"], str(path))
    snapshot = json.loads(path.read_text())
    snapshot["data"]["user:1"] = {"name": "evil", "score": 0}
    path.write_text(json.dumps(snapshot))

    host = FakeHost(import_path=str(path))
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.status == ui.STATUS_ERROR
    assert "integrity" in host.errors[0][1].lower()


def test_import_preview_is_shown_and_declining_applies_nothing(tmp_path):
    store = make_store()
    service, _, _ = make_service(store)
    path = tmp_path / "snap.json"
    service.export(["counter"], str(path))

    fresh_store = {"counter": 999}
    service2, store2, sink2 = make_service(fresh_store)
    host = FakeHost(import_path=str(path), confirm_answer=False)
    result = ui.ExportImportFlows(host, service2).run_import()

    assert result.cancelled
    title, summary = host.confirms[0]
    assert title == "Confirm import"
    assert "Keys: 1" in summary and str(path) in summary  # preview rendered
    assert store2["counter"] == 999  # untouched
    assert sink2 == {}


def test_import_confirming_applies_values(tmp_path):
    service, _, _ = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:2", "flag"], str(path))

    fresh = {"user:2": "OLD", "flag": None}
    service2, store2, sink2 = make_service(fresh)
    host = FakeHost(import_path=str(path), confirm_answer=True)
    result = ui.ExportImportFlows(host, service2).run_import()

    assert result.ok and result.status == ui.STATUS_IMPORTED
    assert result.key_count == 2
    assert store2["user:2"] == "bob" and store2["flag"] is True
    assert host.infos and host.infos[0][0] == "Import complete"


def test_import_writer_failure_surfaces_error(tmp_path, monkeypatch):
    service, _, _ = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:1"], str(path))

    def boom(p):
        raise RuntimeError("connection lost")

    monkeypatch.setattr(service, "preview", lambda p: ui.ImportPreview(p, 1, "now"))
    monkeypatch.setattr(service, "apply", boom)
    host = FakeHost(import_path=str(path), confirm_answer=True)
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.status == ui.STATUS_ERROR
    assert host.errors[-1][0] == "Import failed"
    assert "connection lost" in host.errors[-1][1]


def test_import_reader_unexpected_failure_surfaces_error(tmp_path, monkeypatch):
    service, _, _ = make_service()

    def boom(p):
        raise RuntimeError("fs exploded")

    monkeypatch.setattr(service, "preview", boom)
    host = FakeHost(import_path=str(tmp_path / "s.json"))
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.status == ui.STATUS_ERROR
    assert "Unexpected error reading snapshot" in host.errors[-1][1]


# ---------------------------------------------------------------------------
# Command-runner wiring
# ---------------------------------------------------------------------------


def test_build_commands_exposes_both_dialogs_as_runner_commands(tmp_path):
    service, _, _ = make_service()
    host = FakeHost(select_result=None, import_path=None)
    commands = ui.build_commands(ui.ExportImportFlows(host, service))

    assert set(commands) == {ui.COMMAND_EXPORT, ui.COMMAND_IMPORT}
    for spec in commands.values():
        assert spec.title and callable(spec.callback)

    assert ui.run_command(commands, ui.COMMAND_EXPORT).cancelled
    assert ui.run_command(commands, ui.COMMAND_IMPORT).cancelled
    assert host.calls == ["select_keys", "choose_import_path"]


def test_run_command_unknown_id_lists_known_commands():
    commands = {"export_keys": ui.CommandSpec("export_keys", "x", lambda: None)}
    with pytest.raises(KeyError, match="Unknown command 'nope'"):
        ui.run_command(commands, "nope")


# ---------------------------------------------------------------------------
# TkDialogHost glue (monkeypatched dialogs — no display required)
# ---------------------------------------------------------------------------


def test_tk_host_file_dialogs_delegate_and_normalise_cancel(monkeypatch):
    if not ui.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
        assert not hasattr(ui, "TkDialogHost")
        return
    seen = {}

    def fake_save(**kwargs):
        seen["save"] = kwargs
        return ""  # user cancelled

    def fake_open(**kwargs):
        seen["open"] = kwargs
        return "/tmp/snap.json"

    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", fake_save)
    monkeypatch.setattr(ui.filedialog, "askopenfilename", fake_open)

    host = ui.TkDialogHost(root=object())  # sentinel parent; never touched
    assert host.choose_export_path("suggested.json") is None
    assert seen["save"]["initialfile"] == "suggested.json"
    assert seen["save"]["defaultextension"] == ".json"
    assert host.choose_import_path() == "/tmp/snap.json"
    assert "JSON snapshot" in seen["open"]["filetypes"][0][0]


def test_tk_host_message_boxes_delegate(monkeypatch):
    if not ui.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
        assert not hasattr(ui, "TkDialogHost")
        return
    calls = []

    monkeypatch.setattr(
        ui.messagebox, "showinfo", lambda t, m, parent=None: calls.append(("info", t, m))
    )
    monkeypatch.setattr(
        ui.messagebox, "showerror", lambda t, m, parent=None: calls.append(("error", t, m))
    )
    monkeypatch.setattr(
        ui.messagebox, "askyesno", lambda t, m, parent=None: (calls.append(("ask", t, m)), True)[1]
    )

    host = ui.TkDialogHost(root=object())
    host.show_info("T", "hello")
    host.show_error("T", "bad")
    assert host.confirm("T", "sure?") is True
    assert [c[0] for c in calls] == ["info", "error", "ask"]


# ---------------------------------------------------------------------------
# KeySelectionDialog against a real Tk root (where one exists) — M8 UI
# acceptance: user can literally select keys in the UI.
# ---------------------------------------------------------------------------


def _exercise_selection_round_trip(tk_root) -> None:  # pragma: no cover - needs display
    """Drive the real dialog: filter, toggle, marks, accept, cancel."""
    import tkinter as tk

    keys = ["alpha", "beta", "gamma"]
    dialog = ui.KeySelectionDialog(tk_root, keys)
    try:
        assert [ln.replace("\u2610 ", "") for ln in dialog.listbox.get(0, "end")] == keys

        dialog.model.toggle("beta")
        dialog.refresh()
        marks = dialog.listbox.get(0, "end")
        assert marks[1].startswith("\u2611") and not marks[0].startswith("\u2611")

        dialog.filter_var.set("alp")  # only 'alpha' (beta/gamma excluded)
        dialog._select_all()
        assert dialog.model.matched == ["alpha"]
        assert dialog.model.selected == {"beta", "alpha"}

        dialog.filter_var.set("")
        dialog._select_none()
        dialog.model.toggle("gamma")
        dialog._accept()
        assert dialog.result == ["gamma"]
    finally:
        try:
            dialog.destroy()
        except tk.TclError:
            pass  # already destroyed by _accept()


def _exercise_selection_cancel(tk_root) -> None:  # pragma: no cover - needs display
    dialog = ui.KeySelectionDialog(tk_root, ["x"])
    dialog._cancel()
    assert dialog.result is None


def test_key_selection_dialog_round_trip(tk_root):
    """With a display: real selection works. Headless (CI): Tk fails cleanly."""
    if not ui.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
        assert tk_root is None and not hasattr(ui, "KeySelectionDialog")
        return
    import tkinter as tk

    if tk_root is not None:
        _exercise_selection_round_trip(tk_root)  # pragma: no cover - needs display
    else:  # the documented contract: no window -> TclError, never another crash
        with pytest.raises(tk.TclError):
            tk.Toplevel()


def test_key_selection_dialog_cancel_returns_none(tk_root):
    if not ui.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
        assert tk_root is None
        return
    import tkinter as tk

    if tk_root is not None:
        _exercise_selection_cancel(tk_root)  # pragma: no cover - needs display
    else:
        with pytest.raises(tk.TclError):
            tk.Toplevel()


# ---------------------------------------------------------------------------
# Backend ValueError propagation (t_eb3afde7, audit item P1-C)
# ---------------------------------------------------------------------------


def test_export_rejects_backend_valueerror_verbatim(tmp_path):
    """Backend ``ValueError``s propagate through ``SnapshotService.export``
    unchanged — only ``OSError`` gets reworded into a write-failure message."""
    service, _, _ = make_service(store={"a": object()})
    with pytest.raises(ValueError, match="not JSON serialisable"):
        service.export(["a"], str(tmp_path / "out.json"))
    assert not (tmp_path / "out.json").exists()


def test_apply_reexports_writer_valueerror(tmp_path):
    """A writer's own ``ValueError`` is surfaced as-is (already a UI-facing
    error); only unexpected exceptions get the generic wrapping message."""

    def reject(values):
        raise ValueError("WRITE DENIED by ACL")

    service, _, _ = make_service(apply_values=reject)
    path = tmp_path / "snap.json"
    ui.SnapshotService(list_keys=lambda: ["a"], get_value=lambda k: 1).export(
        ["a"], str(path)
    )
    with pytest.raises(ValueError, match="WRITE DENIED"):
        service.apply(str(path))


def test_import_apply_valueerror_surfaces_as_ui_error(tmp_path, monkeypatch):
    """``run_import`` maps a ``ValueError`` from ``service.apply`` (post-confirm)
    to the Import failed dialog and an ERROR FlowResult carrying its message."""
    service, _, _ = make_service()
    path = tmp_path / "snap.json"
    service.export(["user:1"], str(path))

    def boom(p):
        raise ValueError("READONLY replica")

    monkeypatch.setattr(service, "preview", lambda p: ui.ImportPreview(p, 1, "now"))
    monkeypatch.setattr(service, "apply", boom)
    host = FakeHost(import_path=str(path), confirm_answer=True)
    result = ui.ExportImportFlows(host, service).run_import()
    assert result.status == ui.STATUS_ERROR
    assert result.message == "READONLY replica"
    assert host.errors[-1] == ("Import failed", "READONLY replica")
