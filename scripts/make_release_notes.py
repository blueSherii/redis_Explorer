#!/usr/bin/env python3
"""Generate GitHub Release notes for a version from CHANGELOG.md.

Extracts the matching '## [<version>]' section verbatim, wraps it with a
short header and a footer that links back to the canonical CHANGELOG.md on
the default branch. Deterministic output for a given (CHANGELOG.md, version)
pair so release bodies can be checksum-verified (kanban t_43a92e79).

Usage:
    python3 scripts/make_release_notes.py [--version v1.0.0] \
        [--repo https://github.com/<owner>/<repo>] [--branch main] [-o OUT.md]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RELEASE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO_URL = "https://github.com/blueSherii/redis_Explorer"


def extract_section(changelog_text: str, version: str) -> str:
    """Return the '## [version]' section body (up to the next same-level heading)."""
    token_re = re.compile(r"^## \[?(?P<ver>[^\]\s]+)\]?")
    target = version.lstrip("v").lower()

    def heading_version(line: str) -> str | None:
        if not line.startswith("## "):
            return None
        m = token_re.match(line)
        return m.group("ver").lstrip("v").lower() if m else None

    lines = changelog_text.splitlines(keepends=True)
    start = None
    for i, line in enumerate(lines):
        if heading_version(line) == target:
            start = i
            break
    if start is None:
        raise SystemExit(f"error: version {version!r} not found in CHANGELOG.md")

    end = len(lines)
    for j in range(start + 1, len(lines)):
        if heading_version(lines[j]) is not None:
            end = j
            break
    return "".join(lines[start:end]).rstrip() + "\n"


def build_notes(section: str, version: str, repo_url: str, branch: str) -> str:
    v = version if version.startswith("v") else f"v{version}"
    changelog_url = f"{repo_url}/blob/{branch}/CHANGELOG.md"
    header = (
        f"# {v}\n\n"
        "Release notes for Redis Explorer — excerpted verbatim from the merged "
        "`CHANGELOG.md` on `main`.\n"
    )
    footer = (
        "---\n\n"
        f"Source of truth: [`CHANGELOG.md`]({changelog_url}) "
        f"(branch `{branch}`, section `[{v}]`).\n\n"
        "Binary distribution assets and package-manager listings are pending "
        "the release gates tracked in the Known Issues above "
        "(version bump, per-platform zips, GUI entry point).\n"
    )
    return f"{header}\n{section}\n{footer}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "Release notes generator").splitlines()[0])
    ap.add_argument("--version", default="v1.0.0")
    ap.add_argument("--changelog", default=str(RELEASE_ROOT / "CHANGELOG.md"))
    ap.add_argument("--repo", default=DEFAULT_REPO_URL)
    ap.add_argument("--branch", default="main")
    ap.add_argument("-o", "--out", help="write output to this file (default: stdout)")
    args = ap.parse_args(argv)

    text = Path(args.changelog).read_text(encoding="utf-8")
    notes = build_notes(extract_section(text, args.version), args.version, args.repo, args.branch)

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(notes, encoding="utf-8")
    else:
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
