"""Topology-aware connection layer for Redis Explorer (MANIFEST M2/M6).

Supports the three topologies in MANIFEST §1 — **Standalone**, **Redis
Cluster** and **Sentinel** — behind one typed, JSON-round-trippable config
model plus a client manager that performs cluster node discovery, Sentinel
master resolution and failover handling. TLS and ACL (username/password)
credentials are first-class on every topology.

The persisted config shape is backward compatible with the audited M2
connection-manager contract (card ``t_21dc7592``): a profile JSON object with
flat ``name/host/port/username/password/tls/tls_certfile/tls_keyfile/
tls_ca_certs`` keys still loads unchanged — ``topology`` simply defaults to
``"standalone"``. New optional sections::

    {
      "name": "prod-cluster",
      "topology": "cluster",                  # standalone | cluster | sentinel
      "socket_timeout": 5.0,
      "tls": true, "tls_ca_certs": "/ca.pem",
      "username": "explorer", "password": "***",
      "cluster":  {"seeds": ["10.0.0.1:6379", "10.0.0.2:6379"],
                    "retry_attempts": 3},
      "sentinel": {"sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
                    "service_name": "mymaster",
                    "sentinel_username": null, "sentinel_password": null}
    }

Everything in this module is import-safe and headless: no connection happens
at import time, ``redis`` itself is imported lazily inside the default client
factories, and :class:`TopologyConnectionManager` accepts injected factories so
the UI and the unit tests drive it with fakes (no network required).

Public API:
- ``TopologyKind`` / ``Endpoint`` / ``TlsOptions`` / ``AuthOptions`` /
  ``ClusterOptions`` / ``SentinelOptions`` / ``ConnectionConfig`` — config model
  (``from_dict``/``to_dict`` round-trip for UI persistence).
- ``ClusterNode`` / ``parse_cluster_nodes`` / ``ClusterTopology`` — CLUSTER
  NODES discovery results.
- ``TopologyConnectionManager`` — builds and caches clients, resolves Sentinel
  masters, handles failover with retry (``execute_with_failover``) and emits
  ``FailoverEvent``s for the UI.
- Errors: ``TopologyError``, ``TopologyConfigError``,
  ``MasterResolutionError``, ``ClusterDiscoveryError``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import Enum

__all__ = [
    "TopologyKind",
    "Endpoint",
    "TlsOptions",
    "AuthOptions",
    "ClusterOptions",
    "SentinelOptions",
    "ConnectionConfig",
    "ClusterNode",
    "ClusterTopology",
    "parse_cluster_nodes",
    "FailoverEvent",
    "TopologyConnectionManager",
    "TopologyError",
    "TopologyConfigError",
    "MasterResolutionError",
    "ClusterDiscoveryError",
    "failover_error_types",
]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TopologyError(Exception):
    """Base error for every topology-layer failure."""


class TopologyConfigError(TopologyError, ValueError):
    """Invalid or inconsistent configuration (safe to surface in the UI)."""


class MasterResolutionError(TopologyError):
    """No Sentinel answered ``discover_master`` for the configured service."""


class ClusterDiscoveryError(TopologyError):
    """``CLUSTER NODES`` could not be fetched or parsed."""


# ---------------------------------------------------------------------------
# Config model
# ---------------------------------------------------------------------------


class TopologyKind(str, Enum):
    """Supported Redis topologies (string values: JSON-friendly)."""

    STANDALONE = "standalone"
    CLUSTER = "cluster"
    SENTINEL = "sentinel"

    @classmethod
    def parse(cls, value: "str | TopologyKind") -> "TopologyKind":
        """Coerce a raw UI/JSON value; raises :class:`TopologyConfigError`."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TopologyConfigError(
                f"topology must be a string or TopologyKind, got {type(value).__name__}"
            )
        try:
            return cls(value.strip().lower())
        except ValueError:
            allowed = ", ".join(kind.value for kind in cls)
            raise TopologyConfigError(
                f"unknown topology {value!r} (expected one of: {allowed})"
            ) from None


