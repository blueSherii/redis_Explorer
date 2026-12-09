"""Wiring tests for :class:`src.connection.ui.manager.ConnectionManager` (card t_08af60df).

Two layers, both hermetic:

* **headless** — store access, name-uniqueness, save/test routing and the
  ``_persist_result`` error contract, driven with injected loaders/savers/
  testers against ``tmp_path`` files.
* **Tk view** — the wired dialog on the shared offscreen ``tk_root``:
  duplicate-name validation, async test-connection feedback (button
  disable → "Testing connection…" → outcome), and the full
  enter-profile → save-to-disk round trip. Follows the
  ``dialog_factory`` pattern in ``test_connection_editor.py`` (always
  destroy widgets; tkinter-suite-hygiene).
"""

from __future__ import annotations

import threading
import time

import pytest

from src.connection.client import ConnectionTestError, ConnectionTestResult
from src.connection.profiles import (
    ConnectionProfile,
    ProfileStoreError,
    ProfileValidationError,
    default_connections_path,
    load_profiles,
)
from src.connection.ui.manager import ConnectionManager

try:  # pragma: no cover - trivial guard
    import tkinter as tk

    TK_IMPORTABLE = True
except ImportError:  # pragma: no cover - Tk-less interpreters
    tk = None  # type: ignore[assignment]
    TK_IMPORTABLE = False


def profile(name: str = "local", **overrides) -> ConnectionProfile:
    return ConnectionProfile(name=name, **overrides)


def ok_tester(p: ConnectionProfile) -> ConnectionTestResult:
    return ConnectionTestResult(True, f"Connected to {p.host}:{p.port}")


# ---------------------------------------------------------------------------
# headless: store access + name uniqueness
# ---------------------------------------------------------------------------


class TestStoreAccess:
    def test_default_path_is_the_connections_file(self):
        manager = ConnectionManager()
        assert manager.path == default_connections_path()

    def test_profiles_load_lazily_from_disk(self, tmp_path):
        path = tmp_path / "connections.json"
        ConnectionProfile(name="first")
        from src.connection.profiles import save_profiles  # noqa: PLC0415

        save_profiles([profile("first")], path)
        manager = ConnectionManager(path=path)
        assert [p.name for p in manager.profiles()] == ["first"]

    def test_save_profile_persists_and_reloads(self, tmp_path):
        path = tmp_path / "connections.json"
        manager = ConnectionManager(path=path)
        manager.save_profile(profile("alpha", host="db.internal", port=6380))
        assert path.exists()
        reloaded = ConnectionManager(path=path).profiles()
        assert len(reloaded) == 1
        assert reloaded[0].name == "alpha"
        assert reloaded[0].host == "db.internal"
        assert reloaded[0].port == 6380

    def test_save_profile_replaces_same_name_case_insensitively(self, tmp_path):
        path = tmp_path / "connections.json"
        manager = ConnectionManager(path=path)
        manager.save_profile(profile("Prod", port=6379))
        manager.save_profile(profile("prod", port=6380))  # edit flow
        stored = manager.profiles()
        assert len(stored) == 1
        assert stored[0].port == 6380

    def test_is_name_taken_is_case_insensitive(self, tmp_path):
        manager = ConnectionManager(path=tmp_path / "connections.json")
        manager.save_profile(profile("Local"))
        assert manager.is_name_taken("local") is True
        assert manager.is_name_taken("LOCAL") is True
        assert manager.is_name_taken(" Local ") is True
        assert manager.is_name_taken("other") is False

    def test_save_propagates_validation_errors(self, tmp_path):
        def rejecting_saver(profiles, path):
            raise ProfileValidationError("duplicate profile name 'x'")

        manager = ConnectionManager(path=tmp_path / "c.json", saver=rejecting_saver)
        with pytest.raises(ProfileValidationError):
            manager.save_profile(profile("x"))

    def test_test_routes_to_injected_tester(self):
        calls: list[ConnectionProfile] = []

        def spy(p: ConnectionProfile) -> ConnectionTestResult:
            calls.append(p)
            return ConnectionTestResult(True, "ok")

        manager = ConnectionManager(tester=spy)
        result = manager.test(profile("x"))
        assert result.ok is True
        assert [p.name for p in calls] == ["x"]


