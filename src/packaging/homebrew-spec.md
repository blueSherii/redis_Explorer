# Homebrew Formula Spec — redis_explorer (macOS)

Task `t_bc86ba2b` · Author: packaging · 2026-11-30 · **rev 2: 2026-12-02**
Consumers: `t_34f6b451` (formula author), `t_3d3f4bb8` (validation / homebrew-core PR)

Rev 2 changes: hosting and license GAPs **resolved** (public GitHub remote
configured; MIT declared in pyproject); release CI state updated for the new
`.github/workflows/release.yaml`; remaining gates re-scoped to CI asset naming +
tag push. All statuses below re-verified against `main` on 2026-12-02.

## §0 Grounding note on MANIFEST.md §1–§4

MANIFEST.md §1–§4 is the **collaboration contract**, not a release spec. What it
actually establishes for this work:

- Homebrew is an in-scope distribution channel (§1 In-Scope: "packaging
  (PyInstaller, Homebrew, Chocolatey, PyPI)"; M12 in §5).
- `src/packaging/` is owned exclusively by **packaging** (§2, §4); `docs/` is
  owned by **documentation** — therefore this spec lives at
  `src/packaging/homebrew-spec.md`, **not** `docs/packaging/` (MANIFEST §6:
  never edit another agent's directory).
- Distribution/release ownership → packaging (§4: "create installers, manage
  distribution"). CI release steps → cicd (§4).

MANIFEST §1–§4 defines **no** artifact name, download URL, versioning scheme,
zip layout, checksum strategy, license, or homepage. Everything below is either
verified from repo sources (pyproject.toml, `src/packaging/pyinstaller.spec`,
`src/packaging/launcher.py`, `.github/workflows/build-binaries.yml`,
`.github/workflows/release.yaml`, the configured git remote, live GitHub API)
or marked **DECISION** (packaging's binding call) / **GATE** (external action
required before a working formula can ship).

## §1 Formula inputs

| Field | Value | Status / source |
|---|---|---|
| version | `0.1.0` — single source of truth is `[project].version` in root `pyproject.toml`; embedded into the binary at build time and printed as `redis_explorer <version>` by `--version`/`-V` (verified live, exit 0) | verified |
| versioning scheme | plain `X.Y.Z` (PEP 440 compatible); git tag convention **DECISION**: `v<version>` → tag `v0.1.0` for the release the formula points at; `release.yaml` triggers on `v*` tags, matching | DECISION + verified workflow trigger; tag itself not yet pushed (GATE §3.2) |
| artifact name (macOS zip) | `redis_explorer-<version>-macos-<arch>.zip`, `<arch>` ∈ {`arm64`, `x86_64`} (matches GitHub `runner.arch`) | DECISION; release CI does not yet publish this asset (GATE §3.1) |
| download URL template | `https://github.com/blueSherii/redis_Explorer/releases/download/v<version>/redis_explorer-<version>-macos-<arch>.zip` (GitHub **Release asset** URL) | host **verified** 2026-12-02: remote `git@github.com:blueSherii/redis_Explorer.git`, repo public (GitHub API `private:false`, HTTP 200). Asset publication pending §3.1–§3.2 |
| path inside zip | exactly one entry: `redis_explorer` at zip root, mode 0755 | DECISION (flattest possible formula install) |
| binary name / install target | `redis_explorer` → `#{bin}/redis_explorer` (`/opt/homebrew/bin/redis_explorer` on Apple Silicon) via `bin.install "redis_explorer"` | verified (`dist/redis_explorer`, Mach-O 64-bit arm64, onefile EXE `name="redis_explorer"` in `pyinstaller.spec` line 156) |
| desc | `"Cross-platform desktop GUI for exploring, querying and managing Redis instances"` (from pyproject description; no trailing period per Homebrew style) | verified |
| homepage | `https://github.com/blueSherii/redis_Explorer` | **verified** 2026-12-02 (remote configured; repo public, HTTP 200). GAP from rev 1 resolved |
| license | `MIT` — pyproject declares `license = "MIT"` and `license-files = ["LICENSE"]` (committed on main). LICENSE text (MIT, Copyright (c) 2026 Sherif Labib) present in repo working tree. GAP from rev 1 resolved; ⚠ the LICENSE file itself must be **committed to main** so `license-files` resolves in clean checkouts | verified via pyproject; ⚠ gate: commit LICENSE file |
| dependencies | none declared — PyInstaller onefile bundles Python, redis-py, Matplotlib and Tk/Tcl into the binary | verified (`otool -L` shows no external Tcl/Tk linkage) |
| formula name | recommend `redis-explorer.rb` (class `RedisExplorer`) for homebrew-core naming conventions; the **binary** stays `redis_explorer`. Task body's `homebrew/redis_explorer.rb` is acceptable for the tap stage but may draw audit warnings in core. | DECISION / advisory |

## §2 Checksum strategy (exact)

1. The checksum is a **SHA-256 of the zip archive** (not of the inner binary),
   pinned in the formula's `sha256` field. This is required and standard for
   binary-only formulas.
2. It is **computed, not consumed**: after CI publishes the zip as a GitHub
   Release asset, the formula updater downloads that exact asset and runs
   `shasum -a 256 redis_explorer-<version>-macos-<arch>.zip` (or reads the
   `digest` field of the GitHub Assets API) and pastes the hex into the
   formula.
3. **Never** source the value from an unsigned published checksum file.
   `release.yaml` currently uploads per-binary `checksums/*.sha256` assets —
   these are unsigned and **advisory only**; the formula must not reference
   them (they also hash the inner binary, not a zip). A future `SHA256SUMS.txt`
   is advisory until signed (e.g. minisign/cosign).
4. On each version bump: new URL ⇒ new computed sha; never reuse a previous
   value. Verify by actually running `brew install ./homebrew/…rb` (covers
   checksum + install) before PR.

## §3 Platform constraints & prerequisite gates

1. **Release CI exists but publishes no Homebrew-usable asset yet.**
   `.github/workflows/release.yaml` (owner: cicd, commit `9d14d06`) triggers on
   `v*` tags, builds all three OSes (`ubuntu-latest`, `macos-latest`,
   `windows-latest`) and uploads `dist/*` + `checksums/*.sha256` via
   `softprops/action-gh-release@v2`. Two problems for Homebrew:
   (a) the onefile EXE asset is always named `redis_explorer` (`.exe` on
   Windows), and the three matrix legs upload **the same asset name to one
   Release** → collisions/overwrites; (b) no zip exists, so asset name carries
   neither version nor platform. Required change (owner: cicd): add a per-OS
   zip-and-rename step producing
   `redis_explorer-<version>-macos-<arch>.zip` (single entry `redis_explorer`,
   mode 0755) and upload **only those** as Release assets. The older
   `build-binaries.yml` `actions/upload-artifact` outputs remain ephemeral /
   auth-gated and stay unusable for formulas.
2. **Tags:** the public remote has **no tags and no releases** yet (verified
   via `git ls-remote --tags` + Releases API, 2026-12-02). After §3.1 lands,
   pushing tag `v0.1.0` triggers `release.yaml` and produces the first real
   URLs. Until then `brew audit --online` and formula `url` validation fail —
   gate for `t_3d3f4bb8`.
3. **Architecture:** PyInstaller builds host-arch only. Local build verified
   arm64; `macos-latest` runners are arm64 ⇒ first release is Apple Silicon
   only. Intel coverage needs a `macos-13` (x86_64) matrix leg and an
   additional per-arch `url`/`sha256` block (`on_macos` / per-arch stanzas).
4. **Runtime OS floor:** binary links against the runner's SDK (macOS 14/15);
   older macOS may refuse to launch it. Mitigation if reported: build on the
   oldest supported runner; note in formula caveats if needed.
5. **Signing/notarization:** none. Homebrew installs unsigned CLI binaries
   fine (brew does not apply Gatekeeper quarantine the way browsers do), but
   direct-download users will see Gatekeeper prompts. Ad-hoc signing is enough
   for local arm64 use; Developer ID + notarization is a future decision, not
   a formula blocker.
6. **Headless smoke test:** `--version` does not require a window server and
   works on CI (`redis_explorer 0.1.0`, exit 0 — verified). The Homebrew `test`
   stanza must use only this path; never launch the Tkinter GUI in validation.
7. **Formula vs Cask:** shipping a raw CLI-launchable Mach-O ⇒ a Formula with
   `url` + `sha256` + `bin.install` is correct and homebrew-core-compatible;
   a Cask would only become necessary if we move to a `.app` bundle.

## §4 Reference skeleton (fields filled per §1)

```ruby
class RedisExplorer < Formula
  desc "Cross-platform desktop GUI for exploring, querying and managing Redis instances"
  homepage "https://github.com/blueSherii/redis_Explorer"
  url "https://github.com/blueSherii/redis_Explorer/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip"
  version "0.1.0"                            # must equal pyproject [project].version
  sha256 "0000...000"                        # compute per §2 after the zip asset exists (GATE §3.1–§3.2)
  license "MIT"                              # matches pyproject license = "MIT"

  def install
    bin.install "redis_explorer"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/redis_explorer --version")
  end
end
```

## §5 Acceptance mapping

- version ✔ · URL template ✔ (host verified; asset pending gates) · sha256
  retrieval method ✔ (§2) · binary name/path in zip + install target ✔ ·
  homepage ✔ **resolved** · desc ✔ · license ✔ **resolved (MIT)**.
  All eight formula-author inputs from the task acceptance list are now
  concrete values, no placeholders except the version-dependent sha.
- Remaining gates before `brew install redis_explorer` truly works: CI zip +
  rename step in `release.yaml` (§3.1, owner cicd); tag `v0.1.0` pushed
  (§3.2); LICENSE file committed to main (§1 ⚠). Formula author should build
  against §4 now; gates are fill-in-at-release, not blockers to writing the
  formula.
