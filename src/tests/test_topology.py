"""Unit tests for ``src.connection.topology`` (card t_da2c18d6, MANIFEST M2/M6).

Hermetic layer: no network, no Redis server, no Tk. The topology layer is
driven through its dependency-injection seams (client / cluster / sentinel
factories) with redis-py-shaped fakes, covering the config model (including
the legacy flat profile contract from card ``t_21dc7592``), TLS/ACL kwargs
mapping, CLUSTER NODES discovery parsing, Sentinel master resolution
rotation, and failover/retry behaviour.

The scenario matrix, fixture requirements and acceptance criteria for this
layer and its live companion ``test_topology_integration.py`` are specified
in ``TOPOLOGY_TEST_PLAN.md`` next to this file (card ``t_76b8a4e7``).

Live Docker layer (card ``t_512c9e98``) at the bottom of this file: real
6-node Redis Cluster stacks from ``fixtures/redis-cluster/docker-compose.yml``
— startup, connections, node discovery, slot mapping, MOVED redirects, ASK
redirects during a live slot migration, reconnect after a hard node failure,
and graceful shutdown. The Sentinel live layer (card ``t_d1705b7f``) follows:
authenticated 1-master/2-replica/3-Sentinel stacks from
``fixtures/redis-sentinel/docker-compose.yml`` covering master discovery and
rotation, replica registration/replication, auth failures on both planes,
Sentinel timeouts, SIGKILL failover with event emission and stale-master
rejoin, and graceful shutdown. The layers share no fixtures or state; the
live sections fail loudly when Docker is missing (no silent skips).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.connection import topology as tp  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures / fakes
# ---------------------------------------------------------------------------

# Realistic `CLUSTER NODES` reply (redis 7): two masters (+replicas), one
# failing/disconnected master, columns id addr flags master ping pong epoch link.
NODES_OUTPUT = "\n".join(
    (
        "07c37dfeb235213a872192d90877d0cd55635b91 127.0.0.1:30004@40004 "
        "slave e8d3ee22169343015dfa2a4f1c2c43a57efbb2cb master - 0 1651189582422 4 connected",
        "e8d3ee22169343015dfa2a4f1c2c43a57efbb2cb 127.0.0.1:30002@40002 "
        "myself,master - 0 1651189581000 2 connected 5461-10922",
        "1007bad2dbf7affbae7d2be2aee1b401ca7c0cb7 127.0.0.1:30001@40001 "
        "master - 0 1651189582422 1 connected 0-5460",
        "f617140e7ee2a10ada66d13e642b926665ad5e4e 127.0.0.1:30005@40005 "
        "slave 1007bad2dbf7affbae7d2be2aee1b401ca7c0cb7 0 1651189582422 3 connected",
        "babe11df00d507123456789abcdef0123456789abc 127.0.0.1:30006@40006 "
        "master,fail - 1651189599999 1651189599999 6 disconnected 10923-16383",
    )
)


class FakeRawClient:
    """Stands in for redis.Redis / RedisCluster (execute_command path)."""

    def __init__(self, *, nodes_text: str = NODES_OUTPUT, **build_kwargs) -> None:
        self.nodes_text = nodes_text
        self.build_kwargs = build_kwargs
        self.closed = False

    def execute_command(self, *args):
        assert args == ("CLUSTER", "NODES")
        return self.nodes_text

    def close(self) -> None:
        self.closed = True


class FakeMasterClient:
    """Stands in for the client ``Sentinel.master_for`` hands out."""

    def __init__(self, service_name: str, build_kwargs: dict) -> None:
        self.service_name = service_name
        self.build_kwargs = build_kwargs
        self.closed = False

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        self.closed = True


class SentinelPool:
    """Scriptable Sentinel quorum behind the manager's ``sentinel_factory``."""

    def __init__(self, master=("10.0.0.9", 6379)) -> None:
        self.master = master
        self.down: set[tuple[str, int]] = set()
        self.queried: list[tuple[str, int]] = []
        self.built_clients: list[FakeMasterClient] = []

    def factory(self, sentinels, **sentinel_kwargs):
        (addr,) = sentinels
        pool = self

        class _View:
            def discover_master(self, service_name):
                pool.queried.append(addr)
                if addr in pool.down:
                    raise ConnectionError("sentinel down")
                assert service_name == "mymaster"
                return pool.master

            def master_for(self, service_name, **kwargs):
                client = FakeMasterClient(service_name, kwargs)
                pool.built_clients.append(client)
                return client

        return _View()


def standalone_manager(config: tp.ConnectionConfig, client=None):
    """Manager whose standalone factory records builds and serves one fake."""
    built: list[FakeRawClient] = []

    def factory(**kwargs):
        instance = client or FakeRawClient(**kwargs)
        built.append(instance)
        return instance

    manager = tp.TopologyConnectionManager(config, redis_client_factory=factory)
    return manager, built


# ---------------------------------------------------------------------------
# Config model — legacy (audited M2 contract) + typed extensions
# ---------------------------------------------------------------------------

LEGACY_PROFILE = {
    "name": "lab",
    "host": "redis.lab",
    "port": 6380,
    "username": "alice",
    "password": "***",
    "tls": True,
    "tls_certfile": "/c.pem",
    "tls_keyfile": "/k.pem",
    "tls_ca_certs": "/ca.pem",
}


def test_legacy_flat_profile_loads_as_standalone():
    """t_21dc7592 contract shape loads unchanged, standalone by default."""
    cfg = tp.ConnectionConfig.from_dict(LEGACY_PROFILE)
    assert cfg.topology is tp.TopologyKind.STANDALONE
    assert (cfg.host, cfg.port, cfg.db) == ("redis.lab", 6380, 0)
    assert cfg.auth.to_redis_kwargs() == {"username": "alice", "password": "***"}
    assert cfg.tls.enabled and cfg.tls.ca_certs == "/ca.pem"
    assert cfg.endpoint() == tp.Endpoint("redis.lab", 6380)


def test_minimal_profile_defaults():
    cfg = tp.ConnectionConfig.from_dict({"name": "x"})
    assert (cfg.host, cfg.port) == ("localhost", 6379)
    assert cfg.db == 0 and cfg.decode_responses is True
    assert cfg.tls.to_redis_kwargs() == {}
    assert cfg.auth.to_redis_kwargs() == {}


def test_round_trip_all_topologies():
    standalone = tp.ConnectionConfig.from_dict(LEGACY_PROFILE)
    cluster = tp.ConnectionConfig.from_dict(
        {"name": "c", "topology": "cluster", "host": "seed", "port": 7000,
         "cluster": {"seeds": ["10.0.0.1:7001", "10.0.0.2:7002"], "retry_attempts": 5}}
    )
    sentinel = tp.ConnectionConfig.from_dict(
        {"name": "s", "topology": "sentinel",
         "sentinel": {"sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
                       "service_name": "mymaster"}}
    )
    for cfg in (standalone, cluster, sentinel):
        assert tp.ConnectionConfig.from_dict(cfg.to_dict()) == cfg


def test_topology_parsing_and_unknown_kind():
    assert tp.TopologyKind.parse("Cluster") is tp.TopologyKind.CLUSTER
    with pytest.raises(tp.TopologyConfigError, match="unknown topology"):
        tp.TopologyKind.parse("mesh")


@pytest.mark.parametrize(
    "override",
    [
        {"port": 0},
        {"port": 70000},
        {"db": -1},
        {"socket_timeout": 0},
        {"socket_connect_timeout": -2.5},
    ],
)
def test_numeric_validation(override):
    with pytest.raises(tp.TopologyConfigError):
        tp.ConnectionConfig(name="v", **override)


def test_sentinel_section_required_and_validated():
    with pytest.raises(tp.TopologyConfigError, match="sentinel"):
        tp.ConnectionConfig(name="s", topology="sentinel")
    with pytest.raises(tp.TopologyConfigError, match="service_name"):
        tp.ConnectionConfig(
            name="s", topology="sentinel",
            sentinel=tp.SentinelOptions(sentinels=["h:26379"], service_name=" "),
        )
    with pytest.raises(tp.TopologyConfigError, match="at least one"):
        tp.ConnectionConfig(
            name="s", topology="sentinel",
            sentinel=tp.SentinelOptions(sentinels=(), service_name="mymaster"),
        )
    with pytest.raises(tp.TopologyConfigError, match="only valid"):
        tp.ConnectionConfig(name="x", sentinel=tp.SentinelOptions(
            sentinels=["h:26379"], service_name="mymaster"))


def test_cluster_kind_gets_default_options():
    cfg = tp.ConnectionConfig(name="c", topology="cluster", host="seed", port=7000)
    assert cfg.cluster is not None and cfg.cluster.seeds == ()
    assert cfg.cluster.startup_nodes("seed", 7000) == [{"host": "seed", "port": 7000}]


def test_unknown_keys_rejected():
    with pytest.raises(tp.TopologyConfigError, match="unknown connection profile keys: color"):
        tp.ConnectionConfig.from_dict({"name": "x", "color": "red"})
    with pytest.raises(tp.TopologyConfigError, match="unknown keys in 'cluster'"):
        tp.ConnectionConfig.from_dict(
            {"name": "c", "topology": "cluster", "cluster": {"nope": 1}})


