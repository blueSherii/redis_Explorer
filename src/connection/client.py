"""Live Redis connection testing for saved profiles (MANIFEST M2, card t_08af60df).

This module turns a :class:`~src.connection.profiles.ConnectionProfile` into
a real connection attempt: it builds a client through
:class:`~src.connection.topology.TopologyConnectionManager` (so TLS, ACL,
Cluster and Sentinel options all ride the audited topology layer), sends a
``PING``, and reports a concise, secret-safe verdict.

Guarantees (unit-tested in ``src/tests/test_connection_client.py``):

* **Bounded** — the test action never inherits an unbounded hang: timeouts
  default to :data:`DEFAULT_TEST_TIMEOUT` and any larger user-set value is
  capped for the *test* (the real client keeps the profile's own timeouts).
* **Secret-safe** — every foreign exception message passes through
  :func:`~src.connection.profiles.redact` before it reaches a result, a log
  record or the UI; the profile password never appears in messages or logs.
* **Clean** — the probe client is always closed (``manager.close()``), even
  when the ping fails.
* **Hermetic tests** — ``manager_factory`` injection lets the suite drive
  success/failure paths with fake clients, no Redis server required.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from src.connection.profiles import ConnectionProfile, redact
from src.connection.topology import (
    ConnectionConfig,
    TopologyConnectionManager,
    TopologyKind,
)

__all__ = [
    "ConnectionTestResult",
    "ConnectionTestError",
    "DEFAULT_TEST_TIMEOUT",
    "describe_target",
    "test_connection_profile",
]

logger = logging.getLogger(__name__)

#: Seconds; the default *and* the cap for a single connection test. The UI
#: runs tests off the main thread, but a probe that can hang for minutes is
#: still hostile — the real client keeps the profile's own timeouts.
DEFAULT_TEST_TIMEOUT = 5.0

#: Hard cap on the human-readable message (UI status lines stay concise).
_MESSAGE_LIMIT = 200

#: Cap on the target description so multi-endpoint Sentinel/Cluster profiles
#: cannot push the message past the limit on their own.
_TARGET_LIMIT = 80


@dataclass(frozen=True)
class ConnectionTestResult:
    """Outcome of one connection test; ``message`` is concise and redacted.

    Truthy exactly when ``ok`` — the editor dialog's hook contract treats a
    falsy outcome as failure, and an object with ``.message`` lets the hook
    carry the detail through to the status label.
    """

    ok: bool
    message: str

    def __bool__(self) -> bool:
        return self.ok


class ConnectionTestError(RuntimeError):
    """A connection test failed; the message is concise and secret-redacted.

    Raised by the manager's ``on_test`` hook so the dialog's existing
    exception path renders it as ``Test failed: <message>``.
    """


def describe_target(profile: ConnectionProfile) -> str:
    """Short human description of where a test connects (no credentials)."""
    kind = profile.topology
    if kind is TopologyKind.SENTINEL and profile.sentinel is not None:
        endpoints = ", ".join(str(ep) for ep in profile.sentinel.sentinels)
        return f"Sentinel {endpoints} (service {profile.sentinel.service_name!r})"[:_TARGET_LIMIT]
    if kind is TopologyKind.CLUSTER:
        opts = profile.cluster
        seeds = (
            opts.startup_nodes(profile.host, profile.port)
            if opts is not None
            else [{"host": profile.host, "port": profile.port}]
        )
        listed = ", ".join(f"{node['host']}:{node['port']}" for node in seeds)
        return f"Cluster {listed}"[:_TARGET_LIMIT]
    return f"{profile.host}:{profile.port}"


def test_connection_profile(
    profile: ConnectionProfile,
    *,
    manager_factory: Callable[..., Any] = TopologyConnectionManager,
) -> ConnectionTestResult:
    """Attempt a real Redis connection (``PING``) for ``profile``.

    Returns a :class:`ConnectionTestResult` — never raises for connection
    failures (they are the expected outcome channel); only programmer
    errors (wrong input type) raise. TLS and ACL options are applied by the
    topology layer when the client is built.

    ``manager_factory`` builds the :class:`TopologyConnectionManager` for
    the (timeout-bounded) profile; tests inject a factory wired to fake
    redis-py clients to stay hermetic.
    """
    if not isinstance(profile, ConnectionConfig):
        raise TypeError(
            f"profile must be a ConnectionProfile, got {type(profile).__name__}"
        )
    target = describe_target(profile)
    manager = manager_factory(_bounded_for_test(profile))
    try:
        client = manager.build_client()  # typed object: DI factories (tests inject fakes)
    except Exception as exc:  # noqa: BLE001 - every failure is a verdict
        return _failure(target, exc)
    try:
        started = time.perf_counter()
        client.ping()  # type: ignore[attr-defined]  # redis-py clients all expose ping()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        version = _server_version(client)
        extras = []
        if version:
            extras.append(f"Redis {version}")
        extras.append(
            f"{elapsed_ms:.0f} ms" if elapsed_ms >= 1 else f"{elapsed_ms * 1000:.0f} µs"
        )
        message = f"Connected to {target} ({', '.join(extras)})"
        logger.debug("connection test to %s succeeded", target)
        return ConnectionTestResult(True, message)
    except Exception as exc:  # noqa: BLE001 - every failure is a verdict
        return _failure(target, exc)
    finally:
        # build_client() returns an *uncached* probe client — manager.close()
        # would not touch it, so close it here (best-effort, then release the
        # manager's own state).
        _close_quietly(client)
        manager.close()


def _bounded_for_test(profile: ConnectionProfile) -> ConnectionProfile:
    """Copy of ``profile`` with test timeouts defaulted and capped.

    The probe must not hang the UI for minutes: unset timeouts become
    :data:`DEFAULT_TEST_TIMEOUT`, larger user-set values are capped to it.
    The persisted profile is untouched — this is a per-test copy only.
    """
    connect = profile.socket_connect_timeout
    sock = profile.socket_timeout
    if connect is None or connect > DEFAULT_TEST_TIMEOUT:
        connect = DEFAULT_TEST_TIMEOUT
    if sock is None or sock > DEFAULT_TEST_TIMEOUT:
        sock = DEFAULT_TEST_TIMEOUT
    return dataclasses.replace(
        profile, socket_timeout=sock, socket_connect_timeout=connect
    )


def _server_version(client: object) -> str | None:
    """Best-effort ``INFO server`` redis_version (``None`` when unavailable)."""
    info = getattr(client, "info", None)
    if not callable(info):
        return None
    try:
        details = info("server")
    except Exception:  # noqa: BLE001 - version is cosmetic, never fatal
        return None
    if isinstance(details, dict):
        version = details.get("redis_version")
        if isinstance(version, str) and version:
            return version
    return None


def _close_quietly(client: object) -> None:
    """Best-effort ``client.close()``; cleanup errors never escape."""
    closer = getattr(client, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass


def _failure(target: str, exc: BaseException) -> ConnectionTestResult:
    """Build a concise, redacted failure verdict from any exception."""
    reason = redact(str(exc)).strip() or exc.__class__.__name__
    reason = " ".join(reason.split())[:150]  # collapse newlines, cap length
    message = f"Cannot connect to {target}: {reason}"[:_MESSAGE_LIMIT]
    logger.debug("connection test to %s failed: %s", target, reason)
    return ConnectionTestResult(False, message)