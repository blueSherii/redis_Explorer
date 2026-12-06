"""Key-browser UI tests (MANIFEST §5 M3 — card t_6f9e116a).

Three hermetic layers, mirroring ``test_key_browser_backend.py``:

1. **tree_model** — pure hierarchy building/flattening (no fakes at all).
2. **session** — :class:`KeyBrowserSession` over the real backend with an
   injected redis-py-shaped fake client (the DI seam): listing, substring /
   glob filtering, limits, delete-then-repaint, error degradation.
3. **Tk view** — :class:`KeyBrowserTreeView` rendered on the shared session
   ``tk_root`` fixture from ``test_theme`` (skipped only where Tk cannot
   start at all): the tree paints keys, search filters it, Delete removes
   the key from Redis *and* the widget.

No live Redis here by design — the live end-to-end matrix is card
t_058c0781's job; this suite pins the UI contract hermetically.
"""

from __future__ import annotations

import fnmatch

import pytest

from src.key_browser import InvalidKeyOperationError, KeyBrowser, SearchMode
from src.key_browser.ui import (
    DEFAULT_DELIMITER,
    KeyBrowserSession,
    build_tree,
    flatten,
)
from src.key_browser.ui.tree_model import TreeNode

try:
    import tkinter as tk  # noqa: F401

    TK_IMPORTABLE = True
except ImportError:  # pragma: no cover - Tk-less interpreters
    TK_IMPORTABLE = False

# ---------------------------------------------------------------------------
# Fakes (redis-py-shaped; same DI seam the backend suite uses)
# ---------------------------------------------------------------------------


class FakeRedis:
    """In-memory redis-py-shaped client: scan/delete/type/ttl/close."""

    def __init__(
        self,
        keys: "dict[str, str] | None" = None,
        ttls: "dict[str, int] | None" = None,
    ) -> None:
        self.data: dict[str, str] = dict(keys or {})  # key -> type name
        self.ttls: dict[str, int] = dict(ttls or {})
        self.closed = False
        self.fail_next = False

    def _maybe_fail(self) -> None:
        if self.fail_next:
            self.fail_next = False
            from redis.exceptions import ConnectionError as RedisConnectionError

            raise RedisConnectionError("simulated link failure")

    def scan(self, cursor: int = 0, match: "str | None" = None, count: int = 10):
        self._maybe_fail()
        names = sorted(self.data)
        if match and match != "*":
            names = [n for n in names if fnmatch.fnmatchcase(n, match)]
        return 0, names  # single page

    def delete(self, key: str) -> int:
        self._maybe_fail()
        return 1 if self.data.pop(key, None) is not None else 0

    def type(self, key: str) -> str:
        return self.data.get(key, "none")

    def ttl(self, key: str) -> int:
        if key not in self.data:
            return -2
        return self.ttls.get(key, -1)

    def close(self) -> None:
        self.closed = True


SAMPLE_KEYS = {
    "app:cfg": "string",
    "user:1": "hash",
    "user:1:name": "string",
    "user:2": "hash",
    "Session:beta": "string",
    "zeta": "string",
}
SAMPLE_TTLS = {"app:cfg": 60, "user:1": 300}


@pytest.fixture()
def fake() -> FakeRedis:
    return FakeRedis(SAMPLE_KEYS, SAMPLE_TTLS)


@pytest.fixture()
def session(fake: FakeRedis) -> KeyBrowserSession:
    s = KeyBrowserSession(KeyBrowser(fake))
    s.refresh()
    return s


# ---------------------------------------------------------------------------
# 1. tree_model — pure structure
# ---------------------------------------------------------------------------


