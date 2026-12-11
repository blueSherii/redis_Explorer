$ErrorActionPreference = 'Stop'

# redis_explorer Chocolatey uninstaller — contract chocolatey_contract.md rev 3, §3.
# Chocolatey removes the whole package directory (tools\redis_explorer.exe included) and
# deletes the auto-shim from C:\ProgramData\chocolatey\bin on its own. No registry state
# was created at install. User connection configs under %APPDATA% are left in place by
# design. This script only sweeps leftovers a mid-install failure could have dropped.

$toolsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition

Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $toolsDir 'redis_explorer.exe')
Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $env:TEMP 'redis_explorer-v*-windows-x64.exe')