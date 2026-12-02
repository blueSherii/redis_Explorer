# Chocolatey Package Contract for redis_explorer

- **PackageId**: `redis_explorer`
- **Executable**: `redis_explorer.exe` (one‑file PyInstaller build)
- **Version source**: `project.version` in `pyproject.toml` (currently `0.1.0`)
- **Supported architecture**: Windows x64 (artifact `redis_explorer-windows-X64.zip`)
- **Install directory**: `%ProgramFiles%\\redis_explorer\\bin` (Chocolatey convention `lib\\redis_explorer\\bin`)
- **PATH requirement**: Chocolatey will create a shim in `bin` pointing to the exe, satisfying PATH.
- **Runtime dependencies**: None beyond Windows; the PyInstaller bundle includes Python, `redis-py`, `matplotlib`, and Tkinter.
- **Release metadata** for `.nuspec`:
  - Description: "Cross‑platform desktop GUI for exploring, querying, and managing Redis instances (Tkinter + redis‑py + Matplotlib)"
  - Authors: "Redis Explorer team"
  - License: see `pyproject.toml` (e.g., MIT SPDX identifier)
  - Project URL: to be filled from repository remote when available.

All required fields for authoring `chocolatey/redis_explorer.nuspec` are captured.