# ---------------------------------------------------------------------------
# Endpoint / TLS / ACL mapping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("redis.example:6380", tp.Endpoint("redis.example", 6380)),
        ("redis.example", tp.Endpoint("redis.example", 6379)),
        ("[::1]:26379", tp.Endpoint("::1", 26379)),
        (["h", 1234], tp.Endpoint("h", 1234)),
        ({"host": "h", "port": 2}, tp.Endpoint("h", 2)),
    ],
)
def test_endpoint_parse_forms(raw, expected):
    assert tp.Endpoint.parse(raw) == expected


@pytest.mark.parametrize("raw", ["", ":6379", "h:notaport", 42, {"port": 1}])
def test_endpoint_parse_rejects(raw):
    with pytest.raises(tp.TopologyConfigError):
        tp.Endpoint.parse(raw)


def test_tls_kwargs_mapping():
    tls = tp.TlsOptions(enabled=True, ca_certs="/ca.pem", certfile="/c.pem", keyfile="/k.pem")
    kwargs = tls.to_redis_kwargs()
    assert kwargs["ssl"] is True
    assert kwargs["ssl_ca_certs"] == "/ca.pem"
    assert kwargs["ssl_certfile"] == "/c.pem"
    assert kwargs["ssl_keyfile"] == "/k.pem"
    assert kwargs["ssl_check_hostname"] is True
    assert tp.TlsOptions().to_redis_kwargs() == {}


def test_tls_incomplete_pair_rejected():
    with pytest.raises(tp.TopologyConfigError, match="together"):
        tp.TlsOptions(enabled=True, certfile="/c.pem")


def test_tls_options_ignored_when_disabled():
    """Matches the audited contract: tls=False neutralises cert settings."""
    cfg = tp.ConnectionConfig(
        name="x", tls=tp.TlsOptions(enabled=False, ca_certs="/ca.pem"))
    assert cfg.tls.enabled is False and cfg.tls.ca_certs is None


def test_acl_kwargs_only_when_set():
    creds = {"username": "alice", "password": "***"}
    assert tp.AuthOptions(**creds).to_redis_kwargs() == creds
    assert tp.AuthOptions("alice").to_redis_kwargs() == {"username": "alice"}


# ---------------------------------------------------------------------------
# CLUSTER NODES discovery
# ---------------------------------------------------------------------------

def test_parse_cluster_nodes_shape():
    nodes = tp.parse_cluster_nodes(NODES_OUTPUT)
    assert len(nodes) == 5

    myself = [n for n in nodes if n.is_myself]
    assert len(myself) == 1 and myself[0].role == "master"
    assert myself[0].endpoint == tp.Endpoint("127.0.0.1", 30002)
    assert myself[0].slots == ("5461-10922",)

    replica = next(n for n in nodes if n.node_id.startswith("07c3"))
    assert replica.role == "replica"
    assert replica.master_id == "e8d3ee22169343015dfa2a4f1c2c43a57efbb2cb"

    failing = next(n for n in nodes if n.node_id.startswith("babe"))
    assert failing.failed and not failing.connected


def test_parse_cluster_nodes_accepts_bytes_and_skips_junk():
    nodes = tp.parse_cluster_nodes(
        b"\n# comment-ish junk line\n" + NODES_OUTPUT.encode() + b"\n\n"
    )
    assert len(nodes) == 5


def test_parse_cluster_nodes_empty_raises():
    with pytest.raises(tp.ClusterDiscoveryError, match="no parsable nodes"):
        tp.parse_cluster_nodes("not a cluster reply\n")


def test_cluster_topology_views():
    topo = tp.ClusterTopology.from_nodes_output(NODES_OUTPUT)
    assert len(topo.masters) == 3
    assert len(topo.replicas) == 2
    healthy = topo.healthy_masters
    assert len(healthy) == 2
    assert all("fail" not in n.flags for n in healthy)


def test_handshake_node_has_no_endpoint():
    line = (
        "0" * 40 + " :0@0 myself,master - - 0 0 0 connected"
    )
    node = tp.parse_cluster_nodes(line)[0]
    assert node.endpoint is None


def test_discover_cluster_nodes_through_manager_cache():
    cfg = tp.ConnectionConfig(name="c", topology="cluster", host="127.0.0.1", port=30001)
    client = FakeRawClient()
    calls = {"n": 0}

    def factory(**kwargs):
        calls["n"] += 1
        return client

    manager = tp.TopologyConnectionManager(cfg, cluster_client_factory=factory)
    first = manager.discover_cluster_nodes()
    second = manager.discover_cluster_nodes()
    assert len(first) == 5 and first == second
    assert calls["n"] == 1  # one client build; nodes served from cache
    manager.discover_cluster_nodes(refresh=True)
    assert len(manager.discover_cluster_nodes()) == 5


def test_discover_cluster_nodes_wrong_topology_raises():
    cfg = tp.ConnectionConfig(name="s")
    manager = tp.TopologyConnectionManager(cfg, redis_client_factory=lambda **kw: FakeRawClient())
    with pytest.raises(tp.ClusterDiscoveryError, match="topology"):
        manager.discover_cluster_nodes()


# ---------------------------------------------------------------------------
# Client construction (TLS/ACL plumbing per topology)
# ---------------------------------------------------------------------------

def test_standalone_build_kwargs():
    cfg = tp.ConnectionConfig.from_dict(LEGACY_PROFILE)
    manager, built = standalone_manager(cfg)
    client = manager.client()
    kwargs = client.build_kwargs
    assert kwargs["host"] == "redis.lab" and kwargs["port"] == 6380
    assert kwargs["db"] == 0 and kwargs["decode_responses"] is True
    assert kwargs["username"] == "alice"
    assert kwargs["ssl"] is True and kwargs["ssl_ca_certs"] == "/ca.pem"
    assert manager.client() is client  # cached
    assert len(built) == 1


def test_cluster_build_kwargs():
    cfg = tp.ConnectionConfig.from_dict(
        {"name": "c", "topology": "cluster",
         "cluster": {"seeds": ["10.0.0.1:7001"], "retry_attempts": 4},
         "socket_timeout": 2.5}
    )
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return FakeRawClient()

    manager = tp.TopologyConnectionManager(cfg, cluster_client_factory=factory)
    manager.client()
    assert captured["startup_nodes"] == [{"host": "10.0.0.1", "port": 7001}]
    assert captured["cluster_error_retry_attempts"] == 4
    assert captured["socket_timeout"] == 2.5
    assert "db" not in captured  # RedisCluster rejects db != 0


def test_close_closes_underlying_client():
    cfg = tp.ConnectionConfig(name="x")
    manager, built = standalone_manager(cfg)
    client = manager.client()
    manager.close()
    assert client.closed is True
    assert manager._client is None


# ---------------------------------------------------------------------------
# Sentinel resolution + failover
# ---------------------------------------------------------------------------

SENTINEL_PROFILE = {
    "name": "ha",
    "topology": "sentinel",
    "username": "appuser",
    "password": "***",
    "tls": True,
    "tls_ca_certs": "/ca.pem",
    "sentinel": {
        "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379", "10.0.0.3:26379"],
        "service_name": "mymaster",
    },
}


def sentinel_manager(pool: SentinelPool, events=None):
    cfg = tp.ConnectionConfig.from_dict(SENTINEL_PROFILE)
    manager = tp.TopologyConnectionManager(cfg, sentinel_factory=pool.factory, on_event=events)
    return cfg, manager


def test_resolve_master_rotates_past_down_sentinel():
    pool = SentinelPool(master=("10.0.0.9", 6379))
    pool.down.add(("10.0.0.1", 26379))
    _, manager = sentinel_manager(pool)
    resolved = manager.resolve_master()
    assert resolved == tp.Endpoint("10.0.0.9", 6379)
    assert pool.queried[:2] == [("10.0.0.1", 26379), ("10.0.0.2", 26379)]


def test_resolve_master_all_down_raises():
    pool = SentinelPool()
    pool.down.update({("10.0.0.1", 26379), ("10.0.0.2", 26379), ("10.0.0.3", 26379)})
    _, manager = sentinel_manager(pool)
    with pytest.raises(tp.MasterResolutionError, match="no Sentinel answered"):
        manager.resolve_master()


def test_sentinel_master_for_receives_auth_and_tls():
    pool = SentinelPool()
    _, manager = sentinel_manager(pool)
    client = manager.client()
    assert client.service_name == "mymaster"
    kwargs = client.build_kwargs
    assert kwargs["username"] == "appuser"
    assert kwargs["ssl"] is True and kwargs["ssl_ca_certs"] == "/ca.pem"


def test_master_resolution_requires_sentinel_topology():
    cfg = tp.ConnectionConfig(name="x")
    manager = tp.TopologyConnectionManager(cfg, redis_client_factory=lambda **kw: FakeRawClient())
    with pytest.raises(tp.TopologyConfigError, match="sentinel"):
        manager.resolve_master()


def test_execute_with_failover_follows_new_master():
    events: list[tp.FailoverEvent] = []
    pool = SentinelPool(master=("10.0.0.9", 6379))
    _, manager = sentinel_manager(pool, events=events.append)

    calls: list[FakeMasterClient] = []

    def operation(client):
        calls.append(client)
        if len(calls) == 1:
            # promote a new master while we are still connected to the old one
            pool.master = ("10.0.0.42", 6379)
            raise ConnectionError("master fail in progress")
        return client.ping()

    assert manager.execute_with_failover(operation) is True
    assert len(calls) == 2
    assert calls[0] is not calls[1]          # old client replaced
    assert calls[0].closed is True           # and closed
    assert manager.current_master == tp.Endpoint("10.0.0.42", 6379)
    assert manager.failover_count == 1
    assert events == [tp.FailoverEvent(tp.Endpoint("10.0.0.9", 6379),
                                        tp.Endpoint("10.0.0.42", 6379),
                                        "sentinel failover")]


