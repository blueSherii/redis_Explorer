"""Cross-module integration contracts — MANIFEST §§1–4 (card ``t_ab34516e``).

Where the per-module suites (``test_command_runner``, ``test_export_import_*``,
``test_dashboard``, ``test_packaging_launcher``) verify each module against its
own contract, this file exercises the *seams between* modules end-to-end:

* §2/§4 layout & ownership — ``src/packaging/launcher.py`` invoked as a real
  subprocess (the way a frozen build invokes it), version resolved through the
  §3.4 single source of truth (root ``pyproject.toml``).
* §1 Export/Import + §3 interfaces — the full journey *connection provider →
  command registry dispatch → flows → SnapshotService → export_import backend →
  snapshot file → import → target store*, with the snapshot file itself as the
  inter-module contract (shape + SHA-256 golden recomputed here independently).
* §1 GUI/command-surface entry points — menu callbacks and console dispatch
  reach the same implementations, and a ``force=True`` re-install (new
  connection provider) retargets already-built menus without rebuilding them.

Deterministic and headless by construction: no Tk root, no network, no Redis —
the connection layer appears only through the ``() -> client | None`` provider
callback shape it documents, and the launcher runs as a stdlib-only subprocess.

Note on card wording: the decomposer template's "engine loop / physics / stage
YAML" vocabulary has no counterpart in this repository; ``MANIFEST.md`` §§1–4
(Goal & Scope, Architecture, Interfaces, Team) are the contract, per the audit
in ``TEST_COVERAGE_GAPS.md`` (parent card ``t_a8869de0``).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src import command_runner  # noqa: E402
from src.command_runner import export_import  # noqa: E402
from src.command_runner.ui import export_import_ui as ui  # noqa: E402
from src.tests.test_export_import_ui import FakeHost  # noqa: E402

_LAUNCHER = _ROOT / "src" / "packaging" / "launcher.py"

#: Values mirror the ``decode_responses=True`` semantics the provider bridge
#: documents (src/command_runner/__init__.py `_service_for_provider`).
STORE_SOURCE = {
    "user:1:name": "Ünïcode Élice",
    "user:1:json": '{"tier": "gold", "n": 7}',
    "counter": "42",
}


# ---------------------------------------------------------------------------
# Fakes: minimal redis-py-shaped clients for two "machines" (§1 topology seam)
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
    """Just enough ``redis.Redis`` for the provider bridge (headless)."""

    def __init__(self, store: dict) -> None:
        self.store = dict(store)

    def scan_iter(self, pattern: str):
        assert pattern == "*"
        return iter(sorted(self.store))

    def get(self, key: str) -> object:
        return self.store.get(key)

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)


class FakeMenu:
    """Duck-typed Tk menu: captures ``(label, callback)`` per add_command."""

    def __init__(self) -> None:
        self.entries: list[tuple[str, Callable[[], object]]] = []

    def add_command(self, *, label: str, command: Callable[[], object]) -> None:
        self.entries.append((label, command))

    def invoke(self, index: int):
        return self.entries[index][1]()


@pytest.fixture(autouse=True)
def _clean_registry():
    command_runner.reset_registry()
    yield
    command_runner.reset_registry()


def _run_launcher(*args: str, cwd: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_LAUNCHER), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=60,
    )


# ---------------------------------------------------------------------------
# A. Packaging seam (§2 layout, §4 entry contract, §3.4 version source of truth)
#    Real subprocess invocation — exactly how the PyInstaller wrapper runs it.
# ---------------------------------------------------------------------------


def _pyproject_version() -> str:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def test_launcher_subprocess_version_matches_pyproject():
    """``redis_explorer --version`` == pyproject version (§3.4 single source)."""
    proc = _run_launcher("--version", cwd=_ROOT)

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"redis_explorer {_pyproject_version()}\n"
    assert re.fullmatch(r"redis_explorer \d+\.\d+\.\d+\S*\n", proc.stdout)


def test_launcher_subprocess_short_flag_matches_long_form():
    long_out = _run_launcher("--version", cwd=_ROOT).stdout
    short_out = _run_launcher("-V", cwd=_ROOT).stdout

    assert short_out == long_out


def test_launcher_version_is_cwd_independent(tmp_path):
    """Version resolves from the launcher's own tree, never the CWD.

    A frozen build may be invoked from any directory; the --version branch is
    also contractually taken *before* any GUI entry probing (§4)."""
    proc = _run_launcher("--version", cwd=tmp_path)  # empty dir, no pyproject

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"redis_explorer {_pyproject_version()}\n"


# ---------------------------------------------------------------------------
# B. Snapshot file as an inter-module contract (§1 Export/Import, §3.1 files)
#    Producer = command-runner stack; consumer = raw backend (and vice versa).
# ---------------------------------------------------------------------------


def _expected_hash(data: dict) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_flow_written_snapshot_satisfies_backend_file_contract(tmp_path):
    """What the UI stack writes, the raw backend must accept unmodified.

    Covers shape (§ documented format), version pin, UTC timestamp and an
    independently recomputed golden SHA-256 of the canonical data section."""
    snap = tmp_path / "out.json"
    client = FakeClient(STORE_SOURCE)
    command_runner.install_export_import_commands(
        get_redis_client=lambda: client,
        host=FakeHost(select_result=sorted(STORE_SOURCE), export_path=str(snap)),
    )

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.ok and result.status == "exported"
    raw = json.loads(snap.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "metadata", "data"}
    assert raw["version"] == 1
    exported_at = datetime.fromisoformat(raw["metadata"]["exported_at"])
    assert exported_at.tzinfo is not None and exported_at <= datetime.now(timezone.utc)
    assert raw["data"] == STORE_SOURCE
    assert raw["metadata"]["hash"] == _expected_hash(raw["data"])
    # The backend's own validator agrees with the on-disk bytes.
    assert export_import.import_snapshot(str(snap)) == STORE_SOURCE


def test_backend_written_snapshot_imports_through_registry_dispatch(tmp_path):
    """Backend producer → full dispatch/import consumer path, values preserved."""
    snap = tmp_path / "backend.json"
    export_import.export_selected_keys(
        sorted(STORE_SOURCE), str(snap), get_value_callable=STORE_SOURCE.__getitem__
    )

    target = FakeClient({})
    command_runner.install_export_import_commands(
        get_redis_client=lambda: target,
        host=FakeHost(import_path=str(snap), confirm_answer=True),
    )
    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert result.ok and result.status == "imported"
    assert result.key_count == len(STORE_SOURCE)
    assert target.store == STORE_SOURCE


# ---------------------------------------------------------------------------
# C. End-to-end journeys through the registry (§1 connection + export/import)
# ---------------------------------------------------------------------------


def test_full_journey_source_to_target_via_registry(tmp_path):
    """Machine A exports → machine B imports via the same dispatch surface."""
    snap = tmp_path / "journey.json"

    command_runner.install_export_import_commands(
        get_redis_client=lambda: FakeClient(STORE_SOURCE),
        host=FakeHost(select_result=sorted(STORE_SOURCE), export_path=str(snap)),
    )
    exported = command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert exported.ok and exported.key_count == len(STORE_SOURCE)

    target = FakeClient({})
    command_runner.reset_registry()
    installed = command_runner.install_export_import_commands(
        get_redis_client=lambda: target,
        host=FakeHost(import_path=str(snap), confirm_answer=True),
    )
    assert set(installed) == {command_runner.COMMAND_EXPORT, command_runner.COMMAND_IMPORT}
    imported = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert imported.ok and imported.status == "imported"
    assert target.store == STORE_SOURCE  # values round-trip verbatim


def test_provider_disconnect_and_reconnect_observed_per_call():
    """§3 bridge contract: the provider is consulted on *every* dispatch."""
    holder: dict[str, FakeClient | None] = {"client": FakeClient(STORE_SOURCE)}
    host = FakeHost(select_result=sorted(STORE_SOURCE), export_path=None)
    command_runner.install_export_import_commands(
        get_redis_client=lambda: holder["client"], host=host
    )

    # Cancelled-but-connected run proves the client path is live.
    assert command_runner.dispatch(command_runner.COMMAND_EXPORT).cancelled

    holder["client"] = None  # connection drops between invocations
    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert not result.ok and not result.cancelled and result.status == "error"
    assert host.errors and "Not connected" in host.errors[-1][1]

    holder["client"] = FakeClient(STORE_SOURCE)  # reconnect, no reinstall
    host.export_path = None
    assert command_runner.dispatch(command_runner.COMMAND_EXPORT).cancelled


def test_tampered_snapshot_rejected_without_touching_target(tmp_path):
    """Integrity seam: byte-level tampering ⇒ FlowResult error, store intact."""
    snap = tmp_path / "tampered.json"
    export_import.export_selected_keys(
        sorted(STORE_SOURCE), str(snap), get_value_callable=STORE_SOURCE.__getitem__
    )
    raw = json.loads(snap.read_text(encoding="utf-8"))
    raw["data"]["counter"] = "999999"  # mutate without rehashing
    snap.write_text(json.dumps(raw), encoding="utf-8")

    target = FakeClient({})
    command_runner.install_export_import_commands(
        get_redis_client=lambda: target,
        host=FakeHost(import_path=str(snap), confirm_answer=True),
    )
    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert not result.ok and result.status == "error"
    assert target.store == {}  # nothing applied
    # And the backend refuses it too — same verdict through both entry paths.
    with pytest.raises(ValueError, match="integrity|hash mismatch"):
        export_import.import_snapshot(str(snap))


def test_cancelled_export_writes_no_file(tmp_path):
    snap = tmp_path / "never.json"
    client = FakeClient(STORE_SOURCE)
    command_runner.install_export_import_commands(
        get_redis_client=lambda: client, host=FakeHost(select_result=None)
    )

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.cancelled and not snap.exists()
    assert client.store == STORE_SOURCE  # source untouched


def test_declined_import_confirm_touches_nothing(tmp_path):
    snap = tmp_path / "unused.json"
    export_import.export_selected_keys(
        sorted(STORE_SOURCE), str(snap), get_value_callable=STORE_SOURCE.__getitem__
    )

    target = FakeClient({})
    command_runner.install_export_import_commands(
        get_redis_client=lambda: target,
        host=FakeHost(import_path=str(snap), confirm_answer=False),
    )
    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert result.cancelled and target.store == {}


# ---------------------------------------------------------------------------
# D. Command surface seam (§1 "every entry point reaches the same
#    implementation"): console dispatch + menu indirection + live rewire
# ---------------------------------------------------------------------------


def test_run_command_matches_registry_dispatch_on_same_flow(tmp_path):
    """``run_command(commands, id)`` and registry ``dispatch(id)`` are aliases."""
    snap_a = tmp_path / "a.json"
    snap_b = tmp_path / "b.json"
    client = FakeClient(STORE_SOURCE)
    command_runner.install_export_import_commands(
        get_redis_client=lambda: client,
        host=FakeHost(select_result=["counter"], export_path=str(snap_a)),
    )

    commands = {spec.id: spec for spec in command_runner.list_commands()}
    via_run = ui.run_command(commands, command_runner.COMMAND_EXPORT)
    assert via_run.ok and json.loads(snap_a.read_text())["data"] == {"counter": "42"}

    host_b = FakeHost(select_result=["counter"], export_path=str(snap_b))
    command_runner.install_export_import_commands(
        get_redis_client=lambda: client, host=host_b, force=True
    )
    via_registry = command_runner.dispatch(command_runner.COMMAND_EXPORT)
    data_a = json.loads(snap_a.read_text(encoding="utf-8"))
    data_b = json.loads(snap_b.read_text(encoding="utf-8"))
    assert via_registry.ok and data_b["data"] == data_a["data"]
    # Canonical hash is content-addressed: identical data ⇒ identical digest,
    # regardless of the two exports' wall-clock timestamps.
    assert data_b["metadata"]["hash"] == data_a["metadata"]["hash"]


def test_unknown_command_raises_actionable_keyerror_both_surfaces():
    command_runner.install_export_import_commands(host=FakeHost())

    with pytest.raises(KeyError, match="nope"):
        command_runner.dispatch("nope")
    with pytest.raises(KeyError, match="nope"):
        ui.run_command(
            {command_runner.COMMAND_EXPORT: object()}, "nope"  # type: ignore[dict-item]
        )


def test_menu_callback_follows_force_reinstall_without_rebuilding(tmp_path):
    """Menus built once keep pointing at the *current* provider after rewire.

    Documents the ``attach_menus`` lazy-dispatch contract: a later
    ``install_(..., force=True)`` (e.g. reconnect to a different Redis) changes
    behaviour without rebuilding any menu."""
    snap = tmp_path / "menu.json"
    store_a, store_b = FakeClient({"only": "a"}), FakeClient({"only": "b"})

    command_runner.install_export_import_commands(
        get_redis_client=lambda: store_a, host=FakeHost()
    )
    menu = FakeMenu()
    added = command_runner.attach_menus(menu)
    assert [cid for cid, _ in added] == [
        command_runner.COMMAND_EXPORT,
        command_runner.COMMAND_IMPORT,
    ]

    # Rewire the connection layer under the same, already-built menu.
    host_b = FakeHost(select_result=["only"], export_path=str(snap))
    command_runner.install_export_import_commands(
        get_redis_client=lambda: store_b, host=host_b, force=True
    )

    assert menu.invoke(0) is None  # _menu_safe returns None, never raises
    written = json.loads(snap.read_text(encoding="utf-8"))["data"]
    assert written == {"only": "b"}  # NEW provider answered
    assert store_a.store == {"only": "a"}  # old provider untouched