@dataclass(frozen=True)
class Endpoint:
    """A ``host:port`` pair (Sentinel member, cluster seed, ...)."""

    host: str
    port: int = 6379

    def __post_init__(self) -> None:
        if not isinstance(self.host, str) or not self.host.strip():
            raise TopologyConfigError(f"endpoint host must be a non-empty string, got {self.host!r}")
        if not isinstance(self.port, int) or isinstance(self.port, bool) or not 1 <= self.port <= 65535:
            raise TopologyConfigError(f"endpoint port must be an integer in 1..65535, got {self.port!r}")

    @classmethod
    def parse(cls, value: "str | Endpoint | Sequence") -> "Endpoint":
        """Accept ``"host:port"``, an ``Endpoint``, a ``(host, port)`` pair or
        a ``{"host": ..., "port": ...}`` dict — anything the UI might hold."""
        if isinstance(value, cls):
            return value
        if isinstance(value, dict):
            try:
                return cls(str(value["host"]), int(value.get("port", 6379)))
            except KeyError:
                raise TopologyConfigError(f"endpoint dict needs a 'host' key, got {value!r}") from None
        if isinstance(value, (tuple, list)):
            if len(value) == 1:
                return cls.parse(value[0])
            if len(value) == 2:
                return cls(str(value[0]), int(value[1]))
            raise TopologyConfigError(f"endpoint sequence must be [host] or [host, port], got {value!r}")
        if isinstance(value, str):
            # IPv6 literals may be bracketed: "[::1]:6379"; bare "host" defaults.
            text = value.strip()
            if not text:
                raise TopologyConfigError("endpoint must be a non-empty string")
            if text.startswith("["):
                host, sep, rest = text.partition("]")
                host = host[1:]
                port = int(rest.lstrip(":")) if sep and rest.lstrip(":") else 6379
                return cls(host, port)
            host, colon, port_text = text.rpartition(":")
            if not colon:
                return cls(text, 6379)
            try:
                return cls(host, int(port_text))
            except ValueError:
                raise TopologyConfigError(f"invalid endpoint {value!r} (expected host or host:port)") from None
        raise TopologyConfigError(f"cannot interpret {type(value).__name__} as an endpoint")

    def as_tuple(self) -> tuple[str, int]:
        return (self.host, self.port)

    def __str__(self) -> str:  # pragma: no cover - display helper
        return f"{self.host}:{self.port}"


def _endpoints(values: Iterable | None) -> tuple[Endpoint, ...]:
    if not values:
        return ()
    return tuple(Endpoint.parse(value) for value in values)


@dataclass(frozen=True)
class TlsOptions:
    """TLS settings; flat ``tls*`` keys match the audited M2 contract.

    ``check_hostname`` defaults to ``True``; set it ``False`` only for
    self-signed lab servers (maps to redis-py ``ssl_check_hostname``).
    """

    enabled: bool = False
    ca_certs: str | None = None
    certfile: str | None = None
    keyfile: str | None = None
    check_hostname: bool = True

    def __post_init__(self) -> None:
        if (self.certfile is None) != (self.keyfile is None):
            raise TopologyConfigError(
                "tls certfile and keyfile must be provided together "
                f"(got certfile={self.certfile!r}, keyfile={self.keyfile!r})"
            )

    @property
    def requires_ca_note(self) -> bool:  # pragma: no cover - convenience flag
        return self.enabled and self.ca_certs is None

    def to_redis_kwargs(self) -> dict:
        """redis-py ``ssl*`` kwargs (empty dict when TLS is disabled)."""
        if not self.enabled:
            return {}
        kwargs: dict = {"ssl": True, "ssl_check_hostname": bool(self.check_hostname)}
        if self.ca_certs is not None:
            kwargs["ssl_ca_certs"] = self.ca_certs
        if self.certfile is not None:
            kwargs["ssl_certfile"] = self.certfile
        if self.keyfile is not None:
            kwargs["ssl_keyfile"] = self.keyfile
        return kwargs


@dataclass(frozen=True)
class AuthOptions:
    """ACL credentials; ``None`` fields are omitted from redis-py kwargs.

    ``password`` is excluded from the generated repr (card t_c01a2621: no
    secret leakage in logs/reprs — a stray ``repr()`` in a debug log or
    traceback frame must never surface credentials).
    """

    username: str | None = None
    password: str | None = field(default=None, repr=False)

    def to_redis_kwargs(self) -> dict:
        kwargs: dict = {}
        if self.username is not None:
            kwargs["username"] = self.username
        if self.password is not None:
            kwargs["password"] = self.password
        return kwargs


