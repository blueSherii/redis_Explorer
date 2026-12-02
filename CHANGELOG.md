# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
- `pyproject.toml` declares `license-files = ["LICENSE"]`, but the `LICENSE`
  text file is not yet committed, so packaging builds from a clean checkout
  will fail to resolve licence metadata.
- Package version in `pyproject.toml` is still `0.1.0`; it must be bumped and
  tagged before release artifacts match this v1.0.0 entry.
- Export/Import limitation: streams export metadata only (length, last-id);
  message bodies are not included.
