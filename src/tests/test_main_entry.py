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

The app shell registers the M8 export/import commands on startup and hangs
them off a **Data** menu (t_770775a8); the tests below lock that wiring:
menu entries exist, dispatch runs end-to-end through the registry against
the app's own lazy client hook, and a disconnected shell reports the
documented "connect first" error instead of crashing.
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


@pytest.fixture(autouse=True)
def _clean_command_registry():
    """The app shell installs into the global command registry on startup.

    Reset around every test in this module so shell builds cannot leak
    registrations into other modules' registry expectations.
    """
    from src import command_runner

    command_runner.reset_registry()
    yield
    command_runner.reset_registry()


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


# ---------------------------------------------------------------------------
# Data menu wiring: M8 export/import commands (t_770775a8)
# ---------------------------------------------------------------------------


def _menu_labels(menu) -> list[str]:
    """Labels of every entry in *menu* that carries one, in order.

    Two Tk wrinkles this has to survive:

    * ``index("end")`` is *not* the entry count on Tk 9 — it returns the
      last entry's index, and ``entrycget`` past the end wraps instead of
      raising, so nothing can detect the boundary by probing.
      ``index("last")`` has identical semantics across Tk 8.6/9.
    * Some entries carry no ``-label`` option at all: on X11/Tk 8.6 a
      menu built with the default ``tearoff=1`` exposes a tear-off entry
      at index 0 (and separators likewise), where ``entrycget`` raises
      ``unknown option "-label"``.  Skip those entries.
    """
    import tkinter as tk

    try:
        last = int(menu.index("last"))
    except tk.TclError:  # empty menu
        return []
    labels = []
    for i in range(last + 1):
        try:
            labels.append(menu.entrycget(i, "label"))
        except tk.TclError:
            continue  # tear-off / separator entries have no -label
    return labels


