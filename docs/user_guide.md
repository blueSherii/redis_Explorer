# Redis Explorer User Guide

---

## Release Notes

*Placeholder for release notes – to be filled during the release cycle.*

---

## Introduction

Redis Explorer is a cross‑platform desktop GUI application that lets you explore, query, and manage Redis instances. It supports standalone servers, Redis Cluster, and Sentinel topologies, with TLS and ACL authentication.

## Installation

### Prerequisites
- Python 3.9+ installed.
- `git` for cloning the repository.

### Quick install via pip
```bash
pip install redis-explorer
```
This installs the command‑line entry point `redis-explorer` which launches the GUI.

### Standalone executable (Windows/macOS/Linux)
Pre‑built binaries are available on the GitHub releases page. Download the appropriate archive, extract, and run the `redis-explorer` executable.

## Configuration

### Connection Manager
- Open **Connections → Add New**.
- Provide host, port, and optionally TLS certificate paths and ACL username/password.
- Test the connection; a green indicator confirms success.

### TLS & ACL
- TLS: enable **Use TLS** and specify `ca.pem`, `cert.pem`, `key.pem`.
- ACL: enter **Username** and **Password** fields. The UI masks passwords.

## Core Features

### Key Browser
- Tree view of keys with folders representing prefixes.
- Search, filter by type, edit TTL, delete keys.

### Command Runner
- Interactive console with auto‑completion and syntax highlighting.
- History navigation via ↑/↓ arrows.

### Data Visualisation
- Memory usage chart, key distribution histogram, TTL heatmap.
- Powered by Matplotlib; charts refresh in real time.

### Topology Support
- Automatic discovery of Cluster nodes and Sentinel masters.
- Fail‑over handling shows current primary.

### Real‑time Monitoring
- Pub/Sub viewer displays live messages.
- Slow‑log viewer lists recent slow commands.

### Export / Import

## Exporting keys

1. Open **File → Export** or click the **Export** button in the toolbar.
2. In the dialog, select the keys or key patterns you wish to export.
3. Choose a destination folder and a file name (default `export_<timestamp>.json`).
4. Click **Save**. The tool creates a JSON file containing an array of objects:
   ```json
   [
     {"key": "user:123", "type": "hash", "ttl": 3600, "value": {...}},
     {"key": "session:abc", "type": "string", "ttl": -1, "value": "xyz"}
   ]
   ```
   - `ttl` of `-1` indicates the key has no expiration.
   - Supported Redis types: string, list, set, sorted set, hash, stream (metadata only).

## Importing keys

1. Choose **File → Import** or the **Import** toolbar button.
2. Select a JSON file produced by the Export feature (or compatible format).
3. Review the preview table; you can deselect individual entries.
4. Click **Import**. The application writes each key to the connected Redis instance.
5. Errors (e.g., type mismatches, permission denied) are reported per‑key; successful keys remain imported.

## API notes

- The underlying implementation resides in `src/command_runner/export_import.py`.
- Export uses the `SCAN` command internally to iterate over selected keys without blocking the server.
- Import performs batched `PIPELINE` writes (default batch size 100) to improve throughput.
- Both operations respect the current connection's TLS and ACL settings.
- Large exports ( > 10 000 keys) may produce files up to several hundred MB; ensure sufficient disk space.
- Import aborts on the first fatal error but continues with other keys; the exit code is non‑zero if any key failed.

## Limitations

- Streams are exported with only their metadata (length, last‑id); message bodies are not included.
- Binary values are base64‑encoded in the JSON to keep the file text‑based.

### Theme Switching
### Theme Switching

- **Selection**: Open the **View → Theme** menu and choose **Light** or **Dark**. A keyboard shortcut `Ctrl+T` (Windows/Linux) or `⌘T` (macOS) toggles the theme instantly.
- **Persistence**: The chosen theme is saved in the user configuration file `~/.redis_explorer/config.json` under the key "theme". On startup the application reads this setting and applies the saved theme automatically.
- **Understanding**: Light theme uses a bright background with dark text for optimal readability in well‑lit environments. Dark theme applies a dark background with light text, reducing eye strain in low‑light conditions and saving battery on OLED displays. Custom themes can be added by editing the "custom_themes" array in the config file, following the documented JSON schema.

## Troubleshooting

- **Cannot connect**: Verify host/port, TLS certificates, and ACL credentials.
- **GUI freezes**: Ensure Python event loop is not blocked; restart the application.
- **Missing charts**: Install `matplotlib` (`pip install matplotlib`).
- **Export fails**: Check write permissions of the destination directory.

---

*End of User Guide*
