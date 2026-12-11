# Chocolatey package contract — `redis_explorer` (rev 3)

Task t_b93eee84 (packaging). Ground truth: `MANIFEST.md` §1–§4, `pyproject.toml`,
`src/packaging/pyinstaller.spec`, `.github/workflows/{build-binaries.yml,release.yaml}`,
verified on `main` 2026-12-03. Rev 1 values superseded below; conventions aligned with
`src/packaging/homebrew-spec.md` rev 2 (same release assets).

> **Rev 3 (2026-12-11, t_2a21ace2):** user decision (sherif) waived the Windows zip
> asset gate (§4.1). The installer is redesigned around the **published bare exe**
> `redis_explorer-v<version>-windows-x64.exe` (live in release v0.1.0) with its
> published SHA-256; no Windows zip is produced. §2/§3/§4 updated accordingly.

## §1 Nuspec field contract (`chocolatey/redis_explorer.nuspec`)

| Field | Value | Source / status |
|---|---|---|
| `id` | `redis_explorer` | Card directive; underscores legal in Chocolatey ids. Matches PyInstaller exe base name (spec: "Executable name: redis_explorer"). |
| `title` | `Redis Explorer` | DECISION (human-readable). |
| `version` | `0.1.0` | `project.version` in `pyproject.toml` — single version source; PyInstaller injects it into the exe VERSIONINFO and `redis_explorer.exe --version`. Nuspec must be generated from pyproject at pack time, never hand-bumped. |
| `authors` / `owners` | `Redis Explorer team` | `pyproject.toml` `project.authors`. |
| `copyright` | `Copyright © 2026 Sherif Labib` | LICENSE text (MIT). |
| `licenseUrl` / `<license>` | MIT — `https://opensource.org/licenses/MIT` | `pyproject.toml` `license = "MIT"`, `license-files = ["LICENSE"]`; MIT text (Copyright (c) 2026 Sherif Labib) committed at repo root as of this revision. Rev-1 "verify SPDX identifier" gap CLOSED. |
| `projectUrl` / `projectSourceUrl` | `https://github.com/blueSherii/redis_Explorer` | Remote `git@github.com:blueSherii/redis_Explorer.git`; repo public (verified in homebrew-spec rev 2). Rev-1 "to be filled when available" gap CLOSED. |
| `packageSourceUrl` | `https://github.com/blueSherii/redis_Explorer/tree/main/chocolatey` | DECISION (nuspec will live there). |
| `releaseNotesUrl` | `https://github.com/blueSherii/redis_Explorer/blob/main/CHANGELOG.md` | CHANGELOG.md exists on main. |
| `description` / `summary` | pyproject description: "Cross-platform desktop GUI for exploring, querying, and managing Redis instances (Tkinter + redis-py + Matplotlib)" | Copy verbatim from `pyproject.toml`; keep in sync programmatically. |
| `tags` | `redis gui explorer database tkinter matplotlib` | DECISION. |
| `docs` / iconUrl | omit (no icon asset yet) | DECISION: omit rather than hotlink. |
| `<dependencies>` | none | PyInstaller onefile bundles Python, redis-py, matplotlib and Tcl/Tk; no external runtime, no vcredist (CI smoke check `redis_explorer.exe --version` passes on `windows-latest` without it). |

## §2 Platform & artifact contract

- **Architecture**: Windows x64 only. CI matrix runs `windows-latest`
  (`runner.arch = X64`); no ARM64 leg → declare the package 64-bit; do not claim ARM.
- **Executable**: `redis_explorer.exe` (one-file PyInstaller build, console kept so
  `--version` is visible; smoke gate in build-binaries.yml:
  `./dist/redis_explorer.exe --version`).
- **Release asset URL template** (what `chocolateyInstall.ps1` downloads, rev 3):
  `https://github.com/blueSherii/redis_Explorer/releases/download/v<version>/redis_explorer-v<version>-windows-x64.exe`
  — the bare one-file PyInstaller build published directly by `release.yaml`; no Windows
  zip exists (user decision 2026-12-11 waived the zip gate). The installer places the exe
  in `tools\` as `redis_explorer.exe` (§3).
  ✅ v0.1.0 asset live — sha256 `58e75a77ee0af21b423f2f3d96d85e427702e5183a4f2e7a06a236bf985d7745`
  (published `.exe.sha256` sidecar == `SHA256SUMS.txt` == fresh download of the asset).
- **Rev-1 artifact name corrected**: `redis_explorer-windows-X64.zip` is the
  *ephemeral* CI run-artifact (`actions/upload-artifact@v4`, name
  `redis_explorer-windows-${{ runner.arch }}`) — expires, unusable by Chocolatey. Only
  GitHub Release assets are valid package sources.

## §3 Install & PATH contract

- **Install layout (portable-package convention)**: `chocolateyinstall.ps1` uses
  `Get-ChocolateyWebFile -PackageName redis_explorer -FileFullPath
  "$toolsDir\redis_explorer.exe"` with `-Url64bit` + `-Checksum64`/`-ChecksumType64 sha256`
  (rev 3: checksum = SHA-256 **of the published bare exe asset** — same rule as
  homebrew-spec §2; never a locally built binary). Binary lives at
  `C:\ProgramData\chocolatey\lib\redis_explorer\tools\redis_explorer.exe`.
- **PATH**: satisfied automatically — Chocolatey auto-shims every `.exe` in the
  package's `tools\` directory into `C:\ProgramData\chocolatey\bin`, which is on the
  system PATH. No machine-PATH edits, no Start Menu requirement for v0.1.
- **Rev-1 correction**: the earlier `%ProgramFiles%\redis_explorer\bin` target required a
  custom script and admin elevation; rejected in favour of the standard tools-dir +
  auto-shim layout (less code, convention-compliant). If a Program Files layout is ever
  needed (multi-user GUI install), switch to an NSIS silent installer — out of scope v0.1.
- **Uninstall**: no registry state is created; `chocolateyUninstall.ps1` removes the shim
  automatically with the package. User connection configs (app data) are left in place
  by design.

## §4 Prerequisite gates before publishing — ALL CLOSED (rev 3, 2026-12-11)

1. ~~No usable release asset~~ — CLOSED: user decision (2026-12-11, Gate B waived) — no
   Windows zip is produced; the installer downloads the published bare exe
   `redis_explorer-v<version>-windows-x64.exe` (§2 template).
2. ~~Tag `v0.1.0` not yet pushed~~ — CLOSED: release `v0.1.0` live with the exe +
   `.exe.sha256` sidecar + `SHA256SUMS.txt`.
3. ~~LICENSE not committed~~ — CLOSED: `LICENSE` committed to main.
4. ~~Checksum fill-in~~ — CLOSED: `-Checksum64` in `chocolateyInstall.ps1` is the
   published asset's real sha256 (`58e75a77…d7745` for 0.1.0), verified against the
   sidecar, `SHA256SUMS.txt` and a fresh download — never a locally built binary.

## §5 Acceptance checklist for nuspec authoring (next card)

- [ ] `nuspec` fields §1 generated from pyproject + this contract (no hand-copied version).
- [ ] `chocolateyinstall.ps1` uses §2 URL template + §3 checksum rules; 64-bit only.
- [ ] `choco pack && choco install redis_explorer --source .` on a Windows runner;
      `redis_explorer.exe --version` resolves from PATH and equals pyproject version.
- [ ] Blocked on §4.1/§4.2 for the final smoke install (asset availability).
