# Redis Explorer

Redis Explorer is a cross-platform desktop GUI for exploring, querying,
and managing Redis instances on Linux, macOS, and Windows. It supports
standalone servers, Redis Cluster, and Sentinel topologies, with TLS and
ACL authentication, and is built on Tkinter, redis-py, and Matplotlib.

## Features

### Connection Manager

- Save, edit, delete, and test connection profiles from one place.
- Connect to standalone servers, Redis Cluster, or Sentinel-managed
  masters; TLS and ACL (username/password) credentials are first-class
  on every topology.
- Profiles persist as a versioned JSON file at
  `~/.redis_explorer/connections.json`, written atomically with
  owner-only permissions because profiles may contain passwords.

### Key Browser

- Browse keys in a tree view backed by non-blocking `SCAN` iteration.
- Search by case-insensitive substring or Redis glob pattern.
- Inspect key details (type and remaining TTL) and delete keys.

### Command Console

- Run Redis commands interactively against the connected instance.
- Auto-completion, persistent command history
  (`~/.redis_explorer/command_history.json`), and Pygments-based
  syntax highlighting.

### Export / Import

- Export keys to deterministic JSON snapshots with a SHA-256 integrity
  hash, and import them back into any instance.
- Imports are validated and applied through batched `PIPELINE` writes;
  tampered snapshots are rejected.
- Known limitation: Redis streams export metadata only (length and last
  ID), not message bodies.

### Real-Time Monitoring

- Pub/Sub monitor and slow-log viewer on the Monitoring tab, started
  manually and designed never to block the GUI thread.
- Point the monitor at any host and port; filter slow-log entries by
  minimum duration and substring.

### Charts

- Memory-usage and key-distribution charts (Matplotlib) in a standalone
  chart dashboard with manual or automatic refresh.

### Theming

- Light and dark themes via the View menu; the choice persists across
  restarts, and the status bar shows the active theme.

## Requirements

- Python 3.11 or newer with Tkinter support (on Debian/Ubuntu, install
  the `python3-tk` package).
- [uv](https://docs.astral.sh/uv/) (recommended) or pip for dependency
  management.
- Network access to the Redis instance(s) you want to explore.

Runtime dependencies (installed automatically): `redis>=5.0`,
`matplotlib>=3.8`, `pygments>=2.17`.

## Installation

### From source (recommended)

```bash
git clone https://github.com/blueSherii/redis_Explorer.git
cd redis_Explorer
uv sync
```

`uv sync` installs the runtime and development dependencies declared in
`pyproject.toml` (pinned by `uv.lock`).

If you prefer plain pip, create a virtual environment and install the
three runtime dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install redis matplotlib pygments
```

### Packaged distributions (in progress)

The repository contains a PyInstaller spec and launcher, a Homebrew
formula, a Chocolatey package, and GitHub Actions release workflows.
The `v1.0.0` tag is published on GitHub, but prebuilt binary assets are
not attached to the release yet, and nothing is published on PyPI,
Homebrew, or Chocolatey. Until those channels are live, run Redis
Explorer from source as described above.

## Running the Application

From the repository root:

```bash
uv run python -m src.main
```

Or, with the dependencies installed in an active environment:

```bash
python -m src.main
```

Both forms must be run from the repository root — the application
imports its packages as `src.*`.

### First launch

No connections are saved on a fresh start:

1. Open the **Connections** tab and click **Add** (or use
   **File ▸ Add Connection Profile…**).
2. Choose the topology (standalone, Cluster, or Sentinel), enter the
   host and port, and add TLS/ACL credentials if your server requires
   them.
3. Click **Test** to verify the connection, then **Connect**.
4. The **Keys** tab activates once connected, and the **Console** tab
   runs commands against the live connection.

## Configuration

- `~/.redis_explorer/connections.json` — saved connection profiles
  (versioned JSON; atomic writes; owner-only `0600` permissions).
- `~/.redis_explorer/command_history.json` — console command history.
- `settings.json` in the application root (the repository root when
  running from source) — theme choice under the `"theme"` key.

## Development

```bash
uv sync                      # runtime + dev dependencies (pytest, pytest-cov)
uv run pytest -q             # full test suite
uv run pytest -q --cov=src   # with a coverage report
```

- The suite includes live-Redis fixtures; Docker-backed Cluster and
  Sentinel integration tests (marked `docker`) run wherever a Linux
  container daemon is available.
- Lint gate (as enforced in CI): `uvx ruff@0.8.6 check --select E4,E7,E9,F .`
- Documentation site: `uv run --with mkdocs mkdocs build` renders
  `site/` from `docs/`.

### Project structure

```text
src/
├── main.py            # GUI entry point (four-tab application window)
├── connection/        # profiles, topology handling, editor dialog
├── key_browser/       # SCAN-based key browser and tree UI
├── command_runner/    # console, completion, history, export/import
├── visualization/     # charts, Pub/Sub and slow-log widgets, themes
├── ui/                # standalone chart dashboard
├── packaging/         # PyInstaller launcher and spec
└── tests/             # pytest suite
docs/                  # user guide, developer guide, API reference
scripts/               # screenshot capture and release-notes helpers
homebrew/              # Homebrew formula (packaging)
chocolatey/            # Chocolatey package (packaging)
.github/workflows/     # CI, binary builds, release automation
```

## Documentation

- **User Guide** — installing and using the app:
  [`docs/user_guide.md`](docs/user_guide.md)
- **Developer Guide** — architecture and contribution workflow:
  [`docs/developer_guide.md`](docs/developer_guide.md)
- **API Reference** — the public Python API of the `src/` packages:
  [`docs/api_reference.md`](docs/api_reference.md)

## Contributing

Read [`MANIFEST.md`](MANIFEST.md) and the
[Developer Guide](docs/developer_guide.md) before contributing. Keep
commits small and focused, add new dependencies to `pyproject.toml`
(running `uv sync` afterwards), and make sure the test suite passes
before opening a pull request.

## License

This project is licensed under the MIT License — see
[LICENSE](LICENSE).
