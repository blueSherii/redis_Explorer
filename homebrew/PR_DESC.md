# homebrew-core PR description — redis-explorer 0.1.0

_Validation record + ready-to-paste PR text for submission to
[Homebrew/homebrew-core](https://github.com/Homebrew/homebrew-core) once the
release-asset gates below are closed. Card `t_3d3f4bb8`, 2026-12-03._

## Ready-to-paste PR title & body

> **Title:** `redis-explorer 0.1.0`
>
> **Body:**
>
> New formula: **redis-explorer** — cross-platform desktop GUI for exploring,
> querying and managing Redis instances (CLI-launchable onefile Mach-O binary;
> `--version` runs headless).
>
> - Official source: <https://github.com/blueSherii/redis_Explorer> (public, MIT)
> - Stable download is the maintainers' GitHub Release asset (macOS arm64 for
>   the first release; x86_64 leg planned via a `macos-13` CI matrix).
> - I am a maintainer of the upstream project (author contribution, disclosed
>   per homebrew-core guidelines).
>
> ```ruby
> class RedisExplorer < Formula
>   desc "Cross-platform desktop GUI for exploring, querying and managing Redis instances"
>   homepage "https://github.com/blueSherii/redis_Explorer"
>   url "https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip"
>   sha256 "<SHA256 of the published zip asset>"
>   license "MIT"
>
>   def install
>     bin.install "redis_explorer"
>   end
>
>   test do
>     assert_match version.to_s, shell_output("#{bin}/redis_explorer --version")
>   end
> end
> ```

## Field summary

| Field | Value |
|---|---|
| Formula path (repo) | `homebrew/redis_explorer.rb` (propose `Formula/r/redis-explorer.rb` in homebrew-core; class `RedisExplorer` matches both names) |
| Version | `0.1.0` — single source of truth `pyproject.toml [project].version`; inferred correctly from the URL by Homebrew (`brew info` reports `stable 0.1.0`) |
| Source URL | `https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip` |
| Checksum policy | SHA-256 of the published **zip** asset, computed after release (spec §2, `src/packaging/homebrew-spec.md`). Never sourced from the unsigned per-binary `checksums/*.sha256` CI assets. Formula currently carries a documented all-zero placeholder. |
| License | `MIT` (matches pyproject; LICENSE on main) |
| Dependencies | none — PyInstaller onefile bundles Python/redis-py/Tk (`otool -L` clean, spec §1) |
| Zip layout contract | exactly one entry: `redis_explorer` at zip root, mode 0755 (spec §1) |

## Verification performed locally (2026-12-03, macOS arm64, Homebrew 7.0.18)

All commands run against a clean HTTPS clone of remote `main`.

1. `ruby -c homebrew/redis_explorer.rb` → **Syntax OK**.
2. `brew style redis_explorer` in a real tap directory (`Formula/` layout, tap
   trusted) → **0 offenses** (path-only invocation produces 3 spurious cop
   offenses because Homebrew's formula rubocop config only applies inside taps).
3. `brew audit --strict` → **exit 0** (no problems).
4. `brew info <tap>/redis_explorer` → loads; reports **stable 0.1.0**, MIT.
5. End-to-end install + test against the **real CI-built macOS arm64 binary**:
   packaged a spec-shaped zip (`redis_explorer-0.1.0-macos-arm64.zip`, single
   root entry `redis_explorer`, mode 0755) and installed it through an isolated
   tap with `url`/`sha256` swapped to the local artifact (only those two lines
   differ from canonical):
   - `brew install <tap>/redis_explorer` → **success**
     (`Cellar/redis_explorer/0.1.0: 4 files, 33.6MB`);
   - `/opt/homebrew/bin/redis_explorer --version` → `redis_explorer 0.1.0`, rc=0;
   - `brew test <tap>/redis_explorer` (the formula's own `test` stanza) →
     **exit 0**.
   - Harness note: a non-GitHub-Release URL shape (file://, no `/v<version>/`
     path segment) makes Homebrew mis-infer the version from `-macos-arm64`
     (`64`); the canonical GitHub Releases URL infers `0.1.0` correctly, which is
     why no explicit `version` stanza is shipped.

## Blockers before submitting (exact, verified 2026-12-03)

1. **Release asset missing** — `brew audit --strict --online` fails with:
   `Stable: The source URL https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip is not reachable (HTTP status code 404)`.
   GitHub Releases API for the repo returns `[]` (no tags/releases yet).
2. **CI zip/rename step** (owner: cicd, spec §3.1): `release.yaml` must produce
   and upload per-platform zips (`redis_explorer-<version>-macos-<arch>.zip`,
   single root entry) — today it uploads the bare onefile exe with colliding
   matrix asset names.
3. **Tag push `v0.1.0`** (spec §3.2) to trigger `release.yaml`.
4. **Fill sha256**: after the asset exists, compute SHA-256 of the published zip
   and paste it into the formula; re-run `brew audit --strict --online` and the
   install/test loop above before opening the PR.

## Caveats to carry into the PR

- First release is **Apple Silicon only** (`macos-latest` runner, host-arch
  PyInstaller); Intel needs a `macos-13` leg + per-arch `url`/`sha256` stanzas
  (spec §3.3). State this in the PR so reviewers aren't surprised.
- Binaries are **unsigned/un-notarized**; acceptable for Formula distribution
  (no Gatekeeper quarantine via brew), Developer ID is a future decision
  (spec §3.5).
- Known runtime gap (does not affect `--version`, which is all the `test` stanza
  exercises): GUI entry point not yet wired in packaged builds (issue #1);
  full-app smoke remains gated there.