def test_app_menu_bar_includes_export_import_commands(tk_root, monkeypatch):
    """The shipped menu bar must expose both M8 commands under Data."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    app = _build_app(m, tk_root, monkeypatch)
    try:
        top_labels = _menu_labels(app.menubar)
        assert "Data" in top_labels
        # Data sits between File and Help (View/theme menu in between).
        assert top_labels.index("File") < top_labels.index("Data") < top_labels.index("Help")
        assert _menu_labels(app.data_menu) == ["Export Keys\u2026", "Import Snapshot\u2026"]
    finally:
        app.disconnect(quiet=True)


def test_menu_dispatch_export_end_to_end_through_app_wiring(tk_root, monkeypatch, tmp_path):
    """A connected shell's Export Keys… entry writes a real snapshot.

    Exercises the full shipped path: menu entry -> registry dispatch ->
    ``ExportImportFlows`` -> ``SnapshotService`` -> the app's own
    ``_get_client`` hook -> the live (fake) redis client. Only the dialog
    host is faked (the modal picker cannot run unattended); everything
    else is the real wiring built by ``RedisExplorerApp``.
    """
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.command_runner.ui.export_import_ui as ui
    import src.main as m
    from src.tests.test_command_runner import FakeClient
    from src.tests.test_export_import_ui import FakeHost

    snap = tmp_path / "snap.json"
    host = FakeHost(select_result=["user:1"], export_path=str(snap))
    # install_export_import_commands resolves its host through the ui
    # module, so swapping TkDialogHost there redirects the app wiring.
    monkeypatch.setattr(ui, "TkDialogHost", lambda root: host)

    class FakeManager:
        def __init__(self, client):
            self._client = client

        def client(self):
            return self._client

        def invalidate(self):
            pass

    client = FakeClient({"user:1": {"name": "ada"}})
    app = _build_app(m, tk_root, monkeypatch)
    try:
        # Pretend the user connected (type: ignore — duck-typed stand-in).
        app._manager = FakeManager(client)  # type: ignore[assignment]

        # Invoke the *actual* menu entry (not just dispatch): Tk stores the
        # registered callback name on the entry; evaluating it runs the
        # menu-safe dispatcher exactly like a user click.
        export_index = _menu_labels(app.data_menu).index("Export Keys\u2026")
        callback = app.data_menu.entrycget(export_index, "command")
        tk_root.tk.eval(callback)

        assert snap.exists(), "menu click did not write the snapshot"
        payload = json.loads(snap.read_text(encoding="utf-8"))
        assert payload["version"] == 1
        assert payload["data"] == {"user:1": {"name": "ada"}}
    finally:
        app.disconnect(quiet=True)


def test_disconnected_commands_report_connect_first_not_crash(tk_root, monkeypatch, tmp_path):
    """Acceptance (t_770775a8): disconnected, both commands report the
    documented "connect first" error through the dialog host instead of
    crashing the menu callback."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.command_runner as command_runner
    import src.command_runner.ui.export_import_ui as ui
    import src.main as m
    from src.command_runner import export_import as backend

    class RecordingMessageBox:
        """Stand-in for tkinter.messagebox: records, never blocks."""

        def __init__(self):
            self.errors: list[tuple[str, str]] = []
            self.infos: list[tuple[str, str]] = []

        def showerror(self, title, message, **kw):
            self.errors.append((title, message))

        def showinfo(self, title, message, **kw):
            self.infos.append((title, message))

        def askyesno(self, title, message, **kw):
            return True

    class RecordingFileDialog:
        """Stand-in for tkinter.filedialog: hands back one canned path."""

        def __init__(self, path):
            self.path = path

        def askopenfilename(self, **kw):
            return self.path

        def asksaveasfilename(self, **kw):
            return self.path

    box = RecordingMessageBox()
    monkeypatch.setattr(ui, "messagebox", box)

    # A valid snapshot on disk so import reaches the (disconnected) apply step.
    snap = tmp_path / "in.json"
    backend.export_selected_keys(
        ["k"], str(snap), get_value_callable={"k": "v"}.__getitem__
    )
    monkeypatch.setattr(ui, "filedialog", RecordingFileDialog(str(snap)))

    app = _build_app(m, tk_root, monkeypatch)
    try:
        # No manager -> the app's provider returns None (disconnected).
        assert app._get_client() is None

        export_result = command_runner.dispatch(command_runner.COMMAND_EXPORT)
        assert export_result.status == "error"
        assert "Connect first" in export_result.message

        import_result = command_runner.dispatch(command_runner.COMMAND_IMPORT)
        assert import_result.status == "error"
        assert "Connect first" in import_result.message

        # Both errors surfaced through the Tk dialog host (messagebox): the
        # user sees the documented message instead of a crash or silence.
        assert len(box.errors) == 2
        assert all("Connect first" in message for _, message in box.errors)
    finally:
        app.disconnect(quiet=True)


# ---------------------------------------------------------------------------
# View → Charts… menu entry (t_77324c5b)
# ---------------------------------------------------------------------------


def test_view_menu_contains_charts_entry(tk_root, monkeypatch):
    """The shipped menu bar must expose Charts… under View (t_77324c5b)."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    app = _build_app(m, tk_root, monkeypatch)
    try:
        top_labels = _menu_labels(app.menubar)
        assert "View" in top_labels
        # The theme menu owns the View cascade; Charts… was appended to it.
        view_menu = app.theme_menu.menu
        assert view_menu is not None
        labels = _menu_labels(view_menu)
        assert "Charts\u2026" in labels
        # Theme entries still present (Charts… appended after them).
        assert "Light" in labels and "Dark" in labels
        assert labels.index("Charts\u2026") > labels.index("Dark")
    finally:
        app.disconnect(quiet=True)


def test_charts_entry_opens_dashboard_with_simulator(tk_root, monkeypatch):
    """Activating Charts… while disconnected opens the dashboard on the
    simulator (acceptance: no connection -> simulator data)."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import tkinter as tk

    import src.main as m
    from src.ui import chart_dashboard as cd

    app = _build_app(m, tk_root, monkeypatch)
    try:
        assert app._get_client() is None  # disconnected

        # Invoke the *actual* menu entry like a user click.  _menu_labels
        # skips label-less entries (separators), so its indices do not map
        # to real menu indices — walk the menu directly instead.
        view_menu = app.theme_menu.menu
        last = int(view_menu.index("last"))
        charts_index = None
        for i in range(last + 1):
            try:
                if view_menu.entrycget(i, "label") == "Charts\u2026":
                    charts_index = i
                    break
            except tk.TclError:
                continue  # separator / tear-off entry
        assert charts_index is not None, "Charts… entry not found in View menu"
        callback = view_menu.entrycget(charts_index, "command")
        tk_root.tk.eval(callback)

        dashboard = getattr(app, "_chart_dashboard", None)
        assert dashboard is not None, "menu click did not open the dashboard"
        try:
            # Both charts embedded and rendering simulator data.
            assert dashboard.memory_canvas.figure is dashboard.controller.memory_chart.fig
            assert dashboard.key_dist_canvas.figure is dashboard.controller.key_dist_chart.fig
            series = dashboard.controller.memory_chart.get_series()
            counts = dashboard.controller.key_dist_chart.get_counts()
            assert len(series["used"]) > 0
            assert set(counts) == set(cd.KEY_BUCKETS)
            # The live feed falls back to the simulator while disconnected.
            assert isinstance(dashboard.controller.sample_fn, cd.LiveChartFeed)
        finally:
            dashboard.on_close()
            # The main app root survives the dashboard window closing.
            assert bool(tk_root.winfo_exists())
    finally:
        app.disconnect(quiet=True)


