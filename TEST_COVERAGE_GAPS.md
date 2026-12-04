# Test Coverage Gap Audit — MANIFEST §§1–4 (card `t_a8869de0`)

Audited: 2026-12-04, from ROOT at `main`. Method: read `MANIFEST.md` §§1–4,
inventory every file under `src/` and `src/tests/`, run the full suite with
per-module `pytest-cov`, and map each §1 in-scope contract to existing tests.
No source changes were made (audit card; deliverable is this checklist).

## 0. Baseline (measured, not asserted)

```
uv run python -m pytest src/tests -q --cov=src --cov-report=term-missing
→ 278 passed in 9.88s   TOTAL 3436 stmts / 49 miss / 99%   exit 0
```

Per-module (source files only; test files excluded from this view):

| Module | Stmts | Cover | Missing lines |
|---|---|---|---|
| `src/command_runner/__init__.py` | 70 | 97% | 65, 211 |
| `src/command_runner/export_import.py` | 65 | 97% | 116–117 |
| `src/command_runner/ui/__init__.py` | 0 | 100% | — |
| `src/command_runner/ui/export_import_ui.py` | 197 | 98% | 181, 214, 372–373 |
| `src/visualization/dashboard.py` | 197 | 96% | 219, 360–361, 369, 384–386 |
| `src/visualization/pubsub_widget.py` | 108 | 100% | — |
| `src/visualization/slowlog_widget.py` | 136 | 100% | — |
| `src/packaging/launcher.py` | 55 | **0%** | all — and see P0 finding below |

⚠️ **Reporting pitfall (measured):** `--cov=src` silently **omits
`src/packaging/launcher.py`** because `src/packaging/` has no `__init__.py`
(it only appears when coverage is scoped explicitly with
`--cov=src/packaging`, which shows 0 %). The "99 % TOTAL" above therefore
excludes packaging today. Every CI/gate command in this audit uses the
double-scope form (`--cov=src --cov=src/packaging`).

Non-test source coverage with packaging included at current numbers:
(828 − 70) / 828 ≈ **91.5 %** — above 90 % only because widget modules are at
100 %; the moment launcher stays at 0 %, headroom is thin.

## 1. Contract → test map (MANIFEST §1 In-Scope, §2 layout, §3/§4 constraints)

| §1 In-scope contract | Owning dir (§4) | Implementation status | Tests today | Verdict |
|---|---|---|---|---|
| Connection manager UI | `src/connection/` | **not implemented** (dir absent from every branch) | none | GAP — blocked on M2 impl, see P2 |
| Key browser (tree/search/delete/TTL) | `src/key_browser/` | **not implemented** | none | GAP — blocked on M3 impl, see P2 |
| Value inspector | `src/connection`/`key_browser` | not implemented | none | GAP — blocked, see P2 |
| Standalone topology | `src/connection/` | partial (live-Redis fixture only) | `test_monitoring.py` (22 live tests) | covered for monitoring path |
| Cluster / Sentinel (§1, M6) | `src/connection/` | not implemented | none | GAP — blocked on M6 impl |
| TLS + ACL auth | `src/connection/` | not implemented | none | GAP — blocked on M2 impl |
| Data visualisation (Matplotlib dashboard) | `src/visualization/` | ✅ `dashboard.py` | `test_dashboard.py` (41 tests) | 96 % — polish lines only |
| Real-time monitoring (Pub/Sub, slow log) | `src/visualization/` | ✅ both widgets | `test_monitoring_widgets.py` (55) + `test_monitoring.py` (22 live-Redis) | 100 % each — **done** |
| Export/Import snapshots (§1, M8) | `src/command_runner/` | ✅ core + UI | 4 files, 110 tests | 97–98 % — polish lines only |
| Theme switching (M9, §1 GUI) | product tree | **no product-side theme API** (fixture simulates it; see `test_theme.py` header) | `test_theme.py` (16) + `test_theme_toggle_ui.py` (18) contract-simulation tests | contract tested against stand-in — real API needs re-anchor when implemented |
| Packaging (`--version`, GUI entry, frozen build) | `src/packaging/` | ✅ `launcher.py` (55 stmts) | **none** | **P0 GAP — actionable now** |
| Dependency file sync (§3.4) | root `pyproject.toml` | n/a | `test_placeholder.py` imports baseline deps | smoke-level; keep as CI check, not unit target |

§2/§4 note: the audit found **no tests to write for `src/connection/` and
`src/key_browser/` because no source exists there** — any "0 tests → write
tests" checklist item for those dirs (as in an earlier draft of this audit) is
a hallucinated target. Test authoring there must wait for the implementation;
the pre-authorized specs in P2 let testing start day-one after M2/M3 land.

## 2. Prioritized checklist (ready for parallel test authoring)

All work stays inside `src/tests/` (§4 ownership). Each card: one test file,
one owner, independent fixtures. "Gate" = exact pytest-cov command to paste in
the completion result.

### P0 — actionable now