# ---------------------------------------------------------------------------
# headless: _persist_result error contract (the open_dialog tail)
# ---------------------------------------------------------------------------


class TestPersistResult:
    def test_none_result_is_a_noop(self, tmp_path):
        manager = ConnectionManager(path=tmp_path / "c.json")
        assert manager._persist_result(None, None) is None
        assert not (tmp_path / "c.json").exists()

    def test_success_saves_and_returns_profile(self, tmp_path):
        path = tmp_path / "c.json"
        manager = ConnectionManager(path=path)
        saved = manager._persist_result(profile("alpha"), None)
        assert saved is not None
        assert [p.name for p in load_profiles(path)] == ["alpha"]

    def test_store_failure_routes_to_on_error(self, tmp_path):
        def rejecting_saver(profiles, path):
            raise ProfileStoreError("disk on fire")

        manager = ConnectionManager(path=tmp_path / "c.json", saver=rejecting_saver)
        seen: list[Exception] = []
        result = manager._persist_result(profile("alpha"), seen.append)
        assert result is None
        assert len(seen) == 1
        assert "disk on fire" in str(seen[0])

    def test_store_failure_raises_without_on_error(self, tmp_path):
        def rejecting_saver(profiles, path):
            raise ProfileStoreError("disk on fire")

        manager = ConnectionManager(path=tmp_path / "c.json", saver=rejecting_saver)
        with pytest.raises(ProfileStoreError):
            manager._persist_result(profile("alpha"), None)


# ---------------------------------------------------------------------------
# headless: open_dialog availability contract
# ---------------------------------------------------------------------------


class TestOpenDialogAvailability:
    def test_open_dialog_raises_runtime_error_without_tk(self, monkeypatch):
        import src.connection.ui.dialog as dialog_module  # noqa: PLC0415

        monkeypatch.setattr(dialog_module, "ConnectionEditorDialog", None)
        manager = ConnectionManager()
        with pytest.raises(RuntimeError, match="tkinter"):
            manager.open_dialog()

    def test_make_dialog_raises_runtime_error_without_tk(self, monkeypatch):
        import src.connection.ui.dialog as dialog_module  # noqa: PLC0415

        monkeypatch.setattr(dialog_module, "ConnectionEditorDialog", None)
        manager = ConnectionManager()
        with pytest.raises(RuntimeError, match="tkinter"):
            manager.make_dialog(object())


# ---------------------------------------------------------------------------
# Tk view: wired dialog behaviour
# ---------------------------------------------------------------------------


