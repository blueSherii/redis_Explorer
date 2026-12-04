"""Pytest suite for the export/import backend.

The tests exercise the public API in ``src.command_runner.export_import``
without requiring a real Redis server. A simple in‑memory ``dict`` acts as a
stand‑in store and the ``get_value_callable`` passed to ``export_selected_keys``
reads from that dict.

The suite covers the behaviours required by ``MANIFEST.md`` §1‑§4:

* round‑trip of a representative key set
* handling of an empty key list (export should raise ``ValueError``)
* special‑character keys and JSON‑serialisable values
* verification that keys are deleted before import and re‑added after import
* detection of a tampered snapshot (hash mismatch)

All files are created in a temporary directory provided by ``tmp_path`` so the
tests are isolated and have no side effects on the repository.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

from src.command_runner import export_import

def _make_store(initial: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Create a shallow in‑memory key/value store.

    The store behaves like a Redis ``GET``/``SET`` mapping but is simply a ``dict``.
    """
    return dict(initial or {})

def _getter(store: Dict[str, Any]) -> Callable[[str], Any]:
    """Return a callable compatible with ``export_selected_keys``.

    The callable raises ``KeyError`` if the key is missing, mimicking Redis's
    behaviour where a missing key would return ``None`` – the export function
    treats any exception as a failure.
    """
    def _get(key: str) -> Any:
        return store[key]
    return _get

def _apply_snapshot(store: Dict[str, Any], data: Dict[str, Any]) -> None:
    """Insert snapshot ``data`` back into the store.

    In the real application this would be performed by the import command.
    """
    store.update(data)

def test_export_import_round_trip(tmp_path: Path) -> None:
    """Export a set of keys, delete them, import and verify integrity."""
    store = _make_store({"alpha": 1, "beta": "two", "γ": [3, 4, 5]})
    keys = ["alpha", "beta", "γ"]
    snapshot_path = tmp_path / "snapshot.json"
    export_import.export_selected_keys(keys, str(snapshot_path), get_value_callable=_getter(store))
    assert snapshot_path.is_file()
    with snapshot_path.open() as f:
        raw = json.load(f)
    assert raw["version"] == 1
    assert isinstance(raw["metadata"], dict)
    assert isinstance(raw["data"], dict)
    # Key identity: snapshot carries exactly the exported keys, canonically ordered.
    assert set(raw["data"]) == set(keys)
    assert list(raw["data"]) == sorted(keys)
    # Value integrity: metadata hash is a SHA-256 of the canonical data section,
    # independently recomputed here; exported_at is ISO-8601 parseable.
    canonical = json.dumps(raw["data"], sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert raw["metadata"]["hash"] == hashlib.sha256(canonical).hexdigest()
    datetime.fromisoformat(raw["metadata"]["exported_at"])
    for k in keys:
        store.pop(k, None)
    assert not any(k in store for k in keys)
    data = export_import.import_snapshot(str(snapshot_path))
    _apply_snapshot(store, data)
    assert store == {"alpha": 1, "beta": "two", "γ": [3, 4, 5]}

def test_export_no_keys_raises() -> None:
    """Export with an empty key list must raise ``ValueError``."""
    store = _make_store({"only": "value"})
    with pytest.raises(ValueError, match="No keys provided"):
        export_import.export_selected_keys([], "dummy.json", get_value_callable=_getter(store))

def _write_empty_snapshot(path: Path) -> str:
    """Write a valid snapshot with an empty ``data`` section and correct hash."""
    data: Dict[str, Any] = {}
    digest = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "metadata": {"exported_at": "2026-12-01T00:00:00+00:00", "hash": digest},
                "data": data,
            }
        )
    )
    return str(path)

def test_import_empty_snapshot(tmp_path: Path) -> None:
    """A valid snapshot with an empty ``data`` section imports cleanly.

    ``export_selected_keys`` forbids exporting zero keys, so a legitimate empty
    snapshot is hand-built here (with the correct integrity hash) to cover the
    import half of the empty export/import requirement.
    """
    assert export_import.import_snapshot(_write_empty_snapshot(tmp_path / "empty.json")) == {}

def test_empty_snapshot_import_changes_nothing(tmp_path: Path) -> None:
    """Importing an empty snapshot leaves an untouched store identical."""
    store = _make_store({"keep": "me"})
    before = dict(store)
    data = export_import.import_snapshot(_write_empty_snapshot(tmp_path / "e.json"))
    assert data == {}
    _apply_snapshot(store, data)
    assert store == before

def test_special_characters(tmp_path: Path) -> None:
    """Keys/values containing spaces, Unicode and control characters are handled."""
    store = _make_store({
        "spaced key": "value with spaces",
        "unicode-δ": {"inner": "ß"},
        "newline\nkey": "line1\nline2",
    })
    keys = list(store.keys())
    snapshot_path = tmp_path / "special.json"
    export_import.export_selected_keys(keys, str(snapshot_path), get_value_callable=_getter(store))
    data = export_import.import_snapshot(str(snapshot_path))
    assert data == store

def test_tampered_snapshot_hash(tmp_path: Path) -> None:
    """Modifying the ``data`` section should cause a hash mismatch error."""
    store = _make_store({"a": 1})
    snapshot_path = tmp_path / "tampered.json"
    export_import.export_selected_keys(["a"], str(snapshot_path), get_value_callable=_getter(store))
    with snapshot_path.open("r") as f:
        snap = json.load(f)
    snap["data"]["a"] = 999  # corrupt without updating hash
    with snapshot_path.open("w") as f:
        json.dump(snap, f, indent=2, sort_keys=True)
    with pytest.raises(ValueError, match="hash mismatch"):
        export_import.import_snapshot(str(snapshot_path))
