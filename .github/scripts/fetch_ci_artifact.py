#!/usr/bin/env python3
"""Download and unpack the published CI binary artifact for one platform (card t_53c39a0f).

The verification host has no GitHub API credential (artifact-zip downloads return
HTTP 401 there), but hosted runners always get ``GITHUB_TOKEN`` with ``actions: read``,
so the *runner* can download the real artifacts published by ``Build binaries``
(t_8d0dee84) and run the card's checks against those exact bytes.

Selection policy: newest completed+success run of ``build-binaries.yml`` (any event,
main branch). If none exists or the download fails, exit non-zero so the workflow
falls back to building from source — never a silent pass.

Stdlib only; never logs the token. Outputs via $GITHUB_OUTPUT:
  artifact-id, artifact-run-id, source-sha, zip-sha256, zip-size, exe-path
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import urllib.request
import zipfile
from pathlib import Path

API = "https://api.github.com"
WORKFLOW_FILE = "build-binaries.yml"


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _auth(req: urllib.request.Request) -> urllib.request.Request:
    token = env("GH_TOKEN")
    if token:  # unauthenticated works for listing on public repos (local dry runs)
        req.add_header("Authorization", "token " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    return req


class _NoRedirect(urllib.request.HTTPErrorProcessor):
    """Return 3xx responses verbatim so we can drop auth before hitting the signed URL.

    The presigned storage URL behind the redirect must NOT carry an Authorization
    header (some blob backends reject SAS URLs that also have one).
    """

    def http_response(self, request, response):  # noqa: N802
        return response

    https_response = http_response


def api_json(path: str):
    with urllib.request.urlopen(_auth(urllib.request.Request(API + path)), timeout=30) as r:
        return json.load(r)


def download(url: str, dest: Path) -> None:
    opener = urllib.request.build_opener(_NoRedirect)
    resp = opener.open(_auth(urllib.request.Request(url)), timeout=60)
    if resp.status in (301, 302, 303, 307, 308):
        loc = resp.headers.get("Location")
        if not loc:
            raise RuntimeError(f"redirect without Location (status {resp.status})")
        resp.close()
        # Follow the signed URL with NO auth header.
        req = urllib.request.Request(loc)
        resp = urllib.request.urlopen(req, timeout=120)
    if resp.status != 200:
        raise RuntimeError(f"download returned HTTP {resp.status}")
    with dest.open("wb") as fh:
        while chunk := resp.read(1 << 20):
            fh.write(chunk)


def set_output(name: str, value: str) -> None:
    out = env("GITHUB_OUTPUT")
    line = f"{name}={value}\n"
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(line)
    print(f"::set-output-name::{name}::{value[:200]}")


def find_exe(root: Path, name: str) -> Path | None:
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f.lower() == name.lower():
                return Path(dirpath) / f
    return None


def main() -> int:
    repo = env("REPO")
    artifact_name = env("ARTIFACT_NAME")
    workdir = Path(env("WORKDIR", "."))
    exe_name = env("EXE_NAME", "redis_explorer")
    if not repo or not artifact_name:
        print("REPO and ARTIFACT_NAME are required", file=sys.stderr)
        return 1

    # NOTE: this endpoint has no `conclusion` filter param (silently ignored),
    # so filter client-side over recent completed runs of main.
    runs = [
        r
        for r in api_json(
            f"/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/runs"
            "?status=completed&branch=main&per_page=25"
        )["workflow_runs"]
        if r.get("conclusion") == "success"
    ]
    if not runs:
        print(f"no successful {WORKFLOW_FILE} run found on main", file=sys.stderr)
        return 2
    run = runs[0]
    run_id, source_sha = run["id"], run.get("head_sha", "unknown")
    print(f"latest successful run: {run_id} (sha {source_sha[:10]})")

    arts = api_json(f"/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
    art = next((a for a in arts if a["name"] == artifact_name), None)
    if art is None:
        print(
            f"artifact {artifact_name!r} not found in run {run_id}; "
            f"have: {[a['name'] for a in arts]}",
            file=sys.stderr,
        )
        return 2

    zip_path = workdir / f"{artifact_name}.zip"
    print(f"downloading artifact id={art['id']} name={artifact_name} size={art.get('size_in_bytes')}")
    download(art["archive_download_url"], zip_path)

    zip_bytes = zip_path.read_bytes()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()
    if len(zip_bytes) != art.get("size_in_bytes", len(zip_bytes)):
        print(
            f"warning: downloaded {len(zip_bytes)} B vs listed {art.get('size_in_bytes')} B "
            "(listing is of stored stream; re-zip on download is expected)",
            file=sys.stderr,
        )

    unpacked = workdir / "ci-artifact"
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(unpacked)
    exe = find_exe(unpacked, exe_name)
    if exe is None:
        listing = sorted(str(p.relative_to(unpacked)) for p in unpacked.rglob("*") if p.is_file())
        print(f"executable {exe_name!r} not found in artifact; contents: {listing[:40]}", file=sys.stderr)
        return 3
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    set_output("artifact_id", str(art["id"]))
    set_output("artifact_run_id", str(run_id))
    set_output("source_sha", source_sha)
    set_output("zip_sha256", zip_sha)
    set_output("zip_size", str(len(zip_bytes)))
    # Forward slashes: the workflow drives everything through bash, incl. windows-latest.
    set_output("exe_path", str(exe).replace("\\", "/"))
    print(f"OK exe={exe} zip_sha256={zip_sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
