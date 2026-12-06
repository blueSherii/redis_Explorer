# CI/CD Workflows Manifest

Committed under contract clause 5 of kanban card `t_e7fe9748` (connection
validation contract extraction). This file indexes the GitHub Actions
pipelines in this directory; the workflow YAML remains the executable source
of truth. Owned by `cicd` per MANIFEST §4 — update it whenever a workflow is
added or its gates change.

| Workflow | File | Triggers | Gates |
|---|---|---|---|
| CI | `ci.yaml` | push / PR → `main` | ruff lint (E4,E7,E9,F, repo-wide, hard gate); pytest matrix on Python 3.11–3.13 with live-fixture `redis-server` provisioned; coverage floor 90 (`--cov=src --cov=src/packaging`, `.coveragerc`); `coverage.xml` uploaded per version (missing artifact = error). |
| Build binaries | `build-binaries.yml` | push → `main` | PyInstaller binaries per OS matrix (Python 3.12); `redis-server` provisioned before pytest steps. |
| Verify binaries | `verify-binaries.yml` | push → `main` | Smoke-verifies built binaries across the OS matrix. |
| Validate Chocolatey package | `validate-chocolatey.yml` | push → `main` | Builds and validates the Windows `.nupkg` (windows-latest + ubuntu checks). |
| Release | `release.yaml` | release events | Single-publish flow with checksums and CHANGELOG notes across OS matrix. |

Live-Redis test fixtures spawn an ephemeral `redis-server` and hard-fail
without the binary ("fail loudly, never skip") — the distro package is
installed by the workflows that run the suite; no test is skipped or
deselected in any pipeline.
