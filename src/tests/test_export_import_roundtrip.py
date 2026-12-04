"""Contract-grade round-trip and integrity suite for the M8 export/import backend.

Differentiated from the sibling suites (which cover happy paths, every error
branch, and flow orchestration respectively): this file verifies the snapshot
*contract itself* without trusting the module's own helpers:

* the on-disk shape is exactly what ``MANIFEST.md`` §5 (M8) and the module
  docstring document (``version`` / ``metadata.exported_at`` / ``metadata.hash``
  over a canonical-JSON SHA-256 of ``data``);
* the digest is recomputed **independently** in-test — weakening or removing
  the integrity computation turns these tests red;
* a mutation battery (mutated/added/removed values, wrong/absent digests,
  missing or mistyped version/metadata fields, malformed JSON of every kind)
  proves ``import_snapshot`` rejects tampered and invalid snapshots safely:
  raising before returning data, leaving the file byte-identical, and staying
  stateless for the next import;
* empty selection behaviour is pinned at both ends (export refuses an empty
  key list with no side effects; a structurally valid snapshot whose ``data``
  is empty imports to ``{}``);
* UI smoke tests show the named export/import commands actually reach their
  dialogs, and — wherever Tk can open a window — that the real key-selection
  dialog opens. Headless runs assert the documented clean-failure contract.

Everything runs headless against temp paths only; no Redis server, no display,
and no user-specific path is required for any backend test.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pytest

from src import command_runner
from src.command_runner import export_import
from src.command_runner.ui import export_import_ui as ui
from src.tests.test_command_runner import FakeClient
from src.tests.test_export_import_ui import FakeHost

# ---------------------------------------------------------------------------
# Independent (test-side) helpers — deliberately NOT reusing module internals,
# so a weakened implementation cannot agree with itself.
# ---------------------------------------------------------------------------

def independent_hash(data: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON form documented by the M8 contract.

    Contract (module docstring + MANIFEST §5 M8): sorted keys, no whitespace,
    UTF-8 bytes, computed over the ``data`` section only.
    """
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def store_getter(store: dict[str, Any]) -> Callable[[str], Any]:
    return lambda key: store[key]


def export_fixture(tmp_path: Path, store: dict[str, Any], name: str = "snap.json") -> Path:
    path = tmp_path / name
    export_import.export_selected_keys(
        sorted(store), str(path), get_value_callable=store_getter(store)
    )
    return path


def rewrite(path: Path, snapshot: dict[str, Any]) -> None:
    path.write_text(json.dumps(snapshot, indent=2, sort_keys=True), encoding="utf-8")


MIXED: dict[str, Any] = {
    "int:neg": -42,
    "int:zero": 0,
    "float": 3.5,
    "bool:true": True,
    "bool:false": False,
    "none": None,
    "str:empty": "",
    "str:unicode": "ünïcødé — 日本語\n\ttabbed",
    "list:mixed": [1, "two", None, True, [3]],
    "dict:nested": {"outer": {"inner": [True, {"deep": "value"}]}},
    "dict:empty": {},
}


# ---------------------------------------------------------------------------
# A. On-disk snapshot shape (independent verification)
# ---------------------------------------------------------------------------


def test_snapshot_has_exact_documented_shape(tmp_path: Path) -> None:
    """Top level is exactly ``{version, metadata, data}`` with the documented fields."""
    path = export_fixture(tmp_path, MIXED)
    raw = json.loads(path.read_text(encoding="utf-8"))

    assert set(raw) == {"version", "metadata", "data"}
    assert raw["version"] == 1 and isinstance(raw["version"], int)
    assert set(raw["metadata"]) == {"exported_at", "hash"}
    digest = raw["metadata"]["hash"]
    assert isinstance(digest, str) and len(digest) == 64
    assert all(ch in "0123456789abcdef" for ch in digest)


def test_hash_is_independent_sha256_of_canonical_data(tmp_path: Path) -> None:
    """The stored digest must equal an independently recomputed SHA-256.

    If the integrity computation is removed, switched to a weaker/different
    formula, or made to cover more than ``data``, this test fails.
    """
    path = export_fixture(tmp_path, MIXED)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["metadata"]["hash"] == independent_hash(raw["data"])