@dataclass(frozen=True)
class ClusterOptions:
    """Extra knobs for ``redis.cluster.RedisCluster``.

    ``seeds`` may stay empty: the standalone ``host``/``port`` of the parent
    config then act as the single seed node (standard client behaviour).
    """

    seeds: tuple[Endpoint, ...] = ()
    retry_attempts: int | None = None  # -> cluster_error_retry_attempts
    require_full_coverage: bool | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "seeds", _endpoints(self.seeds))
        if self.retry_attempts is not None and (
            not isinstance(self.retry_attempts, int) or isinstance(self.retry_attempts, bool) or self.retry_attempts < 0
        ):
            raise TopologyConfigError(f"cluster retry_attempts must be >= 0, got {self.retry_attempts!r}")

    def startup_nodes(self, fallback_host: str, fallback_port: int) -> list[dict]:
        seeds = self.seeds or (Endpoint(fallback_host, fallback_port),)
        return [{"host": ep.host, "port": ep.port} for ep in seeds]


@dataclass(frozen=True)
class SentinelOptions:
    """Sentinel quorum + service name; sentinels may have their own ACL."""

    sentinels: tuple[Endpoint, ...] = ()
    service_name: str = ""
    socket_timeout: float | None = 1.0  # per-Sentinel RPC timeout
    sentinel_username: str | None = None
    sentinel_password: str | None = field(default=None, repr=False)  # masked (t_c01a2621)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sentinels", _endpoints(self.sentinels))
        if not isinstance(self.service_name, str) or not self.service_name.strip():
            raise TopologyConfigError("sentinel 'service_name' is required (e.g. 'mymaster')")
        if not self.sentinels:
            raise TopologyConfigError("sentinel 'sentinels' needs at least one host:port endpoint")

    def sentinel_auth(self) -> AuthOptions:
        creds = {"username": self.sentinel_username, "password": self.sentinel_password}
        return AuthOptions(**creds)


