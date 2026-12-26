# API Reference

This document specifies the public API surface of **Redis Explorer** as scoped
by `MANIFEST.md` sections 1-4 (Goal and Scope, Architecture, Interfaces
Between Agents, Team). Symbols documented here exist on `main` or on the
`flet-conversion` lane (noted where they are lane-only); each usage example
has been executed against the source tree. Planned modules without code yet
are listed explicitly as having no public API.

It is intended for developers integrating with or extending core
functionality, and for agents honouring the ownership boundaries of
MANIFEST section 4.

## Scope and MANIFEST coverage

MANIFEST section 1 lists the project's in-scope feature set; the table maps
each feature group to its public API and current status (on `main`, or on
the `flet-conversion` lane where noted):

| Feature (MANIFEST section 1)                               | Public API                                                       | Status                                              |
| ---------------------------------------------------------- | ---------------------------------------------------------------- | --------------------------------------------------- |
| Export/import of key snapshots (M8)                        | `src.command_runner.export_import`                               | Implemented, pytest-covered                         |
| Real-time monitoring: Pub/Sub (M7)                         | `src.visualization.pubsub_widget.PubSubWidget`                   | Implemented, contract in `MANIFEST_CONTRACTS_M7.md` |
| Real-time monitoring: slow log (M7)                        | `src.visualization.slowlog_widget.SlowLogWidget`                 | Implemented, contract in `MANIFEST_CONTRACTS_M7.md` |
| Packaging / distribution entry point (M12)                 | `src/packaging/launcher.py`                                      | Implemented (PyInstaller entry script)              |
| Connection manager GUI, TLS/ACL, Cluster/Sentinel (M2, M6) | `src.connection.topology`, `src.ui.topology_selector`            | Implemented, pytest-covered                         |
| Key browser: list, search, delete keys (M3)                | `src.key_browser`, `src.key_browser.ui`                          | Implemented, pytest-covered                         |
| Value inspector (M3)                                       | `src.key_browser`: `KeyBrowser.get_value`, `KeyValue`            | On flet-conversion lane; pytest-covered             |
| Interactive command console with history (M4)              | `src.command_runner`: `CommandRunner`, completion, history       | Implemented, pytest-covered                         |
| Data visualisation charts: memory, distribution, TTL (M5)  | `src.visualization`: `MemoryChart`, `KeyDistChart`               | Implemented, pytest-covered                         |
| Theme switching (M9)                                       | `src.visualization.theme_manager`                                | Implemented, pytest-covered; GUI toggle shipped     |

When a planned module gains a public API, this reference must be updated in
the same change that introduces it.

## Import conventions

- The project is an **application, not an installable library**
  (`[tool.uv] package = false` in `pyproject.toml`). There is no
  `pip install`-able distribution; run and import from the repository root
  after `uv sync`.
- Import submodules through the `src.` namespace prefix from the repo root,
  matching the pytest suite (`src/tests/`):

  ```python
  from src.command_runner import export_import
  from src.visualization.pubsub_widget import PubSubWidget
  ```

- `src/` and the package directories are implicit namespace packages (no
  `__init__.py` required); Python 3.11+ is the documented minimum
  (`requires-python = ">=3.11"`).
- Modules that talk to Redis import `redis` (redis-py) at module load and
  raise `ImportError` with an install hint when it is missing. Use
  `uv sync`; adding a new dependency requires updating `pyproject.toml` and
  re-syncing first (MANIFEST section 3, interface 4).
- `src/packaging/` is **not importable as a package**: the directory name
  would shadow the well-known PyPI `packaging` distribution. Consume the
  launcher as a script or load it by file path; see its section below.

## Modules overview

| Module                                | Owner (MANIFEST section 4) | Public API                                                                            |
| ------------------------------------- | -------------------------- | ------------------------------------------------------------------------------------- |
| `src/connection/topology.py`          | core-development           | `ConnectionConfig`, `TopologyConnectionManager`, config + manager API                 |
| `src/key_browser/browser.py`          | core-development           | `KeyBrowser`, `KeyInfo`, `SearchMode`, error hierarchy                                |
| `src/key_browser/ui/`                 | core-development           | `KeyBrowserSession`, `build_tree()`, `TreeNode`, `KeyBrowserTreeView`                 |
| `src/command_runner/export_import.py` | core-development           | `export_selected_keys()`, `import_snapshot()`, `validate_snapshot()`                  |
| `src/visualization/pubsub_widget.py`  | data-visualization         | `PubSubWidget` (subscribe/poll API)                                                   |
| `src/visualization/slowlog_widget.py` | data-visualization         | `SlowLogWidget` (poll/filter API)                                                   |
| `src/visualization/theme_manager.py`  | data-visualization         | `ThemeManager`, `get_current_theme()`, `set_theme()`, `toggle_theme()`, `apply_theme()` |
| `src/packaging/launcher.py`           | packaging                  | CLI `redis_explorer [--version]`; functions `main()`, `launch_gui()`, `get_version()` |

The sections below document each symbol's parameters, return values,
exceptions, contracts, and verified usage examples.

