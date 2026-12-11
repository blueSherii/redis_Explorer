# Chocolatey package: redis_explorer

Contract: [`../chocolatey_contract.md`](../chocolatey_contract.md) rev 3 — portable-package
install: `chocolateyInstall.ps1` downloads the Windows x64 GitHub Release executable
(`redis_explorer-v<version>-windows-x64.exe`, bare one-file PyInstaller build) and places
it as `redis_explorer.exe` in the package `tools\` directory; Chocolatey's auto-shim puts
it on PATH via `C:\ProgramData\chocolatey\bin`. No machine-PATH edits (contract §3).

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

## Publishing gates (contract §4) — ALL CLOSED for v0.1.0 (t_2a21ace2, 2026-12-11)

1. ~~Zip release asset~~ — superseded by user decision (2026-12-11, Gate B waived): the
   installer downloads the **published bare exe** `redis_explorer-v<version>-windows-x64.exe`
   instead; no Windows zip is produced.
2. Tag `v0.1.0` pushed — release live with the exe + `.exe.sha256` sidecar + `SHA256SUMS.txt`.
3. Real `-Checksum64` committed in `tools/chocolateyInstall.ps1`:
   `58e75a77ee0af21b423f2f3d96d85e427702e5183a4f2e7a06a236bf985d7745`
   (= published sidecar == `SHA256SUMS.txt` == fresh download of the asset).
4. Final smoke — `.github/workflows/push-chocolatey.yml`: preflight gate (asset published +
   checksum matches) → `choco pack` → `choco push` → community-feed `choco install` +
   PATH shim + `--version` + clean uninstall on a Windows runner.
