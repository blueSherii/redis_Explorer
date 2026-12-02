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
- Export selected keys to a JSON snapshot.
- Import JSON files to restore data.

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
