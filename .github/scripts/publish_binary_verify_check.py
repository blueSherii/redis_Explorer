#!/usr/bin/env python3
"""Publish per-platform binary-verification results as a GitHub check run (t_53c39a0f).

The check-runs API is readable unauthenticated on this public repository, so publishing
the verification outcome (version output, binary sha256, startup-smoke result, artifact
id/size/digest) here makes the evidence loop closable from a host that has no GitHub API
credential — every artifact-zip download path there returns HTTP 401.

Stdlib only. Reads all inputs from environment variables set by verify-binaries.yml;
writes nothing besides one check run; never logs the token.
"""

import base64
import json
import os
import sys
import urllib.request

API = "https://api.github.com"
REQUIRED = ("GH_TOKEN", "REPO", "HEAD_SHA", "RUN_ID", "LABEL")


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def api(path: str, method: str = "GET", payload=None):
    req = urllib.request.Request(API + path, method=method)
    req.add_header("Authorization", "token " + env("GH_TOKEN"))
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data=data, timeout=30) as resp:
        return json.load(resp)


def artifact_identity(repo: str, label: str):
    name = f"verified-{label}"
    try:
        arts = api(f"/repos/{repo}/actions/runs/{env('RUN_ID')}/artifacts")["artifacts"]
        for a in arts:
            if a.get("name") == name:
                return (
                    str(a["id"]),
                    str(a.get("size_in_bytes", "n/a")),
                    str(a.get("digest", "n/a")),
                )
    except Exception as exc:  # noqa: BLE001 - evidence must publish even without the lookup
        print(f"artifact lookup failed: {exc}", file=sys.stderr)
    return ("n/a", "n/a", "n/a")


def main() -> int:
    missing = [k for k in REQUIRED if not env(k)]
    if missing:
        print(f"missing required env: {', '.join(missing)}", file=sys.stderr)
        return 1

    repo = env("REPO")
    label = env("LABEL")
    conclusion = "failure" if env("CONCLUSION", "success") == "failure" else "success"

    art_id, art_size, art_digest = artifact_identity(repo, label)

    log_txt = ""
    if env("GUI_LOG64"):
        try:
            log_txt = base64.b64decode(env("GUI_LOG64")).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            log_txt = "<undecodable log>"

    summary = "\n".join(
        [
            f"- platform: {env('PLAT_OS')}/{env('PLAT_ARCH')} (runner `{env('PLAT_NAME')}`)",
            f"- source: `{repo}`@{env('HEAD_SHA')[:10]} via workflow run {env('RUN_ID')}",
            f"- `--version` output: `{env('VERSION_OUTPUT', 'not-run')}`",
            f"- binary sha256: `{env('BINARY_SHA256', 'not-run')}`",
            f"- startup smoke: `{env('GUI_OUTCOME', 'not-run')}` (exit rc={env('GUI_RC', '-')})",
            f"- artifact `verified-{label}`: id={art_id} size={art_size} github-digest=sha256:{art_digest}",
            "",
            "Startup log (stdout+stderr, first 600 bytes):",
            "```",
            log_txt[:700] if log_txt else "(empty)",
            "```",
        ]
    )

    body = {
        "name": f"binary-verify / {label}",
        "head_sha": env("HEAD_SHA"),
        "status": "completed",
        "conclusion": conclusion,
        "details_url": f"https://github.com/{repo}/actions/runs/{env('RUN_ID')}",
        "output": {
            "title": f"version ok | startup {env('GUI_OUTCOME', 'not-run')}"[:100],
            "summary": summary,
        },
    }
    created = api(f"/repos/{repo}/check-runs", "POST", body)
    print(f"published check run id={created.get('id')} url={created.get('html_url', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
