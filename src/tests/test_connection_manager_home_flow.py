"""End-to-end connection-manager flows rooted at a temporary HOME (card t_de48d8e4).

This module ties the connection-manager pieces into the card's acceptance
contract as one flow, which the per-layer suites do not cover on their own:

* **Open the Add/Edit dialog** — ``ConnectionManager.make_dialog`` and the
  modal ``open_dialog`` entry point, driven on the shared offscreen
  ``tk_root`` (same convention as ``test_connection_editor.py`` /
  ``test_connection_manager.py``).
* **Field validation & cancel** — an invalid form or a cancel leaves the
  store completely untouched.
* **Save to a temporary HOME** — ``HOME`` (and ``USERPROFILE`` on Windows)
  is relocated to ``tmp_path``, so the *default* store path
  ``~/.redis_explorer/connections.json`` lands in the temp dir; the file is
  written owner-only (``0600`` on POSIX).
* **Load the saved profile** — a fresh ``ConnectionManager`` (an "app
  restart", same HOME) reads the profile back losslessly, TLS and ACL
  fields included.
* **Test-connection success/failure** — the real
  :mod:`src.connection.client` verdict channel runs against a mocked
  redis-py client (``manager_factory`` injection), and the dialog renders
  both outcomes; failure messages stay secret-redacted.
* **No real network** — a ``socket.socket.connect`` guard proves the whole
  test-connection flow makes zero real connect attempts.

Per-layer unit coverage lives in ``test_connection_profiles.py`` (store),
``test_connection_editor.py`` (controller + dialog widgets) and
``test_connection_client.py`` (verdict channel); this module only adds the
end-to-end HOME-rooted contract. Tk view classes skip where the platform
genuinely has no display (established suite convention); the headless
classes run everywhere.
"""

from __future__ import annotations

import socket
import stat
import sys

import pytest

from src.connection.client import ConnectionTestResult
from src.connection.client import test_connection_profile as run_connection_test
from src.connection.profiles import (
    ConnectionProfile,
    CorruptConnectionsFileError,
    default_connections_path,
)
from src.connection.topology import (
    TlsOptions,
    TopologyConnectionManager,
)
from src.connection.ui.manager import ConnectionManager

try:  # pragma: no cover - trivial guard
    import tkinter as tk

    TK_IMPORTABLE = True
except ImportError:  # pragma: no cover - Tk-less interpreters
    tk = None  # type: ignore[assignment]
    TK_IMPORTABLE = False

#: Test secret used across this module (never a real credential).
SECRET = "***"


# ---------------------------------------------------------------------------
# Fakes — mirror the hermetic pattern of test_connection_client.py
# ---------------------------------------------------------------------------


class FakeClient:
    """Stand-in for a redis-py client: records calls, scripted behaviour."""

    def __init__(self, *, ping_error: Exception | None = None, version: str | None = "7.4.1"):
        self.ping_error = ping_error
        self.version = version
        self.ping_count = 0
        self.closed = False

    def ping(self):
        self.ping_count += 1
        if self.ping_error is not None:
            raise self.ping_error
        return True

    def info(self, section=None):
        if self.version is None:
            raise RuntimeError("INFO not permitted")
        return {"redis_version": self.version}

    def close(self):
        self.closed = True


def fake_manager_factory(client: FakeClient, captured: dict):
    """Build a real :class:`TopologyConnectionManager` around ``client``.

    Only the standalone ``redis_client_factory`` seam is needed here; the
    manager itself is real, so the verdict channel (timeout bounding,
    redaction, cleanup) runs unchanged.
    """

    def factory(config):
        captured["config"] = config
        return TopologyConnectionManager(
            config,
            redis_client_factory=lambda **kw: captured.update(kwargs=kw) or client,
        )

    return factory