def test_digest_is_canonical_so_selection_order_changes_nothing(tmp_path: Path) -> None:
    """Same content exported in different orders yields identical digests."""
    keys = list(MIXED)
    path_a = tmp_path / "a.json"
    path_b = tmp_path / "b.json"
    getter = store_getter(MIXED)
    export_import.export_selected_keys(keys, str(path_a), get_value_callable=getter)
    export_import.export_selected_keys(list(reversed(keys)), str(path_b), get_value_callable=getter)

    a = json.loads(path_a.read_text(encoding="utf-8"))
    b = json.loads(path_b.read_text(encoding="utf-8"))
    assert a["metadata"]["hash"] == b["metadata"]["hash"]


def test_exported_at_is_a_recent_utc_iso8601_timestamp(tmp_path: Path) -> None:
    path = export_fixture(tmp_path, {"k": 1})
    raw = json.loads(path.read_text(encoding="utf-8"))
    stamp = datetime.fromisoformat(raw["metadata"]["exported_at"])
    assert stamp.tzinfo is not None
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    assert abs(age) < 300


# ---------------------------------------------------------------------------
# B. Round-trip fidelity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "original"), sorted(MIXED.items()), ids=sorted(MIXED)
)
def test_round_trip_preserves_each_value_and_type(
    tmp_path: Path, key: str, original: Any
) -> None:
    """Per-value fidelity incl. exact types (``True`` must not become ``1``)."""
    path = export_fixture(tmp_path, {key: original}, f"{abs(hash(key))}.json")
    restored = export_import.import_snapshot(str(path))
    assert key in restored
    value = restored[key]
    assert type(value) is type(original)
    assert value == original


def test_round_trip_of_full_mixed_store(tmp_path: Path) -> None:
    """The whole mixed battery round-trips through one file, exactly."""
    path = export_fixture(tmp_path, MIXED)
    restored = export_import.import_snapshot(str(path))
    assert set(restored) == set(MIXED)
    for key, original in MIXED.items():
        assert type(restored[key]) is type(original), key
        assert restored[key] == original, key


def test_duplicate_entries_in_selection_are_harmless(tmp_path: Path) -> None:
    path = tmp_path / "dup.json"
    export_import.export_selected_keys(
        ["a", "a", "a"], str(path), get_value_callable=lambda k: k.upper()
    )
    assert export_import.import_snapshot(str(path)) == {"a": "A"}


def test_large_selection_round_trips(tmp_path: Path) -> None:
    store = {f"key:{i:04d}": {"index": i, "tags": [i, str(i)]} for i in range(500)}
    path = export_fixture(tmp_path, store)
    assert export_import.import_snapshot(str(path)) == store


# ---------------------------------------------------------------------------
# C. Empty-selection behaviour (contract pinned at both ends)
# ---------------------------------------------------------------------------


def test_empty_selection_export_is_refused_without_side_effects(tmp_path: Path) -> None:
    path = tmp_path / "never.json"
    with pytest.raises(ValueError, match="No keys provided"):
        export_import.export_selected_keys([], str(path), get_value_callable=lambda k: k)
    assert not path.exists()


def test_snapshot_with_empty_data_section_is_valid(tmp_path: Path) -> None:
    """A well-formed snapshot whose selection happened to be empty imports to ``{}``.

    The backend refuses to *create* an empty selection, but must accept a
    structurally valid snapshot (with matching digest) that carries no keys.
    """
    path = tmp_path / "empty-data.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "metadata": {"exported_at": "2026-12-04T00:00:00+00:00",
                             "hash": independent_hash({})},
                "data": {},
            }
        ),
        encoding="utf-8",
    )
    assert export_import.import_snapshot(str(path)) == {}