def test_execute_with_failover_same_master_rebuilds_socket():
    pool = SentinelPool(master=("10.0.0.9", 6379))
    _, manager = sentinel_manager(pool)

    calls: list[FakeMasterClient] = []

    def operation(client):
        calls.append(client)
        if len(calls) == 1:
            raise ConnectionError("socket reset")
        return "ok"

    assert manager.execute_with_failover(operation) == "ok"
    assert calls[0].closed is True and calls[1] is not calls[0]
    assert manager.failover_count == 0       # same endpoint => not a failover


def test_execute_with_failover_exhausts_retries_and_reraises():
    pool = SentinelPool()
    _, manager = sentinel_manager(pool)
    manager.resolve_master()  # connected fine first…
    # …then the whole quorum goes dark, so recovery is impossible.
    pool.down.update({("10.0.0.1", 26379), ("10.0.0.2", 26379), ("10.0.0.3", 26379)})

    def operation(client):
        raise ConnectionError("still down")

    with pytest.raises(ConnectionError, match="still down"):
        manager.execute_with_failover(operation, retries=1)


def test_standalone_transient_failure_retries_once():
    cfg = tp.ConnectionConfig(name="x", host="h", port=1)
    attempts = {"n": 0}

    def operation(client):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("blip")
        return 7 * 6

    manager, built = standalone_manager(cfg)
    assert manager.execute_with_failover(operation) == 42
    assert attempts["n"] == 2


def test_non_connection_error_propagates_immediately():
    cfg = tp.ConnectionConfig(name="x")
    manager, _ = standalone_manager(cfg)

    def operation(client):
        raise ValueError("logic bug")

    with pytest.raises(ValueError, match="logic bug"):
        manager.execute_with_failover(operation)


def test_handle_failure_rejects_foreign_error_type():
    cfg = tp.ConnectionConfig(name="x")
    manager, _ = standalone_manager(cfg)
    assert manager.handle_failure(ValueError("x"), error_types=(ConnectionError,)) is False


def test_sentinel_kwargs_nests_credentials_for_admin_connections():
    """Sentinel credentials must reach redis-py as nested ``sentinel_kwargs``.

    redis-py's ``Sentinel`` only forwards ``socket_*`` options from its flat
    connection kwargs to the admin connections it makes to the Sentinel nodes;
    a top-level ``password`` therefore authenticates ``master_for`` clients but
    never the Sentinel itself (live-verified on Redis 7.2/8.12 with redis-py
    8.2, card t_d1705b7f). Lock the nesting contract hermetically.
    """
    opts = tp.SentinelOptions(
        sentinels=(tp.Endpoint("127.0.0.1", 26379),),
        service_name="mymaster",
        socket_timeout=2.0,
        sentinel_username="sent-user",
        sentinel_password="***",
    )
    kwargs = tp.TopologyConnectionManager._sentinel_kwargs(opts)
    assert kwargs["socket_timeout"] == 2.0
    assert kwargs["sentinel_kwargs"] == {
        "username": "sent-user",
        "password": "***",
        "socket_timeout": 2.0,
    }

    # anonymous Sentinels: no nesting at all (no empty sentinel_kwargs dict)
    anon = tp.SentinelOptions(sentinels=(tp.Endpoint("127.0.0.1", 26379),), service_name="mymaster")
    assert tp.TopologyConnectionManager._sentinel_kwargs(anon) == {"socket_timeout": 1.0}


# ---------------------------------------------------------------------------
# Misc API surface
# ---------------------------------------------------------------------------

def test_failover_error_types_include_builtin_and_redis():
    import redis.exceptions as rexc

    types = tp.failover_error_types()
    assert ConnectionError in types and TimeoutError in types
    assert rexc.ConnectionError in types and rexc.TimeoutError in types


def test_manager_requires_connection_config():
    with pytest.raises(tp.TopologyConfigError):
        tp.TopologyConnectionManager({"name": "dict is not a config"})  # type: ignore[arg-type]


def test_public_names_importable_from_package():
    import src.connection as pkg

    for name in pkg.__all__:
        assert hasattr(pkg, name), name


# ---------------------------------------------------------------------------
# Finalise pass (t_0d9afbc9) — targeted tests for the remaining guard branches
# ---------------------------------------------------------------------------

def test_topology_kind_parse_rejects_non_string():
    with pytest.raises(tp.TopologyConfigError, match="must be a string"):
        tp.TopologyKind.parse(42)  # type: ignore[arg-type]


@pytest.mark.parametrize("port", [0, -1, 65536, "6379", True])
def test_endpoint_direct_port_validation(port):
    with pytest.raises(tp.TopologyConfigError, match="integer in 1\\.\\.65535"):
        tp.Endpoint("h", port)


def test_endpoint_sequence_forms_and_rejects():
    assert tp.Endpoint.parse(["h:7000"]) == tp.Endpoint("h", 7000)  # [host] unwraps
    with pytest.raises(tp.TopologyConfigError, match="host, port"):
        tp.Endpoint.parse(["h", 1, 2])


def test_cluster_retry_attempts_validation():
    with pytest.raises(tp.TopologyConfigError, match="retry_attempts must be >= 0"):
        tp.ClusterOptions(retry_attempts=-1)
    with pytest.raises(tp.TopologyConfigError, match="retry_attempts must be >= 0"):
        tp.ClusterOptions(retry_attempts=True)  # bools are not counts


def test_config_name_must_be_a_string():
    with pytest.raises(tp.TopologyConfigError, match="name must be a string"):
        tp.ConnectionConfig(name=123)  # type: ignore[arg-type]


def test_sentinel_endpoint_is_none_until_master_resolved():
    cfg = tp.ConnectionConfig.from_dict(
        {"name": "s", "topology": "sentinel",
         "sentinel": {"sentinels": ["10.0.0.1:26379"], "service_name": "mymaster"}})
    assert cfg.endpoint() is None


def test_from_dict_rejects_non_dict_and_accepts_nested_tls_form():
    with pytest.raises(tp.TopologyConfigError, match="profile must be a dict"):
        tp.ConnectionConfig.from_dict("localhost:6379")  # type: ignore[arg-type]
    cfg = tp.ConnectionConfig.from_dict(
        {"name": "x", "tls": {"enabled": True, "ca_certs": "/ca.pem"}})
    assert cfg.tls.enabled and cfg.tls.ca_certs == "/ca.pem"


def test_options_section_must_be_dict_and_errors_are_wrapped():
    with pytest.raises(tp.TopologyConfigError, match="'cluster' section must be a dict"):
        tp.ConnectionConfig.from_dict({"name": "c", "topology": "cluster", "cluster": "seed:7000"})
    # TopologyErrors raised by the options class propagate unwrapped…
    with pytest.raises(tp.TopologyConfigError, match="retry_attempts"):
        tp.ConnectionConfig.from_dict(
            {"name": "c", "topology": "cluster", "cluster": {"retry_attempts": -5}})
    # …everything else becomes an invalid-section error.
    with pytest.raises(tp.TopologyConfigError, match="invalid 'cluster' options"):
        tp.ConnectionConfig.from_dict(
            {"name": "c", "topology": "cluster", "cluster": {"seeds": 5}})


def test_parse_cluster_nodes_skips_line_with_unparseable_address():
    junk = "0" * 40 + " broken-host:notaport@40000 master - 0 0 0 connected"
    nodes = tp.parse_cluster_nodes(f"{junk}\n{NODES_OUTPUT}")
    assert len(nodes) == 5  # malformed address line skipped defensively


def test_default_standalone_factory_builds_lazy_redis_client():
    client = tp._default_standalone_factory(host="127.0.0.1", port=6399, decode_responses=True)
    assert type(client).__name__ == "Redis"  # no connect at build time (lazy pool)
    assert type(client).__module__.startswith("redis")
    client.close()


def test_manager_topology_kind_property():
    standalone, _ = standalone_manager(tp.ConnectionConfig(name="x"))
    assert standalone.topology_kind is tp.TopologyKind.STANDALONE
    cluster = tp.TopologyConnectionManager(
        tp.ConnectionConfig(name="c", topology=tp.TopologyKind.CLUSTER),
        cluster_client_factory=lambda **kw: FakeRawClient())
    assert cluster.topology_kind is tp.TopologyKind.CLUSTER


def test_cluster_require_full_coverage_kwarg():
    built: list[dict] = []

    def factory(startup_nodes, **kwargs):
        built.append({"startup_nodes": startup_nodes, **kwargs})
        return FakeRawClient()

    cfg = tp.ConnectionConfig(
        name="c", topology=tp.TopologyKind.CLUSTER, host="seed", port=7000,
        cluster=tp.ClusterOptions(retry_attempts=4, require_full_coverage=False))
    manager = tp.TopologyConnectionManager(cfg, cluster_client_factory=factory)
    manager.build_client()
    assert built[0]["cluster_error_retry_attempts"] == 4
    assert built[0]["require_full_coverage"] is False