The Flet presentation layer (`src/flet_*.py`) and the lane-new data-layer
modules (`src/visualization/live_dashboard.py`,
`src/visualization/metrics.py`) are documented in the Flet GUI layer
section below.

## Topology connection layer — `src.connection.topology`

The M2/M6 connection stack: a typed, JSON-round-trippable config model
plus a client manager for all three topologies (standalone, Redis
Cluster, Sentinel) with cluster node discovery, Sentinel master
resolution, and fail-over handling. TLS and ACL credentials apply to
every topology. The connection dialog's controller
(`TopologySelectorController` in `src.ui.topology_selector`) assembles
the same profile dicts and validates through this module — it is the
single source of truth for what a legal connection is. Nothing here
imports `redis` or opens sockets until a client is actually built, and
the manager accepts injected client factories, so the UI and tests run
hermetically.

### Config model

- `TopologyKind` — string enum; values `standalone`, `cluster`,
  `sentinel` (`TopologyKind.parse` coerces UI/JSON text).
- `Endpoint(host, port=6379)` — `Endpoint.parse` accepts `"host:port"`,
  a bare `"host"` (implies 6379), bracketed IPv6 (`"[::1]:6379"`),
  `(host, port)` pairs, or `{"host": ..., "port": ...}` dicts.
- `TlsOptions` / `AuthOptions` — TLS files and credentials; file paths
  are ignored unless TLS is enabled.
- `ClusterOptions(seeds=(), retry_attempts=None,
  require_full_coverage=None)` — empty `seeds` falls back to the parent
  config's host/port as a single seed node.