- [x] **P0-A `src/packaging/launcher.py` (0 %)** → `src/tests/test_packaging_launcher.py`
      *(done 2026-12-04, `t_eb3afde7`: 98 %, only the `__main__` guard line missing)*
      - `--version` / `-V` prints `redis_explorer <version>` with version read
        from root `pyproject.toml` (single source of truth, §3.4).
      - Frozen path: inject a fake `_redis_explorer_version` module → launcher
        uses it instead of reading `pyproject.toml`.
      - Entry-candidate probing: fake `main.main` / `src.main.main` on
        `sys.path`; first candidate wins; order matches `_GUI_ENTRY_CANDIDATES`.
      - Missing GUI entry (`src/main.py` absent) → exit code **3** with clear
        diagnostic, no traceback.
      - argparse failure paths (bad flags) → non-zero exit, usage on stderr.
      - Gate: `uv run python -m pytest src/tests/test_packaging_launcher.py -q --cov=src/packaging/launcher.py --cov-report=term-missing` → ≥90 % of 55 stmts (≤5 miss).
- [x] **P0-B coverage-gate hygiene** → add to CI test job (cicd owns
      `.github/workflows/`; testing supplies the command):
      `uv run python -m pytest src/tests -q --cov=src --cov=src/packaging --cov-report=term-missing --cov-report=xml --cov-config=.coveragerc`
      with a new root `.coveragerc` containing `[run] omit = src/tests/*` and
      `fail_under = 90`. Rationale: removes the launcher blind spot (P0
      finding) and stops test files from inflating TOTAL. *(Owner: cicd —
      create linked child task; not a src change.)*
      *(done 2026-12-04, `t_1bddee3e`, commit 70abc6b: command landed as
      specified plus `--cov-fail-under=90`. `fail_under` could NOT live in
      `.coveragerc` — pytest-cov 7.1 whitelists `--cov-config` options, warns
      `Unrecognized option '[run] fail_under='` and ignores it (verified:
      `fail_under = 100` still exited 0), so the threshold is a CLI flag.
      Measured source-only TOTAL with this config: 99.88 % local /
      94.57 % hosted, run 47349630233.)*

### P1 — polish residuals on implemented modules (small, parallel-safe)

- [x] **P1-A** `src/visualization/dashboard.py` 96 % → hit lines 219,
      360–361, 369, 384–386 in existing `test_dashboard.py`. Gate: dashboard ≥98 %.
      *(done 2026-12-04, `t_eb3afde7`: 100 %)*
- [x] **P1-B** `src/command_runner/__init__.py` 97 % → hit lines 65, 211 in
      `test_command_runner.py`; `export_import.py` 116–117 in
      `test_export_import_errors.py`. Gate: both ≥98 %.
      *(done 2026-12-04, `t_eb3afde7`: both 100 %)*
- [x] **P1-C** `src/command_runner/ui/export_import_ui.py` 98 % → hit lines
      181, 214, 372–373 in `test_export_import_ui.py`. Gate: ≥99 %.
      *(done 2026-12-04, `t_eb3afde7`: 100 %)*

### P2 — blocked on implementation (pre-authorized specs; author the day M2/M3 land)

- [ ] **P2-A** when `src/connection/` lands (M2): `test_connection_tls.py`,
      `test_connection_acl.py` + unit tests for the pool manager — TLS
      handshake errors, ACL auth failure surfaces, reconnect/failover (§1
      lines 8–9). Live tests reuse the session-scoped ephemeral
      `redis-server` fixture pattern from `test_monitoring.py`; TLS needs a
      cert pair generated in a tmp fixture (no repo secrets).
- [ ] **P2-B** when `src/key_browser/` lands (M3): `test_key_browser.py`,
      `test_key_browser_ttl.py` — scan/list pagination, search regex, delete,
      TTL edit round-trip against the live fixture (§1 line 7, M3).
- [ ] **P2-C** when a product theme API exists: re-anchor
      `test_theme_toggle_ui.py` from the simulated palette to the real API
      (currently green but driving fixtures, not product code — see
      `test_theme.py` header). Coordinate with core-development.
- [ ] **P2-D** when Cluster/Sentinel land (M6): topology-discovery and
      failover tests; mock-first (`fakeredis` or scripted fake) + one live
      sentinel fixture if CI can run multi-process Redis.

### P3 — housekeeping

- [ ] Retire `test_placeholder.py` once ≥1 real module test exists per M2+
      milestone gate (keep while suite is the M1 gate).
- [ ] Add header line `MANIFEST §§:` reference to every new test file
      (already done in all current files; keep as review criterion).

## 3. Definition of done for this audit

- Every §1 in-scope item mapped above with implementation status verified
  against the tree (`find src`) and live coverage run — done.
- All actionable gaps have a target test file, concrete case list, and an
  exact pytest-cov gate command — done.
- Suite green at audit time: `uv run python -m pytest src/tests -q` →
  **278 passed, exit 0**; coverage TOTAL line in PROGRESS.md entry.
