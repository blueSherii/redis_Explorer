# PyPI clean-install verification — redis_explorer 0.1.0

**Card:** t_f5c35336 · **Date:** 2026-12-10 19:40 CET · **Verifier:** @testing
**Acceptance:** `pip install redis_explorer` succeeds from PyPI in a clean environment.

## Environment (clean, no local source on the path)

- Host: macOS 27.2.1 (arm64) · Python 3.15.3 · fresh `python3 -m venv` in the
  card's scratch workspace (outside the repo checkout).
- Neutral cwd for every install/import step; `PYTHONPATH` unset; default pip
  index (PyPI) — `pip config list` is empty, no mirror overrides.
- Pre-install sanity: `import src` in the fresh venv fails (local tree not on
  the path); post-install imports resolve from `<venv>/lib/python3.15/site-packages`.

## Results — all green

| Check | Command | Result |
|---|---|---|
| Install | `pip install redis_explorer` (unpinned) | rc **0** — `Successfully installed … redis_explorer-0.1.0` |
| Version | `pip show redis_explorer` · `importlib.metadata.version('redis-explorer')` | **0.1.0** (the only release on PyPI) |
| Dependencies | resolved set + `pip check` | redis **8.2.0**, matplotlib **3.11.2**, pygments **2.21.0** + transitive (numpy 2.5.5, pillow 13.0.0, contourpy 1.4.0, fonttools 4.69.1, kiwisolver 1.5.1, cycler 0.12.1, pyparsing 3.3.3, packaging 26.4, python-dateutil 4.0.0, tzdata 2026.6); `pip check` → `No broken requirements found.` |
| Import smoke | `import src.main` from neutral cwd | resolves from site-packages (`…/site-packages/src/main.py`); headless-safe per module contract |
| Entry point | `console_scripts` metadata · `bin/redis_explorer` | `redis_explorer = src.main:main` registered; script present + executable; `src.main.main` callable. GUI mainloop not exercisable headless (documented contract). |
| PyPI API | `GET https://pypi.org/pypi/redis_explorer/json` | **HTTP 200**; latest **0.1.0**; single release in index |

Note: `src` is a namespace package (no `__init__.py`) — the wheel ships the
`src/` tree as-is, so `src.__file__` is `None`; `src.main.__file__` proves
site-packages resolution.

## Artifact digests — PyPI == committed `dist/` pins on main

Fresh `pip download --no-cache-dir` from PyPI (wheel + sdist via
`--no-binary :all:`), sha256 compared against the `dist/` pins committed on
`main` (t_a1a303dd ledger) and against a fresh clean checkout of main
(HEAD `646c155`):

| File | sha256 (PyPI fresh download) | sha256 (ROOT `dist/` pin == clean checkout) | Match |
|---|---|---|---|
| `redis_explorer-0.1.0-py3-none-any.whl` | `6867b2a8306df6cab69308c4589534ef007b94beb107d78fc9e3662380d9463d` | `6867b2a8306df6cab69308c4589534ef007b94beb107d78fc9e3662380d9463d` | ✅ |
| `redis_explorer-0.1.0.tar.gz` | `48ed477e23731dc859ee5226c7b2be53887253566fc432547e135593803fe2bc` | `48ed477e23731dc859ee5226c7b2be53887253566fc432547e135593803fe2bc` | ✅ |

## Verdict — card acceptance met

`pip install redis_explorer` from PyPI in a clean venv installs **0.1.0** with
all dependencies resolving (`pip check` clean); the package imports from
site-packages and the `redis_explorer` console entry point is registered and
callable. Published digests match the committed `dist/` pins exactly.