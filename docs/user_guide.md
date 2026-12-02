# Redis Explorer User Guide

---

## Release Notes

*Placeholder for release notes – to be filled during the release cycle.*

---

## Introduction

Redis Explorer is a cross-platform desktop GUI application that lets you
explore, query, and manage Redis instances. It supports standalone
servers, Redis Cluster, and Sentinel topologies, with TLS and ACL
authentication.

With Redis Explorer you can:

- Manage connections to many Redis instances from one place using the
  Connection Manager.
- Browse keys in a tree view, search and filter them, edit TTLs, and
  delete keys.
- Inspect and edit values for common Redis types in the value inspector.
- Run Redis commands interactively with auto-completion, history, and
  syntax highlighting.
- Visualise memory usage, key distribution, and TTL patterns as charts.
- Monitor Pub/Sub traffic and the slow log in real time.
- Export keys to JSON snapshots and import them back into any instance.
- Switch between light and dark themes.

Redis Explorer is distributed as a Python package on PyPI, as standalone
executables built with PyInstaller for Windows, macOS, and Linux, and
through Homebrew and Chocolatey.

For architecture details and contribution guidelines, see the Developer
Guide (`docs/developer_guide.md`).

## Installation

### Prerequisites

- Python 3.9+ installed (not needed for standalone executables).
- `git` for installing from a source checkout.
- Network access to the Redis instance(s) you want to explore.

### Install from PyPI

```bash
pip install redis-explorer
```

This installs the command-line entry point `redis-explorer`, which
launches the GUI.

### Install with Homebrew (macOS and Linux)

```bash
brew install redis-explorer
```

### Install with Chocolatey (Windows)

```powershell
choco install redis-explorer
```

### Standalone executable

Pre-built binaries are available on the GitHub releases page. Download
the archive for your platform, extract it, and run the `redis-explorer`
executable. No Python installation is required. Each release archive is
published with a SHA-256 checksum file; verify the checksum before use.

### First launch

Run `redis-explorer` from a terminal, or open the application shortcut
created by your package manager. On first start the connection list is
empty; add your first server with **Connections → Add New**.

## Configuration

Settings and saved connections live in the user configuration file at
`~/.redis_explorer/config.json`. The file is created automatically on
first start and can be edited manually while the application is closed.

### Connection Manager

- Open **Connections → Add New**.
- Choose the topology: **Standalone**, **Cluster**, or **Sentinel**.
- Provide host and port (defaults to `6379` for standalone instances).
- Optionally configure TLS and ACL credentials, as described below.
- Click **Test Connection**; a green indicator confirms success.
- Saved connections appear in the sidebar. Select one and click
  **Connect** to open it, **Edit** to change it, or **Remove** to
  delete it.

### TLS

- Enable **Use TLS** in the connection dialog.
- Specify `ca.pem`, `cert.pem`, and `key.pem` as required by your
  server. Client certificates are optional for CA-only verification.
- Use the test button to confirm the handshake before saving.

### ACL authentication

- Enter the **Username** and **Password** fields. The UI masks
  passwords.
- Leave the username empty for legacy `requirepass`-only servers.
- Insufficient key or command permissions are reported as server errors
  while you use the application.

## Core Features

### Key Browser

- Tree view of keys with folders representing prefixes.
- Search by key name pattern and filter by data type.
- Edit TTL directly on a key; set `-1` to remove the expiration.
- Delete single keys or multi-selected groups after confirmation.

### Value Inspector

Selecting a key in the Key Browser opens its value in the inspector:

- String values are shown in an editor matched to the data type and can
  be edited directly.
- Hashes, lists, sets, and sorted sets are listed field by field;
  sorted sets also show each member's score.
- Streams show their metadata (length, last id) alongside recent
  entries.
- The inspector header reports the key type and remaining TTL.

### Command Runner

- Interactive console with auto-completion and syntax highlighting.
- History navigation via ↑/↓ arrows.
- Results are rendered in an output pane that preserves the raw reply
  structure.