@dataclass(frozen=True, repr=False)  # custom masked __repr__ below (t_c01a2621)
class ConnectionConfig:
    """Typed connection profile for any supported topology.

    Flat fields (``host/port/username/password/tls*/db``) match the audited M2
    ``RedisProfile`` contract so existing ``connections.json`` files load with
    ``from_dict`` unchanged; topology specifics live in the optional
    ``cluster`` / ``sentinel`` sections.
    """

    name: str = ""
    topology: TopologyKind = TopologyKind.STANDALONE
    host: str = "localhost"
    port: int = 6379
    db: int = 0
    username: str | None = None
    password: str | None = None
    tls: TlsOptions = field(default_factory=TlsOptions)
    socket_timeout: float | None = None
    socket_connect_timeout: float | None = None
    decode_responses: bool = True
    cluster: ClusterOptions | None = None
    sentinel: SentinelOptions | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "topology", TopologyKind.parse(self.topology))
        if not isinstance(self.name, str):
            raise TopologyConfigError(f"name must be a string, got {type(self.name).__name__}")
        if (
            not isinstance(self.port, int)
            or isinstance(self.port, bool)
            or not 1 <= self.port <= 65535
        ):
            raise TopologyConfigError(f"port must be an integer in 1..65535, got {self.port!r}")
        if not isinstance(self.db, int) or isinstance(self.db, bool) or self.db < 0:
            raise TopologyConfigError(f"db must be an integer >= 0, got {self.db!r}")
        for timeout_name in ("socket_timeout", "socket_connect_timeout"):
            timeout = getattr(self, timeout_name)
            if timeout is not None and (not isinstance(timeout, (int, float)) or timeout <= 0):
                raise TopologyConfigError(f"{timeout_name} must be a positive number or None, got {timeout!r}")
        if self.tls.enabled is not True and (self.tls.ca_certs or self.tls.certfile or self.tls.keyfile):
            # The audited contract ignores TLS options unless tls=True; keep
            # that behaviour but make it explicit rather than silent.
            object.__setattr__(self, "tls", TlsOptions(enabled=False))
        if self.topology is TopologyKind.SENTINEL and self.sentinel is None:
            raise TopologyConfigError("topology 'sentinel' requires a 'sentinel' options section")
        if self.topology is not TopologyKind.SENTINEL and self.sentinel is not None:
            raise TopologyConfigError("'sentinel' options are only valid with topology 'sentinel'")
        if self.topology is TopologyKind.CLUSTER and self.cluster is None:
            object.__setattr__(self, "cluster", ClusterOptions())

    # -- derived helpers ---------------------------------------------------

    @property
    def auth(self) -> AuthOptions:
        return AuthOptions(username=self.username, password=self.password)

    def endpoint(self) -> Endpoint | None:
        """The directly-configured endpoint (``None`` for Sentinel until the
        master is resolved)."""
        if self.topology is TopologyKind.SENTINEL:
            return None
        return Endpoint(self.host, self.port)

    def __repr__(self) -> str:
        """Secret-masked debug repr: the password never appears (t_c01a2621).

        ``to_dict()`` remains the full-fidelity serialisation (it must carry
        the password for round-trip persistence); reprs land in logs and
        tracebacks, so they show only a masked marker (quoted stars when set, None otherwise).
        """
        masked = "'***'" if self.password else "None"
        return (
            f"{type(self).__name__}(name={self.name!r}, "
            f"topology={self.topology.value!r}, host={self.host!r}, "
            f"port={self.port}, db={self.db}, username={self.username!r}, "
            f"password={masked} tls={self.tls!r}, "
            f"socket_timeout={self.socket_timeout!r}, "
            f"socket_connect_timeout={self.socket_connect_timeout!r}, "
            f"decode_responses={self.decode_responses!r}, "
            f"cluster={self.cluster!r}, sentinel={self.sentinel!r})"
        )

    # -- (de)serialisation ---------------------------------------------------

    @classmethod
    def from_dict(cls, data: dict) -> "ConnectionConfig":
        """Parse a profile dict (UI form state or persisted JSON).

        Accepts the legacy flat ``tls`` boolean contract and the extended
        shape with ``cluster`` / ``sentinel`` sections. Unknown keys raise so
        typos in hand-edited files surface instead of silently vanishing.
        """
        if not isinstance(data, dict):
            raise TopologyConfigError(f"connection profile must be a dict, got {type(data).__name__}")
        known = {
            "name", "topology", "host", "port", "db", "username", "password",
            "tls", "tls_certfile", "tls_keyfile", "tls_ca_certs",
            "tls_check_hostname", "socket_timeout", "socket_connect_timeout",
            "decode_responses", "cluster", "sentinel",
        }
        unknown = sorted(set(data) - known)
        if unknown:
            raise TopologyConfigError(f"unknown connection profile keys: {', '.join(unknown)}")

        tls_data = data.get("tls")
        if isinstance(tls_data, dict):  # nested form tolerated for forward-compat
            tls = TlsOptions(**tls_data)
        else:
            tls = TlsOptions(
                enabled=bool(tls_data),
                ca_certs=data.get("tls_ca_certs"),
                certfile=data.get("tls_certfile"),
                keyfile=data.get("tls_keyfile"),
                check_hostname=bool(data.get("tls_check_hostname", True)),
            )

        kwargs = {
            "name": data.get("name", ""),
            "topology": TopologyKind.parse(data["topology"]) if "topology" in data else TopologyKind.STANDALONE,
            "host": data.get("host", "localhost"),
            "port": data.get("port", 6379),
            "db": data.get("db", 0),
            "username": data.get("username"),
            "password": data.get("password"),
            "tls": tls,
            "socket_timeout": data.get("socket_timeout"),
            "socket_connect_timeout": data.get("socket_connect_timeout"),
            "decode_responses": data.get("decode_responses", True),
        }
        if data.get("cluster") is not None:
            kwargs["cluster"] = _options_from_dict(ClusterOptions, data["cluster"], "cluster")
        if data.get("sentinel") is not None:
            kwargs["sentinel"] = _options_from_dict(SentinelOptions, data["sentinel"], "sentinel")
        return cls(**kwargs)

    def to_dict(self) -> dict:
        """Serialise to the flat audited profile shape (+ topology sections)."""
        out: dict = {
            "name": self.name,
            "topology": self.topology.value,
            "host": self.host,
            "port": self.port,
            "db": self.db,
            "username": self.username,
            "password": self.password,
            "tls": self.tls.enabled,
            "tls_certfile": self.tls.certfile,
            "tls_keyfile": self.tls.keyfile,
            "tls_ca_certs": self.tls.ca_certs,
            "tls_check_hostname": self.tls.check_hostname,
            "socket_timeout": self.socket_timeout,
            "socket_connect_timeout": self.socket_connect_timeout,
            "decode_responses": self.decode_responses,
        }
        if self.cluster is not None:
            out["cluster"] = {
                "seeds": [str(ep) for ep in self.cluster.seeds],
                "retry_attempts": self.cluster.retry_attempts,
                "require_full_coverage": self.cluster.require_full_coverage,
            }
        if self.sentinel is not None:
            out["sentinel"] = {
                "sentinels": [str(ep) for ep in self.sentinel.sentinels],
                "service_name": self.sentinel.service_name,
                "socket_timeout": self.sentinel.socket_timeout,
                "sentinel_username": self.sentinel.sentinel_username,
                "sentinel_password": self.sentinel.sentinel_password,
            }
        return out


