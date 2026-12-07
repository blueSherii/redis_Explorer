"""Unit tests for ``src/packaging/launcher.py`` (t_eb3afde7, audit item P0-A).

The launcher is the frozen-application entry point owned by *packaging*
(MANIFEST §4); until this file it had 0 % coverage and was additionally
invisible to ``--cov=src`` (``src/packaging/`` has no ``__init__.py``, see
``TEST_COVERAGE_GAPS.md`` §0). Contract under test, verbatim from the module
docstring:

* ``--version`` / ``-V`` print ``redis_explorer <version>`` with the version
  resolved single-sourced from root ``pyproject.toml`` (MANIFEST §3.4), or
  from the build-time embedded ``_redis_explorer_version`` module in frozen
  builds.
* GUI launch probes ``_GUI_ENTRY_CANDIDATES`` in order; first callable wins;
  its int return value becomes the exit code (non-int → 0).
* No importable GUI entry → exit code 3 with a clear diagnostic, no traceback.
* argparse misuse exits non-zero with usage on stderr.

Determinism notes: the module is loaded from its file path via
``importlib.util`` (no package import possible). Every test that makes fake
entry modules importable replaces ``sys.path`` wholesale (via monkeypatch) and
purges cached ``main``/``src.main`` module objects first, so candidate probing
is hermetic regardless of test order or repo contents.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _load_launcher():
    """Import src/packaging/launcher.py as a fresh module from its file path."""
    path = _ROOT / "src" / "packaging" / "launcher.py"
    spec = importlib.util.spec_from_file_location("rx_launcher_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()


@pytest.fixture(autouse=True)
def _no_cached_entry_modules(monkeypatch):
    """Keep candidate probing hermetic across tests in this file.

    ``src`` must be purged alongside the entry modules: it is a namespace
    package already in ``sys.modules`` (the root conftest registers
    ``src.tests.test_theme`` as a plugin), so ``importlib.import_module(
    "src.main")`` would resolve through its cached ``__path__`` and run the
    REAL src/main.py despite the replaced sys.path — poisoning Tk-availability
    module caches (t_26aa883e). monkeypatch restores it after each test.
    """
    for name in ("main", "src.main", "src"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield
    for name in ("main", "src.main"):
        sys.modules.pop(name, None)


def _pyproject_version() -> str:
    import tomllib

    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _write_fake_entry(base: pathlib.Path, rel: str, body: str) -> None:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


# ---------------------------------------------------------------------------
# --version / -V  (single source of truth: root pyproject.toml, MANIFEST §3.4)
# ---------------------------------------------------------------------------


def test_version_flag_prints_app_name_and_pyproject_version(capsys):
    assert launcher.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert out == f"redis_explorer {_pyproject_version()}\n"


def test_short_version_flag_matches_long_form(capsys):
    assert launcher.main(["-V"]) == 0
    assert capsys.readouterr().out == f"redis_explorer {_pyproject_version()}\n"


def test_get_version_reads_repo_pyproject_from_source_tree():
    # Unfrozen: resolves by walking up from the launcher's own location.
    version = launcher.get_version()
    assert version == _pyproject_version()


# ---------------------------------------------------------------------------
# Frozen-build version resolution (embedded module beats pyproject)
# ---------------------------------------------------------------------------


def test_frozen_build_uses_embedded_version_module(monkeypatch):
    fake = types.ModuleType("_redis_explorer_version")
    fake.__version__ = "12.34.56+frozen"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setitem(sys.modules, "_redis_explorer_version", fake)
    assert launcher.get_version() == "12.34.56+frozen"


def test_frozen_build_without_embedded_module_falls_back_to_pyproject(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delitem(sys.modules, "_redis_explorer_version", raising=False)
    # Import of the generated module fails -> pyproject fallback, no crash.
    assert launcher.get_version() == _pyproject_version()


def test_unknown_marker_when_no_pyproject_found(monkeypatch):
    monkeypatch.setattr(launcher, "_version_from_pyproject", lambda start: None)
    assert launcher.get_version() == "0.0.0+unknown"


# ---------------------------------------------------------------------------
# _version_from_pyproject branch coverage
# ---------------------------------------------------------------------------


def test_version_walks_up_to_ancestor_pyproject(tmp_path):
    _write_fake_entry(tmp_path, "pyproject.toml", '[project]\nname = "x"\nversion = "9.8.7"\n')
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert launcher._version_from_pyproject(nested) == "9.8.7"


def test_malformed_pyproject_returns_none(tmp_path, monkeypatch):
    # Shadow the ancestor walk: tmp dirs have no pyproject above them on all
    # machines, so pin the scan to a tree we fully control.
    isolated = tmp_path / "iso"
    _write_fake_entry(isolated, "pyproject.toml", "[project\nversion = broken")
    assert launcher._version_from_pyproject(isolated / "sub") is None


def test_missing_pyproject_returns_none(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    # tmp_path has no ancestors with pyproject.toml; walk terminates.
    assert launcher._version_from_pyproject(empty) is None


# ---------------------------------------------------------------------------
# GUI entry candidate probing (packaging <-> core-development contract)
#
# Since t_26aa883e the repo *does* contain src/main.py, and launch_gui()
# re-seeds sys.path with the repo root and src/ when unfrozen — which would
# shadow these fakes (or run the real mainloop). Candidate probing is
# therefore exercised with ``sys.frozen`` set (seeding skipped, fakes win);
# unfrozen path seeding is covered separately by
# test_unfrozen_launcher_uses_repo_entry_candidate.
# ---------------------------------------------------------------------------


def test_first_entry_candidate_wins_and_int_return_is_exit_code(tmp_path, monkeypatch):
    winner = tmp_path / "first"
    _write_fake_entry(
        winner,
        "main.py",
        "CALLED = []\n\n"
        "def main():\n    CALLED.append('main')\n    return 7\n",
    )
    loser = tmp_path / "second" / "src"
    _write_fake_entry(
        loser,
        "main.py",
        "def main():\n    raise AssertionError('second candidate must not run')\n",
    )
    monkeypatch.setattr(sys, "path", [str(winner), str(loser.parent)])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert launcher.launch_gui() == 7
    assert sys.modules["main"].CALLED == ["main"]


def test_non_int_entry_return_becomes_zero(tmp_path, monkeypatch):
    entry = tmp_path / "gui"
    _write_fake_entry(entry, "main.py", "def main():\n    return None\n")
    monkeypatch.setattr(sys, "path", [str(entry)])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert launcher.launch_gui() == 0


def test_candidate_without_callable_main_falls_through_then_exit_3(tmp_path, monkeypatch, capsys):
    entry = tmp_path / "gui"
    _write_fake_entry(entry, "main.py", 'MODULE_ONLY = True\n')
    monkeypatch.setattr(sys, "path", [str(entry)])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert launcher.launch_gui() == 3
    err = capsys.readouterr().err
    assert "GUI entry point not found" in err
    assert "src/main.py" in err
    assert "Traceback" not in err


def test_no_candidates_at_all_exits_3_with_contract_diagnostic(capsys, monkeypatch):
    # No candidate resolvable on sys.path (frozen probe mode, empty search
    # dir): the launcher must degrade to the documented exit-3 diagnostic.
    monkeypatch.setattr(sys, "path", [str(pathlib.Path(__file__).parent)])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert launcher.launch_gui() == 3
    err = capsys.readouterr().err
    assert "redis_explorer: GUI entry point not found." in err


def test_unfrozen_launcher_uses_repo_entry_candidate(monkeypatch):
    """Unfrozen launch finds the shipped src/main.py contract (t_26aa883e).

    ``src/main.py`` now exists, so an unfrozen launcher must resolve the
    first candidate instead of printing the exit-3 diagnostic. A stub is
    pre-seeded under ``main`` so the probe can be exercised without opening
    a Tk mainloop; import machinery prefers sys.modules over the path scan.
    """
    assert (_ROOT / "src" / "main.py").exists()

    stub = types.ModuleType("main")
    stub.main = lambda: 42  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "main", stub)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert launcher.launch_gui() == 42


# ---------------------------------------------------------------------------
# main() argument handling
# ---------------------------------------------------------------------------


def test_main_without_flags_delegates_to_launch_gui(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "launch_gui", lambda: calls.append(1) or 42)
    assert launcher.main([]) == 42
    assert calls == [1]


def test_unknown_flags_are_tolerated_and_forwarded(monkeypatch):
    # parse_known_args semantics: stray args never crash the launcher; they
    # are ignored and the GUI launch proceeds.
    monkeypatch.setattr(launcher, "launch_gui", lambda: 0)
    assert launcher.main(["--nope", "--also-unknown"]) == 0


def test_bad_version_flag_exits_via_argparse_with_usage(capsys):
    with pytest.raises(SystemExit) as excinfo:
        launcher.main(["--version=not-a-switch"])
    assert excinfo.value.code != 0
    captured = capsys.readouterr()
    assert "usage" in captured.err
    assert "redis_explorer" in captured.err


def test_module_guard_is_declared():
    # The spec references this file as ``__main__``; guard must exist.
    src = (_ROOT / "src" / "packaging" / "launcher.py").read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in src
