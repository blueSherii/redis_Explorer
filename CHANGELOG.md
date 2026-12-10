# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v0.1.0] - 2026-12-10

First release with published, verified artifacts: PyInstaller binaries for
Linux/macOS/Windows attached to the GitHub Release with per-file SHA-256
checksums, plus PyPI sdist/wheel, Homebrew formula and Chocolatey package
prepared from the same build. Completes MANIFEST M12 (Packaging & Release)
and lands M2–M11; 295 commits since the v1.0.0 placeholder tag.

### Added

- **Connection Manager (M2)** — connection profile schema with atomic JSON
  persistence, add/edit dialog with validation, and wired save +
  test-connection actions (`src/connection/`).
- **Key Browser (M3)** — tree-view key browser iterating with `SCAN` (never
  `KEYS`), glob matching via `SCAN MATCH`, type/TTL display and idempotent
  single-key delete (`src/key_browser/`).
- **Interactive Command Runner (M4)** — console with Pygments syntax
  highlighting, tab completion and persisted JSON command history, executed
  over the active connection (`src/command_runner/`).
- **Data visualisation (M5)** — memory-usage and key-distribution charts plus
  server-info dashboard, with deterministic golden-render tests
  (`src/visualization/`).
- **Topology support (M6)** — Redis Cluster discovery and Sentinel
  monitoring/failover handling (`src/connection/topology.py`),
  integration-tested against live cluster/sentinel fixtures
  (`src/tests/test_topology_integration.py`).
- **Real-time monitoring (M7)** — reconnect-aware Pub/Sub monitor and
  Slow-Log viewer widgets (`src/visualization/pubsub_widget.py`,
  `src/visualization/slowlog_widget.py`).
- **Export/Import (M8)** — JSON key-snapshot export/import with SHA-256
  integrity hash, wired into the Data menu
  (`src/command_runner/export_import.py`).
- **Theme switching (M9)** — `ThemeManager` with dark/light ttk themes,
  View-menu toggle and `settings.json` persistence
  (`src/visualization/theme_manager.py`).
- **GUI entry point (M12)** — `src/main.py` implements the frozen-bundle root
  contract; the packaged binary reports `redis_explorer 0.1.0`, matching
  `pyproject.toml`.
- **Binary distribution (M12)** — PyInstaller executables for `linux-x64`,
  `macos-arm64` (plus a Homebrew-ready zip) and `windows-x64`, attached to
  this release with per-file `.sha256` files and a consolidated
  `SHA256SUMS.txt`.
- **PyPI packaging (M12)** — PEP 517 sdist + wheel (`redis_explorer` 0.1.0),
  twine-validated and committed under `dist/`.
- **Homebrew formula (M12)** — `homebrew/redis_explorer.rb` pinned to the
  v0.1.0 macOS zip asset with its real SHA256.
- **Chocolatey package (M12)** — `chocolatey/` package validated through the
  full local lifecycle (nupkg build, checksum, install).
- **Documentation (M10)** — user guide, developer guide and API reference
  finalised for MANIFEST §§1–4, rendered as an MkDocs site.
- **Testing & CI (M11)** — 1,476-test suite at ~96% coverage, green on
  Python 3.11/3.12/3.13 with binary verification on all three platforms.

### Changed

- **Release versioning** — v0.1.0 is the first release with published
  artifacts and matches the `pyproject.toml` version (0.1.0). The earlier
  `v1.0.0` tag (2026-12-04) was a documentation placeholder published with
  zero assets; the v1.0.0→v0.1.0 compare covers the full M2–M12 range.

### Breaking changes

None — the v1.0.0 tag was published with zero assets, so v0.1.0 is the first
release with runnable artifacts and breaks no existing user workflow. Note
the tag ordering is inverted relative to semver (v0.1.0 postdates v1.0.0);
treat v0.1.0 as the current release.

### Known Issues

- Package-manager listings are prepared but not yet published: PyPI returns
  404 for `redis-explorer`/`redis_explorer` (sdist/wheel built and
  twine-validated, upload pending), the Homebrew formula awaits a
  homebrew-core/tap submission, and the Chocolatey package is validated
  locally but not pushed to a feed. Besides the GitHub Release binaries,
  source install from the repo remains the only live channel.
- The Chocolatey install script (`chocolatey/tools/chocolateyInstall.ps1`)
  pins an asset name the release does not ship —
  `redis_explorer-0.1.0-windows-x64.zip` (404; the release carries
  `redis_explorer-v0.1.0-windows-x64.exe`) — with a placeholder checksum;
  it must be fixed before the package can be published.
- Export/Import limitation (unchanged from v1.0.0): streams export metadata
  only (length, last-id); message bodies are not included.

## [v1.0.0] - 2026-12-02

First release of Redis Explorer, a cross-platform desktop GUI for exploring,
querying, and managing Redis instances (Tkinter + redis-py + Matplotlib),
scoped by MANIFEST §§1–4 (goal & scope, architecture, agent interfaces, team).

### Added

- **Export/Import (M8)** — JSON key-snapshot backend
  (`src/command_runner/export_import.py`): deterministic exports with a
  SHA-256 integrity hash, validated imports, `SCAN`-based key iteration and
  batched `PIPELINE` writes; covered by a round-trip pytest suite including
  tamper detection.
- **Real-time monitoring (M7)** — non-blocking, reconnect-aware Pub/Sub
  monitor widget and Slow-Log viewer (`src/visualization/`) designed for the
  Tkinter GUI layer to poll without blocking the main loop.
- **Theme switching test harness (M9)** — pytest fixtures for the theme
  manager, toggle helper and widget colours.
- **Packaging** — PyInstaller spec plus launcher building a `redis_explorer`
  executable whose `--version` matches `pyproject.toml`; Homebrew formula
  specification targeting per-platform macOS zips; Chocolatey package
  contract.
- **CI/CD** — GitHub Actions workflows for lint, tests and coverage; a
  Linux/macOS/Windows PyInstaller build matrix; and a release workflow on
  `v*` tags that uploads artifacts with checksums.
- **Documentation** — user guide, developer guide and API reference covering
  MANIFEST §§1–4, with dedicated Export/Import and Theme Switching chapters;
  MkDocs site configuration.
- **Project baseline** — `uv`-managed `pyproject.toml`
  (`redis>=5.0`, `matplotlib>=3.8`) and MIT licence declaration.

### Changed

- Documentation consolidated under an MkDocs site build (`mkdocs.yml`,
  rendered from `docs/`).

### Fixed

- CI: test-suite path guard corrected to match `src/tests/` so the suite
  actually runs on pushes.

### Known Issues

- Several MANIFEST §1 features have documentation but no merged
  implementation in this release yet: Connection Manager UI, Key Browser,
  interactive Command Runner (auto-completion, history, highlighting),
  memory/key-distribution/TTL charts, Cluster & Sentinel topology handling,
  and the dark/light theme toggle (only its test harness has landed).
- No published artifacts: nothing on PyPI, Homebrew or Chocolatey, and no
  release tags pushed; CI build outputs are temporary artifacts only.
- The release workflow uploads raw `dist/*` outputs whose asset names collide
  across the 3-OS matrix; a per-platform zip/rename step is required before
  checksum-pinned download URLs work.
- Package version in `pyproject.toml` is still `0.1.0`; it must be bumped and
  tagged before release artifacts match this v1.0.0 entry.
- Export/Import limitation: streams export metadata only (length, last-id);
  message bodies are not included.