def _options_from_dict(kind: type, data: dict, section: str):
    if not isinstance(data, dict):
        raise TopologyConfigError(f"'{section}' section must be a dict, got {type(data).__name__}")
    allowed = {f.name for f in dataclasses.fields(kind)}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise TopologyConfigError(f"unknown keys in '{section}': {', '.join(unknown)}")
    try:
        return kind(**data)
    except TopologyError:
        raise
    except (TypeError, ValueError) as exc:
        raise TopologyConfigError(f"invalid '{section}' options: {exc}") from exc


# ---------------------------------------------------------------------------
# Cluster node discovery
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClusterNode:
    """One line of ``CLUSTER NODES`` output."""

    node_id: str
    host: str
    port: int
    flags: frozenset[str] = frozenset()
    role: str = "unknown"  # "master" | "replica" | "unknown"
    master_id: str | None = None
    link_state: str = ""
    slots: tuple[str, ...] = ()

    @property
    def is_myself(self) -> bool:
        return "myself" in self.flags

    @property
    def failed(self) -> bool:
        return "fail" in self.flags or self.link_state == "fail"

    @property
    def connected(self) -> bool:
        return self.link_state == "connected"

    @property
    def endpoint(self) -> Endpoint | None:
        """Parseable endpoint, or ``None`` for handshake nodes (``:0``)."""
        if not self.host or self.port <= 0:
            return None
        return Endpoint(self.host, self.port)


def parse_cluster_nodes(output: str) -> list[ClusterNode]:
    """Parse the raw text reply of ``CLUSTER NODES``.

    Line format (redis >= 7)::

        <id> <ip:port@cport[,hostname[,aux..]]> <flags> <master> <ping-sent> <pong-recv> <config-epoch> <link-state> [slots...]

    Malformed lines are skipped defensively — a node mid-handshake can emit
    ``:0@cport`` — but output without any parsable node raises
    :class:`ClusterDiscoveryError`.
    """
    if isinstance(output, bytes):  # decode_responses=False clients
        output = output.decode("utf-8", "replace")
    nodes: list[ClusterNode] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 8 or len(parts[0]) < 40:
            continue  # not a node line (partial read, banner, ...)
        address = parts[1].split("@", 1)[0].split(",", 1)[0]
        host, colon, port_text = address.rpartition(":")
        try:
            port = int(port_text) if colon else 0
        except ValueError:
            continue
        flags = frozenset(filter(None, parts[2].split(",")))
        role = "master" if "master" in flags else "replica" if ("slave" in flags or "replica" in flags) else "unknown"
        master_id = parts[3] if parts[3] != "-" else None
        nodes.append(
            ClusterNode(
                node_id=parts[0],
                host=host,
                port=port,
                flags=flags,
                role=role,
                master_id=master_id,
                link_state=parts[7],
                slots=tuple(parts[8:]),
            )
        )
    if not nodes:
        raise ClusterDiscoveryError("CLUSTER NODES output contained no parsable nodes")
    return nodes


@dataclass(frozen=True)
class ClusterTopology:
    """Queryable view over a parsed cluster node list."""

    nodes: tuple[ClusterNode, ...]

    @classmethod
    def from_nodes_output(cls, output: str) -> "ClusterTopology":
        return cls(tuple(parse_cluster_nodes(output)))

    @property
    def masters(self) -> tuple[ClusterNode, ...]:
        return tuple(node for node in self.nodes if node.role == "master")

    @property
    def replicas(self) -> tuple[ClusterNode, ...]:
        return tuple(node for node in self.nodes if node.role == "replica")

    @property
    def healthy_masters(self) -> tuple[ClusterNode, ...]:
        return tuple(node for node in self.masters if node.connected and not node.failed)


