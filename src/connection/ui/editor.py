"""Headless form-state model behind the add/edit connection dialog (M2).

The dialog view (:mod:`src.connection.ui.dialog`) is a thin Tk shell around
this controller: every value the user types lands here as a raw string
first, and *all* typing/validation happens in :meth:`build_profile`. That
keeps the rules testable without a display and guarantees the UI never grows
a second rulebook — the final legality check is delegated to
:meth:`~src.connection.topology.ConnectionConfig.from_dict`, the same entry
point the persistence layer (``src.connection.profiles``) uses.

Design notes:

* **Per-field errors.** :meth:`validate` returns an ordered ``{field:
  message}`` map with human-readable, UI-safe messages (e.g. ``port`` →
  ``"Port must be a whole number between 1 and 65535."``). Anything the
  per-field rules miss surfaces from ``from_dict`` under the ``"_model"``
  key, so cross-field inconsistencies are still reported clearly.
* **Name uniqueness.** A persistence concern, so it is a *hook*: pass
  ``is_name_taken`` (callable or iterable of known names). When editing,
  the profile's own name is always excluded — saving without renaming is
  never a duplicate.
* **TLS path sanity.** When TLS is enabled and a certificate path is set,
  the file must exist locally (this is a desktop tool; the files are used
  by the local client). Disable with ``verify_tls_paths=False`` for
  profiles whose material lives elsewhere.
* **Edit round-trip fidelity.** The controller exposes every field of
  :class:`~src.connection.topology.ConnectionConfig` (including the
  cluster/sentinel sections); initialising from a profile and building it
  again returns an equal object, so editing never silently drops settings.
* **No secrets in messages.** Error strings quote field *names* and user-
  entered non-secret values only; passwords are never echoed back.

Persistence and live-Redis testing are intentionally *not* implemented
here — the dialog hands back a validated profile and callers decide what
to do with it (hooks: ``is_name_taken`` in, ``on_test``/save out).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from src.connection.profiles import ConnectionProfile, redact
from src.connection.topology import (
    Endpoint,
    TopologyConfigError,
    TopologyKind,
)

__all__ = [
    "ConnectionEditorError",
    "ConnectionEditorController",
    "parse_endpoint_list",
]

#: Separators accepted between ``host:port`` endpoints in one text field.
_ENDPOINT_SEP_RE = re.compile(r"[,\s;]+")


def parse_endpoint_list(text: str | list | tuple | None) -> list[str]:
    """Split a UI text field into endpoint strings (``"a:1, b:2"`` → two).

    Deliberately dumb: each item is validated by ``Endpoint.parse`` when
    the profile dict is assembled.
    """
    if text is None:
        return []
    if isinstance(text, (list, tuple)):
        return [str(item).strip() for item in text if str(item).strip()]
    return [piece for piece in _ENDPOINT_SEP_RE.split(str(text).strip()) if piece]


def _clean(value: Any) -> str | None:
    """Trim a UI value; empty string/None collapse to ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class ConnectionEditorError(ValueError):
    """Raised by :meth:`ConnectionEditorController.build_profile` on an
    invalid form. ``errors`` is the same ordered ``{field: message}`` map
    :meth:`validate` returns; ``str(exc)`` joins the messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = dict(errors)
        super().__init__("; ".join(self.errors.values()) or "invalid connection profile")


class ConnectionEditorController:
    """GUI-agnostic state for the add/edit connection form.

    ``profile`` (a :class:`~src.connection.profiles.ConnectionProfile`)
    switches the controller into *edit* mode: every field is pre-filled
    from it, and building without touching anything reproduces it exactly.
    Without a profile the controller starts in *add* mode with the standard
    standalone defaults (``localhost:6379``, db 0, no TLS).
    """

    #: Every scalar field name the view may read/write.
    FIELDS = (
        "name",
        "host",
        "port",
        "db",
        "username",
        "password",
        "tls_enabled",
        "tls_ca_certs",
        "tls_certfile",
        "tls_keyfile",
        "tls_check_hostname",
        "socket_timeout",
        "socket_connect_timeout",
        "decode_responses",
        "cluster_seeds",
        "cluster_retry_attempts",
        "cluster_require_full_coverage",
        "sentinel_endpoints",
        "sentinel_service_name",
        "sentinel_username",
        "sentinel_password",
        "sentinel_socket_timeout",
    )

    #: Fields holding booleans (coerced from any truthy UI value).
    BOOL_FIELDS = frozenset(
        {"tls_enabled", "tls_check_hostname", "decode_responses",
         "cluster_require_full_coverage"}
    )

    def __init__(
        self,
        profile: ConnectionProfile | None = None,
        *,
        is_name_taken: Callable[[str], bool] | Iterable[str] | None = None,
        verify_tls_paths: bool = True,
    ) -> None:
        self.verify_tls_paths = verify_tls_paths
        self._original_name: str | None = None
        if profile is not None and not isinstance(profile, ConnectionProfile):
            raise TypeError(
                f"profile must be a ConnectionProfile or None, got {type(profile).__name__}"
            )
        values = self._initial_values(profile)
        self._values: dict[str, Any] = dict(values)
        if profile is not None:
            self._original_name = profile.name
        self._topology = profile.topology if profile is not None else TopologyKind.STANDALONE
        self._is_name_taken = self._normalize_name_hook(is_name_taken)

    # -- mode / names ---------------------------------------------------------

    @property
    def mode(self) -> str:
        return "edit" if self._original_name is not None else "add"

    @property
    def original_name(self) -> str | None:
        return self._original_name

    @staticmethod
    def _normalize_name_hook(
        is_name_taken: Callable[[str], bool] | Iterable[str] | None,
    ) -> Callable[[str], bool] | None:
        if is_name_taken is None:
            return None
        if callable(is_name_taken):
            return is_name_taken
        taken = {str(name).strip().casefold() for name in is_name_taken}
        return lambda name: name.strip().casefold() in taken

    # -- initial values --------------------------------------------------------

    @staticmethod
    def _initial_values(profile: ConnectionProfile | None) -> dict[str, Any]:
        if profile is None:
            return {
                "name": "",
                "host": "localhost",
                "port": "6379",
                "db": "0",
                "username": "",
                "password": "",
                "tls_enabled": False,
                "tls_ca_certs": "",
                "tls_certfile": "",
                "tls_keyfile": "",
                "tls_check_hostname": True,
                "socket_timeout": "",
                "socket_connect_timeout": "",
                "decode_responses": True,
                "cluster_seeds": "",
                "cluster_retry_attempts": "",
                "cluster_require_full_coverage": None,
                "sentinel_endpoints": "",
                "sentinel_service_name": "",
                "sentinel_username": "",
                "sentinel_password": "",
                "sentinel_socket_timeout": "",
            }
        cluster = profile.cluster
        sentinel = profile.sentinel

        def text(value: Any) -> str:
            return "" if value is None else str(value)

        return {
            "name": profile.name,
            "host": profile.host,
            "port": str(profile.port),
            "db": str(profile.db),
            "username": text(profile.username),
            "password": text(profile.password),
            "tls_enabled": profile.tls.enabled,
            "tls_ca_certs": text(profile.tls.ca_certs),
            "tls_certfile": text(profile.tls.certfile),
            "tls_keyfile": text(profile.tls.keyfile),
            "tls_check_hostname": profile.tls.check_hostname,
            "socket_timeout": text(profile.socket_timeout),
            "socket_connect_timeout": text(profile.socket_connect_timeout),
            "decode_responses": profile.decode_responses,
            "cluster_seeds": ", ".join(str(ep) for ep in cluster.seeds) if cluster else "",
            "cluster_retry_attempts": text(cluster.retry_attempts) if cluster else "",
            "cluster_require_full_coverage": (
                cluster.require_full_coverage if cluster else None
            ),
            "sentinel_endpoints": (
                ", ".join(str(ep) for ep in sentinel.sentinels) if sentinel else ""
            ),
            "sentinel_service_name": sentinel.service_name if sentinel else "",
            "sentinel_username": text(sentinel.sentinel_username) if sentinel else "",
            "sentinel_password": text(sentinel.sentinel_password) if sentinel else "",
            "sentinel_socket_timeout": text(sentinel.socket_timeout) if sentinel else "",
        }

    # -- field access ----------------------------------------------------------

    def set_field(self, name: str, value: Any) -> None:
        if name not in self.FIELDS:
            raise KeyError(f"unknown editor field {name!r}")
        self._values[name] = bool(value) if name in self.BOOL_FIELDS else value

    def get_field(self, name: str) -> Any:
        if name not in self.FIELDS:
            raise KeyError(f"unknown editor field {name!r}")
        return self._values[name]

    @property
    def topology(self) -> TopologyKind:
        return self._topology

    @topology.setter
    def topology(self, value: str | TopologyKind) -> None:
        self._topology = TopologyKind.parse(value)  # raises TopologyConfigError

    def set_topology(self, value: str | TopologyKind) -> None:
        """Named setter (equivalent to ``controller.topology = value``)."""
        self.topology = value

    # -- profile assembly --------------------------------------------------------

    def profile_dict(self) -> dict:
        """Assemble the flat dict consumed by ``ConnectionProfile.from_dict``.

        Empty optionals collapse to ``None``/omitted so redis-py kwargs stay
        minimal; TLS paths are dropped when TLS is off (audited M2 contract).
        Raises nothing — invalid raw values pass through for ``validate()``
        and the final ``from_dict`` to report.
        """
        v = self._values
        profile: dict = {
            "name": str(v.get("name") or "").strip(),
            "topology": self.topology.value,
            "host": str(v.get("host") or "").strip() or "localhost",
            "port": _maybe_int(v.get("port")),
            "db": _maybe_int(v.get("db")) if _clean(v.get("db")) else 0,
            "username": _clean(v.get("username")),
            "password": _clean(v.get("password")),
            "tls": bool(v.get("tls_enabled")),
            "tls_check_hostname": bool(v.get("tls_check_hostname", True)),
            "socket_timeout": _maybe_float(v.get("socket_timeout")),
            "socket_connect_timeout": _maybe_float(v.get("socket_connect_timeout")),
            "decode_responses": bool(v.get("decode_responses", True)),
        }
        if profile["tls"]:
            for key in ("tls_ca_certs", "tls_certfile", "tls_keyfile"):
                value = _clean(v.get(key))
                if value is not None:
                    profile[key] = value
        if self.topology is TopologyKind.CLUSTER:
            cluster: dict = {}
            seeds = parse_endpoint_list(v.get("cluster_seeds"))
            if seeds:
                cluster["seeds"] = seeds
            retry = _clean(v.get("cluster_retry_attempts"))
            if retry is not None:
                cluster["retry_attempts"] = _maybe_int(retry)
            coverage = v.get("cluster_require_full_coverage")
            if coverage is not None:
                cluster["require_full_coverage"] = bool(coverage)
            profile["cluster"] = cluster
        elif self.topology is TopologyKind.SENTINEL:
            sentinel: dict = {
                "sentinels": parse_endpoint_list(v.get("sentinel_endpoints")),
                "service_name": str(v.get("sentinel_service_name") or "").strip(),
                "sentinel_username": _clean(v.get("sentinel_username")),
                "sentinel_password": _clean(v.get("sentinel_password")),
            }
            rpc_timeout = _maybe_float(v.get("sentinel_socket_timeout"))
            if rpc_timeout is not None:
                sentinel["socket_timeout"] = rpc_timeout
            profile["sentinel"] = sentinel
        return profile

    # -- validation ----------------------------------------------------------------

    def validate(self) -> dict[str, str]:
        """Return an ordered ``{field: message}`` map of problems (empty = OK).

        Field-level rules give precise, per-entry messages; the assembled
        dict then runs through :meth:`ConnectionProfile.from_dict` as a
        single-source-of-truth backstop, whose complaints surface under
        ``"_model"``.
        """
        v = self._values
        errors: dict[str, str] = {}

        name = str(v.get("name") or "").strip()
        if not name:
            errors["name"] = "Profile name is required."
        elif self._is_name_taken is not None and name.casefold() != (
            self._original_name or ""
        ).casefold():
            try:
                taken = bool(self._is_name_taken(name))
            except Exception:  # the hook itself failing must not crash the dialog
                taken = False
            if taken:
                errors["name"] = f"Profile name {name!r} is already used."

        topology = self.topology
        host = str(v.get("host") or "").strip()
        if topology is not TopologyKind.SENTINEL:
            if not host:
                errors["host"] = "Host is required."
            elif any(ch.isspace() for ch in host):
                errors["host"] = "Host cannot contain spaces."
        _check_port(v.get("port"), topology, errors)

        db_text = str(v.get("db") or "").strip() or "0"
        if not _is_int(db_text) or int(db_text) < 0:
            errors["db"] = "Database must be a whole number >= 0."

        for field, label in (
            ("socket_timeout", "Socket timeout"),
            ("socket_connect_timeout", "Connect timeout"),
        ):
            raw = _clean(v.get(field))
            if raw is not None and (not _is_number(raw) or float(raw) <= 0):
                errors[field] = f"{label} must be a positive number of seconds, or blank."

        if bool(v.get("tls_enabled")):
            cert = _clean(v.get("tls_certfile"))
            key = _clean(v.get("tls_keyfile"))
            if (cert is None) != (key is None):
                errors["tls_certfile"] = (
                    "TLS certificate and key files must be set together."
                )
            if self.verify_tls_paths:
                for field, label in (
                    ("tls_ca_certs", "TLS CA file"),
                    ("tls_certfile", "TLS certificate file"),
                    ("tls_keyfile", "TLS key file"),
                ):
                    raw = _clean(v.get(field))
                    if raw is not None and not Path(raw).expanduser().is_file():
                        errors[field] = f"{label} not found: {raw}"

        if topology is TopologyKind.CLUSTER:
            retry = _clean(v.get("cluster_retry_attempts"))
            if retry is not None and (not _is_int(retry) or int(retry) < 0):
                errors["cluster_retry_attempts"] = (
                    "Cluster retry attempts must be a whole number >= 0."
                )
            _check_endpoints(
                parse_endpoint_list(v.get("cluster_seeds")), "seed node", errors, "cluster_seeds"
            )
        elif topology is TopologyKind.SENTINEL:
            endpoints = parse_endpoint_list(v.get("sentinel_endpoints"))
            if not endpoints:
                errors["sentinel_endpoints"] = (
                    "Sentinel endpoints are required (host:port, comma-separated)."
                )
            else:
                _check_endpoints(endpoints, "sentinel endpoint", errors, "sentinel_endpoints")
            if not str(v.get("sentinel_service_name") or "").strip():
                errors["sentinel_service_name"] = (
                    "Sentinel service name is required (e.g. 'mymaster')."
                )

        if errors:
            return errors
        try:  # backstop: legality is defined by the model, not duplicated here
            ConnectionProfile.from_dict(self.profile_dict())
        except TopologyConfigError as exc:
            errors["_model"] = redact(str(exc))[:200]
        except (TypeError, ValueError) as exc:
            errors["_model"] = redact(str(exc))[:200]
        return errors

    def build_profile(self) -> ConnectionProfile:
        """Type-check the form into a validated :class:`ConnectionProfile`.

        Raises :class:`ConnectionEditorError` (a ``ValueError``) carrying the
        per-field error map; view code shows ``exc.errors`` inline.
        """
        errors = self.validate()
        if errors:
            raise ConnectionEditorError(errors)
        return ConnectionProfile.from_dict(self.profile_dict())


# ---------------------------------------------------------------------------
# small parsing helpers (kept module-level and total — every input returns,
# never raises)
# ---------------------------------------------------------------------------


def _is_int(text: str) -> bool:
    stripped = text.strip()
    if stripped.startswith(("+", "-")):
        stripped = stripped[1:]
    return stripped.isdigit()


def _is_number(text: str) -> bool:
    try:
        float(text)
    except (TypeError, ValueError):
        return False
    return True


def _maybe_int(value: Any) -> Any:
    """Coerce digit-only UI strings to ``int``; others pass through untouched
    so the model reports them with its own message."""
    if isinstance(value, bool) or isinstance(value, int):
        return value
    text = str(value).strip() if value is not None else ""
    return int(text) if _is_int(text) else value


def _maybe_float(value: Any) -> float | None:
    """Coerce a UI string to ``float``; blank/unparseable collapse to ``None``
    (unparseable numbers are reported by :meth:`validate` first)."""
    text = _clean(value)
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _check_port(value: Any, topology: TopologyKind, errors: dict[str, str]) -> None:
    if topology is TopologyKind.SENTINEL and not str(value or "").strip():
        return  # sentinel dials sentinels; plain port optional here
    text = str(value if value is not None else "").strip()
    if not _is_int(text) or not 1 <= int(text) <= 65535:
        errors["port"] = "Port must be a whole number between 1 and 65535."


def _check_endpoints(
    items: list[str], kind_label: str, errors: dict[str, str], field: str
) -> None:
    if field in errors:
        return
    for raw in items:
        try:
            Endpoint.parse(raw)
        except TopologyConfigError:
            errors[field] = (
                f"Invalid {kind_label} {raw!r} — use host or host:port "
                "(comma-separated)."
            )
            return