# ---------------------------------------------------------------------------
# D. Malformed JSON battery — rejected at parse time, never crashes differently
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "pattern"),
    [
        ("", "Failed to parse JSON snapshot"),
        ("   \n ", "Failed to parse JSON snapshot"),
        ("{", "Failed to parse JSON snapshot"),
        ('{"version": 1', "Failed to parse JSON snapshot"),
        ('{"version": 1}}}', "Failed to parse JSON snapshot"),
        ("{'single': 'quotes'}", "Failed to parse JSON snapshot"),
        ("[1, 2, 3]", "Snapshot must be a dict"),
        ('"just a string"', "Snapshot must be a dict"),
        ("null", "Snapshot must be a dict"),
        ("42", "Snapshot must be a dict"),
    ],
)
def test_malformed_files_are_rejected(tmp_path: Path, payload: str, pattern: str) -> None:
    path = tmp_path / "broken.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError, match=pattern):
        export_import.import_snapshot(str(path))


# ---------------------------------------------------------------------------
# E. Missing / mistyped required fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "pattern"),
    [
        (lambda s: s.pop("version"), "Unsupported snapshot version: None"),
        (lambda s: s.update(version="1"), "Unsupported snapshot version"),
        (lambda s: s.update(version=0), "Unsupported snapshot version"),
        (lambda s: s.update(version=2), "Unsupported snapshot version"),
        (lambda s: s.pop("metadata"), "Missing or invalid 'metadata'"),
        (lambda s: s.update(metadata=[]), "Missing or invalid 'metadata'"),
        (lambda s: s["metadata"].pop("exported_at"), "'exported_at' in metadata"),
        (lambda s: s["metadata"].update(exported_at=12345), "'exported_at' in metadata"),
        (lambda s: s["metadata"].pop("hash"), "'hash' in metadata"),
        (lambda s: s["metadata"].update(hash=None), "'hash' in metadata"),
        (lambda s: s.pop("data"), "Missing or invalid 'data' field"),
        (lambda s: s.update(data=["not", "a", "dict"]), "Missing or invalid 'data' field"),
    ],
)
def test_missing_or_mistyped_required_fields_are_rejected(
    tmp_path: Path, mutate: Callable[[dict], None], pattern: str
) -> None:
    path = export_fixture(tmp_path, MIXED)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    mutate(snapshot)
    rewrite(path, snapshot)
    with pytest.raises(ValueError, match=pattern):
        export_import.import_snapshot(str(path))


# ---------------------------------------------------------------------------
# F. Tamper battery — integrity must reject every mutation of ``data``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update({"bool:true": 1}),          # True swapped for look-alike 1
        lambda d: d.update({"str:empty": "x"}),         # value changed
        lambda d: d.pop("none"),                        # key removed
        lambda d: d.update({"injected": {"evil": True}}),  # key added
        lambda d: d["list:mixed"].append("extra"),      # nested mutation
    ],
    ids=["swap_value", "change_value", "remove_key", "add_key", "nested_mutation"],
)
def test_data_mutations_are_rejected_by_the_integrity_check(
    tmp_path: Path, mutate: Callable[[dict], None]
) -> None:
    path = export_fixture(tmp_path, MIXED)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    mutate(snapshot["data"])
    rewrite(path, snapshot)  # old (valid-format) hash retained, as a tamperer would
    with pytest.raises(ValueError, match="integrity check failed: hash mismatch"):
        export_import.import_snapshot(str(path))


def test_wellformed_but_wrong_digest_is_rejected(tmp_path: Path) -> None:
    """A 64-hex digest that does not match ``data`` must fail, format aside."""
    path = export_fixture(tmp_path, MIXED)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    real = snapshot["metadata"]["hash"]
    flipped = ("0" if real[0] != "0" else "1") + real[1:]
    snapshot["metadata"]["hash"] = flipped
    rewrite(path, snapshot)
    with pytest.raises(ValueError, match="integrity check failed: hash mismatch"):
        export_import.import_snapshot(str(path))


def test_rehashed_data_without_known_secret_still_verifies_only_by_hash(
    tmp_path: Path,
) -> None:
    """An attacker who recomputes the digest matches the contract — proves the
    check is exactly SHA-256 over canonical ``data`` (no hidden salt)."""
    path = export_fixture(tmp_path, MIXED)
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    tampered = dict(snapshot["data"], injected="evil")
    snapshot["data"] = tampered
    snapshot["metadata"]["hash"] = independent_hash(tampered)
    rewrite(path, snapshot)
    # This is the documented behaviour boundary: integrity proves corruption,
    # not authorship. Pin it so changes to the digest scheme are noticed.
    assert export_import.import_snapshot(str(path)) == tampered


