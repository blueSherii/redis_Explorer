"""Hermetic tests for :mod:`src.connection.client` (card t_08af60df).

Everything runs through the ``manager_factory`` injection seam with fake
redis-py clients — no Redis server, no network, no Tk. The live end-to-end
path (real PING against a local server) is covered separately by the
manual verification recorded in PROGRESS.md.
"""

from __future__ import annotations

import pytest

from src.connection.client import (
    DEFAULT_TEST_TIMEOUT,
    ConnectionTestError,
    ConnectionTestResult,
    describe_target,
)
from src.connection.client import test_connection_profile as run_connection_test
from src.connection.profiles import ConnectionProfile
from src.connection.topology import (
    ClusterOptions,
    Endpoint,
    SentinelOptions,
    TlsOptions,
    TopologyConnectionManager,
    TopologyKind,
)


class FakeClient:
    """Stand-in for a redis-py client: records calls, scripted behaviour."""

    def __init__(self, *, ping_error: Exception | None = None, version: str | None = "7.4.1"):
        self.ping_error = ping_error
        self.version = version
        self.ping_count = 0
        self.closed = False

    def ping(self):
        self.ping_count += 1
        if self.ping_error is not None:
            raise self.ping_error
        return True

    def info(self, section=None):
        if self.version is None:
            raise RuntimeError("INFO not permitted")
        return {"redis_version": self.version}

    def close(self):
        self.closed = True


class FakeSentinelView:
    """Stand-in for ``redis.sentinel.Sentinel`` (resolve_master + master_for)."""

    def __init__(self, client: FakeClient, master: tuple[str, int] = ("master-host", 6379)):
        self._client = client
        self._master = master
        self.master_for_calls: list[tuple[str, dict]] = []

    def discover_master(self, service_name):
        return self._master

    def master_for(self, service_name, **kwargs):
        self.master_for_calls.append((service_name, kwargs))
        return self._client


def make_manager_factory(client: FakeClient, captured: dict, **manager_kwargs):
    """manager_factory capturing the bounded config + client kwargs."""

    def factory(config: ConnectionProfile) -> TopologyConnectionManager:
        captured["config"] = config
        return TopologyConnectionManager(
            config,
            redis_client_factory=lambda **kw: captured.update(kwargs=kw) or client,
            cluster_client_factory=lambda **kw: captured.update(kwargs=kw) or client,
            sentinel_factory=lambda sentinels, **kw: captured.update(
                kwargs=kw, sentinels=sentinels
            )
            or FakeSentinelView(client),
            **manager_kwargs,
        )

    return factory


def standalone(name: str = "local", **overrides) -> ConnectionProfile:
    return ConnectionProfile(name=name, **overrides)


# ---------------------------------------------------------------------------
# success path
# ---------------------------------------------------------------------------


class TestSuccess:
    def test_ping_ok_reports_target_and_version(self):
        client = FakeClient(version="7.4.1")
        captured: dict = {}
        result = run_connection_test(
            standalone(), manager_factory=make_manager_factory(client, captured)
        )
        assert result.ok is True
        assert bool(result) is True
        assert "Connected to localhost:6379" in result.message
        assert "Redis 7.4.1" in result.message
        assert client.ping_count == 1
        assert client.closed is True  # probe client always closed

    def test_success_without_version_info_still_ok(self):
        client = FakeClient(version=None)  # INFO raises
        result = run_connection_test(
            standalone(), manager_factory=make_manager_factory(client, {})
        )
        assert result.ok is True
        assert "Connected to localhost:6379" in result.message
        assert "Redis" not in result.message

    def test_client_closed_even_when_ping_raises(self):
        client = FakeClient(ping_error=ConnectionRefusedError("refused"))
        result = run_connection_test(
            standalone(), manager_factory=make_manager_factory(client, {})
        )
        assert result.ok is False
        assert client.closed is True


