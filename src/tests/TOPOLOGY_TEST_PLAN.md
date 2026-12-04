# Topology Integration Test Plan — `src/tests/test_topology.py` (+ integration module)

**Cards:** plan `t_76b8a4e7` · MANIFEST §§1–4 (M2 Connection Manager, M6 Topology Support, §1 TLS/ACL scope).
**Modules under test:** `src/connection/topology.py` (config model, discovery, Sentinel, failover), with GUI
flows through `src/ui` (`TopologySelectorFrame`, `ConnectionDialog`) and `redis-py`.

## 1. Test strategy: two layers

| Layer | File | Driven by | Count |
|---|---|---|---|
| Unit (hermetic) | `test_topology.py` | redis-py-shaped fakes injected via the manager's factory seams — no network, no server, no Tk | 49 |
| Integration (live) | `test_topology_integration.py` | real `redis-server` / `redis-sentinel` / `redis-cli` / `openssl` processes on loopback | 18 |

Rationale: fakes give deterministic coverage of parsing/branch logic; only a live Redis can surface
protocol-level behavior (redirect handling, failover timing, TLS handshake, redis-py version drift — e.g.
the `ClusterNode` dict→object fix, commit `b819685`). Both layers must stay green together; the unit layer
is a strict superset gate for CI environments without Redis binaries.

## 2. Scenario matrix (contract → where verified)

| # | Scenario | Unit (`test_topology.py`) | Integration (`test_topology_integration.py`) | Status |
|---|---|---|---|---|
| 1 | Cluster discovery — connect via seed node(s), parse `CLUSTER NODES`, report masters/replicas, reject standalone endpoints | discovery-parsing group (realistic 5-node reply incl. failed/slave lines) | `test_cluster_discovery_reports_masters_with_full_slot_coverage`, `test_cluster_discovery_rejected_on_standalone_topology` | ✅ implemented |
| 2 | Slot mapping — full 16384-slot coverage across masters; routed cross-slot writes land and read back | slot-range parsing in `ClusterTopology` (masters/healthy_masters) | `test_cluster_client_connects_and_routes_cross_slot_writes` (MOVED-driven routing through redis-py `RedisCluster`) | ✅ implemented |
| 3 | MOVED redirect — wrong-node command transparently retried on the owning node | asserted at redis-py contract level via routed-write fakes | exercised for real by cross-slot writes against a live 3-master cluster | ✅ live-verified (unit: contract-level) |
| 4 | ASK redirect / slot migration | not unit-testable with fakes alone | requires `redis-cli --cluster reshard` mid-run; **open gap** — scheduled on child card `t_512c9e98` | ⚠️ planned (M6 follow-up) |
| 5 | Reconnect after node failure | retry/failure-classification paths (`execute_with_failover`, typed error classes) | `test_execute_with_failover_recovers_after_master_is_killed` (SIGKILL → typed `FailoverEvent` → recovery) | ✅ implemented |
| 6 | Sentinel master discovery — resolve service name through quorum; rotate past dead Sentinels; `MasterResolutionError` when all down | sentinel-resolution rotation group | `test_sentinel_connection_resolves_master_and_writes`, `test_sentinel_rotation_skips_dead_sentinel`, `test_all_sentinels_dead_raises_master_resolution_error` | ✅ implemented |
| 7 | Failover handling — auto (down-after-period) and planned (`SENTINEL FAILOVER`) | `handle_failure` re-resolution logic, `FailoverEvent` fields | both flavours against live promotion | ✅ implemented |
| 8 | Auth — TLS/ACL options → redis kwargs; wrong credentials rejected | `TlsOptions`/`AuthOptions`/`ClusterOptions` mapping group | mutual-TLS handshake w/ runtime self-signed cert; plaintext→TLS-port rejected; ACL user `ACL WHOAMI`; wrong/missing password `AuthenticationError` | ✅ implemented |
| 9 | Timeouts & error propagation | socket/`response_timeout` kwargs, typed exception hierarchy (`TopologyError`/`TopologyConfigError`/`ClusterDiscoveryError`) | deadline-bounded waits in fixtures (30 s poll budgets); TLS connect errors asserted | ✅ implemented (dedicated low-`socket_timeout` negative case folded into #8's reject tests) |
| 10 | Graceful shutdown — `close()` releases sockets; client cache invalidation | `invalidate`/`close`/`_close_quietly` group | fixture teardown (TERM→KILL every spawned process, ports freed) | ✅ implemented |
| 11 | GUI end-to-end — topology selector → manager → live backend | n/a (`test_topology_selector.py`, 38 hermetic UI tests) | 4 GUI flow tests (cluster / sentinel / TLS checkbox / ACL fields) | ✅ implemented |

## 3. Fixture requirements

**Primary (current CI/dev reality — no Docker daemon available):** ephemeral local processes, as
implemented in `test_topology_integration.py`:

- Binaries probed on PATH, overridable via `REDIS_SERVER_BIN` / `REDIS_CLI_BIN` / `REDIS_SENTINEL_BIN`;
  **missing binary ⇒ loud failure, never a silent skip** (no-skip contract).
- Session-scoped stacks, per-test isolation via unique keys; loopback-only binds, probed-free ports,
  persistence off, guaranteed teardown (TERM then KILL) even on interruption.
- Stacks: (a) 3-master cluster via `redis-cli --cluster create`; (b) master+replica + 2 Sentinels
  (quorum 2); (c) failover stack with killable master; (d) TLS-only server w/ runtime-generated
  self-signed cert (SAN localhost) + client cert; (e) ACL server (`default off`, `explorer` user).
- Redis ≥ 8.12 quirks encoded: `--cluster-bus-port-protected-mode no` probed-and-passed conditionally;
  planned failover retries through the `NOGOODSLAVE` window; poll-with-settle instead of sleeps.

**Fallback (CI with container runtime, e.g. GitHub Actions service containers or testcontainers-python):**
a 6-node cluster (3 masters + 3 replicas, ports 7000–7005 + bus offsets), 2 Sentinels (quorum 1 over the
same master set), readiness gate on `CLUSTER INFO:cluster_state:ok` before yielding endpoints. If Docker is
introduced it must **add** coverage (e.g. the ASK-reshard scenario #4), not replace the process fixtures —
the local-binary suite is the source of truth that runs here.

## 4. Acceptance criteria

1. `uv run python -m pytest src/tests/test_topology.py --collect-only -q` lists >0 tests; full
   `uv run python -m pytest src/tests -q` exits 0 from ROOT. (Verified at landing: see PROGRESS.md entry.)
2. **Coverage ≥90%** on `src/connection/topology.py` — currently **95%**
   (`--cov=src.connection.topology`; both topology files).
3. No skips, renames, or deselections to reach green; environment gaps fail loudly with probe paths.
4. Each integration test idempotent + self-cleaning; run time for the live layer ≤60 s on a laptop
   (measured: 67 tests in ~35 s); no flakes over repeated runs (failover pair proven 5× green).
5. Every §1 in-scope topology contract (standalone/Cluster/Sentinel × TLS/ACL) maps to ≥1 live test and
   ≥1 hermetic unit test; the single open gap (#4 ASK reshard) stays tracked on `t_512c9e98`.

## 5. Reporting & conventions

- Run live layer with `-p no:randomly` discipline preserved via session fixtures (order-independent).
- CI: `--junitxml=reports/topology.xml`; DEBUG-level connection logging only on failure via pytest log capture.
- New topology tests go in the existing two files (unit vs live split); shared helpers stay inside
  `test_topology_integration.py` until a second consumer justifies a conftest extraction.
