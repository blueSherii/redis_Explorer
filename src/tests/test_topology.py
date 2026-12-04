"""Unit tests for ``src.connection.topology`` (card t_da2c18d6, MANIFEST M2/M6).

Fully hermetic: no network, no Redis server, no Tk. The topology layer is
driven through its dependency-injection seams (client / cluster / sentinel
factories) with redis-py-shaped fakes, covering the config model (including
the legacy flat profile contract from card ``t_21dc7592``), TLS/ACL kwargs
mapping, CLUSTER NODES discovery parsing, Sentinel master resolution
rotation, and failover/retry behaviour.

The scenario matrix, fixture requirements and acceptance criteria for this
layer and its live companion ``test_topology_integration.py`` are specified
in ``TOPOLOGY_TEST_PLAN.md`` next to this file (card ``t_76b8a4e7``).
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