def test_discover_cluster_nodes_wraps_unparsable_reply():
    cfg = tp.ConnectionConfig(name="c", topology=tp.TopologyKind.CLUSTER)
    manager = tp.TopologyConnectionManager(
        cfg, cluster_client_factory=lambda **kw: FakeRawClient(nodes_text="total garbage\n"))
    with pytest.raises(tp.ClusterDiscoveryError, match="unparsable CLUSTER NODES reply"):
        manager.discover_cluster_nodes()


def test_raw_cluster_nodes_requires_a_supported_method():
    with pytest.raises(tp.ClusterDiscoveryError, match="neither execute_command nor cluster_nodes"):
        tp.TopologyConnectionManager._raw_cluster_nodes(object())


def test_execute_with_failover_rejects_negative_retries():
    manager, _ = standalone_manager(tp.ConnectionConfig(name="x"))
    with pytest.raises(tp.TopologyConfigError, match="retries must be >= 0"):
        manager.execute_with_failover(lambda client: None, retries=-1)


# ===========================================================================
# LIVE LAYER — Docker Redis Cluster integration (card t_512c9e98)
# ===========================================================================
# The section above stays fully hermetic; everything below drives a REAL
# 6-node Redis Cluster (3 masters + 3 replicas) started from the compose
# fixture ``fixtures/redis-cluster/docker-compose.yml`` in this directory.
# The two layers are isolated: this section has its own fixtures, talks only
# to its own ephemeral stacks (project name ``topo-t512-*``), and shares no
# state with the unit tests above. Missing tooling fails LOUDLY — nothing
# here skips silently (no-skip contract from TOPOLOGY_TEST_PLAN.md).
#
# Scenario coverage (plan matrix #1-#5, #10; incl. gap #4 closed here):
#   startup        -> test_cluster_startup...      (6 members, state ok)
#   connections    -> test_manager_connection_...  (build/cache/invalidate)
#   node discovery -> test_node_discovery_...      (masters/replicas/epochs)
#   slot mapping   -> test_slot_mapping_full_...   (16384 slots, routed I/O)
#   MOVED          -> test_moved_redirect_...      (raw redirect followed)
#   ASK            -> test_ask_redirect_during_... (live slot migration)
#   node failure   -> test_reconnect_after_master_failure (SIGKILL + promote)
#   shutdown       -> test_graceful_shutdown_...   (SIGTERM, exit code 0)
# ---------------------------------------------------------------------------

import contextlib  # noqa: E402  (live-section imports stay local to keep the unit layer above uncluttered)
import itertools  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
import re  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402

_COMPOSE_FILE = Path(__file__).resolve().parent / "fixtures" / "redis-cluster" / "docker-compose.yml"
_DOCKER_WAIT_S = 60.0
_CLUSTER_SERVICES = tuple(f"node{i}" for i in range(6))
_STACK_SEQ = itertools.count()


def _docker(*args: str, timeout: float = 300.0, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"`docker {' '.join(args)}` failed (rc={proc.returncode}): {proc.stderr.strip()[:400]}"
        )
    return proc


def _require_docker() -> None:
    """Probe the Docker daemon + compose plugin; fail loudly, never skip."""
    try:
        probe = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=30
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "docker CLI not found on PATH — required by the live topology integration tests"
        ) from exc
    if probe.returncode != 0:
        raise RuntimeError(
            "Docker daemon not reachable — start Docker Desktop (or another engine) before running the "
            f"live topology integration tests. Probe said: {probe.stderr.strip()[:300]}"
        )
    comp = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, timeout=30)
    if comp.returncode != 0:
        raise RuntimeError(f"`docker compose` plugin unavailable: {comp.stderr.strip()[:300]}")
    _purge_stale_topo_stacks()


