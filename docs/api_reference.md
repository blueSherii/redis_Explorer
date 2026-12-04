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
| ----                                                       | ----                                                             | ----                                                |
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
| ----                                  | ----                       | ----                                                                                  |
| `src/command_runner/export_import.py` | core-development           | `export_selected_keys()`, `import_snapshot()`, `validate_snapshot()`                  |
| `src/visualization/pubsub_widget.py`  | data-visualization         | `PubSubWidget` (subscribe/poll API)                                                   |
| `src/visualization/slowlog_widget.py` | data-visualization         | `SlowLogWidget` (poll/filter API)                                                     |
| `src/packaging/launcher.py`           | packaging                  | CLI `redis_explorer [--version]`; functions `main()`, `launch_gui()`, `get_version()` |

The sections below document each symbol's parameters, return values,
exceptions, contracts, and verified usage examples.
