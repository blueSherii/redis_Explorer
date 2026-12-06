"""Hermetic UI tests for the M3 key browser (card t_280bbbd3).

Harness note: this application's GUI is Tkinter (MANIFEST §1), not Qt, so
``pytest-qt`` does not apply. The equivalent GUI test harness already
configured for this repo is used instead: the session-scoped offscreen
``tk_root`` fixture from ``src.tests.test_theme`` (registered as a pytest
plugin by the top-level ``conftest.py``), exactly like the other Tk suites.

Black-box scope — only public surfaces are touched:
:class:`src.key_browser.KeyBrowser` (over an injected redis-py-shaped fake,
no network), :class:`KeyBrowserSession`, and :class:`KeyBrowserTreeView`.
Coverage per the card:

* initial key listing / population (sorted, delimiter-grouped tree),
* search filtering incl. case behaviour — SUBSTRING is case-insensitive,
  GLOB follows Redis semantics (case-sensitive); empty query clears,
* empty database and no-match states ((no keys) filler + status line),
* delete removes the selected key from Redis *and* repaints the tree,
* confirmation dialog (askyesno gate: No keeps the key, Yes deletes) and
  error degradation (failed refresh/delete surface the status banner and
  keep the last good tree).

macOS/Aqua Tk pitfall (recorded in PROGRESS.md): synthetic key events are
dropped offscreen, so the Enter-to-Apply path asserts the ``<Return>``
binding exists and invokes the wrapped command instead of faking a keystroke.
"""

from __future__ import annotations

import fnmatch

import pytest

from src.key_browser import KeyBrowser, SearchMode
from src.key_browser.ui import KeyBrowserSession

try:
    import tkinter as tk  # noqa: F401

    TK_IMPORTABLE = True
except ImportError:  # pragma: no cover - Tk-less interpreters
    TK_IMPORTABLE = False


# ---------------------------------------------------------------------------
# Deterministic fake client (redis-py-shaped: scan/delete/type/ttl/close)
# ---------------------------------------------------------------------------


class FakeRedis:
    """In-memory redis-py-shaped client with optional failure switches."""

    def __init__(self, keys: "dict[str, str] | None" = None) -> None:
        # name -> redis type name (all our fixtures are plain strings).
        self.store: dict[str, str] = dict(keys or {})
        self.fail_next_scan = False
        self.fail_next_delete = False
        self.closed = False
        self.delete_calls: list[str] = []

    # -- redis-py surface -----------------------------------------------------

    def scan(self, cursor=0, match="*", count=10):
        if self.fail_next_scan:
            self.fail_next_scan = False
            import redis.exceptions as rx

            raise rx.ConnectionError("fake link down")
        names = [
            name for name in sorted(self.store) if fnmatch.fnmatchcase(name, match)
        ]
        return 0, names  # single-shot cursor loop (backend stops at 0)

    def delete(self, key):
        self.delete_calls.append(key)
        if self.fail_next_delete:
            self.fail_next_delete = False
            import redis.exceptions as rx

            raise rx.ConnectionError("fake link down")
        return 1 if self.store.pop(key, None) is not None else 0

    def type(self, key):
        return self.store.get(key, "none")

    def ttl(self, key):
        return -1 if key in self.store else -2

    def close(self):
        self.closed = True


#: Seed fixture: mixed-case keys so case behaviour is observable.
#: sorted() order: User:Charlie, cache:session:1, cache:session:2,
#: metrics:latency, plainkey, user:alice, user:bob
SEED_KEYS: dict[str, str] = {
    "User:Charlie": "string",
    "cache:session:1": "string",
    "cache:session:2": "string",
    "metrics:latency": "string",
    "plainkey": "string",
    "user:alice": "string",
    "user:bob": "string",
}

ALL_KEYS_SORTED = sorted(SEED_KEYS)


@pytest.fixture
def fake() -> FakeRedis:
    return FakeRedis(SEED_KEYS)


@pytest.fixture
def browser(fake: FakeRedis) -> KeyBrowser:
    return KeyBrowser(fake)


def _make_view(tk_root, session, *, confirm_deletion: bool):
    """Build a packed KeyBrowserTreeView on the shared offscreen root.

    Callers that construct the view directly must ``destroy()`` it; the
    ``view`` / ``confirming_view`` fixtures handle teardown themselves.
    """
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("no display available for Tk widgets")
    from src.key_browser.ui import KeyBrowserTreeView

    view = KeyBrowserTreeView(tk_root, session, confirm_deletion=confirm_deletion)
    view.pack(fill="both", expand=True)
    if session is not None:
        session.refresh()  # initial population; the view repaints via observer
    return view


