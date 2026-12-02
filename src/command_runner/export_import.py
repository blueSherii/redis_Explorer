# Export/Import backend for Redis Explorer
"""
Provides functions to export selected Redis keys/values to a deterministic JSON snapshot and
import them back with validation and integrity checks. The module is deliberately UI‑independent and suitable for unit testing.

Snapshot format (JSON)::

    {
        "version": 1,
        "metadata": {
            "exported_at": "2026-12-02T14:30:00Z",
            "hash": "<sha256 of data section>"
        },
        "data": {
            "key1": <json‑serialisable value>,
            "key2": ...
        }
    }

The ``hash`` is a SHA‑256 of the canonical JSON representation of the ``data`` object
(sorted keys, no whitespace). This allows ``import_snapshot`` to verify integrity before applying.

Public API:
- ``export_selected_keys(keys, path, get_value_callable)`` – writes snapshot file.
- ``import_snapshot(path)`` – validates and returns the ``data`` dict.
- ``validate_snapshot(snapshot)`` – raises ``ValueError`` on any problem.

All functions raise ``ValueError`` with a clear message on failure.
"""

import json
import hashlib
import os
from datetime import datetime, timezone

__all__ = [
    "export_selected_keys",
    "import_snapshot",
    "validate_snapshot",
]


def _canonical_json(data: dict) -> bytes:
    """Return deterministic JSON bytes for *data* (sorted keys, no spaces)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _compute_hash(data: dict) -> str:
    """Compute SHA‑256 hex digest of the canonical JSON representation of *data*."""
    return hashlib.sha256(_canonical_json(data)).hexdigest()


def export_selected_keys(keys: list[str], path: str, *, get_value_callable=None) -> None:
    """Export *keys* to *path* as a JSON snapshot.

    ``get_value_callable`` is a callable ``(key) -> value`` used to retrieve each key's value.
    It must return JSON‑serialisable objects. If omitted a ``ValueError`` is raised.
    """
    if not keys:
        raise ValueError("No keys provided for export")
    if get_value_callable is None:
        raise ValueError("A callable to retrieve key values must be supplied")
    data = {}
    for key in keys:
        try:
            value = get_value_callable(key)
        except Exception as exc:
            raise ValueError(f"Failed to retrieve value for key {key!r}: {exc}") from exc
        # Ensure JSON serialisable – let json.dumps raise TypeError if not.
        try:
            json.dumps(value)
        except TypeError as exc:
            raise ValueError(f"Value for key {key!r} is not JSON serialisable: {exc}") from exc
        data[key] = value
    snapshot = {
        "version": 1,
        "metadata": {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "hash": _compute_hash(data),
        },
        "data": data,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(snapshot, fp, indent=2, sort_keys=True)


def validate_snapshot(snapshot: dict) -> None:
    """Validate *snapshot* structure and integrity.

    Raises ``ValueError`` with an explanatory message if any check fails.
    """
    if not isinstance(snapshot, dict):
        raise ValueError("Snapshot must be a dict")
    version = snapshot.get("version")
    if version != 1:
        raise ValueError(f"Unsupported snapshot version: {version!r}")
    metadata = snapshot.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("Missing or invalid 'metadata' field")
    exported_at = metadata.get("exported_at")
    if not isinstance(exported_at, str):
        raise ValueError("Missing or invalid 'exported_at' in metadata")
    expected_hash = metadata.get("hash")
    if not isinstance(expected_hash, str):
        raise ValueError("Missing or invalid 'hash' in metadata")
    data = snapshot.get("data")
    if not isinstance(data, dict):
        raise ValueError("Missing or invalid 'data' field")
    actual_hash = _compute_hash(data)
    if actual_hash != expected_hash:
        raise ValueError("Snapshot integrity check failed: hash mismatch")
    for key, value in data.items():
        try:
            json.dumps(value)
        except TypeError as exc:
            raise ValueError(f"Value for key {key!r} is not JSON serialisable: {exc}") from exc


def import_snapshot(path: str) -> dict:
    """Load and validate a snapshot from *path* and return the ``data`` dict.

    Raises ``ValueError`` if the file cannot be read, the JSON is malformed, or validation fails.
    """
    if not os.path.isfile(path):
        raise ValueError(f"Snapshot file not found: {path}")
    with open(path, "r", encoding="utf-8") as fp:
        try:
            snapshot = json.load(fp)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Failed to parse JSON snapshot: {exc}") from exc
    validate_snapshot(snapshot)
    return snapshot["data"]
