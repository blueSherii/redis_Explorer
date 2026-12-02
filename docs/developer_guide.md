# Redis Explorer Developer Guide

---

## Release Notes

*Placeholder for release notes – to be filled during the release cycle.*

---

## Introduction

This guide describes how to set up a development environment, understand the project structure, follow coding conventions, run tests, contribute changes, and extend the codebase. It aligns with **MANIFEST.md** sections §1‑§4.

## Development Environment Setup

1. **Prerequisites**
   - macOS 27.2.1 (or Linux) with **Python 3.9+** installed.
   - **git** for source control.
   - **uv** (or **pip**) for dependency management.
2. **Clone the repository**
   ```bash
   git clone https://github.com/your-org/redis_Explorer.git
   cd redis_Explorer
   ```
3. **Create a virtual environment**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```
4. **Install dependencies**
   ```bash
   uv sync   # reads pyproject.toml and installs exact versions
   ```
5. **IDE configuration**
   - Enable **black**, **ruff**, and **isort** for formatting and linting.
   - Use the provided **.vscode/settings.json** (if present) or configure your editor to run `ruff check` on save.

## Project Structure (from MANIFEST §2)

```
redis_Explorer/
├── docs/                # Documentation (owned by documentation profile)
│   ├── user_guide.md
│   ├── developer_guide.md   <-- you are reading this
│   └── api_reference.md
├── src/                 # Source code (owned by core-development profile)
│   ├── connection/      # Connection manager
│   ├── key_browser/     # Key browser UI
│   ├── command_runner/  # Interactive console
│   ├── visualization/   # Matplotlib charts
│   ├── packaging/       # PyInstaller scripts
│   └── tests/           # pytest suite (owned by testing profile)
├── .github/workflows/  # CI/CD pipelines (cicd profile)
├── PROGRESS.md          # Progress tracking file
├── MANIFEST.md          # Project contract (read first!)
└── kanban.json          # Kanban board configuration
```

Each top‑level directory is owned by a single agent as defined in **MANIFEST §4**. Do not edit directories owned by other profiles without creating a linked parent→child kanban task.

## Coding Conventions

- **Style**: Follow **PEP 8**; `black` enforces line length 88.
- **Imports**: Sorted alphabetically, grouped by stdlib, third‑party, project modules (`isort`).
- **Naming**:
  - Modules & packages: `snake_case`.
  - Classes: `PascalCase`.
  - Functions & variables: `snake_case`.
- **Docstrings**: Google style; required for all public callables.
- **Type hints**: Mandatory for function signatures; `mypy --strict` runs in CI.
- **Linting**: `ruff check src/` must pass with zero errors before committing.

## Testing Workflow (MANIFEST §3 Interface 1 & §6 Rule)

1. **Run the test suite**
   ```bash
   pytest -q
   ```
2. **Add new tests** under `src/tests/` for any new functionality.
3. **Coverage**: CI enforces ≥ 90 % coverage (`coverage run -m pytest` then `coverage report`).
4. **Local verification**: Ensure all tests pass locally before opening a PR.

## Contribution Process

1. **Create a feature branch**
   ```bash
   git checkout -b feat/<short-description>
   ```
2. **Make small, focused commits** (≤ 20 lines each). Do not modify files owned by other agents.
3. **Run lint & tests** locally.
4. **Push and open a Pull Request** targeting `main`.
5. **Link the PR to a kanban task** by adding the task ID in the PR description.
6. **Review**: Assigned reviewer runs CI; after approval, merge.
7. **Update PROGRESS.md**: The reviewer adds a line `✅ <task-id> – <description>`.

## Extending / Maintaining Features (MANIFEST §§1‑4)

- **New GUI component**: Add code under the appropriate `src/` sub‑directory owned by the core‑development profile. Create a child kanban task for any cross‑directory changes.
- **Visualization update**: Modify `src/visualization/` and add unit tests in `src/tests/visualization/`.
- **Packaging change**: Edit `src/packaging/` and bump version in `pyproject.toml`.
- **Documentation**: Update `docs/` files; ensure the developer guide stays in sync with MANIFEST.

When a change touches multiple owned directories, comment on the current task with `@<profile>` and create linked child tasks using `kanban_create`.

---

*End of Developer Guide*