- `SentinelOptions(sentinels, service_name, socket_timeout=1.0,
  sentinel_username=None, sentinel_password=None)` — Sentinel-specific
  credentials are sent only to the Sentinels themselves (nested under
  redis-py's `sentinel_kwargs`), never to the monitored Redis.
- `ConnectionConfig.from_dict(data)` / `.to_dict()` — profile
  round-trip. Unknown keys are rejected; legacy flat M2 profiles load
  unchanged and default to `standalone`. Topology rules are enforced on
  construction: `sentinel` topology requires a `sentinel` section (and
  vice versa), ports are 1–65535, timeouts positive.

### `TopologyConnectionManager`

```text
TopologyConnectionManager(config, *, redis_client_factory=None,
                          cluster_client_factory=None,
                          sentinel_factory=None, on_event=None)
```

- `.client()` — cached client for the configured topology (built on
  first use); `.invalidate()` drops it; `.close()` also forgets the
  resolved master.
- `.discover_cluster_nodes(refresh=False)` — fetch and parse
  `CLUSTER NODES` (cached; cluster topology only, otherwise
  `ClusterDiscoveryError`).
- `.resolve_master(refresh=False)` — ask Sentinels in configured order
  until one answers; raises `MasterResolutionError` listing every
  failure when none did (sentinel topology only).
- `.execute_with_failover(operation, retries=2, error_types=None)` —
  run `operation(client)`; on connection errors rebuild the client
  (standalone/cluster) or re-resolve the master (sentinel), retrying up
  to `retries` times before re-raising.
- `.current_master`, `.topology_kind`, `.failover_count`.
- On a detected Sentinel fail-over, an `on_event(FailoverEvent)`
  callback receives `previous`, `current`, and `reason`.

### Errors and validation

`TopologyError` is the base; `TopologyConfigError` (a `ValueError`)
covers every bad-profile/validation problem with UI-safe messages
(unknown topology value, malformed endpoints, missing Sentinel fields).
Runtime discovery failures raise `ClusterDiscoveryError` or
`MasterResolutionError`. `TopologySelectorController.validate()`
returns these messages as a list (`[]` when connectable) without ever
connecting.

### Sentinel fail-over example (verified)

```python
from src.connection.topology import (
    ConnectionConfig,
    TopologyConnectionManager,
)

PROFILE = {
    "name": "prod-ha",
    "topology": "sentinel",
    "username": "explorer",
    "password": "***",
    "sentinel": {
        "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
        "service_name": "mymaster",
    },
}

events = []


class FakeSentinel:  # stand-in for redis.sentinel.Sentinel
    current = ("10.0.0.5", 6379)

    def __init__(self, sentinels, **kwargs):
        pass

    def discover_master(self, service_name):
        return self.current

    def master_for(self, service_name, **kwargs):
        host, port = self.discover_master(service_name)
        return f"client->{host}:{port}"


manager = TopologyConnectionManager(
    ConnectionConfig.from_dict(PROFILE),
    sentinel_factory=FakeSentinel,
    on_event=events.append,
)
print(manager.resolve_master())
result = manager.execute_with_failover(
    lambda c: f"PING on {c} -> PONG"
)
print(result)

# Simulated fail-over: the quorum reports a moved primary.
FakeSentinel.current = ("10.0.0.9", 6379)
manager.resolve_master(refresh=True)
print(manager.current_master, manager.failover_count)
event = events[0]
print(event.previous, "->", event.current, f"({event.reason})")
```

Output (executed from the repository root with `uv run python`):

```text
10.0.0.5:6379
PING on client->10.0.0.5:6379 -> PONG
10.0.0.9:6379 1
10.0.0.5:6379 -> 10.0.0.9:6379 (sentinel failover)
```

## Key browser layer — `src.key_browser`

The M3 key-level operations and tree UI in two layers: a deterministic,
dependency-injected backend facade (`KeyBrowser`) that never touches
Tkinter, and an observable UI stack (`KeyBrowserSession` controller,
pure `tree_model`, Tk `KeyBrowserTreeView` widget) built exclusively on
that facade. Nothing connects or creates a Tk root at import time, so
both layers are headless-safe; `redis` is imported lazily inside
`KeyBrowser.connect`.

### Data layer — `src.key_browser.browser`

- `KeyBrowser(client, *, scan_count=100)` — wraps any redis-py-shaped
  client (dependency injection; tests and the UI use fakes). Also
  constructible against a live server with
  `KeyBrowser.connect(host="localhost", port=6379, *, db=0, username=None,
  password=None, socket_connect_timeout=5.0, scan_count=100)`, which
  PINGs fail-fast. Both forms are context managers; `close()` is
  idempotent and never raises, and using a closed browser raises
  `KeyBrowserConnectionError`.
- `.list_keys(pattern="*") -> list[str]` — every key matching the Redis
  glob *pattern*, collected with a `SCAN` cursor loop (never `KEYS`),
  returned de-duplicated and sorted.
- `.search_keys(query, mode="substring"|"glob", *, limit=None) -> list[str]`
  — `substring` is a case-insensitive match anywhere in the key name;
  `glob` runs *query* as a Redis key pattern server-side. Sorted like
  `list_keys`; `limit` (positive int) keeps a deterministic top-N.
- `.describe_key(key) -> KeyInfo(name, key_type, ttl)` — snapshot for
  tree rendering; `ttl` is seconds or `None` for persistent keys. A
  missing key raises `InvalidKeyOperationError`.
- `.delete_key(key) -> bool` — deletes the **literal** key (never a
  glob); `True` if removed, `False` if it did not exist.

Errors: `KeyBrowserError` base; `KeyBrowserConnectionError` (also a
`ConnectionError`) for unreachable servers or mid-call link failures;
`InvalidKeyOperationError` (also a `ValueError`) for bad arguments and
missing keys. Client-side redis-py failures are always translated to
these three classes before surfacing, so UI layers never see raw
redis-py exceptions on documented paths.

### Value inspector — `KeyBrowser.get_value`

On the `flet-conversion` lane (card `t_bf19d6e6`), this is the data API the
Flet value inspector renders: a decoded snapshot of one key.

- `KeyBrowser.get_value(key: str) -> KeyValue` — returns the key's type, TTL
  and decoded value. Raises `InvalidKeyOperationError` on a missing key (the
  same rule as `describe_key`). Exotic types yield `value=None` (no reader)
  rather than an error, so the inspector can still show type and TTL.
- `KeyValue` — frozen dataclass snapshot with fields `name: str`,
  `key_type: str`, `ttl: int | None` (`None` = persistent) and `value: Any`.
  The `value` payload depends on the Redis type: `string` maps to `str`
  (`None` if the key vanished mid-call), `hash` to `dict[str, str]`, `list`
  to `list[str]`, `set` to `list[str]` (sorted, deterministic), `zset` to
  `list[tuple[str, float]]` (ascending score), `stream` to `int` (entry
  count via `XLEN`), and any other type to `None`.

### UI layer — `src.key_browser.ui`

- `KeyBrowserSession(browser=None, *, delimiter=":", limit=None,
  include_metadata=False, on_update=None)` — the listing/search/
  filter/delete controller. `.attach()` swaps the browser (reconnect
  flow keeps filters and observers), `.refresh()` re-fetches honouring
  the active filter, `.search(query, mode)` applies a filter (an empty
  query clears it; bad input returns `False` and keeps the last view),
  `.delete_key(key)` / `.delete_selected()` remove a key from Redis and
  refresh the tree either way. Reads: `.visible_keys`, `.tree`,
  `.key_info`, `.selected_key`, `.status`. Every state change notifies
  observers, so "delete updates the UI" holds without manual repaints;
  a failed refresh keeps the last good tree and reports
  `Refresh failed: …` in `.status`. `include_metadata` opts into one
  `TYPE`/`TTL` round-trip per visible key.
- `build_tree(keys, delimiter=":") -> list[TreeNode]` (plus `flatten`)
  — pure hierarchy building: a key that is also a prefix stays a real
  node *and* gains children; segments round-trip exactly (including
  empty ones like `a::b`). `DEFAULT_DELIMITER = ":"`.
- `KeyBrowserTreeView(master, session=None, *, confirm_deletion=True,
  dark=False)` — the Tk widget: search entry + substring/glob mode
  combo, Apply/Clear/Refresh, **Delete Selected** behind a modal
  confirmation (`messagebox.askyesno`), a read-only `Type / TTL` column,
  and a status bar. Single selection (`selectmode="browse"`); folders
  default to expanded and keep the user's collapse state across
  repaints; an empty tree renders a `(no keys)` filler. Defined only
  when `tkinter` imports; never calls `mainloop()`.

### Key browser usage example (verified)

```python
from src.key_browser import InvalidKeyOperationError, KeyBrowser, SearchMode
from src.key_browser.ui import KeyBrowserSession


class FakeRedis:  # minimal redis-py-shaped client for a demo keyspace
    def __init__(self):
        self.data = {
            "user:1:name": "string", "user:1:email": "string",
            "user:2:name": "string", "session:alpha": "hash",
            "config:maxmemory": "string",
        }

    def scan(self, cursor=0, match="*", count=10):
        import fnmatch
        return 0, sorted(k for k in self.data if fnmatch.fnmatchcase(k, match))

    def type(self, key):
        return self.data.get(key, "none")

    def ttl(self, key):
        return 90 if key == "session:alpha" else -1

    def delete(self, key):
        return 1 if self.data.pop(key, None) is not None else 0


with KeyBrowser(FakeRedis()) as browser:
    browser.list_keys(pattern="user:*")
    # ['user:1:email', 'user:1:name', 'user:2:name']
    browser.search_keys("NAME", limit=2)          # case-insensitive substring
    # ['user:1:name', 'user:2:name']
    browser.search_keys("session:*", mode=SearchMode.GLOB)
    # ['session:alpha']
    info = browser.describe_key("session:alpha")
    # KeyInfo(name='session:alpha', key_type='hash', ttl=90)
    browser.delete_key("user:2:name")             # True
    browser.delete_key("user:2:name")             # False (already gone)
    try:
        browser.describe_key("nope")
    except InvalidKeyOperationError as exc:
        ...  # key does not exist: 'nope'

    session = KeyBrowserSession(browser, include_metadata=True)
    session.refresh()                             # status: '4 keys'
    session.search("user:", "substring")          # status: "2 keys match 'user:' (substring)"
    [node.label for node in session.tree]         # ['user']
    session.select("user:1:name")
    session.delete_selected()                     # True
    # status now: "Deleted 'user:1:name' · 1 keys match 'user:' (substring)"
```

## Export/Import backend — `src.command_runner.export_import`

Owned by **core-development** (MANIFEST section 4). Provides deterministic
JSON snapshot export of selected Redis keys and validated, integrity-checked
import. The module is deliberately UI-independent and Redis-free: callers
supply a value-retrieval callable, which keeps it unit-testable against an
in-memory dict.

Exported symbols (`__all__`): `export_selected_keys`, `import_snapshot`,
`validate_snapshot`.

### Snapshot format (contract)

```json
{
  "version": 1,
  "metadata": {
    "exported_at": "2026-12-02T14:30:00+00:00",
    "hash": "<sha256 of data section>"
  },
  "data": {
    "key1": "json-serialisable value"
  }
}
```

`hash` is the SHA-256 hex digest of the **canonical JSON** representation of
the `data` object (sorted keys, `,`/`:` separators with no whitespace, UTF-8
encoding). `import_snapshot()` verifies this digest before returning data, so
a tampered or corrupted file is rejected rather than applied. A format change
requires bumping the integer `version` and accepting the old version in
`validate_snapshot()`.

### `export_selected_keys(keys, path, *, get_value_callable=None)`

```python
def export_selected_keys(
    keys: list[str], path: str, *, get_value_callable=None
) -> None
```

| Parameter            | Type                | Meaning                                                                                    |
| -------------------- | ------------------- | ------------------------------------------------------------------------------------------ |
| `keys`               | `list[str]`         | Key names to export; must be non-empty.                                                    |
| `path`               | `str`               | Destination file path; parent directories are created.                                     |
| `get_value_callable` | `(key: str) -> Any` | Keyword-only. Retrieves each key's value; must return JSON-serialisable objects. Required. |

Returns `None` (the snapshot is written to *path*).

Raises `ValueError` when:

- `keys` is empty (`"No keys provided for export"`);
- `get_value_callable` is omitted
  (`"A callable to retrieve key values must be supplied"`);
- the callable raises for a key (original exception chained as `__cause__`);
- a value is not JSON-serialisable (chained `TypeError`).

### `validate_snapshot(snapshot)`

```python
def validate_snapshot(snapshot: dict) -> None
```

Checks structure and integrity of an in-memory snapshot. Raises `ValueError`
with an explanatory message on any failure: non-dict input, `version != 1`,
missing/invalid `metadata`, `exported_at`, or `hash` fields, missing/invalid
`data`, digest mismatch (`"Snapshot integrity check failed: hash mismatch"`),
or a non-JSON-serialisable value inside `data`. Returns `None` on success.

### `import_snapshot(path)`

```python
def import_snapshot(path: str) -> dict
```

Loads the JSON file at *path*, runs `validate_snapshot()` on it, and returns
the `data` dict (key to value). Does **not** write anything to Redis; the
caller decides how to apply the values. Raises `ValueError` when the file is
missing (`f"Snapshot file not found: {path}"`), the JSON is malformed
(chained `json.JSONDecodeError`), or validation fails.

### Usage example (verified)

```python
from src.command_runner.export_import import export_selected_keys, import_snapshot

store = {"greeting": "hello", "counter": 3}
export_selected_keys(
    sorted(store), "snapshots/demo.json", get_value_callable=lambda k: store[k]
)
data = import_snapshot("snapshots/demo.json")
assert data == store
```

Tamper detection: editing any value in `data` without recomputing the digest
makes the next `validate_snapshot()`/`import_snapshot()` call raise
`ValueError("Snapshot integrity check failed: hash mismatch")`.

## Monitoring widgets (`src.visualization.*`)

Both widgets are owned by **data-visualization** (MANIFEST section 4) and
share a common design contract, formalised in `MANIFEST_CONTRACTS_M7.md`:

- **Non-blocking for the Tkinter GUI layer.** `start()` spawns a daemon
  background thread; the UI polls a `get_new_*()` method on its own timer
  and calls `stop()` during shutdown. Neither operation ever blocks the
  caller beyond a bounded join (`timeout=5` seconds in `stop()`).
- **Thread-safe public methods.** Retrieval drains an internal unbounded
  queue; repeated polling is safe from any thread.
- **Errors never propagate to the UI thread.** `redis.ConnectionError` and
  `redis.TimeoutError` trigger client teardown and automatic retry; an
  unexpected error silently ends the background thread instead of crashing
  the application. `ImportError` is raised at import time only if redis-py
  is not installed.
- Both classes support the **context-manager protocol** (`with ... as w:`
  starts the worker; leaving the block stops it).

### `PubSubWidget` — `src.visualization.pubsub_widget`

Non-blocking, reconnect-aware Redis Pub/Sub listener.

Constructor parameters:

| Parameter         | Default       | Meaning                                                                                           |
| ----------------- | ------------- | ------------------------------------------------------------------------------------------------- |
| `host`            | `"localhost"` | Redis server hostname.                                                                            |
| `port`            | `6379`        | Redis server port.                                                                                |
| `channels`        | `None`        | Optional iterable of channel names to subscribe to initially (also subscribed on each reconnect). |
| `reconnect_delay` | `2.0`         | Seconds to wait before reconnecting after a connection failure.                                   |

Methods:

| Method                     | Returns      | Behaviour                                                                                                                          |
| -------------------------- | ------------ | ---------------------------------------------------------------------------------------------------------------------------------- |
| `start()`                  | `None`       | Start the listener thread; idempotent (no-op if already running).                                                                  |
| `stop()`                   | `None`       | Signal shutdown, join the thread, close PubSub/client.                                                                             |
| `subscribe(*channels)`     | `None`       | Add channels; effective immediately when running, otherwise at next `start()`. Duplicates are ignored.                             |
| `unsubscribe(*channels)`   | `None`       | Remove channels; unknown channels are ignored.                                                                                     |
| `get_new_messages()`       | `list[dict]` | Drain and return all messages received since the last call (see schema below). Payloads are decoded UTF-8 with `errors="replace"`. |
| `format_message(msg)`      | `str`        | Render one message dict as `"[<timestamp>] <channel>: <data>"`.                                                                    |
| `get_formatted_messages()` | `list[str]`  | Convenience: format every drained message.                                                                                         |

Message schema (each entry of `get_new_messages()`, per the M7 contract):

| Field       | Type  | Notes                                                        |
| ----------- | ----- | ------------------------------------------------------------ |
| `timestamp` | `str` | ISO-8601 UTC at receive time, e.g. `"2026-12-04T10:00:00Z"`. |
| `channel`   | `str` | Channel the message arrived on (decoded).                    |
| `data`      | `str` | Payload decoded from bytes with `errors="replace"`.          |

Non-`message` Pub/Sub packets (subscribe confirmations, pings) are dropped by
the internal loop and never reach callers.

Usage example (verified):

```python
from src.visualization.pubsub_widget import PubSubWidget

with PubSubWidget(host="localhost", port=6379, channels=["news"]) as widget:
    widget.subscribe("alerts")
    for line in widget.get_formatted_messages():
        print(line)  # e.g. "[2026-12-04T10:00:00Z] news: hello"
# leaving the with-block calls stop()
```

### `SlowLogWidget` — `src.visualization.slowlog_widget`

Non-blocking, reconnect-aware `SLOWLOG GET` poller.

Constructor parameters:

| Parameter       | Default       | Meaning                                                                              |
| --------------- | ------------- | ------------------------------------------------------------------------------------ |
| `host`          | `"localhost"` | Redis server hostname.                                                               |
| `port`          | `6379`        | Redis server port.                                                                   |
| `poll_interval` | `2.0`         | Seconds between successive `SLOWLOG GET` calls (also the retry wait after failures). |
| `max_entries`   | `0`           | Entries requested per poll; `0` uses the Redis server default.                       |

Methods:

| Method                                                    | Returns      | Behaviour                                                                                                                                                                                                |
| --------------------------------------------------------- | ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `start()` / `stop()`                                      | `None`       | Same lifecycle semantics as `PubSubWidget`.                                                                                                                                                              |
| `set_filter(*, min_duration=None, command_contains=None)` | `None`       | Runtime filtering: keep entries with `duration >= min_duration` (ms) and/or whose rendered command string contains `command_contains` (case-insensitive substring). Passing `None` disables a criterion. |
| `get_new_entries()`                                       | `list[dict]` | Drain and return new slow-log entries since the last call.                                                                                                                                               |
| `format_entry(entry)`                                     | `str`        | Render one entry as `"[<timestamp>] id=<id> duration=<ms>ms CMD: <command...>"`.                                                                                                                         |
| `get_formatted_entries()`                                 | `list[str]`  | Convenience: format every drained entry.                                                                                                                                                                 |

Entry schema (each element of `get_new_entries()`, per the M7 contract):

| Field       | Type        | Notes                                                                                              |
| ----------- | ----------- | -------------------------------------------------------------------------------------------------- |
| `id`        | `int`       | Redis slow-log entry id. Entries with an id already seen are never re-queued (dedup across polls). |
| `timestamp` | `str`       | ISO-8601 UTC derived from the entry's epoch seconds, e.g. `"2026-12-04T10:00:00Z"`.                |
| `duration`  | `int`       | Execution time in **milliseconds** as reported by Redis.                                           |
| `command`   | `list[str]` | Command and arguments as strings.                                                                  |

Raw records that cannot be unpacked into `(id, timestamp, duration, command)`
are skipped; filtering silently drops non-matching entries. No exception ever
propagates to the polling UI code.

Usage example (verified):

```python
from src.visualization.slowlog_widget import SlowLogWidget

with SlowLogWidget(poll_interval=1.0) as widget:
    widget.set_filter(min_duration=5, command_contains="GET")
    for line in widget.get_formatted_entries():
        print(line)  # e.g. "[2026-12-04T10:00:00Z] id=42 duration=15ms CMD: GET k"
```

## Theme switching — `src.visualization.theme_manager`

The M9 theme stack (owned by **data-visualization** per MANIFEST section 4):
validation, persistence, and ttk application of the two supported themes,
`"light"` (default) and `"dark"`. `tkinter`/`ttk` are imported lazily inside
`apply_theme()`, so importing this module is safe in headless environments
and starts no UI. Colours come from the `THEMES` mapping (palette per theme;
roles `background`, `panel`, `button`, `menu`, `label`, `foreground`) and
`AVAILABLE_THEMES = ("light", "dark")` fixes the toggle order. See the user
guide's Theme Switching section for the palette semantics and current GUI
wiring status.

Constructor parameters (`ThemeManager(settings_path=None, theme=None)`):

| Parameter       | Default | Meaning                                                                                       |
| --------------- | ------- | --------------------------------------------------------------------------------------------- |
| `settings_path` | `None`  | Explicit JSON settings file. When `None`, resolved per call: module global `SETTINGS_PATH` override → repository-root `settings.json`. |
| `theme`         | `None`  | Explicit initial theme (case-insensitive). Invalid values raise `ValueError`; when omitted, the saved theme is loaded, defaulting to `"light"`. |

Methods and module-level functions:

| Function / method              | Returns | Behaviour                                                                                                                                     |
| ------------------------------ | ------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `get_current_theme()`          | `str`   | Always `"light"` or `"dark"`.                                                                                                                   |
| `set_theme(theme)`             | `bool`  | Normalises (strip + lowercase), persists, and switches. Invalid values return `False`, change nothing, and write nothing.                       |
| `toggle_theme()`               | `str`   | Cycles light → dark → light, persists the result, returns the new theme.                                                                        |
| `apply_theme(widget=None)`     | `bool`  | Applies a palette-backed ttk theme (`redis_explorer_<theme>`, based on `clam` where available) to *widget*'s toplevel, or to the existing default Tk root. Never creates a root and never starts a mainloop. Returns `False` when nothing UI-side is reachable (e.g. headless). |
| `palette` (property)           | `dict`  | Copy of the current theme's role → hex colour map.                                                                                              |

Settings persistence: the selected theme is stored under `THEME_KEY`
(`"theme"`) in a JSON file resolved as constructor argument → module-level
`SETTINGS_PATH` override → repository-root `settings.json`. A missing,
unreadable, or corrupt file — or an invalid stored value — falls back to
`"light"` without raising. Writes preserve any other keys already present in
the file (a corrupt existing file is replaced, since its contents cannot be
safely preserved). `get_default_manager()` / `set_default_manager()` expose
and replace the lazily created module-level manager used by the bare
`get_current_theme()` / `set_theme()` / `toggle_theme()` / `apply_theme()`
functions; `set_default_manager(None)` resets it (test seam).

Usage example (verified):

```python
from src.visualization import theme_manager as tm

tm.get_current_theme()   # 'light'  — no settings file yet
tm.set_theme("Dark ")    # True     — normalised to 'dark', persisted
                         # settings.json now: { "theme": "dark" }
tm.toggle_theme()        # 'light'  — cycles back and persists
tm.set_theme("neon")     # False    — state unchanged, nothing written

# Explicit settings file (e.g. tests or a relocated install):
mgr = tm.ThemeManager(settings_path="/tmp/settings.json")
mgr.apply_theme(my_frame)  # repaints immediately; True only if a Tk target exists
```

## Flet GUI layer — `src/flet_*.py`

> **Lane status:** the modules in this section live on the `flet-conversion`
> branch (the Tk->Flet conversion lane, `t_3acf5f3d`) and are not yet merged
> to `main`. They are a presentation layer over the unchanged data layer:
> every pane is a thin Flet shell that reuses the already-shipped
> `src.connection`, `src.key_browser`, `src.command_runner` and
> `src.visualization` modules without modifying them. The legacy Tkinter app
> (`src/main.py`, `src/ui/`) still exists on the branch and is what the
> packaged `v0.1.0` builds bundle; it is removed once the lane merges.

### Application shell — `src.flet_app`

The entry point of the Flet GUI. It builds the main window with a navigation
sidebar and a content area; it defines no feature logic of its own.

- `NavSection` — frozen dataclass describing one sidebar entry (its label and
  the pane it shows).
- `FletApp` — the window shell: a `NavigationRail` sidebar plus the content
  area. Its `on_change` handler reads `e.control.selected_index` and mounts
  the selected pane.
- `main(page: ft.Page) -> None` — the handler passed to `flet.run`; builds
  and runs the `FletApp` shell for a Flet page.

Run it from the repository root:

```bash
uv run python src/flet_app.py
```

### Panes and theme

Each pane is a thin presentation shell over the shared data layer:

- `src.flet_connections` — Connection Manager pane. Exports `ConnectionPane`,
  `ConnectionEditorDialog`, `TOPOLOGY_LABELS`. Reuses
  `src.connection.ui.manager.ConnectionManager` and
  `src.connection.ui.editor.ConnectionEditorController` for profile
  management, validation and topology selection.
- `src.flet_key_browser` — Key Browser + value inspector pane. Exports
  `KeyBrowserPane`. Renders a `KeyValue` snapshot from
  `src.key_browser.KeyBrowser.get_value`, capped at `MAX_VALUE_ITEMS = 500`
  items so a huge collection never freezes the UI.
- `src.flet_command_runner` — Command Runner pane. Exports
  `CommandRunnerPane`, `CommonCommandsProvider`, `COMMON_COMMANDS`. Wires
  `src.command_runner.integration.build_command_console` (completion,
  history, execution) into the Flet page.
- `src.flet_visualization` — Visualization pane. Exports `VisualizationPane`,
  `DEFAULT_REFRESH_SECONDS = 5.0`. Drives
  `src.visualization.live_dashboard.VisualizationController` and renders its
  Matplotlib figures as PNG.
- `src.flet_monitoring` — Monitoring pane (Pub/Sub + slow log). Exports
  `MonitoringPane`, `DEFAULT_POLL_SECONDS = 0.25`, `MAX_TRANSCRIPT_LINES =
  500`. Reuses `src.visualization.pubsub_widget.PubSubWidget` and
  `src.visualization.slowlog_widget.SlowLogWidget`.
- `src.flet_settings` — Settings pane. Exports `SettingsPane` (theme toggle +
  persistence transparency).
- `src.flet_theme` — Flet theme manager. Exports `FletThemeManager`, a subclass
  of `src.visualization.theme_manager.ThemeManager` that inherits the full M9
  contract and relocates the settings file; plus `build_theme`,
  `apply_theme_to_page`, `theme_mode_for`, `default_settings_path`, `THEMES`,
  `AVAILABLE_THEMES`, `DEFAULT_THEME = "light"`, `THEME_KEY`, `SETTINGS_PATH`.

### Lane-new data-layer modules

Two `src.visualization` modules were added on this lane to back the
Visualization pane; both are pure data/collection logic with no Flet imports:

- `src.visualization.live_dashboard` — exports `VisualizationController`,
  `render_figure_png(fig, *, dpi=110) -> bytes` (headless Agg encode),
  `DEFAULT_WINDOW = 40`.
- `src.visualization.metrics` — exports `scan_keyspace`,
  `server_info_summary`, `bucket_ttl`, `format_uptime`, `KeyspaceSnapshot`,
  `TTL_BUCKETS`. `scan_keyspace` caps the described keys
  (`DEFAULT_MAX_KEYS = 2000`) and flags the snapshot `truncated` rather than
  stalling the UI.

## Application launcher — `src/packaging/launcher.py`

Owned by **packaging** (MANIFEST section 4). This is the frozen-application
entry script referenced by `src/packaging/pyinstaller.spec`; it deliberately
contains **no application logic**. Because `src/packaging/` must not be
imported as the top-level package `packaging` (it would shadow the PyPI
distribution of that name), the launcher is consumed as a **script**, either
directly or from a frozen build:

```bash
python src/packaging/launcher.py --version   # prints: redis_explorer 0.1.0
pyinstaller --noconfirm src/packaging/pyinstaller.spec   # build (from repo root)
```

### Command-line interface

| Flag              | Effect                                       |
| ----------------- | -------------------------------------------- |
| `--version`, `-V` | Print `redis_explorer <version>` and exit 0. |
| *(none)*          | Hand over to the GUI via `launch_gui()`.     |

Unrecognised arguments are ignored (`parse_known_args`), so flags intended
for the GUI are not rejected here. Program name: `redis_explorer`.

### Functions

```python
def get_version() -> str
def launch_gui() -> int
def main(argv: list[str] | None = None) -> int
```

- `get_version()` resolves the version in this order: embedded build-time
  module `_redis_explorer_version.__version__` (generated by
  `pyinstaller.spec`, frozen builds only), then `[project] version` from the
  nearest `pyproject.toml` walking up from the source tree, then the marker
  string `"0.0.0+unknown"`. The single source of truth is `pyproject.toml`
  (MANIFEST section 3, interface 4).
- `launch_gui()` probes GUI entry candidates in order - module `main`
  function `main`, then module `src.main` function `main` - inserts the repo
  root and `src/` on `sys.path` when unfrozen, calls the first callable
  found, and returns its result if it is an `int` (otherwise 0). If no entry
  point is found it prints a diagnostic to stderr naming the contract and
  returns **3**.
- `main(argv=None)` implements the CLI above; suitable for embedding in a
  spec file or tests.

### Exit-code contract

| Code          | Meaning                                                            |
| ------------- | ------------------------------------------------------------------ |
| `0`           | Version printed, or GUI entry point returned success (`None`/`0`). |
| *GUI-defined* | Whatever integer the GUI `main()` returns is propagated.           |
| `3`           | GUI entry point not found (application core not present).          |

### GUI entry contract (packaging <-> core-development)

The application core exposes `main()` in `src/main.py`, importable as
`main` once `src/` is on `sys.path`. The launcher
(`src/packaging/launcher.py`) probes the candidates `main` then `src.main`
and hands over to the first callable found. Exit code **3** remains the
diagnostic for a missing or degraded entry (see the exit-code contract
above). This boundary is the MANIFEST section 4 interface between the
*packaging* and *core-development* profiles; changing it requires updating
both `launcher.py` and this reference together.

## Inter-module contracts (MANIFEST section 3)

| Contract                       | Surface                                                   | Stable guarantee                                                                                                     |
| ------------------------------ | --------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| GUI entry point                | `src/main.py::main()` probed by the launcher              | Module/function names are the contract; changing them requires updating both sides.                                  |
| Snapshot format                | `"version": 1` JSON with SHA-256 digest (`export_import`) | Bump `version` on any format change; readers must reject unknown versions.                                           |
| Widget message schemas         | `PubSubWidget` / `SlowLogWidget` dict shapes above        | Formalised in `MANIFEST_CONTRACTS_M7.md`; covered by the test suite at the CI coverage gate (>= 90%).                |
| Version single source of truth | `[project] version` in `pyproject.toml` + `uv.lock`       | Runtime version reporting (`launcher.get_version`) and PyInstaller builds derive from it; never hard-code elsewhere. |

## Error handling summary

| Module                             | Raises                                               | Notes                                                                                                                                        |
| ---------------------------------- | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `src.connection.topology`          | `TopologyConfigError`, discovery/resolution errors   | All derive from `TopologyError`; `TopologyConfigError` is also a `ValueError` and its messages are UI-safe.                                  |
| `src.command_runner.export_import` | `ValueError` (all failure modes)                     | Original errors chained via `raise ... from`; catch this one exception type to handle every snapshot problem.                                |
| `src.visualization.*` widgets      | `ImportError` at import time only (redis-py missing) | Runtime connection failures never propagate: widgets reconnect (Pub/Sub honours `reconnect_delay`, slow log re-polls after `poll_interval`). |
| `src/packaging/launcher.py`        | No exceptions from its public functions              | Failures are reported via stderr diagnostics and exit codes (0 / 3 / GUI result).                                                            |

## Versioning and release notes

The API surface tracks the application's releases: versions follow Semantic
Versioning with entries in `CHANGELOG.md` (Keep a Changelog format). Current
state: `pyproject.toml` declares version `0.1.0`; `CHANGELOG.md` records the
`v1.0.0` release entry describing the shipped public APIs documented above
(export/import backend, monitoring widgets, packaging launcher).

*Placeholder:* when a release introduces breaking or additive changes to any
public symbol in this reference, add a row below **and** a matching
`CHANGELOG.md` entry before tagging the release.

| Version         | API changes                                                                        |
| --------------- | ---------------------------------------------------------------------------------- |
| *(placeholder)* | No versioned API changes recorded yet beyond the initial surface documented above. |

---

Maintained by the **documentation** profile (MANIFEST section 4). Update this
file in the same change that adds, renames, or removes any public symbol.