def _purge_stale_topo_stacks() -> None:
    """Remove leftover topo-* containers/networks from interrupted prior runs.

    Orphan residue exhausts the ephemeral port space and causes spurious
    ``--cluster create`` failures in subsequent test runs (observed in CI
    where prior runs are killed mid-teardown). This is a best-effort cleanup
    at fixture start; it never fails the suite.
    """
    import contextlib

    with contextlib.suppress(Exception):
        # list containers whose names start with topo- (our fixture projects)
        proc = subprocess.run(
            ["docker", "ps", "-a", "--filter", "name=topo-", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            names = proc.stdout.strip().splitlines()
            if names:
                subprocess.run(
                    ["docker", "rm", "-f", *names],
                    capture_output=True, timeout=60, check=False,
                )

    with contextlib.suppress(Exception):
        proc = subprocess.run(
            ["docker", "network", "ls", "--filter", "name=topo-", "--format", "{{.Name}}"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            names = proc.stdout.strip().splitlines()
            if names:
                subprocess.run(
                    ["docker", "network", "rm", *names],
                    capture_output=True, timeout=60, check=False,
                )


def _wait_dc(predicate, *, what: str, timeout: float = _DOCKER_WAIT_S) -> None:
    """Poll ``predicate`` with settle semantics (no fixed sleeps)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            if predicate():
                return
        time.sleep(0.25)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


def _port_free(port: int) -> bool:
    if not 1 <= port <= 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _reserve_cluster_ports() -> list[int]:
    """Six free localhost ports whose +10000 bus companions are free too."""
    chosen: list[int] = []
    for _ in range(500):
        if len(chosen) >= 6:
            break
        candidate = random.randint(20000, 45000)
        family = {candidate, candidate + 10000}
        if reserved := set(chosen) | {p + 10000 for p in chosen}:
            if reserved & family:
                continue
        if not all(_port_free(p) for p in sorted(family)):
            continue
        chosen.append(candidate)
    if len(chosen) < 6:
        raise RuntimeError(f"could not reserve 6 free cluster ports (got {chosen!r})")
    return chosen


def _raw(port: int):
    """Plain host-side redis client for observing redirects/protocol errors."""
    import redis

    return redis.Redis(host="127.0.0.1", port=port, socket_timeout=5, decode_responses=True)


class _ClusterStack:
    """One running 6-node compose cluster plus driver helpers.

    ``cli`` runs redis-cli *inside* node0's (shared) network namespace so it
    reaches all six data ports over 127.0.0.1 regardless of host port maps.
    """

    def __init__(self, project: str, ports: list[int], env: dict[str, str]) -> None:
        self.project = project
        self.ports = ports  # index i == node<i>'s published data port
        self.service_for_port = {port: f"node{i}" for i, port in enumerate(ports)}
        self.env = env  # compose must always resolve with the same port set
        self._ids: dict[str, str] = {}

    def compose(self, *args: str, timeout: float = 300.0) -> subprocess.CompletedProcess:
        """docker compose against this stack's project, always with its env."""
        return subprocess.run(
            ["docker", "compose", "-p", self.project, "-f", str(_COMPOSE_FILE), *args],
            capture_output=True, text=True, timeout=timeout, check=False, env=self.env,
        )

    def container_id(self, service: str) -> str:
        if service not in self._ids:
            # -a so ids remain resolvable after stop/kill (shutdown test)
            self._ids[service] = self.compose("ps", "-a", "-q", service).stdout.strip()
        return self._ids[service]

    def cli(self, port: int, *args: object, check: bool = True) -> str:
        argv = ["exec", self.container_id("node0"), "redis-cli", "-p", str(port)]
        argv += [str(a) for a in args]
        return _docker(*argv, check=check).stdout.strip()

    # -- readiness -----------------------------------------------------------

    def wait_sockets(self) -> None:
        def open_all() -> bool:
            for port in self.ports:
                with contextlib.suppress(Exception):
                    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                        continue
                return False
            return True

        _wait_dc(open_all, what="all six data ports accepting connections")

    def state(self, port: int) -> str:
        info = self.cli(port, "CLUSTER", "INFO", check=False)
        match = re.search(r"cluster_state:(\S+)", info)
        return match.group(1) if match else "?"

    def wait_state_ok(self) -> None:
        # every node must see the full map before tests start, otherwise a
        # lagging master answers CLUSTERDOWN for perfectly placed keys
        _wait_dc(
            lambda: all(self.state(p) == "ok" for p in self.ports),
            what="cluster_state:ok on every node",
        )

    def nodes_text(self, port: int | None = None) -> str:
        return self.cli(port or self.ports[0], "CLUSTER", "NODES")

    def masters(self) -> list[tp.ClusterNode]:
        return list(tp.ClusterTopology.from_nodes_output(self.nodes_text()).masters)

    def teardown(self) -> None:
        self._ids.clear()
        proc = self.compose("down", "-v", "--remove-orphans", timeout=180)
        if proc.returncode != 0:
            raise RuntimeError(f"compose teardown failed for {self.project}: {proc.stderr.strip()[:300]}")


def _bring_up_cluster() -> _ClusterStack:
    project = f"topo-t512-{os.getpid()}-{next(_STACK_SEQ)}"
    ports = _reserve_cluster_ports()
    env = dict(os.environ)
    for i, port in enumerate(ports):
        env[f"NODE{i}_PORT"] = str(port)
        env[f"NODE{i}_BUS_PORT"] = str(port + 10000)
    stack = _ClusterStack(project, ports, env)
    up = stack.compose("up", "-d")
    if up.returncode != 0:
        stack.teardown()
        raise RuntimeError(f"cluster up failed (rc={up.returncode}): {(up.stderr or up.stdout)[-500:]}")
    try:
        stack.wait_sockets()
        services = stack.compose("config", "--services").stdout.split()
        assert sorted(services) == sorted(_CLUSTER_SERVICES), f"fixture must define 6 nodes: {services}"
        endpoints = [f"127.0.0.1:{p}" for p in ports]
        out = stack.cli(
            ports[0], "--cluster", "create", *endpoints, "--cluster-replicas", "1", "--cluster-yes"
        )
        assert "All 16384 slots covered" in out, f"--cluster create failed: {out[-400:]}"
        stack.wait_state_ok()
    except BaseException:
        with contextlib.suppress(Exception):
            stack.teardown()
        raise
    return stack


@pytest.fixture(scope="session")
def docker_cluster():
    """Session-wide live cluster for the non-destructive scenarios."""
    _require_docker()
    stack = _bring_up_cluster()
    yield stack
    stack.teardown()


@pytest.fixture()
def fresh_cluster():
    """Factory fixture: disposable clusters torn down when the test ends."""
    _require_docker()
    made: list[_ClusterStack] = []

    def factory() -> _ClusterStack:
        stack = _bring_up_cluster()
        made.append(stack)
        return stack

    yield factory
    for stack in made:
        stack.teardown()


def _cluster_manager(stack: _ClusterStack, **cluster_kwargs) -> tp.TopologyConnectionManager:
    config = tp.ConnectionConfig(
        name="t512-live-cluster",
        topology=tp.TopologyKind.CLUSTER,
        host="127.0.0.1",
        port=stack.ports[0],
        cluster=tp.ClusterOptions(
            seeds=tuple(tp.Endpoint("127.0.0.1", p) for p in stack.ports), **cluster_kwargs
        ),
    )
    return tp.TopologyConnectionManager(config)


def _master_ports(stack: _ClusterStack) -> list[int]:
    return [node.port for node in stack.masters()]


def _owner_port_of(key: str, masters: list[int]) -> int:
    """The single master that serves ``key`` without a redirect.

    redis-py strips the MOVED/ASK prefix into dedicated exception types, so
    owner detection keys on ``MovedError`` vs a plain successful reply.
    """
    import redis as redis_lib

    for port in masters:
        try:
            _raw(port).get(key)
            return port
        except redis_lib.exceptions.MovedError:
            continue
    raise AssertionError(f"no master serves {key!r}")


@pytest.mark.docker  # t_8779627f: needs a Linux-container daemon (redis images have no windows variant); runs on the ubuntu lanes, mac/win legs exclude via -m "not docker"
class TestDockerRedisClusterIntegration:
    """Live cluster scenarios against the Docker compose fixture."""

    # -- 1. startup -----------------------------------------------------------

    def test_cluster_startup_reaches_healthy_six_member_state(self, docker_cluster):
        stack = docker_cluster
        for port in stack.ports:
            assert stack.cli(port, "PING") == "PONG", f"node on {port} must answer PING"
        info = stack.cli(stack.ports[0], "CLUSTER", "INFO")
        assert "cluster_state:ok" in info, "state must be ok once --cluster create returned"
        cfg = stack.cli(stack.ports[0], "CONFIG", "GET", "cluster-enabled")
        assert cfg.split()[-1] == "yes", f"fixture nodes must run with cluster-enabled yes: {cfg!r}"
        assert "cluster_known_nodes:6" in info, "compose fixture must form a 6-node cluster"
        assert stack.masters().__len__() == 3, "3 masters after --cluster create --cluster-replicas 1"

    # -- 2. connection handling -------------------------------------------------

    def test_manager_connection_roundtrip_cache_and_close(self, docker_cluster):
        manager = _cluster_manager(docker_cluster)
        try:
            client = manager.client()
            assert client is manager.client(), "client must be cached between calls"
            key = f"t512-rt-{uuid.uuid4().hex[:8]}"
            assert client.set(key, "hello") is True
            assert client.get(key) == "hello"
            manager.invalidate()
            assert manager.client() is not client, "invalidate must drop the cached client"
            assert manager.client().get(key) == "hello", "fresh client sees the same cluster data"
        finally:
            manager.close()
            manager.close()  # idempotent

    # -- 3. node discovery --------------------------------------------------------

    def test_node_discovery_reports_masters_replicas_and_slots(self, docker_cluster):
        stack = docker_cluster
        manager = _cluster_manager(stack)
        try:
            nodes = manager.discover_cluster_nodes()
            assert len(nodes) == 6
            masters = [n for n in nodes if n.role == "master"]
            replicas = [n for n in nodes if n.role == "replica"]
            assert (len(masters), len(replicas)) == (3, 3)
            master_ids = {n.node_id for n in masters}
            for replica in replicas:
                assert replica.master_id in master_ids, f"{replica.node_id} attached to a known master"
            assert all(n.slots for n in masters), "every master owns slot ranges"
            assert all(n.connected and not n.failed for n in nodes)
            refreshed = manager.discover_cluster_nodes(refresh=True)
            assert {n.node_id for n in refreshed} == master_ids | {r.node_id for r in replicas}
        finally:
            manager.close()

    # -- 4. slot mapping ------------------------------------------------------------

    def test_slot_mapping_full_disjoint_coverage_and_routed_io(self, docker_cluster):
        stack = docker_cluster
        topology = tp.ClusterTopology.from_nodes_output(stack.nodes_text())
        ranges: list[tuple[int, int]] = []
        for master in topology.masters:
            for slot in master.slots:
                low, _, high = slot.partition("-")
                ranges.append((int(low), int(high or low)))
        ranges.sort()
        assert ranges[0][0] == 0 and ranges[-1][1] == 16383, f"slots must span 0..16383: {ranges}"
        for (a_lo, a_hi), (b_lo, _) in zip(ranges, ranges[1:]):
            assert b_lo == a_hi + 1, f"slot ranges must tile without gaps/overlap: {ranges}"
        # routed writes/reads across multiple slots through the manager client
        client = _cluster_manager(stack).client()
        try:
            keys = {f"t512-slot-{i}-{uuid.uuid4().hex[:6]}": str(i) for i in range(30)}
            for key, value in keys.items():
                assert client.set(key, value) is True
            assert {k: client.get(k) for k in keys} == keys
        finally:
            client.close()

    # -- 5. MOVED redirect ------------------------------------------------------------

    def test_moved_redirect_is_observed_and_transparently_followed(self, docker_cluster):
        import redis as redis_lib

        stack = docker_cluster
        masters = _master_ports(stack)
        manager = _cluster_manager(stack)
        key = f"t512-moved-{uuid.uuid4().hex[:8]}"
        try:
            client = manager.client()
            assert client.set(key, "redirected") is True
            owner_port = _owner_port_of(key, masters)
            wrong_port = next(p for p in masters if p != owner_port)
            # a raw client aimed at the wrong node sees the protocol redirect...
            with pytest.raises(redis_lib.exceptions.MovedError) as excinfo:
                _raw(wrong_port).get(key)
            moved = excinfo.value
            assert 0 <= moved.slot_id <= 16383, "MOVED must name a valid slot"
            assert moved.host == "127.0.0.1", f"redirects must be host-reachable: {moved!r}"
            assert moved.port == owner_port, "MOVED must name the owning node"
            # ...while the manager's redis-py cluster client follows it transparently
            assert client.get(key) == "redirected"
        finally:
            with contextlib.suppress(Exception):
                _raw(owner_port).delete(key)
            manager.close()

    # -- 6. ASK redirect (live slot migration; plan gap #4) -----------------------------

    def test_ask_redirect_during_live_slot_migration(self, docker_cluster):
        import redis as redis_lib

        stack = docker_cluster
        masters = _master_ports(stack)
        assert len(masters) >= 2, "ASK test needs two masters"
        node_id = {n.port: n.node_id for n in tp.ClusterTopology.from_nodes_output(stack.nodes_text()).masters}
        key = f"t512-ask-{uuid.uuid4().hex[:8]}"
        manager = _cluster_manager(stack)
        client = manager.client()
        src_port = target_port = None
        slot: int | None = None
        try:
            assert client.set(key, "migrating") is True
            src_port = _owner_port_of(key, masters)
            target_port = next(p for p in masters if p != src_port)
            # parse the exact slot for this key from a MOVED reply on the target
            with pytest.raises(redis_lib.exceptions.MovedError) as moved:
                _raw(target_port).get(key)
            slot = int(moved.value.slot_id)

            src_client, target_client = _raw(src_port), _raw(target_port)
            # open a migration window src -> target and move exactly our key
            src_client.execute_command("CLUSTER", "SETSLOT", str(slot), "MIGRATING", node_id[target_port])
            target_client.execute_command("CLUSTER", "SETSLOT", str(slot), "IMPORTING", node_id[src_port])
            src_client.execute_command(
                "MIGRATE", "127.0.0.1", str(target_port), "", "0", "5000", "KEYS", key
            )

            # the source now answers ASK for the migrated key...
            with pytest.raises(redis_lib.exceptions.AskError) as excinfo:
                src_client.get(key)
            ask = excinfo.value
            assert ask.slot_id == slot, "ASK must name the migrating slot"
            assert ask.host == "127.0.0.1" and ask.port == target_port, (
                f"expected ASK pointing at the importing node {target_port}, got {ask!r}"
            )

            # ...and the manager's redis-py cluster client follows it transparently
            assert client.get(key) == "migrating", "ASK redirect must be retried on the target"
        finally:
            # close the migration window and hand the slot back to its
            # original owner so later tests see the pristine full-coverage ring
            if slot is not None and src_port in node_id:
                for port in stack.ports:
                    with contextlib.suppress(Exception):
                        _raw(port).execute_command(
                            "CLUSTER", "SETSLOT", str(slot), "NODE", node_id[src_port]
                        )
            with contextlib.suppress(Exception):
                _raw(target_port or src_port or stack.ports[0]).delete(key)
            manager.close()
        assert stack.state(stack.ports[0]) == "ok"
        restored = tp.ClusterTopology.from_nodes_output(stack.nodes_text())
        assert len(restored.masters) == 3

    # -- 7. reconnect after node failure ----------------------------------------------

    def test_reconnect_after_master_failure_and_promotion(self, fresh_cluster):
        stack = fresh_cluster()
        manager = _cluster_manager(stack)
        try:
            client = manager.client()
            # never kill node0 — it owns the shared network namespace
            killable = [m for m in _master_ports(stack) if stack.service_for_port[m] != "node0"]
            victim_master = killable[0]
            key = f"t512-fail-{uuid.uuid4().hex[:8]}"
            # write until the key lands on the victim master we intend to kill
            for _ in range(100):
                client.set(key, "survives")
                if _owner_port_of(key, _master_ports(stack)) == victim_master:
                    break
                key = f"t512-fail-{uuid.uuid4().hex[:8]}"
            else:  # pragma: no cover - 100 tries against a third of the keyspace
                raise AssertionError("could not place a key on the victim master")
            assert client.get(key) == "survives"

            # raw CLUSTER NODES view — immune to manager-side caching, and
            # honest about fail flags that a masters-only helper may hide
            def nodes() -> list[dict]:
                text = stack.nodes_text()
                rows = []
                for line in text.splitlines():
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    rows.append(
                        {
                            "id": parts[0],
                            "port": int(re.search(r":(\d+)@", parts[1]).group(1)),
                            "flags": parts[2],
                            "master_id": parts[3] if len(parts) > 3 else "-",
                            "slots": [p for p in parts[8:] if not p.startswith("[")],
                        }
                    )
                return rows

            pre = nodes()
            victim_id = next(n["id"] for n in pre if n["port"] == victim_master)
            replica_ids = {n["id"] for n in pre if n["master_id"] == victim_id}
            replica_ports = {n["port"] for n in pre if n["master_id"] == victim_id}
            assert replica_ids, "fixture must give the victim master a replica"

            # Redis replicates asynchronously: without this gate the key can
            # still live only in the master's backlog when SIGKILL lands and
            # the promoted replica legitimately answers None (measured ~1 s
            # write→kill windows lost writes). Wait until the replica reports
            # having consumed every byte the master had at placement time.
            def replicas_caught_up() -> bool:
                need = int(str(_raw(victim_master).info("replication")["master_repl_offset"]))
                for rp in replica_ports:
                    info = _raw(rp).info("replication")
                    if str(info.get("master_link_status")) != "up":
                        return False
                    if int(str(info["slave_repl_offset"])) < need:
                        return False
                return True

            _wait_dc(replicas_caught_up, what="victim replica to catch up before SIGKILL", timeout=30)
            _docker("kill", stack.container_id(stack.service_for_port[victim_master]), timeout=60)

            # Docker Desktop's port proxy keeps published ports connectable after
            # kill, so watch protocol-level convergence instead of TCP: the
            # victim gains the fail flag and its replica serves slots as master.
            def promoted() -> bool:
                with contextlib.suppress(Exception):
                    now = nodes()
                    victim_now = next((n for n in now if n["id"] == victim_id), None)
                    if victim_now is not None and "fail" not in victim_now["flags"]:
                        return False
                    return any(
                        n["id"] in replica_ids and "master" in n["flags"] and n["slots"]
                        for n in now
                    )
                return False

            _wait_dc(promoted, what="replica promotion after SIGKILL of the master", timeout=90)

            # the SAME manager reconnects through execute_with_failover while
            # topology is stale — retries rebuild the client and redis-py
            # rediscovers slots until the promoted replica answers
            def read(c):
                return c.get(key)

            _wait_dc(
                lambda: manager.execute_with_failover(read, retries=2) == "survives",
                what="recovered read of the key that lived on the killed master",
                timeout=90,
            )
            after = nodes()
            serving = {
                n["port"] for n in after if "master" in n["flags"] and "fail" not in n["flags"] and n["slots"]
            }
            assert victim_master not in serving, "killed master is out of the serving master set"
            assert len(serving) == 3, f"exactly one replica promoted, masters now: {sorted(serving)}"
            # writes work again through the reconnected client
            assert manager.execute_with_failover(lambda c: c.set(key + ":w", "1"), retries=2)
        finally:
            manager.close()

    # -- 8. graceful shutdown -------------------------------------------------------------

    def test_graceful_shutdown_stops_all_nodes_cleanly(self, fresh_cluster):
        import redis as redis_lib

        stack = fresh_cluster()
        manager = _cluster_manager(stack)
        client = manager.client()
        assert client.set(f"t512-shut-{uuid.uuid4().hex[:6]}", "bye") is True

        # SIGTERM every node (joiners first, namespace owner last): redis must
        # shut down cleanly with exit code 0.
        for service in [s for s in _CLUSTER_SERVICES if s != "node0"] + ["node0"]:
            container = stack.container_id(service)
            _docker("stop", "-t", "15", container, timeout=90)

        for service in _CLUSTER_SERVICES:
            state = _docker(
                "inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", stack.container_id(service)
            ).stdout.strip()
            status, _, code = state.partition(" ")
            assert status == "exited" and code == "0", f"{service} exited uncleanly: {state!r}"

        # the cached client is now dead; close() must not raise, twice
        manager.close()
        manager.close()
        with pytest.raises(redis_lib.exceptions.ConnectionError):
            _raw(stack.ports[0]).ping()


# ---------------------------------------------------------------------------
# LIVE Docker Sentinel layer (card t_d1705b7f)
#
# One-master + two-replica + three-Sentinel authenticated stacks from
# ``fixtures/redis-sentinel/docker-compose.yml`` (shared network namespace,
# probed-free ports per stack, ephemeral passwords). Scenario mapping:
#
#   master discovery   -> test_sentinel_master_discovery_rotates_and_auths
#   replica selection  -> test_replicas_registered_and_data_replicates
#   failover           -> test_auto_failover_promotes_replica (SIGKILL, quorum)
#   reconnect          -> same test: manager re-resolves + stale-master rejoin
#   auth               -> test_sentinel_wrong_passwords_surfaced
#   timeouts/errors    -> test_unreachable_and_silent_sentinels_time_out
#   shutdown           -> test_graceful_sentinel_shutdown
#
# The stack is shared at session scope for the non-destructive scenarios;
# failover/shutdown tests bring up their own stack. Nothing skips: a missing
# Docker daemon fails via _require_docker() (no-skip contract from
# TOPOLOGY_TEST_PLAN.md).
# ---------------------------------------------------------------------------

_SENTINEL_COMPOSE_FILE = Path(__file__).resolve().parent / "fixtures" / "redis-sentinel" / "docker-compose.yml"
_SENTINEL_REDIS_SERVICES = ("master", "replica-a", "replica-b", "sentinel1", "sentinel2", "sentinel3")


def _reserve_sentinel_ports() -> tuple[list[int], list[int]]:
    """(data ports, sentinel ports) free on localhost.

    Sentinel ports stay <= 15000 so the auto-computed bus port
    (port + 50000) never exceeds 65535 inside the shared namespace.
    """
    data: list[int] = []
    sents: list[int] = []
    for _ in range(1000):
        if len(data) < 3:
            candidate = random.randint(20000, 45000)
            if candidate not in data and _port_free(candidate):
                data.append(candidate)
        elif len(sents) < 3:
            candidate = random.randint(11000, 15000)
            if candidate not in sents and _port_free(candidate):
                sents.append(candidate)
        else:
            break
    if len(data) < 3 or len(sents) < 3:
        raise RuntimeError(f"could not reserve Sentinel-stack ports (data={data}, sentinels={sents})")
    return data, sents


class _SentinelStack:
    """One running 1M/2R/3S stack plus driver helpers.

    All containers share the ``net`` container's network namespace and every
    port is published from it, so both pytest (host) and ``redis-cli`` run
    inside the namespace address nodes as 127.0.0.1:<same port>. The ``net``
    container owns ``redis-cli`` and is never killed.
    """

    def __init__(
        self, project: str, ports: list[int], sent_ports: list[int],
        env: dict[str, str], redis_password: str, sentinel_password: str,
    ) -> None:
        self.project = project
        self.ports = ports            # [master, replica-a, replica-b]
        self.sent_ports = sent_ports  # [sentinel1..3]
        self.env = env                # compose must always resolve the same env
        self.redis_password = redis_password
        self.sentinel_password = sentinel_password
        self._ids: dict[str, str] = {}

    def compose(self, *args: str, timeout: float = 300.0) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "compose", "-p", self.project, "-f", str(_SENTINEL_COMPOSE_FILE), *args],
            capture_output=True, text=True, timeout=timeout, check=False, env=self.env,
        )

    def container_id(self, service: str) -> str:
        if service not in self._ids:
            # -a so ids remain resolvable after stop/kill (failover/shutdown tests)
            proc = self.compose("ps", "-a", "-q", service)
            cid = proc.stdout.strip()
            if proc.returncode != 0 or not cid:
                raise RuntimeError(f"no container id for {service}: {proc.stderr.strip()[:200]}")
            self._ids[service] = cid
        return self._ids[service]

    def cli(self, port: int, *args: object, kind: str = "data", check: bool = True) -> str:
        """redis-cli inside the net container against 127.0.0.1:<port>.

        ``kind`` selects REDISCLI_AUTH (data node vs Sentinel password); use
        kind="none" for anonymous probes of the auth wall itself. Auth travels
        via --env-file so passwords never appear in any process listing.
        """
        import tempfile

        pw = {"data": self.redis_password, "sentinel": self.sentinel_password}.get(kind)
        argv = ["exec"]
        auth_file = None
        if pw is not None:
            fd, auth_file = tempfile.mkstemp(prefix="rediscli-auth-")
            with os.fdopen(fd, "w") as fh:
                fh.write(f"REDISCLI_AUTH={pw}\n")
            argv += ["--env-file", auth_file]
        argv += [self.container_id("net"), "redis-cli", "-p", str(port)] + [str(a) for a in args]
        try:
            proc = _docker(*argv, check=check)
        finally:
            if auth_file is not None:
                with contextlib.suppress(OSError):
                    os.unlink(auth_file)
        return proc.stdout.strip()

    # -- readiness -----------------------------------------------------------

    def wait_sockets(self) -> None:
        def open_all() -> bool:
            for port in self.ports + self.sent_ports:
                with contextlib.suppress(Exception):
                    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                        continue
                return False
            return True

        _wait_dc(open_all, what="all six stack ports accepting connections")

    def reported_master(self, which_sentinel: int = 0) -> tuple[str, int] | None:
        out = self.cli(self.sent_ports[which_sentinel], "SENTINEL", "get-master-addr-by-name",
                       "mymaster", kind="sentinel", check=False)
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if len(lines) >= 2 and lines[-1].isdigit():
            return lines[0], int(lines[-1])
        return None

    def replica_ports(self, which_sentinel: int = 0) -> set[int]:
        out = self.cli(self.sent_ports[which_sentinel], "SENTINEL", "replicas", "mymaster",
                       kind="sentinel", check=False)
        lines = out.splitlines()
        ports: set[int] = set()
        for i, line in enumerate(lines):
            if line.strip() == "port" and i + 1 < len(lines):
                with contextlib.suppress(ValueError):
                    p = int(lines[i + 1].strip())
                    if 1 <= p <= 65535:
                        ports.add(p)
        return ports

    def wait_topology_elected(self, timeout: float = _DOCKER_WAIT_S) -> tuple[str, int]:
        """Wait until the quorum reports a master and both replicas."""
        holder: list[tuple[str, int]] = []

        def ready() -> bool:
            for i in range(3):
                reported = self.reported_master(i)
                if reported is None:
                    continue
                holder[:] = [reported]
                # every healthy Sentinel must know the master and both replicas
                if len(self.replica_ports(i)) == 2 and reported[1] in self.ports:
                    return True
            return False

        _wait_dc(ready, what="Sentinel quorum to elect master and register both replicas", timeout=timeout)
        return holder[0]

    def wait_replicas_caught_up(self, timeout: float = 30.0) -> None:
        """Block until both replicas report master_link_status up."""
        def synced() -> bool:
            for port in self.ports[1:]:
                info = self.cli(port, "INFO", "replication", check=False)
                if "master_link_status:up" not in info:
                    return False
            return True

        _wait_dc(synced, what="both replicas to be fully synced with the master", timeout=timeout)

    # -- chaos ---------------------------------------------------------------

    def kill(self, service: str) -> None:
        self._ids.pop(service, None)
        _docker("kill", self.container_id(service))

    def start(self, service: str) -> None:
        self._ids.pop(service, None)
        _docker("start", self.container_id(service))

    def logs_tail(self, service: str, chars: int = 800) -> str:
        proc = self.compose("logs", "--no-log-prefix", service)
        return (proc.stdout + proc.stderr)[-chars:]

    def teardown(self) -> None:
        proc = self.compose("down", "-v", "--remove-orphans")
        if proc.returncode != 0:
            raise RuntimeError(
                f"compose teardown failed for {self.project}: {(proc.stderr or proc.stdout)[:300]}"
            )


def _bring_up_sentinel_stack() -> _SentinelStack:
    project = f"topo-sent-{os.getpid()}-{next(_STACK_SEQ)}"
    ports, sent_ports = _reserve_sentinel_ports()
    redis_password = uuid.uuid4().hex
    sentinel_password = uuid.uuid4().hex
    env = dict(os.environ)
    env.update(
        MASTER_PORT=str(ports[0]),
        REPLICA_A_PORT=str(ports[1]),
        REPLICA_B_PORT=str(ports[2]),
        SENT1_PORT=str(sent_ports[0]),
        SENT2_PORT=str(sent_ports[1]),
        SENT3_PORT=str(sent_ports[2]),
        REDIS_PASSWORD=redis_password,
        SENTINEL_PASSWORD=sentinel_password,
        DOWN_AFTER_MS="1500",
        FAILOVER_TIMEOUT_MS="8000",
    )
    stack = _SentinelStack(project, ports, sent_ports, env, redis_password, sentinel_password)
    up = stack.compose("up", "-d")
    if up.returncode != 0:
        stack.teardown()
        raise RuntimeError(f"sentinel stack up failed (rc={up.returncode}): {(up.stderr or up.stdout)[-500:]}")
    try:
        stack.wait_sockets()
        services = stack.compose("config", "--services").stdout.split()
        assert sorted(services) == sorted(_SENTINEL_REDIS_SERVICES + ("net",)), \
            f"fixture must define master+2 replicas+3 sentinels+net: {services}"
        elected_host, elected_port = stack.wait_topology_elected()
        assert elected_port == ports[0], (
            f"initial master should be {ports[0]}, quorum says {elected_port}; "
            f"sentinel1 logs:\n{stack.logs_tail('sentinel1')}"
        )
    except BaseException:
        with contextlib.suppress(Exception):
            stack.teardown()
        raise
    return stack


@pytest.fixture(scope="session")
def docker_sentinel():
    """Session-wide live Sentinel stack for the non-destructive scenarios."""
    _require_docker()
    stack = _bring_up_sentinel_stack()
    yield stack
    stack.teardown()


@pytest.fixture()
def fresh_sentinel_stack():
    """Factory fixture: disposable stacks torn down when the test ends."""
    _require_docker()
    made: list[_SentinelStack] = []

    def factory() -> _SentinelStack:
        stack = _bring_up_sentinel_stack()
        made.append(stack)
        return stack

    yield factory
    for stack in made:
        stack.teardown()


def _sentinel_client(port: int, password: str):
    """Host-side data client (raw redis-py) against a stack node."""
    import redis

    return redis.Redis(host="127.0.0.1", port=port, password=password,
                       socket_timeout=5, decode_responses=True)


def _sentinel_manager(stack: _SentinelStack, *, events: list | None = None,
                      sentinels: tuple[tp.Endpoint, ...] | None = None,
                      sentinel_password: str | None = None,
                      password: str | None = None,
                      socket_timeout: float | None = 5.0) -> tp.TopologyConnectionManager:
    """Product manager aimed at the stack (real redis-py Sentinel under the hood)."""
    config = tp.ConnectionConfig(
        name="t-sent-live",
        topology=tp.TopologyKind.SENTINEL,
        host="127.0.0.1",
        port=stack.ports[0],
        password=stack.redis_password if password is None else password,
        socket_timeout=socket_timeout,
        socket_connect_timeout=socket_timeout,
        sentinel=tp.SentinelOptions(
            sentinels=sentinels if sentinels is not None
            else tuple(tp.Endpoint("127.0.0.1", p) for p in stack.sent_ports),
            service_name="mymaster",
            socket_timeout=socket_timeout,
            sentinel_password=stack.sentinel_password if sentinel_password is None else sentinel_password,
        ),
    )
    return tp.TopologyConnectionManager(config, on_event=events.append if events is not None else None)


@pytest.mark.docker  # t_8779627f: needs a Linux-container daemon (redis images have no windows variant); runs on the ubuntu lanes, mac/win legs exclude via -m "not docker"
class TestLiveDockerSentinel:
    """Plan scenarios #6/#7/#8 against a live authenticated Sentinel stack."""

    # -- master discovery ------------------------------------------------------

    def test_sentinel_master_discovery_rotates_and_auths(self, docker_sentinel):
        stack = docker_sentinel
        manager = _sentinel_manager(stack)
        resolved = manager.resolve_master()
        assert (resolved.host, resolved.port) == ("127.0.0.1", stack.ports[0])
        assert manager.current_master == resolved

        # rotation: dead endpoints in front must be skipped, not fatal
        dead_sockets = [socket.socket() for _ in range(2)]
        dead_ports = []
        for s in dead_sockets:
            s.bind(("127.0.0.1", 0))
            dead_ports.append(s.getsockname()[1])
            s.close()
        rotated = _sentinel_manager(stack, sentinels=tuple(
            [tp.Endpoint("127.0.0.1", p) for p in dead_ports]
            + [tp.Endpoint("127.0.0.1", p) for p in stack.sent_ports]))
        assert rotated.resolve_master().port == stack.ports[0]

        # the quorum sees the master it reports and both replicas
        assert stack.replica_ports() == set(stack.ports[1:])

        # and a client built through the manager actually reaches the master
        client = manager.build_client()
        assert client.ping() is True
        probe = f"t-sent-{uuid.uuid4().hex[:8]}"
        client.set(probe, "discovered")
        assert client.get(probe) == "discovered"
        manager.close()

    # -- replica selection -----------------------------------------------------

    def test_replicas_registered_and_data_replicates(self, docker_sentinel):
        stack = docker_sentinel
        stack.wait_replicas_caught_up()
        manager = _sentinel_manager(stack)
        probe = f"t-sent-{uuid.uuid4().hex[:8]}"

        written = manager.execute_with_failover(lambda c: c.set(probe, "replicated"))
        assert written is True

        # the product writes via the master only; Sentinel routes readers to
        # replicas, so verify both replicas accept authenticated reads and
        # converge on the value (Sentinel-side replica selection inputs).
        for port in stack.ports[1:]:
            replica = _sentinel_client(port, stack.redis_password)

            def serving(p=port, r=replica):
                try:
                    return r.get(probe) == "replicated"
                except Exception:
                    return False

            _wait_dc(serving, what=f"replica {port} to serve the replicated value", timeout=30)

        # a replica really is read-only (the master/replica roles are live truth)
        with pytest.raises(Exception) as excinfo:
            _sentinel_client(stack.ports[1], stack.redis_password).set(probe, "nope")
        assert "READONLY" in str(excinfo.value) or "replica" in str(excinfo.value).lower()
        manager.close()

    # -- auth --------------------------------------------------------------------

    def test_sentinel_wrong_passwords_surfaced(self, docker_sentinel):
        import redis as redis_lib

        stack = docker_sentinel

        # wrong Sentinel password: no Sentinel can answer -> MasterResolutionError
        bad_sent = _sentinel_manager(stack, sentinel_password="***" + uuid.uuid4().hex)
        with pytest.raises(tp.MasterResolutionError, match="no Sentinel answered"):
            bad_sent.resolve_master()

        # right Sentinel, wrong data-node password: surfaces as an auth error
        bad_data = _sentinel_manager(stack, password="***" + uuid.uuid4().hex)
        with pytest.raises(redis_lib.exceptions.AuthenticationError):
            bad_data.execute_with_failover(lambda c: c.ping(), retries=0)

        # anonymous access is refused by the auth wall itself (NOAUTH on both
        # planes), proving the stack enforces auth end to end
        anon_master = stack.cli(stack.ports[0], "PING", kind="none", check=False)
        assert "NOAUTH" in anon_master
        anon_sent = stack.cli(stack.sent_ports[0], "PING", kind="none", check=False)
        assert "NOAUTH" in anon_sent

    # -- timeouts / error surfacing -------------------------------------------------

    def test_unreachable_and_silent_sentinels_time_out(self):
        """Dead + black-holed Sentinels fail fast with MasterResolutionError.

        No live stack needed: one endpoint accepts-but-never-replies (connect
        succeeds, reads hit socket_timeout), the other refuses outright. Covers
        the timeout wiring and aggregated error surfacing on the Sentinel path.
        """
        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        silent_port = silent.getsockname()[1]

        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        dead_port = dead.getsockname()[1]
        dead.close()  # nothing listening -> connection refused

        config = tp.ConnectionConfig(
            name="t-sent-timeout",
            topology=tp.TopologyKind.SENTINEL,
            host="127.0.0.1",
            port=6379,
            sentinel=tp.SentinelOptions(
                sentinels=(tp.Endpoint("127.0.0.1", dead_port), tp.Endpoint("127.0.0.1", silent_port)),
                service_name="mymaster",
                socket_timeout=0.4,
            ),
        )
        manager = tp.TopologyConnectionManager(config)
        started = time.monotonic()
        try:
            with pytest.raises(tp.MasterResolutionError, match="no Sentinel answered") as excinfo:
                manager.resolve_master()
        finally:
            silent.close()
        elapsed = time.monotonic() - started
        assert elapsed < 20, f"Sentinel probing ignored socket_timeout (took {elapsed:.1f}s)"
        text = str(excinfo.value)
        assert str(dead_port) in text and str(silent_port) in text

    # -- failover ------------------------------------------------------------

    def test_auto_failover_promotes_replica(self, fresh_sentinel_stack):
        stack = fresh_sentinel_stack()
        events: list[tp.FailoverEvent] = []
        manager = _sentinel_manager(stack, events=events)
        old_master_port = stack.ports[0]

        probe = f"t-sent-{uuid.uuid4().hex[:8]}"
        stack.wait_replicas_caught_up()
        assert manager.execute_with_failover(lambda c: c.set(probe, "survivor")) is True
        # make sure the value reached every replica *before* chaos (no data race)
        for port in stack.ports[1:]:
            _wait_dc(lambda p=port: _sentinel_client(p, stack.redis_password).get(probe) == "survivor",
                     what=f"replica {port} to acknowledge the probe value", timeout=30)

        # SIGKILL the master container; the shared 'net' namespace survives
        manager.resolve_master()  # pins current_master == old
        assert manager.current_master.port == old_master_port
        stack.kill("master")

        def elected(candidate: list[tuple[str, int]]) -> bool:
            for i in range(3):
                reported = stack.reported_master(i)
                if reported is not None and reported[1] != old_master_port and reported[1] in stack.ports:
                    candidate[:] = [reported]
                    return True
            return False

        holder: list[tuple[str, int]] = []
        _wait_dc(lambda: elected(holder), what="Sentinel quorum to promote a replica", timeout=90)
        new_host, new_master_port = holder[0]
        assert new_master_port in stack.ports[1:]

        # the promoted node accepts writes carrying the replicated value
        promoted = _sentinel_client(new_master_port, stack.redis_password)

        def writable() -> bool:
            try:
                return promoted.get(probe) == "survivor" and promoted.set(probe + "-2", "post") is True
            except Exception:
                return False

        _wait_dc(writable, what=f"promoted master {new_master_port} to accept writes", timeout=30)

        # let the quorum fully agree on the promotion (all three Sentinels
        # report it) so handle_failure tests recovery, not gossip lag
        def all_agree() -> bool:
            return all(stack.reported_master(i) == (new_host, new_master_port) for i in range(3))

        _wait_dc(all_agree, what="all three Sentinels to agree on the promoted master", timeout=60)

        # the manager's own failover machinery reacts to a stale connection:
        # handle_failure re-resolves through the quorum, reports the move and
        # rebuilds the client (FailoverEvent with previous == old master).
        # Mid-settle, one discovery sweep can transiently fail every Sentinel;
        # keep calling exactly as execute_with_failover would on later errors.
        deadline = time.monotonic() + 20
        recovered = manager.handle_failure(ConnectionError("simulated stale connection"))
        while not recovered and time.monotonic() < deadline:
            time.sleep(0.5)
            recovered = manager.handle_failure(ConnectionError("simulated stale connection"))
        assert recovered is True, (
            "handle_failure could not recover; quorum reports: "
            + "; ".join(f"s{i + 1}={stack.reported_master(i)}" for i in range(3))
        )
        assert manager.current_master.port == new_master_port
        moves = [e for e in events if e.previous is not None]
        assert moves and moves[-1].previous.port == old_master_port
        assert moves[-1].current == tp.Endpoint(new_host, new_master_port)

        # connection re-establishment: the SAME manager now reads through the
        # new master via the retry wrapper
        got = manager.execute_with_failover(lambda c: c.get(probe))
        assert got == "survivor"

        # restart the killed master: Sentinel demotes it and re-attaches it as
        # a replica of the promoted node (topology fully healed)
        stack.start("master")

        def rejoined() -> bool:
            try:
                ports_seen = stack.replica_ports(1)
                if old_master_port not in ports_seen:
                    return False
                info = stack.cli(old_master_port, "INFO", "replication", check=False)
                return "role:slave" in info and "master_host:127.0.0.1" in info \
                    and "master_link_status:up" in info
            except Exception:
                return False

        _wait_dc(rejoined, what="old master to rejoin as a replica of the new master", timeout=90)
        manager.close()

    # -- shutdown ---------------------------------------------------------------

    def test_graceful_sentinel_shutdown(self, fresh_sentinel_stack):
        import redis as redis_lib

        stack = fresh_sentinel_stack()
        manager = _sentinel_manager(stack)
        client = manager.client()
        assert client.set(f"t-sent-shut-{uuid.uuid4().hex[:6]}", "bye") is True

        # SIGTERM every service (Sentinels and replicas first, namespace
        # owner trio last); the five Redis processes must exit 0.
        stop_order = ["sentinel3", "sentinel2", "sentinel1", "replica-b", "replica-a", "master"]
        for service in stop_order:
            _docker("stop", "-t", "15", stack.container_id(service), timeout=90)

        for service in _SENTINEL_REDIS_SERVICES:
            state = _docker("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}",
                            stack.container_id(service)).stdout.strip()
            status, _, code = state.partition(" ")
            assert status == "exited" and code == "0", f"{service} exited uncleanly: {state!r}"

        # cached clients are dead; close() must be quiet and idempotent
        manager.close()
        manager.close()
        with pytest.raises(redis_lib.exceptions.ConnectionError):
            _raw(stack.ports[0]).ping()
