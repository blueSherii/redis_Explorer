# Chocolatey package: redis_explorer

Contract: [`../chocolatey_contract.md`](../chocolatey_contract.md) rev 2 — portable-package
install: `chocolateyInstall.ps1` downloads the Windows x64 GitHub Release zip, unpacks
`redis_explorer.exe` into the package `tools\` directory; Chocolatey's auto-shim puts it on
PATH via `C:\ProgramData\chocolatey\bin`. No machine-PATH edits (contract §3).

## Authoring workflow (any OS)

```bash
python3 chocolatey/generate_nuspec.py          # regenerate nuspec from pyproject.toml
python3 chocolatey/generate_nuspec.py --check  # CI drift check (version + install script)
python3 chocolatey/build_nupkg.py [out-dir]    # .nupkg build without Windows (see below)
python3 chocolatey/build_nupkg.py --cross-validate  # also re-pack with `dotnet pack`
```

`--cross-validate` re-packs the same nuspec with the official Microsoft NuGet packer
(NuGet.Build.Tasks.Pack via the .NET SDK) — strongest off-Windows validation available;
skipped with a notice when no `dotnet` is on PATH.

`redis_explorer.nuspec` is generated — never hand-bump version/description/authors;
change `pyproject.toml` `project.version` and re-run the generator.

## Packing truth table

| Command | Where it runs | Status |
|---|---|---|
| `choco pack redis_explorer.nuspec` (canonical, Windows) | Windows + Chocolatey CLI | `choco.exe` hard-requires the Windows PowerShell assembly and cannot start on Linux/macOS/mono — verified 2026-12-03 (ReflectionTypeLoadException on `System.Management.Automation`). |
| `python3 build_nupkg.py` (equivalent OPC writer) | any | Mirrors choco 2.2.2's own archive layout byte-for-structure (`_rels/.rels`, nuspec, `tools/*`, `[Content_Types].xml`, core-properties psmdcp, all Deflate — compared against the published notepadplusplus 8.6.2 nupkg). The resulting package installs cleanly with the real NuGet client (`nuget install redis_explorer -Source <dir>`). |

## Publishing gates (contract §4 — do NOT push to chocolatey.org before)

1. `release.yaml` gains the zip/rename step producing
   `redis_explorer-<version>-windows-x64.zip` (single entry `redis_explorer.exe`) — owner cicd.
2. Tag `v0.1.0` pushed.
3. Replace the all-zero `-Checksum64` placeholder in `tools/chocolateyInstall.ps1` with the
   SHA-256 of the **published** zip asset (same rule as `homebrew/redis_explorer.rb`).
4. Final smoke on a Windows runner: `choco pack && choco install redis_explorer --source .`
   then `redis_explorer.exe --version` from PATH equals the pyproject version.
