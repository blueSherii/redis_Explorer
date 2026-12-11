#!/usr/bin/env python3
"""Generate chocolatey/redis_explorer.nuspec from pyproject.toml (contract §1, §5).

Single version source: `project.version` in pyproject.toml — the nuspec is never
hand-bumped. Field values come from chocolatey_contract.md rev 2. The generator also
verifies that the version pinned inside tools/chocolateyInstall.ps1 matches, so the
download URL cannot silently lag a release.

Usage: python3 chocolatey/generate_nuspec.py [--check]
  --check  verify generated content is up to date and scripts in sync (exit 1 on drift)
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent          # <root>/chocolatey
ROOT = HERE.parent
PYPROJECT = ROOT / "pyproject.toml"
NUSPEC = HERE / "redis_explorer.nuspec"
INSTALL_PS1 = HERE / "tools" / "chocolateyInstall.ps1"

REPO = "https://github.com/blueSherii/redis_Explorer"
DESCRIPTION_TEMPLATE = """Cross-platform desktop GUI for exploring, querying, and managing Redis instances (Tkinter + redis-py + Matplotlib).

Windows x64 portable package: downloads the official GitHub Release Windows x64 executable (one-file PyInstaller build) and places it as redis_explorer.exe in the package tools directory. Chocolatey auto-shims it into C:\\ProgramData\\chocolatey\\bin (already on PATH). Python, redis-py, matplotlib and Tcl/Tk are bundled by PyInstaller — zero runtime dependencies."""

TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<!-- GENERATED FILE by chocolatey/generate_nuspec.py from pyproject.toml — never hand-bump
     version/description/authors here; run the generator instead. Contract:
     chocolatey_contract.md rev 3 (§1 fields, §2 asset URL, §3 tools-dir + auto-shim).
     Schema namespace 2013/05: byte-identical to what choco 2.2.2 itself emits inside
     published .nupkg files (verified against community.chocolatey.org package archive),
     and accepted by the NuGet package reader. -->
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>redis_explorer</id>
    <version>{version}</version>
    <title>Redis Explorer</title>
    <authors>{authors}</authors>
    <owners>{authors}</owners>
    <licenseUrl>https://opensource.org/licenses/MIT</licenseUrl>
    <copyright>Copyright \u00a9 2026 Sherif Labib</copyright>
    <requireLicenseAcceptance>false</requireLicenseAcceptance>
    <projectUrl>{repo}</projectUrl>
    <projectSourceUrl>{repo}</projectSourceUrl>
    <packageSourceUrl>{repo}/tree/main/chocolatey</packageSourceUrl>
    <!-- releaseNotesUrl intentionally absent: choco's nuspec 2013/05 XSD rejects it
         as an invalid <metadata> child (choco pack exit=1). The changelog URL is
         carried inside <releaseNotes> below, so no information is lost. -->
    <!-- iconUrl omitted: no icon asset yet (contract \u00a71 DECISION, do not hotlink). -->
    <description>{description}</description>
    <summary>{summary}</summary>
    <releaseNotes>Redis Explorer {version} \u2014 initial Chocolatey package. Full changelog: {repo}/blob/main/CHANGELOG.md</releaseNotes>
    <tags>redis gui explorer database tkinter matplotlib</tags>
    <!-- Contract \u00a72: onefile PyInstaller build bundles everything; no runtime deps. -->
    <dependencies />
  </metadata>
  <!-- File mapping: tools\\ sits next to this nuspec and packs verbatim; nothing else. -->
  <files>
    <file src="tools\\**" target="tools" />
  </files>
</package>
"""


def read_project() -> dict:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    proj = data["project"]
    authors = ", ".join(a["name"] for a in proj.get("authors", []))
    return {
        "version": proj["version"],
        "summary": proj["description"].strip(),
        "authors": authors or "Redis Explorer team",
    }


def render(fields: dict) -> str:
    return TEMPLATE.format(
        version=fields["version"],
        authors=fields["authors"],
        repo=REPO,
        description=DESCRIPTION_TEMPLATE,
        summary=fields["summary"],
    )


def check_install_script(version: str) -> list[str]:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    m = re.search(r"^\$version\s*=\s*'([^']+)'", text, re.MULTILINE)
    if not m:
        return ["tools/chocolateyInstall.ps1: no $version constant found"]
    if m.group(1) != version:
        return [
            f"tools/chocolateyInstall.ps1 pins {m.group(1)!r} but pyproject says {version!r}"
        ]
    return []


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    fields = read_project()
    rendered = render(fields)

    problems = check_install_script(fields["version"])
    if not check:
        NUSPEC.write_text(rendered, encoding="utf-8")
    elif NUSPEC.read_text(encoding="utf-8") != rendered:
        problems.append(f"{NUSPEC.relative_to(ROOT)} is stale; run generate_nuspec.py")

    if problems:
        for p in problems:
            print(f"DRIFT: {p}", file=sys.stderr)
        return 1
    action = "in sync with" if check else "wrote"
    print(f"{NUSPEC.name}: {'checked' if check else 'generated'} — version {fields['version']}")
    print(f"nuspec {action} pyproject.toml project.version={fields['version']}; install script version matches.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