def _browser_view(tk_root, browser: KeyBrowser, *, confirm_deletion: bool):
    view = _make_view(tk_root, KeyBrowserSession(browser), confirm_deletion=confirm_deletion)
    try:
        yield view
    finally:
        view.destroy()


@pytest.fixture
def view(tk_root, browser: KeyBrowser):
    """Connected browser view (delete confirmation disabled by default).

    A test that needs the modal gate uses the ``confirming_view`` fixture.
    """
    yield from _browser_view(tk_root, browser, confirm_deletion=False)


@pytest.fixture
def confirming_view(tk_root, browser: KeyBrowser):
    """View with the modal *Are you sure?* gate active (default UX)."""
    yield from _browser_view(tk_root, browser, confirm_deletion=True)


def _all_items(tree) -> "dict[str, str]":
    """Every tree item iid -> text, depth-first (folders included)."""
    out: dict[str, str] = {}

    def walk(parent: str) -> None:
        for iid in tree.get_children(parent):
            out[iid] = str(tree.item(iid, "text"))
            walk(iid)

    walk("")
    return out


# ---------------------------------------------------------------------------
# §1 Initial key listing / population
# ---------------------------------------------------------------------------


class TestInitialListing:
    def test_attach_populates_sorted_keys(self, view, browser):
        items = _all_items(view.tree)
        for key in ALL_KEYS_SORTED:
            assert key in items, f"{key!r} missing from tree"
        assert view.status_text == f"{len(ALL_KEYS_SORTED)} keys"

    def test_tree_groups_keys_by_delimiter(self, view):
        items = _all_items(view.tree)
        assert items["user"] == "user/ (2)"
        assert items["cache"] == "cache/ (2)"  # key_count = leaf keys beneath
        # Nested folders exist and carry the key leaves under them.
        children_of_cache = view.tree.get_children("cache")
        assert "cache:session" in children_of_cache
        assert "cache:session:1" in view.tree.get_children("cache:session")
        # A key without a delimiter sits at the root level.
        assert "plainkey" in view.tree.get_children("")

    def test_refresh_repaints_after_out_of_band_write(self, view, fake):
        fake.store["newscore"] = "string"
        view.refresh()
        assert "newscore" in _all_items(view.tree)
        assert view.status_text == f"{len(ALL_KEYS_SORTED) + 1} keys"

    def test_view_without_session_shows_waiting_status(self, tk_root):
        v = _make_view(tk_root, None, confirm_deletion=False)
        try:
            from src.key_browser.ui.tree_view import STATUS_READY

            assert v.status_text == STATUS_READY
        finally:
            v.destroy()

    def test_disconnected_session_reports_not_connected(self, tk_root):
        session = KeyBrowserSession()
        v = _make_view(tk_root, session, confirm_deletion=False)
        try:
            assert "Not connected" in v.status_text
            assert list(v.tree.get_children(""))  # placeholder row present
            assert _all_items(v.tree)["__empty_placeholder__"] == "(no keys)"
        finally:
            v.destroy()


# ---------------------------------------------------------------------------
# §2 Search filtering (incl. case behaviour)
# ---------------------------------------------------------------------------