# ---------------------------------------------------------------------------
# Failover + client management
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FailoverEvent:
    """Emitted through ``on_event`` when the live master endpoint changes."""

    previous: Endpoint | None
    current: Endpoint
    reason: str = ""


def failover_error_types() -> tuple[type[BaseException], ...]:
    """Exception classes that count as a connection failure worth retrying.

    Always includes the builtin ``ConnectionError``/``TimeoutError`` (which
    also covers fakes), plus redis-py's own error hierarchy when importable —
    it is *not* derived from the builtins.
    """
    errors: list[type[BaseException]] = [ConnectionError, TimeoutError]
    try:  # lazy: the module must import without redis installed
        import redis.exceptions as _rexc  # noqa: PLC0415

        errors.extend([_rexc.ConnectionError, _rexc.TimeoutError])
    except ImportError:  # pragma: no cover - redis is a declared dependency
        pass
    return tuple(errors)


def _default_standalone_factory(**kwargs):
    import redis  # noqa: PLC0415

    return redis.Redis(**kwargs)


def _default_cluster_factory(startup_nodes, **kwargs):
    from redis.cluster import ClusterNode, RedisCluster  # noqa: PLC0415

    # redis-py >= 8 requires ``ClusterNode`` instances for startup_nodes
    # (plain dicts raise AttributeError inside NodesManager); converting is a
    # no-op on redis-py 5/6/7 where dicts were accepted, so old envs keep
    # working. Discovered by the t_2ad9ae21 live-cluster integration test.
    nodes = [
        ClusterNode(node["host"], node["port"]) if isinstance(node, dict) else node
        for node in startup_nodes or []
    ]
    return RedisCluster(startup_nodes=nodes, **kwargs)


def _default_sentinel_factory(sentinels, **kwargs):
    from redis.sentinel import Sentinel  # noqa: PLC0415

    return Sentinel(sentinels, **kwargs)