def stub_tester(profile: ConnectionProfile) -> ConnectionTestResult:
    """Default dialog tester: never touches the network."""
    return ConnectionTestResult(True, "ok")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    """Relocate HOME (and USERPROFILE on Windows) to a temp directory.

    ``default_connections_path()`` resolves ``~`` per call, so every
    default-path consumer inside a test sees the temporary home. Windows
    resolves ``~`` via ``USERPROFILE`` (HOME is POSIX-only), so both are
    relocated for hermeticity on every platform (t_8779627f convention).
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@pytest.fixture
def display_root(tk_root):
    """Shared offscreen Tk root; skips when the platform has no display.

    Mirrors the ``ui_frame``/``tk_root`` skip convention (``test_visualization.py``,
    ``test_connection_editor.py``): widget tests must skip — not crash — on
    display-less runners. The build-binaries ubuntu leg runs pytest without
    xvfb (t_aba6e8ff); ci.yaml's leg provisions Xvfb, so nothing is skipped
    there and the mac/win legs have working Tk.
    """
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - display-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    return tk_root


@pytest.fixture
def home_dialog(tk_root, temp_home):
    """Manager rooted at the temp HOME + a dialog factory on the shared root.

    The manager gets *no* explicit path, so it uses the default
    ``~/.redis_explorer/connections.json`` under the relocated HOME — the
    card's "saving a profile to a temporary HOME directory" flow.
    """
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    made: list = []

    def build(profile=None, tester=stub_tester, async_test=False):
        manager = ConnectionManager(tester=tester)
        dialog = manager.make_dialog(
            tk_root, profile=profile, async_test=async_test
        )
        made.append(dialog)
        return manager, dialog

    yield build

    for dialog in made:  # tkinter-suite-hygiene: no leaked widget trees
        try:
            if dialog.winfo_exists():
                dialog.destroy()
        except tk.TclError:  # pragma: no cover - already gone
            pass


def fill_tls(dialog, tmp_path) -> tuple:
    """Enable TLS in the dialog and point the pickers at real dummy files."""
    ca = tmp_path / "ca.pem"
    cert = tmp_path / "client.pem"
    key = tmp_path / "client.key"
    ca.write_text("ca")
    cert.write_text("cert")
    key.write_text("key")
    dialog.checks["tls_enabled"].invoke()  # toggles + fires _apply_tls_enabled
    dialog.entries["tls_ca_certs"].insert(0, str(ca))
    dialog.entries["tls_certfile"].insert(0, str(cert))
    dialog.entries["tls_keyfile"].insert(0, str(key))
    return ca, cert, key


def store_path(home):
    """The default connections file under a (possibly relocated) HOME."""
    return home / ".redis_explorer" / "connections.json"


# ---------------------------------------------------------------------------
# 1. Headless: the HOME-rooted persistence contract (runs everywhere)
# ---------------------------------------------------------------------------


class TestHomePersistenceFlow:
    def test_manager_defaults_to_the_home_connections_file(self, temp_home):
        manager = ConnectionManager()
        assert manager.path == temp_home / ".redis_explorer" / "connections.json"
        assert manager.path == default_connections_path()

    def test_save_profile_lands_under_home_owner_only(self, temp_home):
        manager = ConnectionManager()
        manager.save_profile(
            ConnectionProfile(
                name="cache-prod",
                host="redis.internal",
                port=6380,
                username="explorer",
                password=SECRET,
                tls=TlsOptions(enabled=True, ca_certs="/certs/ca.pem", check_hostname=False),
            )
        )
        store = store_path(temp_home)
        assert store.is_file()
        if sys.platform != "win32":  # POSIX permission semantics only
            assert stat.S_IMODE(store.stat().st_mode) == 0o600

    def test_fresh_manager_loads_saved_profile_losslessly(self, temp_home):
        """The card's load leg: save under HOME, then read it back (app restart)."""
        profile = ConnectionProfile(
            name="cache-prod",
            host="redis.internal",
            port=6380,
            db=2,
            username="explorer",
            password=SECRET,
            tls=TlsOptions(
                enabled=True,
                ca_certs="/certs/ca.pem",
                certfile="/certs/client.pem",
                keyfile="/certs/client.key",
                check_hostname=False,
            ),
        )
        ConnectionManager().save_profile(profile)

        reloaded = ConnectionManager().profiles()  # fresh manager, same HOME
        assert reloaded == [profile]
        assert reloaded[0].tls.enabled is True
        assert reloaded[0].tls.certfile == "/certs/client.pem"
        assert reloaded[0].username == "explorer"
        assert reloaded[0].password == SECRET

    def test_corrupt_home_store_raises_on_reload(self, temp_home):
        store = store_path(temp_home)
        store.parent.mkdir(parents=True)
        store.write_text("{this is not json", encoding="utf-8")
        with pytest.raises(CorruptConnectionsFileError):
            ConnectionManager().reload()