class TestSearchFiltering:
    def test_substring_filter_is_case_insensitive(self, view):
        # MANIFEST-M3 contract (KeyBrowser.search_keys docstring): SUBSTRING
        # matching is case-insensitive — uppercase query must hit lowercase
        # keys *and* the mixed-case key.
        view.set_query("USER")
        view.apply_search()
        items = _all_items(view.tree)
        assert sorted(k for k in items if ":" in k and k in view.session.visible_keys) == [
            "User:Charlie",
            "user:alice",
            "user:bob",
        ]
        assert view.status_text == "3 keys match 'USER' (substring)"

    def test_substring_lowercase_query_matches_same_set(self, view):
        view.set_query("cache:")
        view.apply_search()
        assert set(view.session.visible_keys) == {
            "cache:session:1",
            "cache:session:2",
        }

    def test_glob_filter_uses_redis_glob_pattern(self, view):
        view.set_query("cache:*")
        view.mode_combo.set("glob")
        view.apply_search()
        assert set(view.session.visible_keys) == {
            "cache:session:1",
            "cache:session:2",
        }
        assert "(glob)" in view.status_text

    def test_glob_is_case_sensitive_like_redis(self, view):
        # Redis glob matching is case-sensitive: 'User:*' must NOT match
        # 'user:alice', while the substring mode would match it.
        view.set_query("User:*")
        view.mode_combo.set("glob")
        view.apply_search()
        assert set(view.session.visible_keys) == {"User:Charlie"}

        view.set_query("User:")
        view.mode_combo.set("substring")
        view.apply_search()
        assert "user:alice" in view.session.visible_keys

    def test_return_key_binding_drives_apply_search(self, view):
        # Aqua Tk drops synthetic key events; assert the binding exists and
        # invoke the same command the binding wraps (see module docstring).
        assert view.search_entry.bind("<Return>") != ""
        view.set_query("metrics")
        view.search_entry.event_generate("<Return>")  # no-op on Aqua, safe
        view.apply_search()  # the bound command itself
        assert set(view.session.visible_keys) == {"metrics:latency"}

    def test_clear_button_drops_filter_and_entry_text(self, view):
        view.set_query("plain")
        view.apply_search()
        assert view.session.has_filter
        view.clear_search()
        assert not view.session.has_filter
        assert view.get_query() == ""
        assert set(view.session.visible_keys) == set(ALL_KEYS_SORTED)

    def test_whitespace_query_clears_filter(self, view):
        view.set_query("plain")
        view.apply_search()
        assert view.session.has_filter
        view.set_query("   ")
        view.apply_search()
        assert not view.session.has_filter
        assert set(view.session.visible_keys) == set(ALL_KEYS_SORTED)


# ---------------------------------------------------------------------------
# §3 Empty / no-match states
# ---------------------------------------------------------------------------


class TestEmptyAndNoMatchStates:
    def test_empty_database_shows_placeholder(self, tk_root):
        empty_browser = KeyBrowser(FakeRedis())
        session = KeyBrowserSession(empty_browser)
        v = _make_view(tk_root, session, confirm_deletion=False)
        try:
            top = list(v.tree.get_children(""))
            assert len(top) == 1
            assert v.tree.item(top[0], "text") == "(no keys)"
            assert v.status_text == "0 keys"
        finally:
            v.destroy()

    def test_no_match_shows_placeholder_and_status(self, view):
        view.set_query("does-not-exist")
        view.apply_search()
        top = list(view.tree.get_children(""))
        assert len(top) == 1
        assert view.tree.item(top[0], "text") == "(no keys)"
        assert view.status_text == "0 keys match 'does-not-exist' (substring)"

    def test_no_match_then_clear_restores_full_tree(self, view):
        view.set_query("zzz")
        view.apply_search()
        assert not view.tree.get_children("") or all(
            iid == "__empty_placeholder__" for iid in view.tree.get_children("")
        )
        view.clear_search()
        assert sorted(k for k in _all_items(view.tree) if k in ALL_KEYS_SORTED) == (
            ALL_KEYS_SORTED
        )

    def test_delete_last_visible_key_shows_placeholder(self, tk_root):
        solo = KeyBrowser(FakeRedis({"only:key": "string"}))
        session = KeyBrowserSession(solo)
        v = _make_view(tk_root, session, confirm_deletion=False)
        try:
            v.tree.selection_set("only:key")
            v.update()  # let the queued selection event land
            v.delete_button.invoke()
            top = list(v.tree.get_children(""))
            assert len(top) == 1
            assert v.tree.item(top[0], "text") == "(no keys)"
            assert v.status_text.startswith("Deleted 'only:key'")
        finally:
            v.destroy()


# ---------------------------------------------------------------------------
# §4 Delete action: removes from Redis and updates the UI
# ---------------------------------------------------------------------------


