# API Reference

This document specifies the public API surface of **Redis Explorer** as scoped
by `MANIFEST.md` sections 1-4 (Goal and Scope, Architecture, Interfaces
Between Agents, Team). Every symbol documented here exists on `main` and each
usage example has been executed against the source tree; planned modules
without code yet are listed explicitly as having no public API.

It is intended for developers integrating with or extending core
functionality, and for agents honouring the ownership boundaries of
MANIFEST section 4.

## Scope and MANIFEST coverage

MANIFEST section 1 lists the project's in-scope feature set; the table maps
each feature group to its public API and current status on `main`:

| Feature (MANIFEST section 1)                               | Public API                                                       | Status                                              |
| ---------------------------------------------------------- | ---------------------------------------------------------------- | --------------------------------------------------- |
| Export/import of key snapshots (M8)                        | `src.command_runner.export_import`                               | Implemented, pytest-covered                         |
| Real-time monitoring: Pub/Sub (M7)                         | `src.visualization.pubsub_widget.PubSubWidget`                   | Implemented, contract in `MANIFEST_CONTRACTS_M7.md` |
| Real-time monitoring: slow log (M7)                        | `src.visualization.slowlog_widget.SlowLogWidget`                 | Implemented, contract in `MANIFEST_CONTRACTS_M7.md` |
| Packaging / distribution entry point (M12)                 | `src/packaging/launcher.py`                                      | Implemented (PyInstaller entry script)              |
| Connection manager GUI, TLS/ACL, Cluster/Sentinel (M2, M6) | Planned under `src/connection/`                                  | No public API yet                                   |
| Key browser and value inspector (M3)                       | Planned under `src/key_browser/`                                 | No public API yet                                   |
| Interactive command console with history (M4)              | `src/command_runner/`: export/import only today, console planned | No public API yet                                   |
| Data visualisation charts: memory, distribution, TTL (M5)  | `src/visualization/`: monitoring widgets today, charts planned   | No public API yet                                   |
| Theme switching (M9)                                       | Fixtures only in `src/tests/test_theme.py`                       | No production module or public API yet              |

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
| `src/command_runner/export_import.py` | core-development           | `export_selected_keys()`, `import_snapshot()`, `validate_snapshot()`                  |
| `src/visualization/pubsub_widget.py`  | data-visualization         | `PubSubWidget` (subscribe/poll API)                                                   |
| `src/visualization/slowlog_widget.py` | data-visualization         | `SlowLogWidget` (poll/filter API)                                                     |
| `src/packaging/launcher.py`           | packaging                  | CLI `redis_explorer [--version]`; functions `main()`, `launch_gui()`, `get_version()` |

The sections below document each symbol's parameters, return values,
exceptions, contracts, and verified usage examples.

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
    "exported_at": "2026-12-02T14:30:00Z",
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
  point exists yet it prints a diagnostic to stderr naming the contract and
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

The application core must expose `main()` in `src/main.py`, importable as
`main` once `src/` is on `sys.path`. Until that module exists, packaged
builds start, report version, and exit 3 with a clear message instead of
crashing. This boundary is the MANIFEST section 4 interface between the
*packaging* and *core-development* profiles; changing it requires updating
both `launcher.py` and this reference together.

## Inter-module contracts (MANIFEST section 3)

| Contract                       | Surface                                                   | Stable guarantee                                                                                                     |
| ------------------------------ | --------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| GUI entry point                | `src/main.py::main()` probed by the launcher              | Launcher exit code 3 until implemented; keep the module/function names or update both sides.                         |
| Snapshot format                | `"version": 1` JSON with SHA-256 digest (`export_import`) | Bump `version` on any format change; readers must reject unknown versions.                                           |
| Widget message schemas         | `PubSubWidget` / `SlowLogWidget` dict shapes above        | Formalised in `MANIFEST_CONTRACTS_M7.md`; covered by the test suite at the CI coverage gate (>= 90%).                |
| Version single source of truth | `[project] version` in `pyproject.toml` + `uv.lock`       | Runtime version reporting (`launcher.get_version`) and PyInstaller builds derive from it; never hard-code elsewhere. |

## Error handling summary

| Module                             | Raises                                               | Notes                                                                                                                                        |
| ---------------------------------- | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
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