# ---------------------------------------------------------------------------
# 2. Tk: dialog → save → HOME store (the card's UI/persistence contract)
# ---------------------------------------------------------------------------


class TestDialogHomeFlow:
    def test_add_dialog_save_persists_under_home(self, tk_root, home_dialog, temp_home):
        """Fill a valid profile (TLS + ACL included) → Save → file under HOME."""
        manager, dialog = home_dialog()
        dialog.entries["name"].insert(0, "acceptance")
        dialog.entries["host"].delete(0, tk.END)  # pre-filled with "localhost"
        dialog.entries["host"].insert(0, "db.example")
        dialog.entries["port"].delete(0, tk.END)
        dialog.entries["port"].insert(0, "6380")
        dialog.entries["username"].insert(0, "app")
        dialog.entries["password"].insert(0, SECRET)
        ca, cert, key = fill_tls(dialog, temp_home)

        saved = dialog.save()
        assert saved is not None
        manager.save_profile(saved)  # what open_dialog does after the modal closes

        assert store_path(temp_home).is_file()
        stored = ConnectionManager().profiles()  # fresh manager, same HOME
        assert len(stored) == 1
        profile = stored[0]
        assert profile.name == "acceptance"
        assert profile.host == "db.example"
        assert profile.port == 6380
        assert profile.username == "app"
        assert profile.password == SECRET
        # TLS fields exercised end-to-end through the dialog
        assert profile.tls.enabled is True
        assert profile.tls.ca_certs == str(ca)
        assert profile.tls.certfile == str(cert)
        assert profile.tls.keyfile == str(key)

    def test_edit_dialog_replaces_profile_under_home(self, tk_root, home_dialog, temp_home):
        """Opening the dialog with an existing profile edits it in place."""
        ConnectionManager().save_profile(
            ConnectionProfile(name="alpha", host="db.internal", port=6379)
        )
        existing = ConnectionManager().profiles()[0]

        manager, dialog = home_dialog(profile=existing)
        assert dialog.title().startswith("Edit Redis Connection")
        dialog.entries["port"].delete(0, tk.END)
        dialog.entries["port"].insert(0, "6380")

        saved = dialog.save()
        assert saved is not None
        manager.save_profile(saved)

        stored = ConnectionManager().profiles()
        assert len(stored) == 1  # replaced, not duplicated
        assert stored[0].name == "alpha"
        assert stored[0].port == 6380

    def test_cancel_leaves_home_store_untouched(self, tk_root, home_dialog, temp_home):
        manager, dialog = home_dialog()
        dialog.entries["name"].insert(0, "never-saved")
        dialog.cancel()
        assert dialog.result is None
        assert manager._persist_result(dialog.result, None) is None
        assert not store_path(temp_home).exists()

    def test_invalid_form_blocks_save_and_writes_nothing(self, tk_root, home_dialog, temp_home):
        manager, dialog = home_dialog()
        dialog.entries["name"].insert(0, "")  # name required
        dialog.entries["port"].delete(0, tk.END)
        dialog.entries["port"].insert(0, "not-a-port")

        assert dialog.save() is None  # invalid: dialog stays open, errors inline
        status = dialog.status_label.cget("text")
        assert "Name" in status
        assert "Port" in status
        assert manager._persist_result(dialog.result, None) is None
        assert not store_path(temp_home).exists()

    def test_duplicate_name_rejected_against_home_store(self, tk_root, home_dialog, temp_home):
        ConnectionManager().save_profile(ConnectionProfile(name="alpha"))
        manager, dialog = home_dialog()
        dialog.entries["name"].insert(0, "ALPHA")  # case-insensitive clash

        assert dialog.save() is None
        assert "already used" in dialog.status_label.cget("text")
        assert [p.name for p in ConnectionManager().profiles()] == ["alpha"]

    def test_corrupt_home_store_surfaces_via_on_error(self, display_root, temp_home):
        """A corrupt default store reaches open_dialog's caller, not a crash."""
        store = store_path(temp_home)
        store.parent.mkdir(parents=True)
        store.write_text("{broken", encoding="utf-8")

        manager = ConnectionManager(tester=stub_tester)
        seen: list[Exception] = []
        assert manager.open_dialog(display_root, on_error=seen.append) is None
        assert len(seen) == 1
        assert isinstance(seen[0], CorruptConnectionsFileError)