class TestDeleteAction:
    def test_delete_removes_key_from_redis_and_tree(self, view, fake):
        view.tree.selection_set("user:alice")
        view.update()  # <<TreeviewSelect>> arrives at the event-loop tail
        assert view.session.selected_key == "user:alice"

        view.delete_button.invoke()

        assert "user:alice" not in fake.store  # gone from Redis
        assert fake.delete_calls == ["user:alice"]  # literal key, no glob
        assert "user:alice" not in _all_items(view.tree)  # gone from widget
        assert view.tree.selection() == ()
        assert view.session.selected_key is None
        assert view.status_text.startswith("Deleted 'user:alice'")

    def test_delete_updates_folder_count_and_status(self, view):
        view.tree.selection_set("cache:session:1")
        view.update()
        view.delete_button.invoke()
        # Folder node repainted with the reduced key count.
        assert view.tree.item("cache", "text") == "cache/ (1)"
        assert str(len(ALL_KEYS_SORTED) - 1) in view.status_text

    def test_delete_other_key_keeps_selection_consistent(self, view):
        view.tree.selection_set("user:bob")
        view.update()
        view.delete_button.invoke()
        items = _all_items(view.tree)
        assert "user:bob" not in items
        assert "user:alice" in items  # neighbour untouched

    def test_selecting_folder_is_not_a_delete_target(self, view, fake):
        view.tree.selection_set("user")  # folder row
        view.update()
        assert view.session.selected_key is None

        view.delete_button.invoke()

        assert view.status_text == "Select a key to delete first."
        assert fake.delete_calls == []  # nothing was sent to Redis
        assert "user:alice" in fake.store

    def test_delete_without_selection_hints(self, view, fake):
        view.delete_button.invoke()
        assert view.status_text == "Select a key to delete first."
        assert fake.delete_calls == []

    def test_filter_survives_delete_refresh(self, view, fake):
        view.set_query("user:*")
        view.mode_combo.set("glob")  # case-sensitive: excludes User:Charlie
        view.apply_search()
        view.tree.selection_set("user:alice")
        view.update()
        view.delete_button.invoke()
        # Filter is still active and the remaining match is still shown.
        assert view.session.has_filter
        assert set(view.session.visible_keys) == {"user:bob"}
        assert "user:alice" not in _all_items(view.tree)


# ---------------------------------------------------------------------------
# §4b Confirmation dialog + error behaviour
# ---------------------------------------------------------------------------


class TestConfirmationAndErrors:
    def test_confirm_dialog_gates_delete_and_no_keeps_key(self, confirming_view, fake, monkeypatch):
        import src.key_browser.ui.tree_view as tv

        calls: list[tuple[str, str]] = []
        monkeypatch.setattr(
            tv.messagebox, "askyesno", lambda title, msg, **kw: (calls.append((title, msg)), False)[1]
        )

        confirming_view.tree.selection_set("user:alice")
        confirming_view.update()
        confirming_view.delete_button.invoke()

        assert calls == [("Delete key", "Permanently delete key 'user:alice' from Redis?")]
        assert "user:alice" in fake.store  # "No" → nothing deleted
        assert "user:alice" in _all_items(confirming_view.tree)
        assert fake.delete_calls == []

    def test_confirm_dialog_yes_performs_delete(self, confirming_view, fake, monkeypatch):
        import src.key_browser.ui.tree_view as tv

        monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)

        confirming_view.tree.selection_set("user:bob")
        confirming_view.update()
        confirming_view.delete_button.invoke()

        assert "user:bob" not in fake.store
        assert "user:bob" not in _all_items(confirming_view.tree)
        assert confirming_view.status_text.startswith("Deleted 'user:bob'")

    def test_failed_refresh_keeps_last_tree_and_reports(self, view, fake):
        keys_before = set(view.session.visible_keys)
        view.refresh()  # sanity: still good
        fake.fail_next_scan = True
        view.refresh()

        assert view.status_text.startswith("Refresh failed:")
        assert set(view.session.visible_keys) == keys_before  # stale-on-error
        assert "user:alice" in _all_items(view.tree)

    def test_failed_delete_reports_and_keeps_key(self, view, fake):
        view.tree.selection_set("user:alice")
        view.update()
        fake.fail_next_delete = True

        view.delete_button.invoke()

        assert view.status_text.startswith("Delete failed:")
        assert "user:alice" in _all_items(view.tree)  # row stays until truth changes

    def test_search_mode_combo_switch_changes_semantics(self, view):
        # Combobox value is pushed into the session on Apply (UI-visible mode).
        view.mode_combo.set("glob")
        view.set_query("*latency")
        view.apply_search()
        assert view.session.filter_mode is SearchMode.GLOB
        assert set(view.session.visible_keys) == {"metrics:latency"}