class TestBuildTree:
    def test_empty_input_gives_empty_tree(self):
        assert build_tree([]) == ()

    def test_flat_keys_become_sorted_roots(self):
        roots = build_tree(["zeta", "alpha"])
        assert [n.label for n in roots] == ["alpha", "zeta"]
        assert all(n.is_key for n in roots)

    def test_nesting_by_delimiter_and_is_key_flags(self):
        app, user, zeta = build_tree(["app:cfg", "user:1:name", "user:2", "zeta"])
        assert (app.label, user.label, zeta.label) == ("app", "user", "zeta")
        assert not app.is_key  # only 'app:cfg' is a real key
        assert app.children[0].path == "app:cfg"
        assert app.children[0].is_key

    def test_key_that_is_also_a_prefix_keeps_both_roles(self):
        roots = build_tree(["user:1", "user:1:name"])
        one = roots[0].children[0]
        assert one.path == "user:1" and one.is_key and one.children
        assert one.children[0].path == "user:1:name"

    def test_custom_delimiter(self):
        roots = build_tree(["a-b-c"], delimiter="-")
        assert roots[0].children[0].children[0].path == "a-b-c"

    def test_empty_segments_round_trip_paths(self):
        roots = build_tree(["a::b"])
        node = roots[0].children[0]
        assert node.label == "" and node.children[0].path == "a::b"

    def test_key_counts_are_bottom_up_totals(self):
        roots = build_tree(["user:1:name", "user:2", "zeta"])
        user, zeta = roots
        assert zeta.key_count == 1
        assert user.key_count == 2
        assert user.children[0].key_count == 1  # folder 'user:1' + child key

    def test_children_sorted_by_label(self):
        roots = build_tree(["x:b", "x:A", "x:10", "x:2"])
        assert [c.label for c in roots[0].children] == ["10", "2", "A", "b"]

    def test_find_and_iter_keys(self):
        roots = build_tree(["user:1:name", "zeta"])
        assert roots[0].label == "user"
        one = roots[0].find("user:1")
        # 'user:1' was never a key here — it exists only as a folder node
        assert isinstance(one, TreeNode) and not one.is_key
        leaf = roots[0].find("user:1:name")
        assert leaf is not None and leaf.is_key
        assert roots[0].find("nope:nope") is None
        assert {n.path for n in roots[0].iter_keys()} == {"user:1:name"}

    def test_rejects_bad_inputs(self):
        with pytest.raises(ValueError):
            build_tree([""])
        with pytest.raises(ValueError):
            build_tree([None])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            build_tree(["a", "a"])
        with pytest.raises(ValueError):
            build_tree(["a"], delimiter="")


class TestFlatten:
    def test_default_is_fully_expanded_depth_first(self):
        roots = build_tree(["user:1:name", "user:2", "zeta"])
        rows = flatten(roots)
        assert [(r.node.path, r.depth) for r in rows] == [
            ("user", 0),
            ("user:1", 1),
            ("user:1:name", 2),
            ("user:2", 1),
            ("zeta", 0),
        ]

    def test_collapsed_subtree_is_pruned(self):
        roots = build_tree(["user:1:name", "user:2", "zeta"])
        rows = flatten(roots, collapsed={"user"})
        assert [r.node.path for r in rows] == ["user", "zeta"]
        assert not rows[0].expanded

    def test_collapsing_a_leaf_only_marks_it(self):
        roots = build_tree(["zeta"])
        rows = flatten(roots, collapsed={"zeta"})
        assert [r.node.path for r in rows] == ["zeta"]


# ---------------------------------------------------------------------------
# 2. session — headless controller over the backend
# ---------------------------------------------------------------------------


class TestSessionBasics:
    def test_starts_disconnected_and_degrades(self):
        s = KeyBrowserSession()
        assert s.connected is False
        assert s.refresh() == ()
        assert "Not connected" in s.status
        assert s.delete_key("anything") is False
        assert s.delete_selected() is False

    def test_attach_rejects_wrong_type(self):
        with pytest.raises(TypeError):
            KeyBrowserSession().attach(object())  # type: ignore[arg-type]

    def test_attach_populates_and_notifies(self, fake: FakeRedis):
        seen: list[int] = []
        s = KeyBrowserSession(on_update=lambda sess: seen.append(len(sess.visible_keys)))
        s.attach(KeyBrowser(fake))
        assert s.visible_keys == tuple(sorted(SAMPLE_KEYS))
        assert "6 keys" in s.status
        assert seen  # observer fired for the attach-refresh

    def test_attach_none_clears_state(self, session: KeyBrowserSession):
        session.attach(None)
        assert session.visible_keys == ()
        assert session.tree == ()
        assert "Not connected" in session.status

    def test_every_visible_key_reachable_at_exact_path(self, session: KeyBrowserSession):
        for key in session.visible_keys:
            assert any(r.find(key) is not None for r in session.tree), key

    def test_observer_add_remove_and_idempotent_add(self, fake: FakeRedis):
        calls: list[str] = []

        def hook(_sess: KeyBrowserSession) -> None:
            calls.append("tick")

        s = KeyBrowserSession(KeyBrowser(fake))
        s.add_observer(hook)
        s.add_observer(hook)  # idempotent
        s.refresh()
        assert calls == ["tick"]
        s.remove_observer(hook)
        s.refresh()
        assert calls == ["tick"]


