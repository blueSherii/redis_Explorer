# Redis Explorer Developer Guide

This guide is the entry point for anyone contributing code to Redis
Explorer. Read `MANIFEST.md` (repo root) first — it is the project
contract. This guide expands on MANIFEST §1 (Goal and Scope), §2
(Architecture), §3 (Interfaces Between Agents), and §4 (Team), and adds
environment setup, conventions, testing, contribution, and extension
guidance.

## Goal and Scope (MANIFEST §1)

Redis Explorer is a cross-platform desktop GUI application for
exploring, querying, and managing Redis instances.

**In scope for contributors:**

- Tkinter-based GUI: connection manager, key browser, value inspector.
- Topologies: standalone, Redis Cluster, and Sentinel.
- TLS and ACL authentication.
- Data visualisation (memory usage, key distribution, TTL analysis)
  using Matplotlib.
- Real-time monitoring: Pub/Sub and slow log.
- Export/import of key snapshots (JSON).
- Automated testing, CI/CD, and packaging (PyInstaller, Homebrew,
  Chocolatey, PyPI).
- Comprehensive documentation.

**Out of scope — do not build these:** web-based explorer, mobile
apps, advanced analytics beyond basic visualisation, or database
migration tools.

## Development Environment Setup

1. **Prerequisites**
   - Python **3.11+** (`pyproject.toml` sets `requires-python >=3.11`;
     CI tests 3.11, 3.12, and 3.13). Tkinter ships with the standard
     library — on Linux you may need the `python3-tk` package.
   - **git** for source control.
   - **[uv](https://docs.astral.sh/uv/)** for dependency management.
2. **Clone the repository**

   ```bash
   git clone https://github.com/blueSherii/redis_Explorer.git
   cd redis_Explorer
   ```

3. **Install dependencies** — `uv sync` reads `pyproject.toml`,
   resolves `uv.lock`, and creates `.venv/`:

   ```bash
   uv sync                 # runtime + dev dependencies
   source .venv/bin/activate
   ```

4. **Add a new Python library** (MANIFEST §3, interface 4): add it to
   `pyproject.toml` (`[project.dependencies]`, or the `dev` group under
   `[dependency-groups]`) and run `uv sync` before importing it in any
   module. Never install packages into the venv alone — CI runs
   `uv sync --frozen-lockfile` and will fail if the lockfile is stale.

5. **Run the app locally**

   ```bash
   uv run python -m src.command_runner   # or the package you changed
   ```

6. **IDE setup**: enable `ruff` for linting and format-on-save; Google
   style docstrings render best. No editor config is committed — keep
   changes tool-agnostic.

## Project Structure (MANIFEST §2)

```text
redis_Explorer/
├── MANIFEST.md          # Project contract — read first
├── PROGRESS.md          # Progress tracking (updated on every Done)
├── kanban.json          # Kanban board configuration
├── pyproject.toml       # Single dependency file (uv-managed)
├── mkdocs.yml           # Docs site build (user/developer/API guides)
├── docs/                # Documentation              [documentation]
│   ├── user_guide.md
│   ├── developer_guide.md   <-- you are reading this
│   └── api_reference.md
├── src/
│   ├── connection/      # Redis connection manager  [core-development]
│   ├── key_browser/     # Key browser UI            [core-development]
│   ├── command_runner/  # Interactive command runner [core-development]
│   ├── visualization/   # Charts & monitoring widgets [data-visualization]
│   ├── packaging/       # PyInstaller scripts        [packaging]
│   └── tests/           # pytest suite               [testing]
└── .github/workflows/   # CI/CD pipelines            [cicd]
```

Each top-level directory is owned by exactly one agent profile, as
defined in **MANIFEST §4**. Do not edit a directory you do not own —
create a linked parent→child kanban task for the owning profile
instead (see Contribution Process).

> Current status: every directory in the tree above exists on `main` —
> `connection/` landed with M2/M6 and `key_browser/` with M3; the
> cross-cutting widgets (`src/ui/`) hold the topology selector and the
> chart dashboard. The tree above is the contract, not a snapshot.

## Team and Directory Ownership (MANIFEST §4)

| Profile | Role | Owns directory |
| --- | --- | --- |
| core-development | Primary Python developer | `src/connection`, `src/key_browser`, `src/command_runner` |
| data-visualization | Visualization specialist | `src/visualization` |
| packaging | Packaging lead | `src/packaging` |
| documentation | Docs author | `docs/` |
| testing | QA engineer | `src/tests` |
| cicd | CI/CD engineer | `.github/workflows/` |

## Interfaces Between Agents (MANIFEST §3)

1. **File-based contracts**: `MANIFEST.md`, `kanban.json`, and
   `PROGRESS.md` are the authoritative shared state. Check them before
   starting any work.
2. **Git workflow**: pull requests for code changes; GitHub issues for
   coordination. `main` is kept green by CI at all times.
3. **Memory service**: agents read and write shared memories via
   `qdrant-memory` before and after working on a task.
4. **Dependency file**: every Python library lives in
   `pyproject.toml`; run `uv sync` afterwards (see setup step 4).
5. **Event hooks**: work is announced as done by updating
   `PROGRESS.md` and moving the kanban task forward.

## Coding Conventions

- **Style**: PEP 8; `ruff` is the linter wired into CI
  (`uv run ruff check .`). Ruff currently runs in advisory mode, so
  code must still be committed warning-free by author discipline.
- **Imports**: stdlib, third-party, then project modules; sorted.
- **Naming**: `snake_case` for modules/functions/variables,
  `PascalCase` for classes.
- **Docstrings**: Google style on all public callables — they feed
  `docs/api_reference.md`.
- **Type hints**: annotate function signatures; new code targets
  mypy-clean output.
- **Commits**: small and focused (MANIFEST §6). Prefix with the area,
  e.g. `docs:`, `packaging:`, `cicd:`, and reference the kanban task id.

## Testing Workflow

The `testing` profile owns `src/tests/`; every feature lands with
tests there.

1. **Run the suite locally**

   ```bash
   uv run pytest -q
   ```

2. **Run the exact CI gate** (Python 3.11–3.13 matrix; coverage is
   enforced at ≥ 90 %):

   ```bash
   uv run pytest -q --cov=src --cov-report=term-missing \
       --cov-fail-under=90
   ```

3. **Add tests** under `src/tests/` (e.g.
   `src/tests/test_<feature>.py`) for every new behaviour, including
   failure paths.
4. **All tests must pass before a task is marked Done** (MANIFEST §6).
   Never skip, rename, or deselect failing tests to get green.

## Contribution Process

1. Pick up a kanban task; read `MANIFEST.md` and `PROGRESS.md`.
2. Create a feature branch: `git checkout -b feat/<short-description>`.
3. Stay inside the directory your profile owns (MANIFEST §4). For
   cross-directory changes, create linked child tasks for the owning
   profiles and comment `@<profile>` on the kanban thread — never edit
   another agent's files directly.
4. Add any new dependency to `pyproject.toml` + `uv sync`.
5. Run lint and the full test suite locally (see Testing Workflow).
6. Commit in small steps; push and open a pull request against `main`,
   linking the kanban task id in the PR description.
7. After CI passes and the review is approved, merge; then update
   `PROGRESS.md` with one line: `✅ <task-id> – <description>`.

## Extending and Maintaining Features

Route changes by owning directory and milestone (MANIFEST §5):

| Change | Where | Milestone |
| --- | --- | --- |
| Connection manager, TLS/ACL UI | `src/connection/` | M2 |
| Key browser (tree, search, TTL) | `src/key_browser/` | M3 |
| Command console (history, highlighting) | `src/command_runner/` | M4 |
| Charts, dashboards | `src/visualization/` | M5 |
| Cluster/Sentinel discovery + fail-over | `src/connection/`, `src/ui/` | M6 |
| Pub/Sub monitor, slow-log viewer | `src/visualization/` | M7 |
| Snapshot export/import | `src/connection/` + tests | M8 |
| Theme switching (dark/light) | `src/visualization/theme_manager.py` | M9 |
| Installers, PyPI/Homebrew/Chocolatey | `src/packaging/` | M12 |
| Pipelines, release automation | `.github/workflows/` | M11–M12 |
| Docs (user, developer, API) | `docs/` | M10 |

For any change: code in the owning directory, tests in `src/tests/`,
docs updated to match, PR linked to a kanban task.

## Documentation Tooling

The three guides under `docs/` build into the project site via
`mkdocs.yml`:

```bash
uv run --with mkdocs mkdocs build   # renders site/ from all guides
```

Keep this developer guide in sync with `MANIFEST.md`; when a MANIFEST
section changes, the matching section here must be updated in the same
PR.

## Release Process and Release Notes

Releases are cut by the `cicd` and `packaging` profiles via the
workflows in `.github/workflows/` (`release.yaml`,
`build-binaries.yml`); version numbers live in `pyproject.toml` and
change history is kept in `CHANGELOG.md`.

### Release Notes

*Placeholder — release notes for each version are written here during
the release cycle (MANIFEST §5, milestone M12).*