### Data Visualisation

- Memory usage chart, key distribution histogram, and TTL heatmap.
- Powered by Matplotlib; charts refresh in real time.

### Cluster and Sentinel Support

- Automatic discovery of Cluster nodes and Sentinel masters.
- Fail-over handling shows the current primary.

### Real-time Monitoring

- Pub/Sub viewer displays live messages on channels you subscribe to.
- Slow-log viewer lists recent slow commands.

### Export and Import

#### Exporting keys

1. Open **File → Export** or click the **Export** button in the toolbar.
2. In the dialog, select the keys or key patterns you wish to export.
3. Choose a destination folder and a file name (default
   `export_<timestamp>.json`).
4. Click **Save**.

The application writes a JSON file containing an array of objects:

```json
[
  {
    "key": "user:123",
    "type": "hash",
    "ttl": 3600,
    "value": {}
  },
  {
    "key": "session:abc",
    "type": "string",
    "ttl": -1,
    "value": "xyz"
  }
]
```

- A `ttl` of `-1` indicates the key has no expiration.
- Supported Redis types: string, list, set, sorted set, hash, and
  stream (metadata only).
- Binary values are base64-encoded in the JSON to keep the file
  text-based.

#### Importing keys

1. Choose **File → Import** or the **Import** toolbar button.
2. Select a JSON file produced by the Export feature (or compatible
   format).
3. Review the preview table; you can deselect individual entries.
4. Click **Import**. The application writes each key to the connected
   Redis instance.
5. Errors (for example, type mismatches or permission denied) are
   reported per key; successful keys remain imported.

#### How export and import work

- Export uses the `SCAN` command internally to iterate over selected
  keys without blocking the server.
- Import performs batched `PIPELINE` writes (default batch size 100) to
  improve throughput.
- Both operations respect the current connection's TLS and ACL settings.
- Large exports (more than 10,000 keys) may produce files up to several
  hundred MB; ensure sufficient disk space.
- Import stops at the first fatal error for a key but continues with
  the other keys; failed keys are listed when the run finishes.

### Theme Switching

- Open the **View → Theme** menu and choose **Light** or **Dark**. The
  shortcut `Ctrl+T` (Windows/Linux) or `⌘T` (macOS) toggles the theme
  instantly.
- The chosen theme is saved in `~/.redis_explorer/config.json` under
  the `"theme"` key and applied automatically on startup.
- Light theme uses a bright background with dark text for readability
  in well-lit environments; dark theme applies a dark background with
  light text, reducing eye strain in low-light conditions. Custom
  themes can be added by editing the `"custom_themes"` array in the
  config file, following the documented JSON schema.

## Troubleshooting

- **Cannot connect**: verify host and port, that the server is reachable
  (for example with `redis-cli ping`), and that a local firewall or
  security group is not blocking the connection.
- **TLS handshake failures**: confirm the certificate paths match your
  server's TLS configuration and that the certificates have not expired.
- **Authentication errors** (`WRONGPASS` or `NOPERM`): check the ACL
  username and password, and confirm the user is permitted to run the
  commands you are using.
- **GUI freezes**: ensure a long-running command has not blocked the
  application; restart it if it stays unresponsive.
- **Missing charts**: install `matplotlib` (`pip install matplotlib`).
- **Export fails**: check write permissions of the destination directory
  and available disk space.
- **Import errors**: fix mismatched entries in the JSON file or deselect
  them in the preview table, then run the import again.

## Known Limitations

- Redis Explorer is a desktop application only; there is no web-based or
  mobile interface.
- Visualisation is limited to the built-in charts; advanced analytics
  and database migration tools are out of scope.
- Streams are exported with their metadata only (length, last id);
  message bodies are not included in snapshots.

---

This guide is maintained in the Redis Explorer repository under `docs/`.
If you find errors or missing coverage, please open an issue.