class TopologyConnectionManager:
    """Builds and maintains a live client for any :class:`ConnectionConfig`.

    * **standalone** — one cached ``Redis`` client.
    * **cluster** — ``RedisCluster`` seeded from the configured seeds;
      :meth:`discover_cluster_nodes` returns parsed ``CLUSTER NODES`` results
      and is re-run on :meth:`invalidate`.
    * **sentinel** — the master is resolved via the Sentinel quorum (rotating
      through every configured Sentinel); :meth:`execute_with_failover`
      re-resolves after connection errors, swaps in a client for the new
      master when it moved, and emits :class:`FailoverEvent` for the UI.

    The three ``*_factory`` injection points make the manager fully hermetic
    in unit tests (and reusable by the M2 UI's fake-client mode).
    """

    def __init__(
        self,
        config: ConnectionConfig,
        *,
        redis_client_factory: Callable[..., object] | None = None,
        cluster_client_factory: Callable[..., object] | None = None,
        sentinel_factory: Callable[..., object] | None = None,
        on_event: Callable[[FailoverEvent], None] | None = None,
    ) -> None:
        if not isinstance(config, ConnectionConfig):
            raise TopologyConfigError("TopologyConnectionManager needs a ConnectionConfig")
        self.config = config
        self._redis_factory = redis_client_factory or _default_standalone_factory
        self._cluster_factory = cluster_client_factory or _default_cluster_factory
        self._sentinel_factory = sentinel_factory or _default_sentinel_factory
        self._on_event = on_event

        self._client: object | None = None
        self._master: Endpoint | None = None
        self._sentinel_view: object | None = None  # Sentinel that answered last
        self._nodes_cache: list[ClusterNode] | None = None
        self.failover_count = 0

    # -- introspection -------------------------------------------------------

    @property
    def current_master(self) -> Endpoint | None:
        """Resolved Sentinel master (``None`` on other topologies)."""
        return self._master

    @property
    def topology_kind(self) -> TopologyKind:
        return self.config.topology

    # -- client lifecycle ------------------------------------------------------

    def _base_kwargs(self, *, include_db: bool = True) -> dict:
        kwargs: dict = {"decode_responses": self.config.decode_responses}
        if include_db:
            kwargs["db"] = self.config.db
        for name in ("socket_timeout", "socket_connect_timeout"):
            value = getattr(self.config, name)
            if value is not None:
                kwargs[name] = value
        kwargs.update(self.config.auth.to_redis_kwargs())
        kwargs.update(self.config.tls.to_redis_kwargs())
        return kwargs

    def build_client(self) -> object:
        """Create a fresh (uncached) client for the configured topology."""
        kind = self.config.topology
        if kind is TopologyKind.CLUSTER:
            cluster_opts = self.config.cluster or ClusterOptions()
            kwargs = self._base_kwargs(include_db=False)
            if cluster_opts.retry_attempts is not None:
                kwargs["cluster_error_retry_attempts"] = cluster_opts.retry_attempts
            if cluster_opts.require_full_coverage is not None:
                kwargs["require_full_coverage"] = cluster_opts.require_full_coverage
            return self._cluster_factory(
                startup_nodes=cluster_opts.startup_nodes(self.config.host, self.config.port),
                **kwargs,
            )
        if kind is TopologyKind.SENTINEL:
            assert self.config.sentinel is not None  # enforced by config validation
            opts = self.config.sentinel
            # resolve_master() pins the first answering Sentinel in
            # _sentinel_view; master_for() then rides that same view.
            self.resolve_master()
            view = self._sentinel_view
            master_for = getattr(view, "master_for", None)  # noqa: B009 - DI-typed view
            if not callable(master_for):  # pragma: no cover
                raise MasterResolutionError("resolved Sentinel view is missing master_for()")
            return master_for(opts.service_name, **self._base_kwargs())
        return self._redis_factory(host=self.config.host, port=self.config.port, **self._base_kwargs())

    def client(self) -> object:
        """Current cached client (built on first use)."""
        if self._client is None:
            self._client = self.build_client()
        return self._client

    def invalidate(self) -> None:
        """Drop the cached client and node cache; next ``client()`` rebuilds."""
        self._close_quietly(self._client)
        self._client = None
        self._nodes_cache = None

    def close(self) -> None:
        self.invalidate()
        self._master = None
        self._sentinel_view = None

    @staticmethod
    def _close_quietly(client: object | None) -> None:
        if client is None:
            return
        closer = getattr(client, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # pragma: no cover - best-effort cleanup
                pass

    # -- discovery -------------------------------------------------------------

    def discover_cluster_nodes(self, *, refresh: bool = False) -> list[ClusterNode]:
        """Fetch and parse ``CLUSTER NODES`` (cached; ``refresh=True`` refetches)."""
        if self.config.topology is not TopologyKind.CLUSTER:
            raise ClusterDiscoveryError(
                f"cluster discovery requires topology 'cluster', got {self.config.topology.value!r}"
            )
        if self._nodes_cache is not None and not refresh:
            return list(self._nodes_cache)
        client = self.client()
        raw = self._raw_cluster_nodes(client)
        try:
            nodes = parse_cluster_nodes(raw if isinstance(raw, str) else bytes(raw).decode("utf-8", "replace"))
        except ClusterDiscoveryError as exc:
            raise ClusterDiscoveryError(f"unparsable CLUSTER NODES reply: {exc}") from exc
        self._nodes_cache = nodes
        return list(nodes)

    @staticmethod
    def _raw_cluster_nodes(client: object) -> str:
        # execute_command first: raw text in one call (redis-py's
        # cluster_nodes() returns a dict, useful only as a fallback probe).
        for name, args in (("execute_command", ("CLUSTER", "NODES")), ("cluster_nodes", ())):
            method = getattr(client, name, None)
            if callable(method):
                reply = method(*args)
                if isinstance(reply, (str, bytes)):
                    return reply.decode("utf-8") if isinstance(reply, bytes) else reply
        raise ClusterDiscoveryError("client exposes neither execute_command nor cluster_nodes for CLUSTER NODES")

    # -- Sentinel master resolution + failover ----------------------------------

    def resolve_master(self, *, refresh: bool = False) -> Endpoint:
        """Ask the Sentinel quorum for the current master endpoint.

        Sentinels are tried in configured order until one answers; results are
        cached (Sentinel's own pubsub would be the push channel — polling this
        cache from the UI is sufficient). Raises :class:`MasterResolutionError`
        when no Sentinel answers.
        """
        if self.config.topology is not TopologyKind.SENTINEL or self.config.sentinel is None:
            raise TopologyConfigError("master resolution requires topology 'sentinel'")
        if self._master is not None and not refresh:
            return self._master
        opts = self.config.sentinel
        failures: list[str] = []
        self._sentinel_view = None
        for endpoint in opts.sentinels:
            try:
                sentinel = self._sentinel_factory([endpoint.as_tuple()], **self._sentinel_kwargs(opts))
                host, port = sentinel.discover_master(opts.service_name)
                resolved = Endpoint(str(host), int(port))
            except Exception as exc:  # noqa: BLE001 - rotate to next Sentinel
                failures.append(f"{endpoint}: {exc}")
                continue
            self._sentinel_view = sentinel
            previous = self._master
            if previous is None or previous != resolved:
                self.failover_count += 1 if previous is not None else 0
                reason = "initial resolution" if previous is None else "sentinel failover"
                if previous is not None and self._on_event is not None:
                    self._on_event(FailoverEvent(previous=previous, current=resolved, reason=reason))
            self._master = resolved
            return resolved
        raise MasterResolutionError(
            f"no Sentinel answered for service {opts.service_name!r}: " + "; ".join(failures)
        )

    @staticmethod
    def _sentinel_kwargs(opts: SentinelOptions) -> dict:
        kwargs: dict = {}
        if opts.socket_timeout is not None:
            kwargs["socket_timeout"] = opts.socket_timeout
        auth = opts.sentinel_auth().to_redis_kwargs()
        if auth:
            # redis-py's ``Sentinel`` only forwards ``socket_*`` options from
            # its connection kwargs to the admin connections it makes to the
            # Sentinel nodes themselves; credentials for the Sentinels must be
            # nested under ``sentinel_kwargs`` or they never reach the
            # Sentinel (verified live against password-protected Sentinels on
            # Redis 7.2/8.12 with redis-py 8.2 — a top-level ``password``
            # only authenticates the ``master_for``/``replica_for`` clients).
            sentinel_conn = dict(auth)
            if opts.socket_timeout is not None:
                sentinel_conn.setdefault("socket_timeout", opts.socket_timeout)
            kwargs["sentinel_kwargs"] = sentinel_conn
        return kwargs

    def handle_failure(self, error: BaseException | None = None, *, error_types: tuple[type[BaseException], ...] | None = None) -> bool:
        """React to a connection failure. Returns ``True`` when a fresh client
        has been prepared (endpoint may have moved), ``False`` when recovery
        is impossible (e.g. no Sentinel answered)."""
        if error is not None and error_types is not None and not isinstance(error, error_types):
            return False
        if self.config.topology is TopologyKind.SENTINEL:
            try:
                previous = self._master
                self.resolve_master(refresh=True)
            except (MasterResolutionError, TopologyConfigError):
                return False
            if previous is None or previous == self._master:
                # Same endpoint: rebuild the client so the socket resets.
                self.invalidate()
                try:
                    self.client()
                except Exception:  # pragma: no cover - caller retries and surfaces
                    return False
            else:
                self.invalidate()  # next client() targets the new master
            return True
        # standalone / cluster: rebuild; redis-py cluster refreshes slots itself
        self.invalidate()
        try:
            self.client()
        except Exception:  # pragma: no cover - caller retries and surfaces
            return False
        return True

    def execute_with_failover(self, operation: Callable[[object], object], *, retries: int = 2, error_types: tuple[type[BaseException], ...] | None = None) -> object:
        """Run ``operation(client)``; on connection failures rebuild (and for
        Sentinel re-resolve the master), then retry up to ``retries`` times.

        Re-raises the last original exception when the retry budget is
        exhausted or recovery is impossible.
        """
        if retries < 0:
            raise TopologyConfigError(f"retries must be >= 0, got {retries}")
        types = error_types or failover_error_types()
        for attempt in range(retries + 1):
            try:
                return operation(self.client())
            except types as exc:
                recovered = self.handle_failure(exc, error_types=types)
                if not recovered or attempt == retries:
                    raise
        raise AssertionError("unreachable: loop always returns or re-raises")  # pragma: no cover