def test_charts_entry_uses_live_data_when_connected(tk_root, monkeypatch):
    """With an active connection the dashboard samples live data
    (acceptance: connected -> INFO memory / DBSIZE, not the simulator)."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    class FakeInfoClient:
        def ping(self):
            return True

        def info(self, section=None):
            assert section == "memory"
            return {"used_memory": 12 * 1024 * 1024,
                    "used_memory_peak": 20 * 1024 * 1024}

        def dbsize(self):
            return 99

    class FakeManager:
        def __init__(self, client):
            self._client = client

        def client(self):
            return self._client

        def invalidate(self):
            pass

    app = _build_app(m, tk_root, monkeypatch)
    try:
        # Pretend the user connected (duck-typed stand-in, as in the M8 tests).
        app._manager = FakeManager(FakeInfoClient())  # type: ignore[assignment]
        assert app._get_client() is not None

        app._open_charts()
        dashboard = app._chart_dashboard
        try:
            dashboard.refresh_now()  # one poll through the live feed
            series = dashboard.controller.memory_chart.get_series()
            counts = dashboard.controller.key_dist_chart.get_counts()
            # The controller samples once at construction and once per
            # refresh(), so the window holds two identical live polls.
            assert series["used"] == [12.0, 12.0]  # type: ignore[index]
            assert series["peak"] == [20.0, 20.0]  # type: ignore[index]
            assert counts == {"keys": 99.0}
            assert dashboard.controller.last_error is None
        finally:
            dashboard.on_close()
    finally:
        app.disconnect(quiet=True)


def test_charts_window_close_disposes_charts_not_main_root(tk_root, monkeypatch):
    """Closing the Charts window disposes the charts AND the window itself."""
    if tk_root is None:  # pragma: no cover - only on display-less runners
        pytest.skip("no display available for Tk widgets")
    import src.main as m

    app = _build_app(m, tk_root, monkeypatch)
    try:
        app._open_charts()
        dashboard = app._chart_dashboard
        window = dashboard.root  # the Toplevel the dashboard was built in
        fig_nos = [dashboard.controller.memory_chart.fig.number,
                   dashboard.controller.key_dist_chart.fig.number]
        # Invoke the exact handler the window manager runs on close.
        app._chart_window_close()
        import matplotlib.pyplot as plt

        assert not any(plt.fignum_exists(n) for n in fig_nos)
        assert not dashboard.memory_frame.winfo_exists()
        assert not dashboard.key_frame.winfo_exists()
        # The charts window itself must be gone (regression: wiring
        # on_close() bare left the Toplevel open forever).
        assert not window.winfo_exists()
        # The main app root and its widgets survive.
        assert bool(tk_root.winfo_exists())
        assert app.notebook.winfo_exists()
    finally:
        app.disconnect(quiet=True)
