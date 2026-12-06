# Key Browser chapter — outline (card t_bd60f322)

Outline for the **Key Browser** chapter of `docs/user_guide.md`, aligned with
MANIFEST §1–§4 and verified against the shipped implementation
(`src/key_browser/browser.py`, `src/key_browser/ui/{session,tree_view,tree_model}.py`).
Per the card, `docs/user_guide.md` itself is not edited by this card.

> **Status note (2026-12-06):** the chapter drafted from this outline already
> ships in `docs/user_guide.md` under *Core Features → Key Browser* and was
> corrected to the shipped contract during M3 (`9f26fb4`, gate `t_e0f18c69`).
> This file is the standing outline for that chapter.

## Style anchors (from the existing guide)

- Chapter is a `###` section under `## Core Features`; subsections use `####`.
- Prose describes shipped behaviour only; unimplemented MANIFEST goals
  (MANIFEST §1 scope, §5 M3 "filter / TTL edit") are labelled *planned* and
  cross-referenced to *Known Limitations* — the convention enforced when the
  M3 docs review corrected fabricated claims (`9f26fb4`).
- Screenshots live under `docs/assets/` with descriptive alt text, placed
  after the subsection they illustrate.
- Owner: `documentation` profile (MANIFEST §4); component owned by
  `core-development` in `src/key_browser/` (MANIFEST §2).

## Outline

1. **Purpose** — list, search, and delete keys of the connected Redis
   database; part of the core GUI scope (MANIFEST §1: Tkinter GUI with key
   browser between connection manager and value inspector).
2. **Opening the Key Browser** — current state: embeddable component
   (`src.key_browser.ui`), not yet wired into the packaged window; describe
   how it appears once embedded and point to the API Reference
   (`KeyBrowserSession`, `KeyBrowserTreeView`) for embedding usage.
3. **Browsing / listing keys** — tree view splitting key names on `:`
   (Redis namespace convention); folder counts; keys that are also prefixes
   render as keys with children; collapse state preserved across refreshes;
   `(no keys)` filler row distinguishes empty result from failed fetch;
   read-only second column `Type / TTL` (`string · persistent`, `hash · 90s`).
4. **Searching keys** — search box + **Apply**/**Clear**; mode dropdown with
   exactly two modes (`SearchMode` enum): **substring** (case-insensitive,
   default) and **glob** (Redis `SCAN MATCH` pattern, `*`/`?`); results
   sorted and de-duplicated; status-bar report (`42 keys match 'user:'
   (substring)`); refresh-failure keeps the stale tree with
   `Refresh failed: …`. *Data-type filter: not implemented — Known
   Limitations.*
5. **Viewing key details** — selection model is single-select; details are
   the read-only `KeyInfo` (type + TTL) in the second column; value editing
   and the Value Inspector are *planned* (MANIFEST §1), not shipped.
6. **Deleting keys** — **Delete Selected** behind a modal confirmation
   (`Permanently delete key '…' from Redis?`); status confirms with remaining
   count; vanished key reported as `'…' did not exist`, not an error; no
   multi-select.
7. **Common usage examples** (only shipped capabilities):
   1. Browse a namespaced dataset (`user:*` tree navigation).
   2. Find keys by substring (`name`) vs glob (`cache:?7`).
   3. Locate and delete a single stale key with confirmation.
8. **Screenshot placement** — after §3, §4, and §6:
   `assets/key-browser/tree.png`, `assets/key-browser/search.png`,
   `assets/key-browser/delete-confirm.png` (relative refs under
   `docs/assets/`, mirroring the Command Runner / Monitoring layout), each
   with descriptive alt text.

## Acceptance check

- Covers all six mandated topics + screenshot placement: ✔ (§1–§8)
- Every behavioural claim verified against `src/key_browser` source, not
  MANIFEST aspirations; gaps labelled planned: ✔
- Ready for drafting: ✔ (drafted and shipped; see status note above)
