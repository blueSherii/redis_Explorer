"""Redis connection-profile persistence for Redis Explorer (MANIFEST M2).

The profile *model* is :class:`ConnectionProfile` — an alias of
:class:`~src.connection.topology.ConnectionConfig`, the frozen, typed
dataclass whose flat keys (``name/host/port/username/password/db/tls/
tls_certfile/tls_keyfile/tls_ca_certs/tls_check_hostname``) are the audited
M2 ``RedisProfile`` contract, extended with the optional ``topology`` /
``cluster`` / ``sentinel`` sections required by MANIFEST §1 (Cluster +
Sentinel) and TLS/ACL support.

This module is the *persistence layer* around that model: load/save of
``~/.redis_explorer/connections.json`` in schema-versioned form::

    {"version": 1, "profiles": [ {<flat profile dict>}, ... ]}

A bare top-level list of profile dicts is also accepted on load (legacy or
hand-edited files) and is normalised by the next save.

Guarantees (unit-tested in ``src/tests/test_connection_profiles.py``):

* **Round-trip** — :func:`save_profiles` followed by :func:`load_profiles`
  returns ``ConnectionProfile`` objects equal to what was saved, including
  TLS settings, ACL credentials and topology sections.
* **Atomic writes** — data goes to a hidden temp file in the destination
  directory (``tempfile.mkstemp``, created ``0600``), is flushed and
  fsync'ed, then :func:`os.replace`d over the target: readers never see a
  half-written file, and a failed save leaves the previous file intact.
* **Least privilege** — the backing file is written ``0600`` (owner
  read/write only) because profiles carry plaintext passwords. Plaintext
  at rest is an explicit contract choice for a local desktop tool; disk
  encryption is the user's OS responsibility.
* **Graceful loads** — a missing or empty file yields ``[]``; a file that
  cannot be interpreted raises :class:`CorruptConnectionsFileError` (a
  clean, typed, catchable error naming the path — never file contents); a
  single bad *entry* only skips that entry with a redacted warning, so one
  typo in a hand-edited file does not hide all other connections.
* **No secret leakage** — passwords never appear in log records or
  exception messages: every foreign reason string passes through
  :func:`redact`, and ``ConnectionConfig.__repr__`` masks the password.

Validation happens at both ends: individual profile fields are validated by
:meth:`ConnectionConfig.from_dict` (port range, db, timeout types, TLS key/
cert pairing, unknown keys, topology consistency); store-level rules
(non-empty, case-insensitively unique profile names) are enforced by
:func:`save_profiles`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from src.connection.topology import ConnectionConfig, TopologyError

__all__ = [
    "ConnectionProfile",
    "PROFILES_FILE_VERSION",
    "ProfileStoreError",
    "ProfileValidationError",
    "CorruptConnectionsFileError",
    "default_connections_path",
    "redact",
    "load_profiles",
    "save_profiles",
]

logger = logging.getLogger(__name__)

#: On-disk schema version; bump when the layout changes.
PROFILES_FILE_VERSION = 1

#: The persisted connection profile model (audited M2 ``RedisProfile``
#: shape). Aliased rather than duplicated so the topology layer, the UI and
#: the store share one typed definition.
ConnectionProfile = ConnectionConfig


def default_connections_path() -> Path:
    """``~/.redis_explorer/connections.json``.

    Resolved per call (not at import) so a relocated ``HOME`` — tests,
    portable installs — is always honoured.
    """
    return Path.home() / ".redis_explorer" / "connections.json"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ProfileStoreError(RuntimeError):
    """Base error for the connection-profile store."""


class ProfileValidationError(ProfileStoreError, ValueError):
    """A profile rejected at save time (bad type, blank or duplicate name)."""


class CorruptConnectionsFileError(ProfileStoreError, ValueError):
    """The backing file exists but cannot be read as a profiles document.

    The message names the path and the failure kind — never file contents
    or values from them (secrets must not reach logs via exception text).
    """


# ---------------------------------------------------------------------------
# Secret hygiene
# ---------------------------------------------------------------------------

_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)\S+"
)


def redact(text: str) -> str:
    """Blank ``password``-style *values* out of free text.

    Applied to every foreign message (exception strings from hand-edited
    file parsing) before it reaches a log record or an exception message,
    so a secret riding along in one of those can never be persisted in
    plaintext logs.
    """
    return _SECRET_PATTERN.sub(r"\1\2***", text)


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------


def load_profiles(path: str | os.PathLike[str] | None = None) -> list[ConnectionProfile]:
    """Load all connection profiles, tolerating missing/empty/partial files.

    * Missing file or empty/whitespace-only contents → ``[]``.
    * File not parseable as JSON, wrong document shape, or an unsupported
      ``version`` → :class:`CorruptConnectionsFileError` (message mentions
      the path and reason only — never the offending contents).
    * An individual entry that fails validation is skipped with a redacted
      warning; the valid neighbours still load.

    Entry order is preserved, which is the order the connection-manager UI
    should list profiles in.
    """
    target = default_connections_path() if path is None else Path(path).expanduser()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.debug("no connections file at %s; starting with no profiles", target)
        return []
    except OSError as exc:
        raise ProfileStoreError(
            f"cannot read connections file {target}: {exc.__class__.__name__}"
        ) from exc
    if not raw.strip():
        logger.debug("connections file %s is empty; treating as no profiles", target)
        return []

    try:
        document = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        reason = redact(str(exc))[:200]
        raise CorruptConnectionsFileError(
            f"{target} is not valid JSON ({reason}); fix or remove the file"
        ) from exc

    entries = _entries_from_document(document, target)
    profiles: list[ConnectionProfile] = []
    for index, entry in enumerate(entries):
        profile, reason = _entry_to_profile(entry)
        if profile is not None:
            profiles.append(profile)
        else:
            logger.warning(
                "connections file %s: skipping profile #%d: %s", target, index, reason
            )
    return profiles


def _entries_from_document(document: object, target: Path) -> list:
    """Extract the profile-entry list from a parsed JSON document."""
    if isinstance(document, dict):
        version = document.get("version", PROFILES_FILE_VERSION)
        if version != PROFILES_FILE_VERSION:
            raise CorruptConnectionsFileError(
                f"{target}: unsupported profiles file version {version!r} "
                f"(this build reads version {PROFILES_FILE_VERSION})"
            )
        entries = document.get("profiles")
        if not isinstance(entries, list):
            raise CorruptConnectionsFileError(
                f"{target}: 'profiles' must be a list, got {_kind(entries)}"
            )
        return entries
    if isinstance(document, list):  # legacy/hand-edited: bare list of profiles
        return document
    raise CorruptConnectionsFileError(
        f"{target}: expected a JSON object or list, got {_kind(document)}"
    )


def _entry_to_profile(entry: object) -> tuple[ConnectionProfile | None, str | None]:
    """Parse one entry; return ``(profile, None)`` or ``(None, reason)``.

    ``reason`` is already redacted and length-capped — safe for logs.
    """
    if not isinstance(entry, dict):
        return None, f"expected an object, got {_kind(entry)}"
    try:
        return ConnectionProfile.from_dict(entry), None
    except TopologyError as exc:  # from_dict translates its own failures
        return None, redact(str(exc))[:200]
    except (TypeError, ValueError) as exc:  # defensive belt for odd payloads
        return None, redact(str(exc))[:200]


# ---------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------


def save_profiles(
    profiles: Iterable[ConnectionProfile | Mapping],
    path: str | os.PathLike[str] | None = None,
) -> Path:
    """Validate and atomically write all profiles; return the target path.

    Accepts :class:`ConnectionProfile` objects or profile-shaped mappings
    (converted through ``from_dict`` so save-time validation matches load).
    Store-level rules: every name must be non-empty and unique ignoring
    case. On any rejection nothing is written; on I/O failure the previous
    file survives untouched (atomic replace, temp file cleaned up).

    Serialised payloads contain plaintext passwords by design — that is
    what makes round-trip work — so the file itself is written ``0600`` and
    no payload contents are ever logged.
    """
    target = default_connections_path() if path is None else Path(path).expanduser()
    normalized = _validate_profiles(profiles)
    payload = {
        "version": PROFILES_FILE_VERSION,
        "profiles": [profile.to_dict() for profile in normalized],
    }
    _atomic_write_json(target, payload)
    logger.debug("saved %d connection profile(s) to %s", len(normalized), target)
    return target


def _validate_profiles(
    profiles: Iterable[ConnectionProfile | Mapping],
) -> list[ConnectionProfile]:
    if isinstance(profiles, (ConnectionConfig, Mapping)):
        raise ProfileValidationError(
            "save_profiles expects a sequence of profiles, not a single profile"
        )
    result: list[ConnectionProfile] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(profiles):
        if isinstance(item, ConnectionConfig):
            profile = item
        elif isinstance(item, Mapping):
            try:
                profile = ConnectionProfile.from_dict(dict(item))
            except TopologyError as exc:
                raise ProfileValidationError(
                    f"profile #{index}: {redact(str(exc))[:200]}"
                ) from exc
        else:
            raise ProfileValidationError(
                f"profile #{index} must be a ConnectionProfile or dict, got {_kind(item)}"
            )
        if not profile.name.strip():
            raise ProfileValidationError(
                f"profile #{index} ({profile.host}:{profile.port}) needs a non-empty name"
            )
        key = profile.name.casefold()
        if key in seen:
            raise ProfileValidationError(
                f"duplicate profile name {profile.name!r} "
                f"(entries #{seen[key]} and #{index})"
            )
        seen[key] = index
        result.append(profile)
    return result


def _atomic_write_json(target: Path, payload: dict) -> None:
    """Write ``payload`` to ``target`` atomically with ``0600`` perms."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )  # mkstemp creates the file 0600; os.replace carries that onto target
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)  # best effort; the original error propagates
        raise


def _kind(value: object) -> str:
    return type(value).__name__
