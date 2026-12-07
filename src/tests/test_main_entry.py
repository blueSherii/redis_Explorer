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
