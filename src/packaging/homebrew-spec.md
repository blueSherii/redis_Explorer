# Homebrew Formula Spec — redis_explorer (macOS)

Task `t_bc86ba2b` · Author: packaging · 2026-11-30
Consumers: `t_34f6b451` (formula author), `t_3d3f4bb8` (validation / homebrew-core PR)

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
`src/packaging/launcher.py`, `.github/workflows/build-binaries.yml`, live binary
test) or marked **DECISION** (packaging's binding call) / **GAP** (external
input required before a working formula can ship).

## §1 Formula inputs

| Field | Value | Status / source |
|---|---|---|
| version | `0.1.0` — single source of truth is `[project].version` in root `pyproject.toml`; embedded into the binary at build time and printed as `redis_explorer <version>` by `--version`/`-V` (verified locally, exit 0) | verified |
| versioning scheme | plain `X.Y.Z` (PEP 440 compatible); git tag convention **DECISION**: `v<version>` → tag `v0.1.0` for the release the formula points at | DECISION (repo has no tags yet) |
| artifact name (macOS zip) | `redis_explorer-<version>-macos-<arch>.zip`, `<arch>` ∈ {`arm64`, `x86_64`} (matches GitHub `runner.arch`) — extends the existing CI artifact stem `redis_explorer-macos-<arch>` | DECISION |
| download URL template | `https://github.com/OWNER/REPO/releases/download/v<version>/redis_explorer-<version>-macos-<arch>.zip` (GitHub **Release asset** URL) | GAP: repo currently has **no git remote**; OWNER/REPO must be set by project lead |
| path inside zip | exactly one entry: `redis_explorer` at zip root, mode 0755 | DECISION (flattest possible formula install) |
| binary name / install target | `redis_explorer` → `#{bin}/redis_explorer` (`/opt/homebrew/bin/redis_explorer` on Apple Silicon) via `bin.install "redis_explorer"` | verified (`dist/redis_explorer`, Mach-O 64-bit arm64, one-file PyInstaller EXE named in spec line 156) |
| desc | `"Cross-platform desktop GUI for exploring, querying and managing Redis instances"` (from pyproject description; no trailing period per Homebrew style) | verified |
| homepage | repo URL, e.g. `https://github.com/OWNER/REPO` — fill when hosting exists | GAP (no URL declared anywhere in repo today) |
| license | **undecided** — repo has no LICENSE file and pyproject declares none. Formula author must not invent one; project lead to choose SPDX id (suggestion: MIT). Keep as placeholder until resolved. | GAP |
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
3. **Never** source the value from an unsigned published checksum file. A
   future `SHA256SUMS.txt` asset is advisory only until signed (e.g. minisign/
   cosign) — the formula must not reference it.
4. On each version bump: new URL ⇒ new computed sha; never reuse a previous
   value. Verify by actually running `brew install ./homebrew/…rb` (covers
   checksum + install) before PR.

## §3 Platform constraints & prerequisite gates

1. **CI has no Homebrew-usable artifact yet.** `build-binaries.yml` uploads the
   raw executable via `actions/upload-artifact` — ephemeral (~90-day expiry),
   auth-gated, per-run URLs. Unsuitable for a formula. Required change (owner:
   cicd): add a tag-triggered job (`v*`) that zips
   `dist/redis_explorer` to `redis_explorer-<version>-macos-<arch>.zip` and
   publishes it as a **Release asset** (e.g. `softprops/action-gh-release`).
2. **No git remote and no tags** in the repo ⇒ the URL template above cannot be
   finalized; this also blocks `brew audit --online`. Gate for `t_3d3f4bb8`.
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
  homepage "https://github.com/OWNER/REPO"  # GAP: fill when repo hosting exists
  url "https://github.com/OWNER/REPO/releases/download/v0.1.0/redis_explorer-0.1.0-macos-arm64.zip"
  version "0.1.0"                            # must equal pyproject [project].version
  sha256 "0000...000"                        # compute per §2 after release upload
  license "MIT-PENDING-LEAD-APPROVAL"        # GAP: real SPDX id required for audit

  def install
    bin.install "redis_explorer"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/redis_explorer --version")
  end
end
```

## §5 Acceptance mapping

- version ✔ (§1) · URL template ✔ provisional (§1, GAP on OWNER/REPO) ·
  sha256 retrieval method ✔ (§2) · binary name/path in zip + install target ✔
  (§1) · homepage ⚠ GAP routed to project lead (§1) · desc ✔ (§1) · license ⚠
  GAP routed to project lead (§1).
- Remaining gates before `brew install redis_explorer` can truly work: git
  remote created, LICENSE chosen, CI release-zip step added (items §3.1–§3.2
  + §1 GAPs). Formula author should build against the template and treat the
  three GAPs as fill-in parameters, not blockers to writing the formula.
