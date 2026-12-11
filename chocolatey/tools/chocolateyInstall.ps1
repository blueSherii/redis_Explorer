$ErrorActionPreference = 'Stop'

# redis_explorer Chocolatey installer — contract chocolatey_contract.md rev 3, §2–§3.
# Downloads the Windows x64 GitHub Release executable — the bare one-file PyInstaller
# build published as the v0.1.0 asset redis_explorer-v0.1.0-windows-x64.exe (user
# decision 2026-12-11 waived the zip-asset gate; the release carries no Windows zip) —
# and places it as redis_explorer.exe in this package's tools\ directory
# (portable-package convention). Chocolatey auto-shims every .exe in tools\ into
# C:\ProgramData\chocolatey\bin, which is on the system PATH — no machine-PATH edits
# and no elevation beyond Chocolatey itself (contract §3).

$version  = '0.1.0'  # keep in sync with pyproject.toml via chocolatey/generate_nuspec.py

$toolsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$exeName  = "redis_explorer-v$version-windows-x64.exe"
$exeUrl   = "https://github.com/blueSherii/redis_Explorer/releases/download/v$version/$exeName"

# SHA-256 of the *published* release asset — never a locally built binary
# (contract §4.4). Source: release sidecar redis_explorer-v0.1.0-windows-x64.exe.sha256,
# cross-checked against SHA256SUMS.txt and a fresh full download of the asset
# (2026-12-11, t_2a21ace2).
$exeSha256 = '58e75a77ee0af21b423f2f3d96d85e427702e5183a4f2e7a06a236bf985d7745'

Get-ChocolateyWebFile -PackageName 'redis_explorer' `
    -FileFullPath (Join-Path $toolsDir 'redis_explorer.exe') `
    -Url64bit $exeUrl `
    -Checksum64 $exeSha256 `
    -ChecksumType64 'sha256' | Out-Null