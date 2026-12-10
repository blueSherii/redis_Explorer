$ErrorActionPreference = 'Stop'

# redis_explorer Chocolatey installer — contract chocolatey_contract.md rev 2, §2–§3.
# Downloads the Windows x64 GitHub Release zip and unpacks redis_explorer.exe into this
# package's tools\ directory (portable-package convention). Chocolatey auto-shims every
# .exe in tools\ into C:\ProgramData\chocolatey\bin, which is on the system PATH — no
# machine-PATH edits and no elevation beyond Chocolatey itself (contract §3).

$version  = '0.1.0'  # keep in sync with pyproject.toml via chocolatey/generate_nuspec.py

$toolsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$zipName  = "redis_explorer-$version-windows-x64.zip"
$zipUrl   = "https://github.com/blueSherii/redis_Explorer/releases/download/v$version/$zipName"
$zipPath  = Join-Path $env:TEMP $zipName

# PLACEHOLDER checksum (all-zero), same gate as homebrew/redis_explorer.rb: the zip
# Release asset does not exist until release.yaml gains the zip/rename step and tag
# v0.1.0 is pushed (contract §4.1–§4.2). Before publishing, replace with the SHA-256
# of the *published* asset — never a locally built zip (contract §4.4).
$zipSha256 = '0000000000000000000000000000000000000000000000000000000000000000'

Get-ChocolateyWebFile -PackageName 'redis_explorer' `
    -FileFullPath $zipPath `
    -Url64bit $zipUrl `
    -Checksum64 $zipSha256 `
    -ChecksumType64 'sha256' | Out-Null

# Zip contains exactly one entry, redis_explorer.exe at root → tools\redis_explorer.exe.
# Get-ChocolateyUnzip is the real Chocolatey helper (bundled 7z.exe, -aoa overwrite,
# extracts into $toolsDir); no Get-ChocolateyUnpack exists in any choco version.
Get-ChocolateyUnzip -FileFullPath $zipPath `
    -PackageName 'redis_explorer' `
    -Destination $toolsDir

Remove-Item -Force -ErrorAction SilentlyContinue $zipPath