# ---------------------------------------------------------------------------
# failure path + secret hygiene
# ---------------------------------------------------------------------------


class TestFailure:
    def test_connection_error_becomes_failure_verdict(self):
        client = FakeClient(ping_error=ConnectionRefusedError("Connection refused"))
        result = run_connection_test(
            standalone(), manager_factory=make_manager_factory(client, {})
        )
        assert result.ok is False
        assert bool(result) is False
        assert "Cannot connect to localhost:6379" in result.message
        assert "Connection refused" in result.message

    def test_auth_failure_password_never_leaks(self):
        client = FakeClient(ping_error=RuntimeError("NOAUTH password=hunter2 needs auth"))
        result = run_connection_test(
            standalone(password="hunter2"), manager_factory=make_manager_factory(client, {})
        )
        assert result.ok is False
        assert "hunter2" not in result.message
        assert "***" in result.message

    def test_message_capped_at_200_chars(self):
        client = FakeClient(ping_error=RuntimeError("x" * 5000))
        result = run_connection_test(
            standalone(), manager_factory=make_manager_factory(client, {})
        )
        assert len(result.message) <= 200

    def test_build_client_failure_is_a_verdict_not_an_exception(self):
        def broken_factory(config):
            class BrokenManager:
                def build_client(self):
                    raise RuntimeError("bad cluster seed")

                def close(self):
                    pass

            return BrokenManager()

        result = run_connection_test(standalone(), manager_factory=broken_factory)
        assert result.ok is False
        assert "bad cluster seed" in result.message

    def test_non_profile_input_raises_type_error(self):
        with pytest.raises(TypeError):
            run_connection_test("not-a-profile")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# timeout bounding
# ---------------------------------------------------------------------------


class TestTimeoutBounding:
    def test_unset_timeouts_default_to_test_timeout(self):
        captured: dict = {}
        run_connection_test(
            standalone(), manager_factory=make_manager_factory(FakeClient(), captured)
        )
        kwargs = captured["kwargs"]
        assert kwargs["socket_timeout"] == DEFAULT_TEST_TIMEOUT
        assert kwargs["socket_connect_timeout"] == DEFAULT_TEST_TIMEOUT

    def test_larger_user_timeout_is_capped(self):
        captured: dict = {}
        run_connection_test(
            standalone(socket_timeout=120, socket_connect_timeout=300),
            manager_factory=make_manager_factory(FakeClient(), captured),
        )
        kwargs = captured["kwargs"]
        assert kwargs["socket_timeout"] == DEFAULT_TEST_TIMEOUT
        assert kwargs["socket_connect_timeout"] == DEFAULT_TEST_TIMEOUT

    def test_smaller_user_timeout_is_respected(self):
        captured: dict = {}
        run_connection_test(
            standalone(socket_timeout=1.5, socket_connect_timeout=2),
            manager_factory=make_manager_factory(FakeClient(), captured),
        )
        kwargs = captured["kwargs"]
        assert kwargs["socket_timeout"] == 1.5
        assert kwargs["socket_connect_timeout"] == 2.0

    def test_bounding_does_not_mutate_the_profile(self):
        profile = standalone(socket_timeout=120)
        captured: dict = {}
        run_connection_test(
            profile, manager_factory=make_manager_factory(FakeClient(), captured)
        )
        assert profile.socket_timeout == 120  # persisted profile untouched
        assert captured["config"] is not profile
        assert captured["config"].socket_timeout == DEFAULT_TEST_TIMEOUT


# ---------------------------------------------------------------------------
# TLS + ACL plumbing (redis kwargs mapping)
# ---------------------------------------------------------------------------


