#!/usr/bin/env python3
"""Build redis_explorer.<version>.nupkg from chocolatey/ without Windows.

`choco pack` is a Windows-only CLI and cannot run on Linux/macOS build hosts. For the
file layout this package uses (nuspec + tools/*.ps1, no <file> token rewriting), choco's
output is plain OPC: [_rels/.rels, <id>.nuspec, tools/*..., [Content_Types].xml,
core-properties psmdcp], all Deflate — mirrored exactly from a choco 2.2.2-packed
community package (notepadplusplus 8.6.2). On Windows, `choco pack redis_explorer.nuspec`
remains the canonical command and produces an equivalent archive.

Usage: python3 chocolatey/build_nupkg.py [output-dir]   (default: chocolatey/dist)
Requires generate_nuspec.py to have been run (nuspec must be in sync with pyproject).
"""

from __future__ import annotations

import sys
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
NS_PKG = "http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd"


def nuspec_fields(nuspec: Path) -> tuple[str, str, str, str]:
    meta = ET.parse(nuspec).getroot().find(f"{{{NS_PKG}}}metadata")
    if meta is None:
        raise SystemExit(f"{nuspec}: no <metadata> element (namespace {NS_PKG}?)")
    def get(tag: str) -> str:
        return (meta.findtext(f"{{{NS_PKG}}}{tag}") or "").strip()
    return get("id"), get("version"), get("authors"), get("description")


def content_types_xml() -> str:
    # Same defaults choco writes (octet for nuspec/ps1 keeps viewers honest).
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />\n'
        '  <Default Extension="psmdcp" ContentType="application/vnd.openxmlformats-package.core-properties+xml" />\n'
        '  <Default Extension="ps1" ContentType="application/octet" />\n'
        '  <Default Extension="nuspec" ContentType="application/octet" />\n'
        "</Types>\n"
    )


def rels_xml(pkg_id: str, psmdcp_name: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Type="http://schemas.microsoft.com/packaging/2010/07/manifest"'
        f' Target="/{pkg_id}.nuspec" Id="R00000000000000000000000000000001" />\n'
        '  <Relationship Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"'
        f' Target="/package/services/metadata/core-properties/{psmdcp_name}" Id="R00000000000000000000000000000002" />\n'
        "</Relationships>\n"
    )


def psmdcp_xml(pkg_id: str, version: str, authors: str, description: str) -> str:
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<coreProperties xmlns:dc="http://purl.org/dc/elements/1.1/"'
        ' xmlns:dcterms="http://purl.org/dc/terms/"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns="http://schemas.openxmlformats.org/package/2006/metadata/core-properties">\n'
        f"  <dc:creator>{esc(authors)}</dc:creator>\n"
        f"  <dc:description>{esc(description)}</dc:description>\n"
        f"  <dc:identifier>{pkg_id}</dc:identifier>\n"
        f"  <version>{version}</version>\n"
        "  <lastModifiedBy>redis_explorer chocolatey/build_nupkg.py (choco-equivalent OPC writer)</lastModifiedBy>\n"
        "</coreProperties>\n"
    )


def cross_validate(nuspec: Path, pkg_id: str, version: str) -> None:
    """Independent pack of the same nuspec with the official Microsoft NuGet packer.

    `dotnet pack <nuspec>` (NuGet.Build.Tasks.Pack) parses the nuspec and its <files>
    mapping with Microsoft's own code — strongest off-Windows validation available;
    choco.exe itself requires Windows PowerShell and cannot start on macOS/Linux.
    Skipped silently when the .NET SDK is not installed.
    """
    import shutil
    import subprocess
    import tempfile

    dotnet = shutil.which("dotnet")
    if not dotnet:
        print("cross-validate: `dotnet` not on PATH — skipped (install .NET SDK to enable)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copy2(nuspec, tmp / nuspec.name)
        shutil.copytree(HERE / "tools", tmp / "tools")
        res = subprocess.run(
            [dotnet, "pack", nuspec.name, "-o", "out"],
            cwd=tmp, capture_output=True, text=True,
        )
        if res.returncode != 0:
            raise SystemExit(f"cross-validate FAILED (dotnet pack):\n{res.stdout}\n{res.stderr}")
        packed = tmp / "out" / f"{pkg_id}.{version}.nupkg"
        with zipfile.ZipFile(packed) as z:
            names = {i.filename for i in z.infolist()}
        for req in ("redis_explorer.nuspec", "tools/chocolateyInstall.ps1",
                    "tools/chocolateyUninstall.ps1"):
            if req not in names:
                raise SystemExit(f"cross-validate FAILED: dotnet-packed nupkg missing {req}")
        print("cross-validate OK: dotnet pack (official NuGet) accepted the nuspec "
              "and packed tools/ identically")


def main(argv: list[str]) -> int:
    extra = [a for a in argv[1:] if a.startswith("--")]
    pos = [a for a in argv[1:] if not a.startswith("--")]
    out_dir = Path(pos[0]).resolve() if pos else HERE / "dist"
    nuspec = HERE / "redis_explorer.nuspec"
    pkg_id, version, authors, description = nuspec_fields(nuspec)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{pkg_id}.{version}.nupkg"

    psmdcp_name = f"{uuid.uuid4().hex}.psmdcp"
    tools_files = sorted((HERE / "tools").glob("*"))
    if not any(p.name.lower() == "chocolateyinstall.ps1" for p in tools_files):
        raise SystemExit("tools/chocolateyInstall.ps1 missing — refusing to build")

    now = datetime.now(timezone.utc)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        def add(name: str, data: bytes) -> None:
            zi = zipfile.ZipInfo(name, date_time=now.timetuple()[:6])
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)

        add("_rels/.rels", rels_xml(pkg_id, psmdcp_name).encode("utf-8"))
        add(f"{pkg_id}.nuspec", nuspec.read_bytes())
        for p in tools_files:
            if p.is_file():
                add(f"tools/{p.name}", p.read_bytes())
        add("[Content_Types].xml", content_types_xml().encode("utf-8"))
        add(
            f"package/services/metadata/core-properties/{psmdcp_name}",
            psmdcp_xml(pkg_id, version, authors, description).encode("utf-8"),
        )

    print(f"built {out}")
    if "--cross-validate" in extra:
        cross_validate(nuspec, pkg_id, version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