class TestSessionFiltering:
    def test_substring_search_is_case_insensitive_and_filters_tree(
        self, session: KeyBrowserSession
    ):
        assert session.search("USER", "substring") is True
        assert set(session.visible_keys) == {"user:1", "user:1:name", "user:2"}
        assert [r.label for r in session.tree] == ["user"]
        assert session.has_filter and session.filter_query == "USER"
        assert "match" in session.status and "substring" in session.status

    def test_glob_search_passes_pattern_to_backend(self, session: KeyBrowserSession):
        assert session.search("user:*", SearchMode.GLOB) is True
        assert set(session.visible_keys) == {"user:1", "user:1:name", "user:2"}
        assert session.filter_mode is SearchMode.GLOB

    def test_blank_query_clears_filter(self, session: KeyBrowserSession):
        session.search("zeta")
        assert session.visible_keys == ("zeta",)
        assert session.search("   ") is True  # blank clears
        assert not session.has_filter
        assert "zeta" in session.visible_keys

    def test_mode_persists_between_searches(self, session: KeyBrowserSession):
        session.search("user:*", "glob")
        assert session.search("session:") is True  # glob kept; case-sensitive miss
        assert session.visible_keys == ()
        assert session.filter_mode is SearchMode.GLOB

    def test_invalid_mode_rejected_without_touching_state(
        self, session: KeyBrowserSession
    ):
        before = session.visible_keys
        assert session.search("user", "regex") is False
        assert "Invalid search mode" in session.status
        assert session.visible_keys == before

    def test_limit_caps_visible_results(self, fake: FakeRedis):
        s = KeyBrowserSession(KeyBrowser(fake), limit=2)
        s.refresh()
        assert s.visible_keys == ("Session:beta", "app:cfg")  # sorted top-2
        s.search("user")
        assert s.visible_keys == ("user:1", "user:1:name")

    def test_delete_of_last_match_stays_filtered_then_clear_shows_rest(
        self, session: KeyBrowserSession
    ):
        session.search("zeta")
        assert session.delete_key("zeta") is True
        assert session.visible_keys == ()
        assert not session.tree
        session.clear_filter()
        assert "zeta" not in session.visible_keys


class TestSessionDeletion:
    def test_delete_removes_from_backend_and_view(self, session, fake):
        target = "user:2"
        before = len(session.visible_keys)
        updates: list[int] = []
        session.add_observer(lambda s: updates.append(1))

        assert session.delete_key(target) is True
        assert target not in fake.data  # gone from Redis
        assert target not in session.visible_keys  # gone from the model
        assert not any(r.find(target) for r in session.tree)  # gone from tree
        assert len(session.visible_keys) == before - 1
        assert "Deleted" in session.status
        assert updates  # view would repaint via observer

    def test_delete_missing_key_is_false_and_refreshes(self, session):
        assert session.delete_key("ghost") is False
        assert "did not exist" in session.status
        assert "ghost" not in session.visible_keys

    def test_delete_selected_flow(self, session, fake):
        session.select("app:cfg")
        assert session.selected_key == "app:cfg"
        assert session.delete_selected() is True
        assert "app:cfg" not in fake.data
        assert "app:cfg" not in session.visible_keys
        assert session.selected_key is None  # selection cleared

    def test_delete_without_selection_hint(self, session: KeyBrowserSession):
        assert session.delete_selected() is False
        assert "Select a key" in session.status

    def test_select_reports_visibility(self, session: KeyBrowserSession):
        assert session.select("zeta") is True
        assert session.select("nope") is False
        assert "not in the current view" in session.status
        session.select(None)
        assert session.selected_key is None


class TestSessionErrors:
    def test_refresh_failure_keeps_last_good_view(self, session, fake):
        good = set(session.visible_keys)
        assert good  # pre-condition: healthy view
        fake.fail_next = True
        session.refresh()
        assert "Refresh failed" in session.status
        assert set(session.visible_keys) == good  # stale-on-error

    def test_delete_failure_surfaces_error_not_exception(self, session, fake):
        fake.fail_next = True
        assert session.delete_key("zeta") is False
        assert "Delete failed" in session.status
        assert "zeta" in session.visible_keys  # nothing changed locally

    def test_closed_backend_degrades_to_status(self, fake):
        browser = KeyBrowser(fake)
        s = KeyBrowserSession(browser)
        s.refresh()
        browser.close()
        s.refresh()  # must not raise
        assert "Refresh failed" in s.status and "closed" in s.status


class TestSessionMetadata:
    def test_key_info_populated_when_enabled(self, fake: FakeRedis):
        s = KeyBrowserSession(KeyBrowser(fake), include_metadata=True)
        s.refresh()
        info = s.key_info
        assert info["app:cfg"].key_type == "string"
        assert info["app:cfg"].ttl == 60
        assert info["zeta"].ttl is None  # persistent

    def test_describe_helper_and_missing_key(self, session: KeyBrowserSession):
        info = session.describe("user:1")
        assert info is not None and info.key_type == "hash"
        assert session.describe("ghost") is None
        assert "Describe failed" in session.status

    def test_metadata_off_by_default(self, session: KeyBrowserSession):
        assert session.key_info == {}