class TestTlsAclPlumbing:
    def test_tls_options_ride_into_client_kwargs(self, tmp_path):
        ca = tmp_path / "ca.crt"
        ca.write_text("-----BEGIN CERTIFICATE-----\n")
        profile = standalone(
            tls=TlsOptions(enabled=True, ca_certs=str(ca)),
        )
        captured: dict = {}
        result = run_connection_test(
            profile, manager_factory=make_manager_factory(FakeClient(), captured)
        )
        assert result.ok is True
        kwargs = captured["kwargs"]
        assert kwargs["ssl"] is True
        assert kwargs["ssl_ca_certs"] == str(ca)

    def test_acl_credentials_ride_into_client_kwargs(self):
        profile = standalone(username="app", password="s3cret")
        captured: dict = {}
        run_connection_test(
            profile, manager_factory=make_manager_factory(FakeClient(), captured)
        )
        kwargs = captured["kwargs"]
        assert kwargs["username"] == "app"
        assert kwargs["password"] == "s3cret"


# ---------------------------------------------------------------------------
# cluster + sentinel topologies
# ---------------------------------------------------------------------------


class TestClusterAndSentinel:
    def test_cluster_profile_targets_seed_nodes(self):
        client = FakeClient()
        captured: dict = {}
        profile = ConnectionProfile(
            name="cl",
            topology=TopologyKind.CLUSTER,
            cluster=ClusterOptions(seeds=(Endpoint("seed-a", 7000), Endpoint("seed-b", 7001))),
        )
        result = run_connection_test(
            profile, manager_factory=make_manager_factory(client, captured)
        )
        assert result.ok is True
        assert "Cluster seed-a:7000, seed-b:7001" in result.message
        nodes = captured["kwargs"]["startup_nodes"]
        assert nodes == [{"host": "seed-a", "port": 7000}, {"host": "seed-b", "port": 7001}]

    def test_sentinel_profile_resolves_master_and_pings(self):
        client = FakeClient()
        captured: dict = {}
        profile = ConnectionProfile(
            name="sent",
            topology=TopologyKind.SENTINEL,
            sentinel=SentinelOptions(
                sentinels=(Endpoint("sent-1", 26379), Endpoint("sent-2", 26379)),
                service_name="mymaster",
            ),
        )
        result = run_connection_test(
            profile, manager_factory=make_manager_factory(client, captured)
        )
        assert result.ok is True
        assert "Sentinel sent-1:26379, sent-2:26379" in result.message
        assert "'mymaster'" in result.message
        assert client.ping_count == 1
        # resolve_master() pins the first answering Sentinel: one factory call
        # carrying that single endpoint tuple.
        assert captured["sentinels"] == [("sent-1", 26379)]

    def test_no_sentinel_answering_is_a_failure_verdict(self):
        def broken_sentinel_factory(sentinels, **kwargs):
            raise ConnectionRefusedError("sentinel down")

        def factory(config):
            return TopologyConnectionManager(
                config, sentinel_factory=broken_sentinel_factory
            )

        profile = ConnectionProfile(
            name="sent",
            topology=TopologyKind.SENTINEL,
            sentinel=SentinelOptions(
                sentinels=(Endpoint("sent-1", 26379),), service_name="mymaster"
            ),
        )
        result = run_connection_test(profile, manager_factory=factory)
        assert result.ok is False
        assert "Cannot connect to Sentinel" in result.message
        assert "no Sentinel answered" in result.message


# ---------------------------------------------------------------------------
# describe_target + result contract
# ---------------------------------------------------------------------------


class TestDescribeTarget:
    def test_standalone(self):
        assert describe_target(standalone(host="db.internal", port=6380)) == "db.internal:6380"

    def test_target_description_never_contains_credentials(self):
        profile = standalone(username="app", password="s3cret")
        assert "s3cret" not in describe_target(profile)
        assert "app" not in describe_target(profile)

    def test_result_truthiness(self):
        assert bool(ConnectionTestResult(True, "ok")) is True
        assert bool(ConnectionTestResult(False, "bad")) is False

    def test_connection_test_error_is_runtime_error(self):
        assert issubclass(ConnectionTestError, RuntimeError)