# ---------------------------------------------------------------------------
# 3. Tk: the modal open_dialog entry point (save + cancel legs)
# ---------------------------------------------------------------------------


class TestModalOpenDialog:
    def test_open_dialog_save_round_trip_under_home(self, display_root, temp_home, monkeypatch):
        """open_dialog: fill the modal, Save, profile lands under the temp HOME."""
        manager = ConnectionManager(tester=stub_tester)

        def fake_wait_window(window):
            # Drive the modal dialog programmatically (no mainloop, no block):
            # fill the form and press Save, which destroys the dialog.
            window.entries["name"].insert(0, "modal")
            window.entries["port"].delete(0, tk.END)
            window.entries["port"].insert(0, "6380")
            window.save()

        monkeypatch.setattr(display_root, "wait_window", fake_wait_window)
        result = manager.open_dialog(display_root, async_test=False)

        assert result is not None
        assert result.name == "modal"
        assert result.port == 6380
        assert store_path(temp_home).is_file()
        stored = ConnectionManager().profiles()
        assert [p.name for p in stored] == ["modal"]
        assert stored[0].port == 6380

    def test_open_dialog_cancel_persists_nothing(self, display_root, temp_home, monkeypatch):
        manager = ConnectionManager(tester=stub_tester)

        def fake_wait_window(window):
            window.cancel()

        monkeypatch.setattr(display_root, "wait_window", fake_wait_window)
        assert manager.open_dialog(display_root, async_test=False) is None
        assert not store_path(temp_home).exists()


# ---------------------------------------------------------------------------
# 4. Test-connection verdict chain: dialog → manager → real client module,
#    mocked redis-py client (no server, no network)
# ---------------------------------------------------------------------------


class TestConnectionVerdictChain:
    def _wired(self, tk_root, temp_home, client: FakeClient):
        """Manager whose tester runs the real verdict channel on ``client``."""
        captured: dict = {}
        manager = ConnectionManager(
            tester=lambda p: run_connection_test(
                p, manager_factory=fake_manager_factory(client, captured)
            )
        )
        dialog = manager.make_dialog(tk_root, async_test=False)
        dialog.entries["name"].insert(0, "live")
        dialog.entries["host"].delete(0, tk.END)
        dialog.entries["host"].insert(0, "fakehost")
        return manager, dialog, captured

    def test_success_message_shown_in_dialog(self, display_root, temp_home):
        client = FakeClient()
        manager, dialog, captured = self._wired(display_root, temp_home, client)
        try:
            dialog.test_button.invoke()
            status = dialog.status_label.cget("text")
            assert "Connected to fakehost:6379" in status
            assert "Redis 7.4.1" in status
            assert client.ping_count == 1
            assert client.closed is True  # probe client always closed
            # The bounded profile (test timeouts capped) reached the manager.
            assert captured["config"].socket_connect_timeout is not None
        finally:
            dialog.destroy()

    def test_failure_message_shown_redacted_in_dialog(self, display_root, temp_home):
        client = FakeClient(ping_error=ConnectionError("AUTH denied for password=hunter2"))
        manager, dialog, _captured = self._wired(display_root, temp_home, client)
        try:
            dialog.test_button.invoke()
            status = dialog.status_label.cget("text")
            assert status.startswith("Test failed:")
            assert "Cannot connect to fakehost:6379" in status
            assert "hunter2" not in status  # secret redacted end-to-end
            assert "***" in status
            assert client.closed is True
        finally:
            dialog.destroy()


# ---------------------------------------------------------------------------
# 5. Hermeticity guard: the verdict flow makes zero real network calls
# ---------------------------------------------------------------------------


class TestNoRealNetwork:
    def test_connection_test_flow_opens_no_sockets(self, temp_home, monkeypatch):
        """Arm a socket.connect guard; the whole test flow must not touch it."""
        attempts: list = []

        def guard(self, *args, **kwargs):
            attempts.append((self, args))
            raise AssertionError("real network connect attempted")

        monkeypatch.setattr(socket.socket, "connect", guard)

        client = FakeClient()
        manager = ConnectionManager(
            tester=lambda p: run_connection_test(
                p, manager_factory=fake_manager_factory(client, {})
            )
        )
        result = manager.test(ConnectionProfile(name="hermetic", host="fakehost"))

        assert result.ok is True
        assert attempts == []  # zero real connect attempts
        assert client.ping_count == 1