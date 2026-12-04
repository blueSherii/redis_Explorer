"""Error-path tests for ``src.command_runner.export_import``.

Complements ``test_export_import.py`` (happy paths + tamper detection) by
exercising every failure branch of the public API:

* ``export_selected_keys`` – missing callable, failing getter, non-serialisable value
* ``validate_snapshot`` – each structural/integrity check it performs
* ``import_snapshot` – missing file and malformed JSON

Note on coverage honesty: the per-value ``json.dumps`` guard in
``validate_snapshot`` (the loop after the integrity check) is shadowed by
design — the hash computation serialises the whole ``data`` dict first and
would raise ``TypeError`` before the loop is reached. The only way to exercise
that safety net is a snapshot whose hash was produced without serialisation
(i.e. an adversarial/corrupt producer), modelled here by pinning
``_compute_hash`` in :func:`test_validate_reports_non_serialisable_value_with_pinned_hash`;
the loop itself and its error message are the real product code under test.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.command_runner import export_import


def _valid_snapshot() -> dict[str, Any]:
    """Return a snapshot that passes ``validate_snapshot`` untouched."""
    data = {"alpha": 1, "beta": "two"}
    return {
        "version": 1,
        "metadata": {
            "exported_at": "2026-12-04T00:00:00+00:00",
            "hash": export_import._compute_hash(data),
        },
        "data": data,
    }


# ---------------------------------------------------------------------------
# export_selected_keys failure modes
# ---------------------------------------------------------------------------

def test_export_without_callable_raises(tmp_path: Path) -> None:
    """Omitting ``get_value_callable`` must raise ``ValueError``."""
    path = tmp_path / "out.json"
    with pytest.raises(ValueError, match="callable to retrieve key values"):
        export_import.export_selected_keys(["a"], str(path))
    assert not path.exists()


def test_export_getter_exception_is_wrapped(tmp_path: Path) -> None:
    """Any exception raised by the getter becomes a ``ValueError`` naming the key."""

    def broken_getter(key: str) -> Any:
        raise KeyError(key)

    with pytest.raises(ValueError, match=r"Failed to retrieve value for key 'missing'"):
        export_import.export_selected_keys(
            ["missing"], str(tmp_path / "out.json"), get_value_callable=broken_getter
        )


def test_export_non_serialisable_value_raises(tmp_path: Path) -> None:
    """A value that ``json.dumps`` rejects becomes a ``ValueError``."""
    with pytest.raises(ValueError, match=r"key 'bad'.*not JSON serialisable"):
        export_import.export_selected_keys(
            ["bad"],
            str(tmp_path / "out.json"),
            get_value_callable=lambda key: object(),
        )


# ---------------------------------------------------------------------------
# validate_snapshot structural checks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("candidate", [None, [], "text", 42])
def test_validate_rejects_non_dict(candidate: Any) -> None:
    with pytest.raises(ValueError, match="Snapshot must be a dict"):
        export_import.validate_snapshot(candidate)


def test_validate_rejects_wrong_version() -> None:
    snap = _valid_snapshot()
    snap["version"] = 2
    with pytest.raises(ValueError, match="Unsupported snapshot version: 2"):
        export_import.validate_snapshot(snap)


def test_validate_rejects_missing_metadata() -> None:
    snap = _valid_snapshot()
    del snap["metadata"]
    with pytest.raises(ValueError, match="Missing or invalid 'metadata'"):
        export_import.validate_snapshot(snap)


def test_validate_rejects_bad_exported_at() -> None:
    snap = _valid_snapshot()
    snap["metadata"]["exported_at"] = 12345
    with pytest.raises(ValueError, match="'exported_at' in metadata"):
        export_import.validate_snapshot(snap)


def test_validate_rejects_missing_hash() -> None:
    snap = _valid_snapshot()
    del snap["metadata"]["hash"]
    with pytest.raises(ValueError, match="'hash' in metadata"):
        export_import.validate_snapshot(snap)


def test_validate_rejects_non_dict_data() -> None:
    snap = _valid_snapshot()
    # Recompute a matching hash is impossible for a non-dict; the data-type
    # check fires before the hash comparison, which is what we assert here.
    snap["data"] = ["not", "a", "dict"]
    with pytest.raises(ValueError, match="Missing or invalid 'data' field"):
        export_import.validate_snapshot(snap)


def test_validate_accepts_clean_snapshot() -> None:
    """Control: the fixture itself validates without raising."""
    export_import.validate_snapshot(_valid_snapshot())


# ---------------------------------------------------------------------------
# import_snapshot failure modes
# ---------------------------------------------------------------------------

def test_import_missing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"
    with pytest.raises(ValueError, match="Snapshot file not found"):
        export_import.import_snapshot(str(missing))


def test_import_malformed_json_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{ this is not json ", encoding="utf-8")
    with pytest.raises(ValueError, match="Failed to parse JSON snapshot"):
        export_import.import_snapshot(str(bad))


def test_round_trip_still_holds_after_errors(tmp_path: Path) -> None:
    """Sanity check: errors above must leave no half-written snapshot behind."""
    path = tmp_path / "clean.json"

    def getter(key: str) -> Any:
        return {"payload": key.upper()}

    export_import.export_selected_keys(["k1", "k2"], str(path), get_value_callable=getter)
    data = export_import.import_snapshot(str(path))
    assert data == {"k1": {"payload": "K1"}, "k2": {"payload": "K2"}}
    # File is valid JSON with the documented top-level shape.
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "metadata", "data"}


# ---------------------------------------------------------------------------
# Per-value serialisability net behind the integrity check (P1-B)
# ---------------------------------------------------------------------------


def test_validate_reports_non_serialisable_value_with_pinned_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a pinned hash function (standing in for a producer that computed
    the digest without serialising), the per-value guard must reject exotic
    values with a key-naming ``ValueError``."""
    monkeypatch.setattr(export_import, "_compute_hash", lambda data: "deadbeef")
    snapshot = {
        "version": 1,
        "metadata": {
            "exported_at": "2026-12-04T00:00:00+00:00",
            "hash": "deadbeef",
        },
        "data": {"alpha": 1, "weird": object()},
    }
    with pytest.raises(
        ValueError, match=r"Value for key 'weird' is not JSON serialisable"
    ):
        export_import.validate_snapshot(snapshot)
