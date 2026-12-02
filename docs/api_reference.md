# API Reference

This document provides the public API surface of the **Redis Explorer** project as defined in `MANIFEST.md` sections §1‑4. It is intended for developers integrating or extending the core functionality.

---

## Table of Contents

- [Modules Overview](#modules-overview)
- [Public Classes & Functions](#public-classes--functions)
- [Data Models](#data-models)
- [Error Handling](#error-handling)
- [Versioning & Release Notes](#versioning--release-notes)

---

## Modules Overview

| Module | Description | Public API |
|--------|-------------|-----------|
| `connection` | Manages Redis connections, TLS/ACL handling, and topology discovery. | `ConnectionManager`, `ConnectionConfig`, `connect()`, `disconnect()` |
| `key_browser` | Provides browsing, searching, and manipulation of keys. | `KeyBrowser`, `list_keys()`, `get_key()`, `set_key()`, `delete_key()` |
| `command_runner` | Interactive command execution with history and auto‑completion. | `CommandRunner`, `run_command()` |
| `visualization` | Generates charts for memory usage, key distribution, and TTL analysis. | `ChartBuilder`, `plot_memory_usage()`, `plot_key_distribution()` |
| `packaging` | Build and distribution helpers (PyInstaller, Homebrew, Chocolatey). | `build_executable()`, `create_homebrew_formula()`, `create_chocolatey_package()` |

*Note:* The underlying implementation lives under `src/` directories owned by the respective agents. The APIs listed are stable contracts that other agents or external tools may rely on.

---

## Public Classes & Functions

### `connection`

```python
class ConnectionConfig:
    """Configuration for a Redis connection.

    Attributes:
        host: str – Redis host name or IP.
        port: int – Port number (default 6379).
        password: Optional[str] – Password for authentication.
        tls: bool – Enable TLS.
        acl_user: Optional[str] – ACL username if required.
    """
    ...

class ConnectionManager:
    """High‑level manager handling connections and topology discovery.

    Methods:
        add_connection(config: ConnectionConfig) -> str
        remove_connection(name: str) -> None
        get_connection(name: str) -> redis.Redis
        list_connections() -> List[str]
        discover_topology(name: str) -> TopologyInfo
    """
    ...

def connect(config: ConnectionConfig) -> redis.Redis:
    """Create and return a low‑level Redis client.
    Raises `ConnectionError` on failure.
    """
    ...

def disconnect(client: redis.Redis) -> None:
    """Gracefully close the connection.
    """
    ...
```

### `key_browser`

```python
class KeyBrowser:
    """Utility to explore and manipulate keys.
    
    Methods:
        list_keys(pattern: str = "*") -> List[str]
        get_key(key: str) -> Any
        set_key(key: str, value: Any, ttl: Optional[int] = None) -> None
        delete_key(key: str) -> None
        ttl(key: str) -> Optional[int]
    """
    ...
```

### `command_runner`

```python
class CommandRunner:
    """Runs Redis commands with history and auto‑completion support.
    
    Methods:
        run(command: str) -> CommandResult
    """
    ...
```

### `visualization`

```python
class ChartBuilder:
    """Build Matplotlib charts for various metrics.
    
    Methods:
        plot_memory_usage(data: Mapping[str, int]) -> matplotlib.figure.Figure
        plot_key_distribution(data: Mapping[str, int]) -> matplotlib.figure.Figure
        plot_ttl_histogram(ttls: List[int]) -> matplotlib.figure.Figure
    """
    ...
```

### `packaging`

```python
def build_executable(entry_point: str, output_path: str) -> None:
    """Create a standalone executable using PyInstaller.
    """
    ...
```

---

## Data Models

| Model | Fields |
|-------|--------|
| `TopologyInfo` | `type: str` (cluster, sentinel, standalone), `nodes: List[Dict]` |
| `CommandResult` | `output: str`, `error: Optional[str]`, `exit_code: int` |

---

## Error Handling

All public functions raise the following base exception hierarchy:

```python
class RedisExplorerError(Exception): ...
class ConnectionError(RedisExplorerError): ...
class CommandError(RedisExplorerError): ...
class VisualizationError(RedisExplorerError): ...
```

Consumers should catch `RedisExplorerError` to handle any library‑level failure.

---

## Versioning & Release Notes

*This section is a placeholder for future release notes. When a new version introduces breaking changes or adds new public symbols, update the table below.*

| Version | Changes |
|---------|---------|
| 0.1.0 | Initial public API surface (as documented above). |
| 0.2.0 | Added `visualization` module functions and `packaging` helpers. |
| 0.3.0 | Introduced `TopologyInfo` data model and enhanced `ConnectionManager`. |

---

*Documented by the `documentation` profile.*