def _pump_until(root, predicate, timeout: float = 5.0) -> bool:
    """Pump the Tk event loop until ``predicate()`` holds or the deadline hits."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


@pytest.fixture
def wired_dialog(tk_root, tmp_path):
    """A manager + dialog wired together on the shared offscreen root."""
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    made: list = []

    def build(tester=ok_tester, async_test=False, **manager_kwargs):
        manager = ConnectionManager(path=tmp_path / "connections.json", tester=tester, **manager_kwargs)
        dialog = manager.make_dialog(tk_root, async_test=async_test)
        made.append(dialog)
        return manager, dialog

    yield build

    for dialog in made:  # tkinter-suite-hygiene: no leaked widget trees
        try:
            if dialog.winfo_exists():
                dialog.destroy()
        except tk.TclError:  # pragma: no cover - already gone
            pass


class TestWiredDialog:
    def test_test_button_enabled_when_hook_wired(self, wired_dialog):
        _, dialog = wired_dialog()
        assert "disabled" not in dialog.test_button.state()

    def test_duplicate_name_rejected_by_wired_hook(self, wired_dialog):
        manager, dialog = wired_dialog()
        manager.save_profile(profile("alpha"))
        dialog.entries["name"].insert(0, "ALPHA")  # case-insensitive clash
        dialog.entries["host"].insert(0, "localhost")
        assert dialog.save() is None  # invalid form: dialog stays open, errors inline
        status = dialog.status_label.cget("text")
        assert "already used" in status

    def test_sync_test_reports_result_message(self, wired_dialog):
        _, dialog = wired_dialog(tester=lambda p: ConnectionTestResult(True, "Connected to fake:6379"))
        dialog.entries["name"].insert(0, "live")
        dialog.entries["host"].insert(0, "fake")
        dialog.test_button.invoke()
        assert "Connected to fake:6379" in dialog.status_label.cget("text")

    def test_sync_test_failure_object_shows_message(self, wired_dialog):
        _, dialog = wired_dialog(
            tester=lambda p: ConnectionTestResult(False, "Cannot connect to fake:6379: refused")
        )
        dialog.entries["name"].insert(0, "live")
        dialog.entries["host"].insert(0, "fake")
        dialog.test_button.invoke()
        status = dialog.status_label.cget("text")
        assert status.startswith("Test failed:")
        assert "refused" in status

    def test_async_test_does_not_block_and_reports_outcome(self, tk_root, wired_dialog):
        started = threading.Event()
        release = threading.Event()

        def slow_tester(p: ConnectionProfile) -> ConnectionTestResult:
            started.set()
            release.wait(5)
            return ConnectionTestResult(True, "Connected to slow:6379")

        manager, dialog = wired_dialog(tester=slow_tester, async_test=True)
        dialog.entries["name"].insert(0, "slow")
        dialog.entries["host"].insert(0, "slow")

        dialog.test_button.invoke()
        # The hook is running in the worker thread: the main thread already
        # returned, the button is disabled and the status shows progress.
        assert started.wait(2), "worker thread never started"
        assert "Testing connection" in dialog.status_label.cget("text")
        assert "disabled" in dialog.test_button.state()

        release.set()
        assert _pump_until(
            tk_root, lambda: "Connected to slow:6379" in dialog.status_label.cget("text")
        ), "async outcome never reached the status label"
        assert "disabled" not in dialog.test_button.state()

    def test_async_test_failure_is_redacted(self, tk_root, wired_dialog):
        started = threading.Event()
        release = threading.Event()

        def failing_tester(p: ConnectionProfile) -> ConnectionTestResult:
            started.set()
            release.wait(5)
            raise ConnectionTestError("Cannot connect to x: auth refused for password=hunter2")

        manager, dialog = wired_dialog(tester=failing_tester, async_test=True)
        dialog.entries["name"].insert(0, "bad")
        dialog.entries["host"].insert(0, "x")
        dialog.test_button.invoke()
        assert started.wait(2)
        release.set()
        assert _pump_until(
            tk_root, lambda: dialog.status_label.cget("text").startswith("Test failed:")
        )
        status = dialog.status_label.cget("text")
        assert "hunter2" not in status
        assert "***" in status
        assert "disabled" not in dialog.test_button.state()

    def test_dialog_save_then_persist_round_trip(self, tk_root, wired_dialog):
        """Acceptance: enter a valid profile in the dialog → saved to disk → reloadable."""
        manager, dialog = wired_dialog()
        dialog.entries["name"].insert(0, "acceptance")
        dialog.entries["host"].delete(0, tk.END)  # pre-filled with "localhost"
        dialog.entries["host"].insert(0, "db.example")
        dialog.entries["port"].delete(0, tk.END)
        dialog.entries["port"].insert(0, "6380")
        dialog.entries["username"].insert(0, "app")
        dialog.entries["password"].insert(0, "s3cret")

        saved = dialog.save()
        assert saved is not None
        manager.save_profile(saved)  # what open_dialog does after the modal closes

        stored = ConnectionManager(path=manager.path).profiles()
        assert len(stored) == 1
        assert stored[0].name == "acceptance"
        assert stored[0].host == "db.example"
        assert stored[0].port == 6380
        assert stored[0].username == "app"
        assert stored[0].password == "s3cret"

    def test_invalid_form_reports_errors_without_calling_tester(self, wired_dialog):
        calls: list = []

        def counting_tester(p):
            calls.append(p)
            return ConnectionTestResult(True, "ok")

        _, dialog = wired_dialog(tester=counting_tester)
        dialog.entries["host"].insert(0, "")  # name empty + host empty
        dialog.test_button.invoke()
        status = dialog.status_label.cget("text")
        assert "Name" in status
        assert calls == []