# ---------------------------------------------------------------------------
# 3. Tk view — display tests on the shared offscreen tk_root
# ---------------------------------------------------------------------------


def _select(view, path: str) -> None:
    """Programmatically select a tree row and let Tk dispatch the event."""
    view.tree.selection_set(path)
    view.update()  # <<TreeviewSelect>> is queued at event-loop tail


@pytest.fixture()
def view_on_tk(tk_root, fake: FakeRedis):
    """(view, session, fake) rendered on the shared offscreen Tk root.

    The session is attached *before* data exists; the explicit refresh after
    wiring proves the observer repaint path end-to-end.
    """
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    from src.key_browser.ui import KeyBrowserTreeView

    sess = KeyBrowserSession(KeyBrowser(fake))
    view = KeyBrowserTreeView(tk_root, sess, confirm_deletion=False)
    sess.refresh()  # lands data through the observer -> render()
    yield view, sess, fake
    if view.winfo_exists():
        view.destroy()


class TestTreeViewWidget:
    def test_shows_keys_from_backend(self, view_on_tk):
        view, _, _ = view_on_tk
        roots = view.tree.get_children("")
        # 'Session:beta' nests like any other colon-separated key
        assert [view.tree.item(iid, "text") for iid in roots] == [
            "Session/ (1)",
            "app/ (1)",
            "user/ (3)",
            "zeta",
        ]
        assert view.tree.exists("Session:beta")  # exact key path = item id
        assert view.tree.exists("user:1:name")

    def test_search_filters_visible_tree(self, view_on_tk):
        view, sess, _ = view_on_tk
        view.set_query("user:1")
        view.apply_search()
        roots = view.tree.get_children("")
        assert [view.tree.item(iid, "text") for iid in roots] == ["user/ (2)"]
        assert not view.tree.exists("zeta")
        assert "match" in view.status_text

        view.clear_search()
        assert view.tree.exists("zeta")
        assert sess.filter_query is None

    def test_glob_mode_switch_used_by_search(self, view_on_tk):
        view, sess, _ = view_on_tk
        view.mode_combo.set("glob")
        view.set_query("user:*")
        view.apply_search()
        assert sess.filter_mode is SearchMode.GLOB
        assert view.tree.exists("user:2")

    def test_delete_removes_key_from_redis_and_widget(self, view_on_tk):
        view, sess, fake = view_on_tk
        _select(view, "user:2")
        assert sess.selected_key == "user:2"

        view.delete_button.invoke()  # confirm_deletion=False -> direct delete

        assert "user:2" not in fake.data
        assert not view.tree.exists("user:2")
        assert "Deleted" in view.status_text
        assert view.tree.exists("user:1")  # siblings intact

    def test_folder_selection_is_not_a_delete_target(self, view_on_tk):
        view, sess, fake = view_on_tk
        _select(view, "app")  # folder (only its child is a key)
        assert sess.selected_key is None
        view.delete_button.invoke()
        assert "Select a key" in view.status_text
        assert "app:cfg" in fake.data  # nothing deleted

    def test_metadata_rendered_in_info_column(self, fake: FakeRedis, tk_root):
        if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover
            pytest.skip("Tkinter/display unavailable for widget tests")
        from src.key_browser.ui import KeyBrowserTreeView

        sess = KeyBrowserSession(KeyBrowser(fake), include_metadata=True)
        view = KeyBrowserTreeView(tk_root, sess)
        sess.refresh()
        assert view.tree.set("app:cfg", "info") == "string · 60s"
        assert view.tree.set("zeta", "info") == "string · persistent"
        view.destroy()

    def test_observer_repaints_after_backend_change(self, view_on_tk):
        """The observer wiring IS the 'UI updates after delete/filter' proof."""
        view, sess, fake = view_on_tk
        del fake.data["zeta"]  # mutate Redis behind the session's back
        sess.refresh()  # drive through the session API only
        assert not view.tree.exists("zeta")

    def test_destroy_unhooks_observer(self, view_on_tk):
        view, sess, _ = view_on_tk
        view.destroy()
        sess.search("user")  # updates with a dead view must not raise
        assert sess.filter_query == "user"


def test_default_delimiter_is_colon():
    assert DEFAULT_DELIMITER == ":"


def test_backend_error_types_not_shadowed_by_ui_package():
    # The UI re-uses backend errors for its status handling; make sure the
    # public hierarchy is intact (UI imports these from src.key_browser).
    assert issubclass(InvalidKeyOperationError, ValueError)
