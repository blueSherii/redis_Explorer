"""Contract tests for the GUI entry point ``src/main.py::main()`` (t_26aa883e).

The frozen launcher (``src/packaging/launcher.py``) probes
``_GUI_ENTRY_CANDIDATES = (("main", "main"), ("src.main", "main"))``; until
``src/main.py`` existed every packaged binary exited rc=3 with the launcher's
"GUI entry point not found" diagnostic on all three platforms. These tests
lock the fulfilled contract from the core side:

* ``src.main`` exposes a callable ``main`` (candidate ``src.main``), and the
  module is importable under the bare name ``main`` too when ``src/`` is on
  ``sys.path`` (candidate ``main``, the frozen layout).
* Building the app shell never touches the network, saves nothing, and
  survives an already-disconnected ``disconnect()``.

Tk tests reuse the session-wide offscreen ``tk_root`` fixture (owned by
``src.tests.test_theme``, registered as a plugin in the root conftest) and
are skipped when no display is available — matching CI, where Xvfb provides
one (see workflow for t_0abe3723).
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def test_main_exposes_callable_entry_point():
    module = importlib.import_module("src.main")
    assert callable(module.main)
    # The launcher propagates the GUI return value; main must be plain-int
    # friendly — it takes no required arguments.
    import inspect

    sig = inspect.signature(module.main)
    assert all(p.default is not inspect.Parameter.empty for p in sig.parameters.values())


def test_main_importable_as_bare_module_like_frozen_layout(monkeypatch):
    """Candidate ("main", "main"): importable with src/ itself on sys.path."""
    src_dir = _ROOT / "src"
    monkeypatch.syspath_prepend(str(src_dir))
    for name in ("main", "src.main"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("main")
    assert callable(getattr(module, "main", None))


def test_app_version_resolves():
    from src.main import get_app_version

    import tomllib

    expected = str(
        tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ]
    )
    assert get_app_version() == expected


def test_app_builds_with_expected_tabs(tk_root, monkeypatch):
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    # Deterministic, user-independent profile store; nothing may save.
    monkeypatch.setattr(m, "load_profiles", lambda *a, **k: [])
    monkeypatch.setattr(
        m, "save_profiles", lambda *a, **k: pytest.fail("app build must not persist")
    )

    app = m.RedisExplorerApp(tk_root)
    try:
        tabs = [app.notebook.tab(tab_id, "text") for tab_id in app.notebook.tabs()]
        assert tabs == ["Connections", "Keys", "Console", "Monitoring"]
        assert "Disconnected" in app._status_var.get()
        # Console's lazy client hook and repeated disconnects are safe.
        assert app._get_client() is None
        app.disconnect()
        app.disconnect(quiet=True)
        assert not app.session.connected
    finally:
        app.disconnect(quiet=True)


def _build_app(m, tk_root, monkeypatch):
    """Build the app shell on the shared offscreen root with no profile I/O."""
    monkeypatch.setattr(m, "load_profiles", lambda *a, **k: [])
    monkeypatch.setattr(
        m, "save_profiles", lambda *a, **k: pytest.fail("test must not persist profiles")
    )
    return m.RedisExplorerApp(tk_root)


def test_tab_index_maps_labels_to_positions(tk_root, monkeypatch):
    """Regression for t_760199be: ``_tab_index`` must map tab labels to positions.

    ``notebook.tabs()`` yields Tk widget paths (``'.!notebook.!frame2'``), so the
    old ``int(tab_id)`` raised ``ValueError`` for every lookup — the Connect
    button crashed before switching to the Keys tab. ``notebook.index(tab_id)``
    is the correct path→position conversion.
    """
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    app = _build_app(m, tk_root, monkeypatch)
    try:
        assert app._tab_index("Connections") == 0
        assert app._tab_index("Keys") == 1
        assert app._tab_index("Console") == 2
        assert app._tab_index("Monitoring") == 3
        assert app._tab_index("no-such-tab") == 0  # unknown label → fallback
        # Every returned index must actually select the labelled tab.
        for label, expected in (
            ("Connections", 0),
            ("Keys", 1),
            ("Console", 2),
            ("Monitoring", 3),
        ):
            app.notebook.select(app._tab_index(label))
            assert app.notebook.index("current") == expected
            assert app.notebook.tab(app.notebook.select(), "text") == label
    finally:
        app.disconnect(quiet=True)


def test_connect_callback_selects_keys_tab(tk_root, monkeypatch):
    """Regression for t_760199be: the Connect *callback* must not crash.

    Exercises the real ``_connect`` path (``notebook.select(self._tab_index("Keys"))``
    — the line that raised ``ValueError`` on every click) with the connection
    manager and key browser faked out, so no Redis I/O or real Tk widget paths
    are involved beyond the notebook itself.
    """
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    class FakeClient:
        def ping(self):
            return True

    class FakeManager:
        def __init__(self, profile):
            self.profile = profile
            self.invalidated = False

        def client(self):
            return FakeClient()

        def invalidate(self):
            self.invalidated = True

    class FakeBrowser:
        def __init__(self, client):
            self.client = client

        def close(self):
            pass

    monkeypatch.setattr(m, "TopologyConnectionManager", FakeManager)
    monkeypatch.setattr(m, "KeyBrowser", FakeBrowser)

    app = _build_app(m, tk_root, monkeypatch)
    try:
        # The session type-checks its backend (isinstance KeyBrowser); stub the
        # attach so the fake browser can stand in without Redis.
        monkeypatch.setattr(app.session, "attach", lambda browser: None)
        profile = m.ConnectionProfile(name="local", host="localhost", port=6379, db=0)

        app._connect(profile)  # must not raise ValueError (t_760199be)

        assert app.notebook.index("current") == 1
        assert app.notebook.tab(app.notebook.select(), "text") == "Keys"
        assert app._manager is not None and app._browser is not None
        assert "Connected to local" in app._status_var.get()
    finally:
        app.disconnect(quiet=True)


def test_app_close_flushes_pending_command_history(tk_root, monkeypatch, tmp_path):
    """Shutdown must flush pending command history (t_74da9136 acceptance).

    The history store autosaves on a ~0.5 s debounced *daemon* timer, so a
    command typed just before the window closes would be lost when the
    process exits — unless ``_on_close`` flushes via ``ConsoleSetup.close()``
    before destroying the window. The file must not exist before the flush
    (autosave has not fired), which makes the assertion sharp: only the
    shutdown flush can put it there.
    """
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.command_runner.integration as integration
    import src.main as m

    history_file = tmp_path / "command_history.json"
    monkeypatch.setattr(integration, "default_history_path", lambda: history_file)
    # The shared offscreen root must survive for later tests in the session.
    monkeypatch.setattr(tk_root, "destroy", lambda: None)

    app = _build_app(m, tk_root, monkeypatch)
    try:
        assert app._console_setup is not None
        app.console.submit("PING")  # attempted command → history append
        # Autosave (0.5 s debounce) has not fired; only the flush can save it.
        assert not history_file.exists()

        app._on_close()  # must flush before destroying the window

        assert history_file.exists(), "shutdown lost pending command history"
        payload = json.loads(history_file.read_text(encoding="utf-8"))
        assert payload["commands"] == ["PING"]
    finally:
        if app._console_setup is not None:
            app._console_setup.close()  # idempotent; cancels any autosave timer


def test_flush_console_history_is_noop_without_setup(tk_root, monkeypatch):
    """A missing console setup (tab build failed) must not break shutdown."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    app = _build_app(m, tk_root, monkeypatch)
    try:
        app._console_setup = None
        app._flush_console_history()  # must not raise
    finally:
        app.disconnect(quiet=True)
