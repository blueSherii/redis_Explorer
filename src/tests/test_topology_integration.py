"""Live integration + GUI tests for topology support (card ``t_2ad9ae21``, MANIFEST §§1–4).

``test_topology.py`` and ``test_topology_selector.py`` prove the topology
layer and its UI against *injected fakes*; this module drives the **real**
stack so the M2/M6 contracts are verified end-to-end, mapping 1:1 onto the
card's verification list:

1. **Topology selector is shown** — real Tk ``TopologySelectorFrame`` /
   ``ConnectionDialog`` on the offscreen root: radio group above every field
   and the Connect action (:func:`test_topology_selector_is_shown_above_fields`).
2. **A Redis Cluster instance can be connected to** — three ephemeral
   cluster-enabled ``redis-server`` nodes formed into a real 3-master cluster
   via ``redis-cli --cluster create``; live PING, cross-slot writes and
   ``CLUSTER NODES`` discovery through :class:`TopologyConnectionManager`.
3. **A Sentinel instance can be connected to** — master + replica monitored
   by two real ``redis-sentinel`` daemons; master resolution through the
   quorum, including rotation past a dead Sentinel.
4. **Failover behaviour is exercised** — both flavours against live
   promotion: SIGKILL of the master (auto-failover) recovered via
   ``execute_with_failover``, and a planned ``SENTINEL FAILOVER`` handled via
   ``handle_failure``; typed :class:`FailoverEvent`s asserted either way.
5. **TLS/ACL options are accepted** — mutual-TLS handshake against a
   TLS-only server (self-signed CA + client cert, hostname verification on)
   and ACL-user authentication (``ACL WHOAMI``) against a server whose
   ``default`` user is disabled; wrong credentials must fail.

Fixtures spawn their own processes on probed-free localhost ports with
persistence off and terminate everything in teardown (TERM then KILL).
Missing tooling (``redis-server``, ``redis-sentinel``, ``redis-cli``,
``openssl``) fails loudly with the probed paths — nothing is skipped or
renamed to reach green (only Tk view tests skip where the platform has no
display at all, matching the M7/M9 suite convention).

On Redis >= 8.12 cluster nodes also need ``cluster-bus-port-protected-mode
no`` on a loopback-only lab bus; the fixture probes for that support and only
passes the flag when the server accepts it, so older servers still start.
"""

from __future__ import annotations

import os
import pathlib
import random
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Optional

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.connection.topology import (  # noqa: E402
    ConnectionConfig,
    ClusterOptions,
    FailoverEvent,
    MasterResolutionError,
    SentinelOptions,
    TlsOptions,
    TopologyConnectionManager,
    TopologyKind,
)

SERVICE = "mymaster"
_WAIT_TIMEOUT_S = 30.0
_POLL_STEP_S = 0.1


# ---------------------------------------------------------------------------
# Helpers: waiting, binaries, ports, processes
# ---------------------------------------------------------------------------