def test_rejected_import_leaves_file_untouched_and_is_stateless(tmp_path: Path) -> None:
    """Failure must not mutate the snapshot, and later good imports still work."""
    good = export_fixture(tmp_path, MIXED)

    bad = tmp_path / "bad.json"
    bad.write_text("{ not json", encoding="utf-8")
    before = bad.read_bytes()
    with pytest.raises(ValueError):
        export_import.import_snapshot(str(bad))
    assert bad.read_bytes() == before

    tampered = json.loads(good.read_text(encoding="utf-8"))
    tampered["data"]["int:zero"] = 999
    bad_path = tmp_path / "tampered.json"
    bad_path.write_text(json.dumps(tampered), encoding="utf-8")
    for _ in range(3):  # repeated failures do not corrupt module state
        with pytest.raises(ValueError, match="hash mismatch"):
            export_import.import_snapshot(str(bad_path))

    # The untouched good file still imports perfectly afterwards.
    assert export_import.import_snapshot(str(good)) == MIXED


# ---------------------------------------------------------------------------
# G. UI smoke: the named commands reach their dialogs; real window opens
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_registry():
    command_runner.reset_registry()
    yield
    command_runner.reset_registry()


def test_named_export_command_opens_key_dialog_with_live_keys() -> None:
    client = FakeClient({"user:1": "ada", "config": "x"})
    host = FakeHost(select_result=None)  # user cancels inside the key dialog
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.cancelled
    assert host.calls == ["select_keys"]  # dialog opened, and it was *the* dialog
    assert host.available_seen == ["config", "user:1"]


def test_named_export_command_reaches_save_chooser_after_selection(tmp_path: Path) -> None:
    client = FakeClient({"user:1": "ada"})
    target = tmp_path / "chosen.json"
    host = FakeHost(select_result=["user:1"], export_path=str(target))
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.ok
    assert host.calls == ["select_keys", "choose_export_path"]
    assert target.is_file()


def test_named_import_command_reaches_file_picker(tmp_path: Path) -> None:
    client = FakeClient({"user:1": "ada"})
    host = FakeHost(import_path=None)  # user cancels in the open dialog
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert result.cancelled
    assert host.calls == ["choose_import_path"]


def test_key_selection_dialog_opens_real_window(tk_root, monkeypatch) -> None:
    """Smoke: through TkDialogHost the export flow really pops the checklist window.

    Where Tk cannot open a window (headless CI), the documented contract is a
    clean :class:`tkinter.TclError` — the same fallback convention as the M9
    theme suite and ``test_export_import_ui``.
    """
    if not ui.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
        assert not hasattr(ui, "KeySelectionDialog")
        return

    import tkinter as tk

    if tk_root is None:
        with pytest.raises(tk.TclError):
            tk.Toplevel()
        return

    captured: dict[str, Any] = {}
    real_dialog = ui.KeySelectionDialog

    def spy(parent, available):  # noqa: ANN001 - mirrors the production signature
        dialog = real_dialog(parent, available)
        captured["dialog"] = dialog
        return dialog

    monkeypatch.setattr(ui, "KeySelectionDialog", spy)

    def fake_wait_window(_window) -> None:  # do not block; inspect, then Cancel
        dialog = captured["dialog"]
        dialog.update_idletasks()
        assert dialog.winfo_exists(), "key-selection window never materialised"
        assert isinstance(dialog, tk.Toplevel)
        # Read the live widget while it is still alive (_cancel destroys it).
        captured["rows"] = dialog.listbox.get(0, "end")
        dialog._cancel()

    monkeypatch.setattr(tk_root, "wait_window", fake_wait_window)

    host = ui.TkDialogHost(tk_root)
    try:
        result = host.select_keys(["alpha", "beta"])
    finally:
        dialog = captured.get("dialog")
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()

    assert captured["rows"] == ("\u2610 alpha", "\u2610 beta")
    assert result is None  # cancellation surfaces as None, never an exception
