# Redis Explorer Project Manifest

## §1 Goal and Scope
**Goal**: Build a cross‑platform desktop GUI application for exploring, querying, and managing Redis instances.

**In‑Scope**:
- Tkinter‑based GUI with connection manager, key browser, value inspector.
- Support for standalone, Redis Cluster, and Sentinel topologies.
- TLS and ACL authentication.
- Data visualisation (memory usage, key distribution, TTL analysis) using Matplotlib.
- Real‑time monitoring (Pub/Sub, slow log).
- Export/Import of key snapshots.
- Automated testing, CI/CD, and packaging (PyInstaller, Homebrew, Chocolatey, PyPI).
- Comprehensive documentation.

**Out‑of‑Scope**:
- Web‑based Redis explorer.
- Mobile applications.
- Advanced analytics beyond basic visualisation.
- Database migration tools.

## §2 Architecture
```
/Users/sherif/lab/redis_Explorer/
├── kanban.json          # Kanban board configuration
├── PROGRESS.md          # Progress tracking file
├── docs/                # Documentation
│   ├── user_guide.md
│   ├── developer_guide.md
│   └── api_reference.md
├── src/                 # Source code
│   ├── connection/       # Redis connection manager (core-development)
│   ├── key_browser/     # Key browser UI (core-development)
│   ├── command_runner/  # Interactive command runner (core-development)
│   ├── visualization/    # Charts & monitoring widgets (data-visualization)
│   ├── packaging/        # PyInstaller scripts (packaging)
│   └── tests/           # pytest suite (testing)
└── .github/workflows/  # CI/CD pipelines (cicd)
```
Each top‑level directory is owned exclusively by a single agent (see §4).

## §3 Interfaces Between Agents
1. **File‑based contracts**: `MANIFEST.md`, `kanban.json`, `PROGRESS.md`.
2. **Git workflow**: Pull requests for code changes; issues for coordination.
3. **Memory service**: `qdrant-memory` – agents load/shared memories before work.
4. **Dependency file**: `pyproject.toml` – agents add Python libs, then run `uv sync`.
5. **Event hooks**: Agents signal completion by updating `PROGRESS.md` and moving kanban tasks.

## §4 Team
| Profile (kebab‑case) | Role | Owns Directory | Does |
|----------------------|------|----------------|------|
| core-development     | Primary Python developer | src/connection, src/key_browser, src/command_runner | Implement core GUI features, maintain main branch |
| data-visualization   | Visualization specialist | src/visualization | Build Matplotlib charts, Pub/Sub and slow‑log widgets |
| packaging            | Packaging lead | src/packaging | Configure PyInstaller, create installers, manage distribution |
| documentation        | Docs author | docs/ | Write user guide, developer guide, API reference |
| testing              | QA engineer | src/tests | Write unit/integration tests, enforce coverage |
| cicd                 | CI/CD engineer | .github/workflows/ | Maintain GitHub Actions, automate tests and releases |

## §5 Milestones
- **M1: Project Setup** – MANIFEST, kanban, PROGRESS, basic dependencies.
- **M2: Connection Manager** – UI for adding/editing/testing connections (incl. TLS/ACL).
- **M3: Key Browser** – Tree view, search, filter, delete, TTL edit.
- **M4: Command Runner** – Interactive console with auto‑completion, history, syntax highlighting.
- **M5: Visualisation Core** – Memory usage chart, key distribution, server info dashboard.
- **M6: Topology Support** – Cluster discovery, Sentinel monitoring, fail‑over handling.
- **M7: Real‑time Monitoring** – Pub/Sub monitor, slow‑log viewer.
- **M8: Export/Import** – JSON snapshot export/import.
- **M9: Theme Switching** – Dark/light theme toggle.
- **M10: Documentation** – Complete user guide, developer guide, API reference.
- **M11: Testing & CI** – Full test suite, 90%+ coverage, CI pipelines.
- **M12: Packaging & Release** – PyInstaller executables, PyPI, Homebrew, Chocolatey, release notes.

## §6 Working Agreement
- All tests must pass before a task is marked *Done*.
- Small, focused commits; never edit another agent's directory directly.
- For cross‑directory changes, create linked parent→child tasks and comment via `kanban_comment @<lead-agent>`.
- Update `PROGRESS.md` after each *Done*.
- Use `qdrant-memory` to read/write shared memories.
- Add any new Python library to `pyproject.toml` and run `uv sync` before using it.
- Agents communicate via GitHub Issues/PRs and the kanban board.

**RULES**: Read this `MANIFEST.md` first, stay within owned directories, keep tests green, commit small, update `PROGRESS.md`.