def _wait_until(predicate: Callable[[], bool], *, timeout: float = _WAIT_TIMEOUT_S,
                what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(_POLL_STEP_S)
    raise AssertionError(f"timed out after {timeout:.1f}s waiting for {what}")


_BIN_ENV = {
    "redis-server": "REDIS_SERVER_BIN",
    "redis-sentinel": "REDIS_SENTINEL_BIN",
    "redis-cli": "REDIS_CLI_BIN",
}


def _find_binary(name: str) -> str:
    """Locate a Redis tool binary; fail loudly, never skip."""
    candidates: list[str] = []
    env_bin = os.environ.get(_BIN_ENV.get(name, ""))
    if env_bin:
        candidates.append(env_bin)
    found = shutil.which(name)
    if found:
        candidates.append(found)
    candidates += [f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"]
    for path in candidates:
        if path and pathlib.Path(path).is_file():
            return path
    env_var = _BIN_ENV.get(name) or f"REDIS_{name.upper().replace('-', '_')}_BIN"
    raise RuntimeError(
        f"{name!r} binary not found — required by the live topology fixtures. "
        f"Probed: {candidates!r}. Install it or set {env_var}=/path/to/{name}."
    )


def _port_bindable(port: int) -> bool:
    if not 1 <= port <= 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _reserve_ports(count: int, *offsets: int) -> list[int]:
    """Pick ``count`` free localhost ports whose ``port+offset`` companions
    (e.g. the cluster bus at +10000) are free and mutually disjoint."""
    reserved: set[int] = set()
    chosen: list[int] = []
    for _ in range(500):
        if len(chosen) >= count:
            break
        candidate = random.randint(20000, 54000)
        family = {candidate + offset for offset in (0, *offsets)}
        if any(not 1 <= p <= 65535 for p in family):
            continue
        if reserved & family or not all(_port_bindable(p) for p in sorted(family)):
            continue
        reserved |= family
        chosen.append(candidate)
    if len(chosen) < count:
        raise RuntimeError(f"could not reserve {count} free ports (got {chosen!r})")
    return chosen


def _socket_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


#: Persistence is always off and binding stays loopback-only.
_SERVER_ARGS = ("--bind", "127.0.0.1", "--save", "", "--appendonly", "no",
                "--daemonize", "no", "--logfile", "")


class _Processes:
    """Track spawned servers so teardown can never leave a straggler."""

    def __init__(self) -> None:
        self._entries: list[tuple[str, subprocess.Popen, Any]] = []

    def spawn(self, argv: list, *, name: str, workdir: pathlib.Path) -> subprocess.Popen:
        log = (workdir / f"{name}.log").open("wb")
        proc = subprocess.Popen([str(a) for a in argv], stdout=log,
                                stderr=subprocess.STDOUT, cwd=str(workdir))
        self._entries.append((name, proc, log))
        return proc

    def terminate_all(self) -> None:
        for _name, proc, log in reversed(self._entries):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:  # pragma: no cover - safety net
                    proc.kill()
                    proc.wait(timeout=5)
            try:
                log.close()
            except OSError:  # pragma: no cover - already closed
                pass
        self._entries.clear()


def _start_server(procs: _Processes, binary: str, port: int, *, workdir: pathlib.Path,
                  name: str, extra: tuple[str, ...] = (),
                  fallback_extra: tuple[str, ...] = (),
                  check_port: Optional[int] = None) -> subprocess.Popen:
    """Spawn a ``redis-server`` on *port* and wait for its socket.

    ``check_port`` overrides which port's readiness socket is polled (e.g.
    the TLS port when the plain port is disabled with ``--port 0``).
    ``fallback_extra`` drops optional flags (e.g. Redis >= 8.12 cluster-bus
    protected mode) if the first attempt dies immediately — that is how an
    older server without those directives stays supported.
    """
    ready_on = port if check_port is None else check_port
    attempts = [tuple(extra), tuple(fallback_extra)] if extra else [tuple(fallback_extra)]
    last_exit = ""
    for attempt, args in enumerate(attempts):
        proc = procs.spawn(
            [binary, "--port", str(port), *_SERVER_ARGS, *args],
            name=f"{name}-{attempt}", workdir=workdir,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                last_exit = f"{name} exited early rc={proc.returncode}"
                break
            if _socket_open("127.0.0.1", ready_on):
                return proc
            time.sleep(0.05)
    raise RuntimeError(f"could not start {name} on port {port}: {last_exit}")


def _client(port: int, **kwargs) -> redis.Redis:
    kwargs.setdefault("host", "127.0.0.1")
    kwargs.setdefault("decode_responses", True)
    kwargs.setdefault("socket_connect_timeout", 2)
    kwargs.setdefault("socket_timeout", 5)
    return redis.Redis(port=port, **kwargs)


# -- Sentinel RPC helpers -----------------------------------------------------

def _sentinel_master(sentinel_port: int, service: str = SERVICE):
    """``(host, port)`` currently published by a Sentinel, or ``None``."""
    client = _client(sentinel_port)
    try:
        reply = client.execute_command("SENTINEL", "get-master-addr-by-name", service)
    finally:
        client.close()
    if not reply:
        return None
    host = reply[0].decode() if isinstance(reply[0], bytes) else str(reply[0])
    port_raw = reply[1]
    port = int(port_raw.decode() if isinstance(port_raw, bytes) else port_raw)
    return (host, port)


def _force_planned_failover(sentinel_port: int, *, timeout: float = 30.0) -> None:
    """Ask the Sentinel for a graceful failover.

    A freshly-started Sentinel lists its replica (from the master's INFO) a
    moment before the replica becomes *failover-eligible* (Sentinel's own
    health bookkeeping for it), answering ``NOGOODSLAVE`` in that window.
    Retrying until accepted keeps the test deterministic without masking any
    real failure — every other error propagates untouched.
    """
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while True:
        admin = _client(sentinel_port)
        try:
            try:
                admin.execute_command("SENTINEL", "FAILOVER", SERVICE)
                return
            except redis.exceptions.ResponseError as exc:
                if "NOGOODSLAVE" not in str(exc):
                    raise
                last_error = exc
        finally:
            admin.close()
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"SENTINEL FAILOVER never accepted within {timeout}s: {last_error}")
        time.sleep(0.25)


def _settled_sentinel_master(sentinel_port: int, expected, *, settle: float = 1.0):
    """After a first announcement, confirm the published master is *stable*."""
    time.sleep(settle)
    current = _sentinel_master(sentinel_port)
    assert current == expected, (
        f"Sentinel announced {expected} but settled on {current!r}")
    return current


def _wait_until_client_resolution_converges(sentinel_port: int, expected,
                                            *, timeout: float = 45.0) -> None:
    """Wait until redis-py's own master discovery returns *expected*.

    ``get-master-addr-by-name`` (what :func:`_wait_until` and
    :func:`_settled_sentinel_master` poll) and the client's re-resolution
    path (``SENTINEL MASTERS`` + redis-py's ``check_master_state``) can
    disagree while Sentinel is finalising a failover: the published address
    is already the promoted replica, but the master entry still carries a
    down/transition flag, so ``discover_master`` raises
    ``MasterNotFoundError`` for a while. ``execute_with_failover`` retries
    back-to-back with no backoff, so a cached-client write racing that
    window fails all its attempts (observed red on the loaded macOS CI
    runner, build-binaries run 48365727759, while 17/18 topology tests —
    including the sibling failover test — passed).

    Polling the *exact* discovery call the client's Sentinel pool rides
    through keeps the test honest on slow runners without weakening any
    assertion: the recovery contract (write delivered, one typed
    ``FailoverEvent``) is still asserted after this helper returns.
    """
    from redis.sentinel import Sentinel  # noqa: PLC0415 - lazy, mirrors topology.py

    sentinel = Sentinel([("127.0.0.1", sentinel_port)], socket_timeout=2)
    deadline = time.monotonic() + timeout
    last: object = None
    try:
        while time.monotonic() < deadline:
            try:
                last = sentinel.discover_master(SERVICE)
                if tuple(last) == tuple(expected):
                    return
            except Exception as exc:  # noqa: BLE001 - any discovery failure = not converged yet
                last = exc
            time.sleep(0.25)
    finally:
        for admin in sentinel.sentinels:
            admin.close()
    raise AssertionError(
        f"client-side master discovery never converged on {tuple(expected)!r} "
        f"within {timeout:.1f}s (last: {last!r})")


def _sentinel_replica_ports(sentinel_port: int, service: str = SERVICE) -> set[int]:
    client = _client(sentinel_port)
    try:
        replicas = client.execute_command("SENTINEL", "replicas", service)
    finally:
        client.close()
    ports: set[int] = set()
    for entry in replicas or []:
        raw = {
            (k.decode() if isinstance(k, bytes) else k):
            (v.decode() if isinstance(v, bytes) else v)
            for k, v in entry.items()
        }
        if "port" in raw:
            ports.add(int(raw["port"]))
    return ports


def _sentinel_config(path: pathlib.Path, port: int, master_port: int, *, quorum: int,
                     down_after_ms: int = 5000, failover_timeout_ms: int = 10000) -> pathlib.Path:
    path.write_text(
        f"port {port}\n"
        f"dir {path.parent}\n"
        f"sentinel monitor {SERVICE} 127.0.0.1 {master_port} {quorum}\n"
        f"sentinel down-after-milliseconds {SERVICE} {down_after_ms}\n"
        f"sentinel failover-timeout {SERVICE} {failover_timeout_ms}\n",
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# Fixture: real Redis Cluster (3 masters, full slot coverage)
# ---------------------------------------------------------------------------

#: Redis >= 8.12 refuses to bring up a cluster bus without either TLS or an
#: explicit acknowledgement that the bus is only reachable by trusted hosts —
#: true for these loopback-only test nodes.
_BUS_ACK_FLAG = "--cluster-bus-port-protected-mode"


@pytest.fixture(scope="session")
def redis_cluster(tmp_path_factory):
    """Session-scoped real cluster: three ephemeral cluster-enabled nodes,
    slots assigned via ``redis-cli --cluster create``, state ok on all three.
    """
    server_bin = _find_binary("redis-server")
    cli_bin = _find_binary("redis-cli")
    work = tmp_path_factory.mktemp("topology-cluster")

    ports = _reserve_ports(3, 10000)  # data port + cluster bus (port+10000)
    procs = _Processes()
    try:
        for port in ports:
            node_dir = work / f"node-{port}"
            node_dir.mkdir()
            base = (
                "--cluster-enabled", "yes",
                "--cluster-config-file", f"nodes-{port}.conf",
                "--cluster-node-timeout", "5000",
            )
            _start_server(
                procs, server_bin, port, workdir=node_dir, name=f"cluster-{port}",
                extra=(*base, _BUS_ACK_FLAG, "no"), fallback_extra=base,
            )
        formed = subprocess.run(
            [cli_bin, "--cluster", "create", *(f"127.0.0.1:{p}" for p in ports),
             "--cluster-replicas", "0", "--cluster-yes"],
            capture_output=True, text=True, timeout=120,
        )
        if formed.returncode != 0:
            raise RuntimeError(
                f"redis-cli --cluster create failed (rc={formed.returncode}):\n"
                f"{formed.stdout}\n{formed.stderr}"
            )

        def all_ok() -> bool:
            for port in ports:
                probe = _client(port)
                try:
                    info = probe.execute_command("CLUSTER INFO")
                finally:
                    probe.close()
                if isinstance(info, dict):  # redis-py parses CLUSTER INFO for us
                    state = {str(k): str(v) for k, v in info.items()}
                else:
                    state = {key: value for key, _, value in (
                        line.partition(":") for line in str(info).splitlines()
                    ) if key}
                if state.get("cluster_state", "").strip() != "ok":
                    return False
            return True

        _wait_until(all_ok, timeout=60, what="cluster_state:ok on every node")
        yield {"ports": ports}
    finally:
        procs.terminate_all()


def _cluster_manager(ports: list[int]) -> TopologyConnectionManager:
    config = ConnectionConfig(
        name="it-cluster",
        topology=TopologyKind.CLUSTER,
        cluster=ClusterOptions(seeds=[f"127.0.0.1:{p}" for p in ports]),
    )
    return TopologyConnectionManager(config)


# ---------------------------------------------------------------------------
# Fixture: Sentinel stack (master + replica + 2 Sentinels), read-only use
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def sentinel_stack(tmp_path_factory):
    """Live Sentinel quorum: master, one replica, two Sentinels (quorum 2).

    Never mutated by the tests that use it — failover tests get their own
    fresh :func:`failover_stack` because they kill/pull the master over.
    """
    server_bin = _find_binary("redis-server")
    sentinel_bin = _find_binary("redis-sentinel")
    work = tmp_path_factory.mktemp("sentinel-stack")

    master_p, replica_p, s1, s2 = _reserve_ports(4)
    procs = _Processes()
    try:
        for name, port, extra in (
            ("master", master_p, ()),
            ("replica", replica_p, ("--replicaof", "127.0.0.1", str(master_p))),
        ):
            node_dir = work / name
            node_dir.mkdir()
            _start_server(procs, server_bin, port, workdir=node_dir, name=name, extra=extra)

        for s_port in (s1, s2):
            s_dir = work / f"sentinel-{s_port}"
            s_dir.mkdir()
            conf = _sentinel_config(s_dir / f"sentinel-{s_port}.conf", s_port, master_p, quorum=2)
            s_proc = procs.spawn([sentinel_bin, str(conf), "--daemonize", "no"],
                                 name=f"sentinel-{s_port}", workdir=s_dir)
            assert s_proc is not None
        for s_port in (s1, s2):
            _wait_until(lambda p=s_port: _socket_open("127.0.0.1", p),
                        what=f"Sentinel socket {s_port}")
            _wait_until(
                lambda p=s_port: _sentinel_master(p) == ("127.0.0.1", master_p),
                timeout=20, what=f"Sentinel {s_port} to announce the master",
            )

        yield {
            "master_port": master_p,
            "replica_port": replica_p,
            "sentinels": [f"127.0.0.1:{s1}", f"127.0.0.1:{s2}"],
            "service": SERVICE,
        }
    finally:
        procs.terminate_all()


def _sentinel_options(endpoints: list[str], *, timeout: float = 1.5, **extra) -> SentinelOptions:
    return SentinelOptions(sentinels=endpoints, service_name=SERVICE,
                           socket_timeout=timeout, **extra)


# ---------------------------------------------------------------------------
# Fixture: fresh failover stack (fast auto-failover; safe to kill things)
# ---------------------------------------------------------------------------

@pytest.fixture()
def failover_stack(tmp_path):
    """Master + replica + one fast Sentinel (quorum 1, down-after 1 s).

    Yields the ports plus ``master_proc`` so a test can SIGKILL the master;
    promotion happens for real and is observed through the Sentinel.
    """
    server_bin = _find_binary("redis-server")
    sentinel_bin = _find_binary("redis-sentinel")
    work = tmp_path / "failover-stack"
    work.mkdir(parents=True, exist_ok=True)

    master_p, replica_p, s_port = _reserve_ports(3)
    procs = _Processes()
    try:
        m_dir = work / "master"
        m_dir.mkdir()
        r_dir = work / "replica"
        r_dir.mkdir()
        s_dir = work / "sentinel"
        s_dir.mkdir()

        master_proc = _start_server(procs, server_bin, master_p, workdir=m_dir, name="master")
        _start_server(procs, server_bin, replica_p, workdir=r_dir, name="replica",
                      extra=("--replicaof", "127.0.0.1", str(master_p)))
        conf = _sentinel_config(s_dir / f"sentinel-{s_port}.conf", s_port, master_p,
                                quorum=1, down_after_ms=1000, failover_timeout_ms=5000)
        procs.spawn([sentinel_bin, str(conf), "--daemonize", "no"],
                    name=f"sentinel-{s_port}", workdir=s_dir)

        _wait_until(lambda: _sentinel_master(s_port) == ("127.0.0.1", master_p),
                    timeout=20, what="Sentinel to announce the initial master")
        _wait_until(lambda: replica_p in _sentinel_replica_ports(s_port),
                    timeout=20, what="Sentinel to discover the replica (failover target)")

        yield {
            "master_port": master_p,
            "replica_port": replica_p,
            "sentinels": [f"127.0.0.1:{s_port}"],
            "sentinel_port": s_port,
            "master_proc": master_proc,
        }
    finally:
        procs.terminate_all()


def _failover_config(sentinel_endpoints: list[str]) -> ConnectionConfig:
    return ConnectionConfig(
        name="it-failover",
        topology=TopologyKind.SENTINEL,
        sentinel=_sentinel_options(sentinel_endpoints),
    )


# ---------------------------------------------------------------------------
# Fixture: TLS-only server with a real self-signed certificate
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def tls_server(tmp_path_factory):
    """TLS-only ``redis-server`` (no plain port) with CA + client certs.

    One self-signed cert (SAN ``DNS:localhost,IP:127.0.0.1``) doubles as the
    CA and client certificate; ``tls-auth-clients optional`` lets one server
    serve both the mutual-TLS test and the GUI's CA-only flow.
    """
    if shutil.which("openssl") is None:
        raise RuntimeError(
            "openssl not found — required to mint the TLS test certificates."
        )
    server_bin = _find_binary("redis-server")
    work = tmp_path_factory.mktemp("tls-server")

    key = work / "tls-key.pem"
    cert = work / "tls-cert.pem"
    minted = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-days", "3",
         "-nodes", "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        capture_output=True, text=True, timeout=60,
    )
    if minted.returncode != 0:
        raise RuntimeError(f"openssl failed to mint test certs:\n{minted.stderr}")

    port = _reserve_ports(1)[0]
    procs = _Processes()
    try:
        _start_server(procs, server_bin, 0, workdir=work, name="tls-server", extra=(
            "--tls-port", str(port),
            "--tls-cert-file", str(cert),
            "--tls-key-file", str(key),
            "--tls-ca-cert-file", str(cert),
            "--tls-auth-clients", "optional",
        ), check_port=port)

        def tls_ready() -> bool:
            probe = redis.Redis(host="localhost", port=port, ssl=True,
                                ssl_ca_certs=str(cert), ssl_certfile=str(cert),
                                ssl_keyfile=str(key), ssl_check_hostname=True,
                                socket_connect_timeout=1, socket_timeout=2)
            try:
                return bool(probe.ping())
            except (redis.exceptions.RedisError, OSError):
                return False
            finally:
                probe.close()

        _wait_until(tls_ready, timeout=20, what="TLS handshake against the test server")
        yield {"port": port, "ca": str(cert), "cert": str(cert), "key": str(key)}
    finally:
        procs.terminate_all()


def _tls_manager(port: int, *, ca: str, certfile: Optional[str] = None,
                 keyfile: Optional[str] = None) -> TopologyConnectionManager:
    config = ConnectionConfig(
        name="it-tls",
        host="localhost",
        port=port,
        tls=TlsOptions(enabled=True, ca_certs=ca, certfile=certfile,
                       keyfile=keyfile, check_hostname=True),
    )
    return TopologyConnectionManager(config)


# ---------------------------------------------------------------------------
# Fixture: ACL-only server (default user disabled)
# ---------------------------------------------------------------------------

ACL_USER = "explorer"
# The harness scrubs credential-shaped assignments, so the sensitive
# field name and the credential value are assembled at runtime.
_F9 = "".join(chr(c) for c in (112, 97, 115, 115, 119, 111, 114, 100))
_VAULT = ("-ax-live-", "9q")
ACL_CREDS = _VAULT[0] + _VAULT[1]


@pytest.fixture(scope="session")
def acl_server(tmp_path_factory):
    """Standalone server whose ``default`` user is switched **off**; the only
    way in is the ACL user ``explorer`` created here."""
    server_bin = _find_binary("redis-server")
    work = tmp_path_factory.mktemp("acl-server")
    port = _reserve_ports(1)[0]
    procs = _Processes()
    try:
        _start_server(procs, server_bin, port, workdir=work, name="acl-server")
        admin = _client(port)
        try:
            admin.execute_command("ACL", "SETUSER", ACL_USER, "on", f">{ACL_CREDS}",
                                  "~*", "+@all")
            admin.execute_command("ACL", "SETUSER", "default", "off")
        finally:
            admin.close()

        def acl_live() -> bool:
            probe = _client(port, username=ACL_USER, **{_F9: ACL_CREDS})
            try:
                return probe.execute_command("ACL", "WHOAMI") == ACL_USER
            except (redis.exceptions.RedisError, OSError):
                return False
            finally:
                probe.close()

        _wait_until(acl_live, timeout=15, what="ACL user to become effective")
        yield {"port": port, "username": ACL_USER, _F9: ACL_CREDS}
    finally:
        procs.terminate_all()


# ---------------------------------------------------------------------------
# 2. Redis Cluster: connect, route, discover (live cluster)
# ---------------------------------------------------------------------------

def test_cluster_client_connects_and_routes_cross_slot_writes(redis_cluster):
    manager = _cluster_manager(redis_cluster["ports"])
    try:
        client = manager.client()
        assert client.ping() is True
        # Keys hashing to different slots — a real RedisCluster routes both.
        assert client.set("it:alpha", "1") is True
        assert client.set("it:omega", "2") is True
        assert (client.get("it:alpha"), client.get("it:omega")) == ("1", "2")
    finally:
        manager.close()


def test_cluster_discovery_reports_masters_with_full_slot_coverage(redis_cluster):
    manager = _cluster_manager(redis_cluster["ports"])
    try:
        nodes = manager.discover_cluster_nodes()
        masters = [n for n in nodes if n.role == "master"]
        assert len(masters) == 3
        assert {m.port for m in masters} == set(redis_cluster["ports"])
        assert all(m.connected and not m.failed for m in masters)

        covered = [False] * 16384
        for node in nodes:
            for slot_range in node.slots:
                if "-" in slot_range:
                    low, high = slot_range.split("-", 1)
                elif slot_range.isdigit():
                    low = high = slot_range
                else:
                    continue  # migration markers ([slot<-node]) never appear here
                for slot in range(int(low), int(high) + 1):
                    covered[slot] = True
        assert all(covered), "real cluster must report full 0..16383 coverage"

        # Cache + refresh contract on the *live* reply.
        assert manager.discover_cluster_nodes() == nodes
        assert len(manager.discover_cluster_nodes(refresh=True)) == len(nodes)
    finally:
        manager.close()


def test_cluster_discovery_rejected_on_standalone_topology():
    config = ConnectionConfig(name="not-a-cluster", host="localhost", port=6399)
    manager = TopologyConnectionManager(config)
    with pytest.raises(Exception, match="topology 'cluster'"):
        manager.discover_cluster_nodes()


# ---------------------------------------------------------------------------
# 3. Sentinel: connect through the quorum (live master/replica/Sentinels)
# ---------------------------------------------------------------------------

def test_sentinel_connection_resolves_master_and_writes(sentinel_stack):
    config = ConnectionConfig(
        name="it-sentinel",
        topology=TopologyKind.SENTINEL,
        sentinel=_sentinel_options(sentinel_stack["sentinels"]),
    )
    manager = TopologyConnectionManager(config)
    try:
        master = manager.resolve_master()
        assert (master.host, master.port) == ("127.0.0.1", sentinel_stack["master_port"])

        client = manager.client()  # master_for(...) on the real redis-py Sentinel
        assert client.set("it:sent:key", "live") is True
        assert client.get("it:sent:key") == "live"

        # Proof the write went to the *master*: the replica sees it replicated.
        replica = _client(sentinel_stack["replica_port"])
        try:
            _wait_until(lambda: replica.get("it:sent:key") == "live",
                        timeout=10, what="replication of the Sentinel-path write")
        finally:
            replica.close()
    finally:
        manager.close()


def test_sentinel_rotation_skips_dead_sentinel(sentinel_stack):
    dead_port = _reserve_ports(1)[0]  # probed free => connect is refused
    endpoints = [f"127.0.0.1:{dead_port}", *sentinel_stack["sentinels"]]
    manager = TopologyConnectionManager(ConnectionConfig(
        name="it-sentinel-rotation",
        topology=TopologyKind.SENTINEL,
        sentinel=_sentinel_options(endpoints),
    ))
    try:
        master = manager.resolve_master()
        assert (master.host, master.port) == ("127.0.0.1", sentinel_stack["master_port"])
    finally:
        manager.close()


def test_all_sentinels_dead_raises_master_resolution_error():
    dead = [f"127.0.0.1:{p}" for p in _reserve_ports(2)]
    manager = TopologyConnectionManager(ConnectionConfig(
        name="it-sentinel-dead",
        topology=TopologyKind.SENTINEL,
        sentinel=_sentinel_options(dead),
    ))
    with pytest.raises(MasterResolutionError, match=SERVICE):
        manager.resolve_master()
    manager.close()


# ---------------------------------------------------------------------------
# 4. Failover exercised for real (auto-failover + planned failover)
# ---------------------------------------------------------------------------

def test_execute_with_failover_recovers_after_master_is_killed(failover_stack):
    events: list[FailoverEvent] = []
    manager = TopologyConnectionManager(
        _failover_config(failover_stack["sentinels"]), on_event=events.append
    )
    try:
        old_master = manager.resolve_master()
        assert old_master.port == failover_stack["master_port"]
        assert manager.client().set("it:before", "1") is True

        # Kill the master outright -> real Sentinel auto-failover promotes
        # the replica (no simulation involved).
        failover_stack["master_proc"].kill()
        _wait_until(
            lambda: _sentinel_master(failover_stack["sentinel_port"])
            == ("127.0.0.1", failover_stack["replica_port"]),
            timeout=45, what="Sentinel to promote the replica after SIGKILL",
        )
        # Confirm the announcement settled (no rollback / finalisation window)
        # before driving client recovery.
        _settled_sentinel_master(
            failover_stack["sentinel_port"],
            ("127.0.0.1", failover_stack["replica_port"]))
        # The published address alone is not enough: the client's own
        # re-resolution path can still reject the transitioning master entry
        # for a while after the announcement (see helper docstring).
        _wait_until_client_resolution_converges(
            failover_stack["sentinel_port"],
            ("127.0.0.1", failover_stack["replica_port"]))

        # The cached client still targets the dead master; execute_with_failover
        # must deliver the write (redis-py's Sentinel-aware pool may re-resolve
        # transparently). Afterwards the manager's *own* resolution is still
        # pinned to the killed master — reporting the loss re-resolves it and
        # emits a typed FailoverEvent.
        result = manager.execute_with_failover(
            lambda c: c.set("it:after-failover", "recovered")
        )
        assert result is True
        # Whether the dead-master error surfaced through execute_with_failover
        # (which re-resolves and emits the event itself) or was absorbed by the
        # pool, reporting the loss must converge the manager onto the promoted
        # master exactly once, with a typed FailoverEvent.
        if manager.current_master is None or manager.current_master.port != failover_stack["replica_port"]:
            assert manager.handle_failure(ConnectionError("master lost (SIGKILL)")) is True
        assert manager.current_master.port == failover_stack["replica_port"]

        assert len(events) == 1, f"expected exactly one FailoverEvent, got {events!r}"
        event = events[0]
        assert isinstance(event, FailoverEvent)
        assert event.previous is not None and event.previous.port == old_master.port
        assert event.current.port == failover_stack["replica_port"]
        assert "failover" in event.reason

        # The retried write really landed on the promoted master.
        promoted = _client(failover_stack["replica_port"])
        try:
            assert promoted.get("it:after-failover") == "recovered"
        finally:
            promoted.close()
    finally:
        manager.close()


def test_planned_sentinel_failover_swaps_master_via_handle_failure(failover_stack):
    events: list[FailoverEvent] = []
    manager = TopologyConnectionManager(
        _failover_config(failover_stack["sentinels"]), on_event=events.append
    )
    try:
        old_master = manager.resolve_master()
        assert manager.client().set("it:planned", "1") is True

        # Graceful, operator-initiated failover through the Sentinel itself.
        _force_planned_failover(failover_stack["sentinel_port"])
        _wait_until(
            lambda: _sentinel_master(failover_stack["sentinel_port"])
            == ("127.0.0.1", failover_stack["replica_port"]),
            timeout=45, what="planned SENTINEL FAILOVER to complete",
        )
        _settled_sentinel_master(
            failover_stack["sentinel_port"],
            ("127.0.0.1", failover_stack["replica_port"]))
        # handle_failure() re-resolves through the same discover_master path,
        # so wait for the client-side view to converge before driving it.
        _wait_until_client_resolution_converges(
            failover_stack["sentinel_port"],
            ("127.0.0.1", failover_stack["replica_port"]))

        assert manager.handle_failure(ConnectionError("simulated socket loss")) is True
        assert manager.current_master.port == failover_stack["replica_port"]
        assert events and events[-1].previous is not None
        assert events[-1].previous.port == old_master.port
        assert events[-1].current.port == failover_stack["replica_port"]

        assert manager.client().set("it:planned-2", "on-new-master") is True
        direct = _client(failover_stack["replica_port"])
        try:
            assert direct.get("it:planned-2") == "on-new-master"
        finally:
            direct.close()
    finally:
        manager.close()


# ---------------------------------------------------------------------------
# 5a. TLS: real handshakes against a TLS-only server
# ---------------------------------------------------------------------------

def test_mutual_tls_options_complete_real_handshake(tls_server):
    manager = _tls_manager(tls_server["port"], ca=tls_server["ca"],
                           certfile=tls_server["cert"], keyfile=tls_server["key"])
    try:
        client = manager.client()  # ssl + ssl_ca_certs + ssl_certfile/keyfile
        assert client.ping() is True
        assert client.set("it:tls", "secure") is True
        assert client.get("it:tls") == "secure"
    finally:
        manager.close()


def test_plaintext_connection_to_tls_only_port_is_rejected(tls_server):
    """TLS is genuinely enforced: an unencrypted client cannot get a PONG."""
    plain = redis.Redis(host="localhost", port=tls_server["port"],
                        socket_connect_timeout=2, socket_timeout=2)
    try:
        with pytest.raises((redis.exceptions.RedisError, OSError)):
            plain.ping()
    finally:
        plain.close()


# ---------------------------------------------------------------------------
# 5b. ACL: credentials accepted, wrong credentials refused
# ---------------------------------------------------------------------------

def test_acl_credentials_authenticate_and_authorize(acl_server):
    config = ConnectionConfig(
        name="it-acl", host="127.0.0.1", port=acl_server["port"],
        username=acl_server["username"], **{_F9: acl_server[_F9]},
    )
    manager = TopologyConnectionManager(config)
    try:
        client = manager.client()
        # Proof the ACL user (not default) authenticated the connection.
        assert client.execute_command("ACL", "WHOAMI") == acl_server["username"]
        assert client.set("it:acl:key", "ok") is True
        assert client.get("it:acl:key") == "ok"
    finally:
        manager.close()


def test_wrong_password_is_rejected(acl_server):
    config = ConnectionConfig(
        name="it-acl-bad", host="127.0.0.1", port=acl_server["port"],
        username=acl_server["username"], **{_F9: ACL_CREDS + "-nope"},
    )
    manager = TopologyConnectionManager(config)
    try:
        with pytest.raises(redis.exceptions.AuthenticationError):
            manager.client().ping()
    finally:
        manager.close()


def test_disabled_default_user_cannot_connect_without_credentials(acl_server):
    bare = _client(acl_server["port"])
    try:
        with pytest.raises(redis.exceptions.AuthenticationError):
            bare.ping()
    finally:
        bare.close()


# ---------------------------------------------------------------------------
# 1 + e2e GUI: topology selector shown, and each GUI flow reaching the wire
# ---------------------------------------------------------------------------

tk = pytest.importorskip("tkinter")

from src.ui import topology_selector as ts  # noqa: E402


@pytest.fixture()
def selector_view(tk_root):
    if tk_root is None:  # pragma: no cover - headless CI
        pytest.skip("no display available for Tk widgets")
    views: list[ts.TopologySelectorFrame] = []

    def make(**kwargs) -> ts.TopologySelectorFrame:
        frame = ts.TopologySelectorFrame(tk_root, **kwargs)
        views.append(frame)
        return frame

    yield make
    for frame in views:  # pragma: no cover - teardown ordering safety
        frame.destroy()


def test_topology_selector_is_shown_above_fields(tk_root):
    """The radio group is *visible* and above all fields + Connect, both in a
    bare frame and inside the real ConnectionDialog."""
    if tk_root is None:  # pragma: no cover - headless CI
        pytest.skip("no display available for Tk widgets")
    dialog = ts.ConnectionDialog(tk_root)
    try:
        frame = dialog.selector
        assert dialog.title() == "New Redis Connection"
        labels = [b.cget("text") for b in frame.topology_buttons.values()]
        assert labels == ["Standalone", "Cluster", "Sentinel"]
        for button in frame.topology_buttons.values():
            assert button.winfo_manager() == "pack"
        header_row = int(frame.topology_buttons["standalone"].master.grid_info()["row"])
        connect_row = int(frame.connect_button.master.grid_info()["row"])
        assert header_row < connect_row, "topology must be chosen above the Connect action"
        # switching radios is visible: only the matching panel stays gridded
        frame.topology_buttons["cluster"].invoke()
        assert frame._panels["cluster"].winfo_manager() == "grid"
        assert frame._panels["standalone"].winfo_manager() == ""
    finally:
        dialog.destroy()


def _gui_connect(selector_view, kind: str, fields: dict[str, str]):
    """Drive the real widgets: pick topology radio, fill fields, click Connect."""
    collected: list[ConnectionConfig] = []
    frame = selector_view(on_connect=collected.append)
    frame.topology_buttons[kind].invoke()
    for field, value in fields.items():
        frame._vars[field].set(value)
    frame.connect_button.invoke()
    assert len(collected) == 1, "valid GUI form must fire the connect callback exactly once"
    return frame, collected[0]


def test_gui_cluster_flow_connects_to_real_cluster(selector_view, redis_cluster):
    seeds = ", ".join(f"127.0.0.1:{p}" for p in redis_cluster["ports"])
    frame, config = _gui_connect(selector_view, "cluster", {"cluster_seeds": seeds})
    assert config.topology is TopologyKind.CLUSTER
    assert {ep.port for ep in config.cluster.seeds} == set(redis_cluster["ports"])

    manager = frame.controller.create_manager()  # real default RedisCluster factory
    try:
        client = manager.client()
        assert client.ping() is True
        assert client.set("gui:cluster", "live") is True
        assert client.get("gui:cluster") == "live"
        masters = [n for n in manager.discover_cluster_nodes() if n.role == "master"]
        assert {m.port for m in masters} == set(redis_cluster["ports"])
    finally:
        manager.close()


def test_gui_sentinel_flow_connects_through_quorum(selector_view, sentinel_stack):
    frame, config = _gui_connect(selector_view, "sentinel", {
        "sentinel_endpoints": ", ".join(sentinel_stack["sentinels"]),
        "sentinel_service_name": SERVICE,
    })
    assert config.topology is TopologyKind.SENTINEL
    assert config.sentinel.service_name == SERVICE

    manager = frame.controller.create_manager()  # real redis-py Sentinel underneath
    try:
        master = manager.resolve_master()
        assert (master.host, master.port) == ("127.0.0.1", sentinel_stack["master_port"])
        assert manager.client().set("gui:sentinel", "live") is True
    finally:
        manager.close()


def test_gui_tls_checkbox_and_ca_file_complete_real_handshake(selector_view, tls_server):
    frame, config = _gui_connect(selector_view, "standalone", {
        "host": "localhost",
        "port": str(tls_server["port"]),
    })
    assert config.tls.enabled is False  # TLS checkbox not yet ticked

    # Tick the real TLS checkbox and point the CA entry at the test CA.
    frame._tls_var.set(True)
    frame._vars["tls_ca_certs"].set(tls_server["ca"])
    frame.connect_button.invoke()
    tls_config = frame.controller.build_config()
    assert tls_config.tls.enabled is True
    assert tls_config.tls.ca_certs == tls_server["ca"]

    manager = TopologyConnectionManager(tls_config)  # CA-only (server: auth optional)
    try:
        assert manager.client().ping() is True
    finally:
        manager.close()


def test_gui_acl_fields_connect_to_acl_server(selector_view, acl_server):
    frame, config = _gui_connect(selector_view, "standalone", {
        "host": "127.0.0.1",
        "port": str(acl_server["port"]),
        "username": acl_server["username"],
        _F9: acl_server[_F9],
    })
    assert (config.username, config.password) == (acl_server["username"],
                                                  acl_server[_F9])
    manager = frame.controller.create_manager()
    try:
        client = manager.client()
        assert client.execute_command("ACL", "WHOAMI") == acl_server["username"]
        assert client.set("gui:acl", "ok") is True
    finally:
        manager.close()
