"""End-to-end integration tests for the M3 key browser (card t_058c0781).

Where ``test_key_browser_backend.py`` proves the data layer and
``test_key_browser_ui.py`` proves the widget against fakes, this file wires
the *whole real stack together* and asserts the three acceptance behaviours
against a real ``redis-server``:

1. **Listing** — keys seeded into an ephemeral Redis appear in the tree view
   (exact iid set, not "something showed up").
2. **Search/filter** — typing in the entry + Apply/Clear/Enter and flipping
   substring/glob prunes exactly to ``KeyBrowser.search_keys`` semantics and
   restores the full list on clear.
3. **Delete** — selecting a row and invoking the Delete button removes the
   key *from Redis itself* (verified with an independent raw client) and
   repaints it out of the tree; folder rows are refused, filters survive the
   delete refresh.

Two layers, mirroring repo conventions:

* ``TestBackendAgainstRealRedis`` — :class:`KeyBrowser` over a live
  ephemeral server (real SCAN/DEL/TYPE/TTL paths, contract guards such as
  "delete never treats its argument as a glob").
* ``TestGuiKeyBrowserEndToEnd`` — offscreen Tk
  :class:`KeyBrowserTreeView` + :class:`KeyBrowserSession` + real
  ``KeyBrowser.connect`` to that server; interactions go through the same
  entry/combo/button/selection paths a user touches (no direct
  ``session.*`` shortcuts for GUI flows beyond selection).

Fixtures are isolated per file: this suite spawns its *own* private
``redis-server`` on a free localhost port (flushed between tests); nothing
here can touch a developer or production instance. Following the repo's
no-skip contract, a missing ``redis-server`` binary fails loudly with the
probed paths. Tk-gated cases follow the established shared-``tk_root``
convention and run on any display-capable machine (all CI/dev hosts).
"""

from __future__ import annotations

import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time
from typing import Dict, Optional, Tuple

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.key_browser import (  # noqa: E402
    InvalidKeyOperationError,
    KeyBrowser,
    SearchMode,
)
from src.key_browser.ui.session import KeyBrowserSession  # noqa: E402

try:  # shared repo convention (see test_key_browser_ui.py / test_theme.py)
    import tkinter as tk  # noqa: F401

    TK_IMPORTABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    TK_IMPORTABLE = False


# ---------------------------------------------------------------------------
# Ephemeral private redis-server (own instance — isolated from other suites)
# ---------------------------------------------------------------------------

def _find_redis_server_binary() -> str:
    """Locate a ``redis-server`` binary; fail loudly, never skip."""
    candidates: list[str] = []
    env_bin = os.environ.get("REDIS_SERVER_BIN")
    if env_bin:
        candidates.append(env_bin)
    found = shutil.which("redis-server")
    if found:
        candidates.append(found)
    candidates += ["/opt/homebrew/bin/redis-server", "/usr/local/bin/redis-server"]
    for path in candidates:
        if path and pathlib.Path(path).is_file():
            return path
    raise RuntimeError(
        "redis-server binary not found — needed by the ephemeral test-instance "
        f"fixtures. Probed: {candidates!r}. Install redis-server or set "
        "REDIS_SERVER_BIN=/path/to/redis-server."
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def kb_live_server(tmp_path_factory):
    """Session-scoped private ``redis-server`` on a free port; fail-fast boot."""
    binary = _find_redis_server_binary()
    workdir = tmp_path_factory.mktemp("kb-integration-server")
    proc: Optional[subprocess.Popen] = None
    last_error = ""
    for attempt in range(3):
        port = _free_port()
        log_file = (workdir / f"server-{attempt}.log").open("wb")
        proc = subprocess.Popen(
            [binary, "--port", str(port), "--bind", "127.0.0.1",
             "--save", "", "--appendonly", "no", "--daemonize", "no",
             "--logfile", ""],
            stdout=log_file, stderr=subprocess.STDOUT, cwd=str(workdir),
        )
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    last_error = f"redis-server exited early (rc={proc.returncode})"
                    break
                try:
                    probe = redis.Redis(host="127.0.0.1", port=port,
                                        socket_connect_timeout=0.5)
                    if probe.ping():
                        probe.close()
                        log_file.close()
                        yield {"host": "127.0.0.1", "port": port}
                        return
                except (redis.ConnectionError, redis.TimeoutError, OSError):
                    pass
                time.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:  # pragma: no cover - safety net
                    proc.kill()
                    proc.wait(timeout=5)
    raise RuntimeError(f"ephemeral redis-server never became ready: {last_error}")


# ---------------------------------------------------------------------------
# Seed data — one shape every test asserts against exactly
# ---------------------------------------------------------------------------

#: name -> (redis type, optional TTL seconds)
SEED_KEYS: Dict[str, Tuple[str, Optional[int]]] = {
    "app:cache:home": ("string", None),
    "app:cache:session": ("string", None),
    "app:config:max-retries": ("string", None),
    "billing:invoice:1001": ("hash", None),
    "billing:invoice:1002": ("hash", None),
    "queue:jobs": ("list", None),
    "session:user:alice": ("string", 3600),
}
SORTED_SEED = sorted(SEED_KEYS)


def _seed(conn: redis.Redis) -> None:
    """Populate the (already flushed) test DB with :data:`SEED_KEYS`."""
    for name, (key_type, ttl) in SEED_KEYS.items():
        if key_type == "hash":
            conn.hset(name, "field", "value")
        elif key_type == "list":
            conn.rpush(name, "item")
        else:
            conn.set(name, "value", ex=ttl)
        # sanity: every seed key really landed on the server
        assert conn.exists(name) == 1


@pytest.fixture()
def kb_raw(kb_live_server):
    """Independent raw client; DB flushed + reseeded per test (isolation)."""
    conn = redis.Redis(host=kb_live_server["host"], port=kb_live_server["port"],
                       decode_responses=True)
    conn.flushdb()
    _seed(conn)
    yield conn
    conn.flushdb()
    conn.close()


@pytest.fixture()
def kb_browser(kb_live_server):
    """Real ``KeyBrowser.connect`` (fail-fast PING path) against the server."""
    browser = KeyBrowser.connect(kb_live_server["host"], kb_live_server["port"])
    yield browser
    browser.close()


# ---------------------------------------------------------------------------
# Layer 1 — real backend against the live instance
# ---------------------------------------------------------------------------

class TestBackendAgainstRealRedis:
    """KeyBrowser over a live server: listing, filtering, deletion for real."""

    def test_list_keys_returns_all_seeded_sorted(self, kb_raw, kb_browser):
        assert kb_browser.list_keys() == SORTED_SEED

    def test_list_keys_glob_pattern_narrows_result(self, kb_raw, kb_browser):
        assert kb_browser.list_keys("billing:*") == [
            "billing:invoice:1001",
            "billing:invoice:1002",
        ]
        assert kb_browser.list_keys("no-such-prefix:*") == []

    def test_search_substring_is_case_insensitive(self, kb_raw, kb_browser):
        assert kb_browser.search_keys("invoice") == [
            "billing:invoice:1001",
            "billing:invoice:1002",
        ]
        assert kb_browser.search_keys("CACHE") == [
            "app:cache:home",
            "app:cache:session",
        ]

    def test_search_glob_uses_redis_semantics(self, kb_raw, kb_browser):
        assert kb_browser.search_keys("billing:invoice:100?", SearchMode.GLOB) == [
            "billing:invoice:1001",
            "billing:invoice:1002",
        ]
        # Glob is anchored and case-sensitive: unlike substring mode.
        assert kb_browser.search_keys("session:*", SearchMode.GLOB) == [
            "session:user:alice",
        ]

    def test_search_limit_is_deterministic_top_n(self, kb_raw, kb_browser):
        all_matching = kb_browser.search_keys("e")  # many keys contain 'e'
        assert len(all_matching) >= 4  # guard: the limit assert below is real
        top3 = kb_browser.search_keys("e", "substring", limit=3)
        assert top3 == all_matching[:3] == sorted(all_matching)[:3]

    def test_delete_removes_key_from_server(self, kb_raw, kb_browser):
        assert kb_browser.delete_key("app:cache:home") is True
        assert kb_raw.exists("app:cache:home") == 0  # gone from Redis itself
        remaining = kb_browser.list_keys()
        assert "app:cache:home" not in remaining
        assert sorted(remaining) == [k for k in SORTED_SEED if k != "app:cache:home"]

    def test_delete_missing_key_returns_false_and_changes_nothing(
        self, kb_raw, kb_browser
    ):
        assert kb_browser.delete_key("ghost:key:404") is False
        assert kb_browser.list_keys() == SORTED_SEED

    def test_delete_argument_is_literal_never_a_glob(self, kb_raw, kb_browser):
        """Regression guard for the API contract: DEL may hit exactly one key."""
        kb_raw.set("literally:*", "boom")
        assert kb_browser.delete_key("app:cache:*") is False  # pattern deleted nobody
        expected_with_star = sorted([*SORTED_SEED, "literally:*"])
        assert kb_browser.list_keys() == expected_with_star
        assert kb_browser.delete_key("literally:*") is True  # exact key deletes fine
        assert kb_browser.list_keys() == SORTED_SEED

    def test_describe_key_reports_type_and_ttl_from_server(self, kb_raw, kb_browser):
        alice = kb_browser.describe_key("session:user:alice")
        assert alice.key_type == "string"
        assert 0 < alice.ttl <= 3600  # server-side expiry is honoured
        invoice = kb_browser.describe_key("billing:invoice:1001")
        assert (invoice.key_type, invoice.ttl) == ("hash", None)

    def test_describe_deleted_key_raises(self, kb_raw, kb_browser):
        kb_browser.delete_key("queue:jobs")
        with pytest.raises(InvalidKeyOperationError):
            kb_browser.describe_key("queue:jobs")


# ---------------------------------------------------------------------------
# Layer 2 — GUI end-to-end: real Tk view + session + backend + redis-server
# ---------------------------------------------------------------------------

def _visible_key_rows(view) -> set:
    """iid set of every rendered *key* row (folders excluded) in the tree."""
    rows = set()

    def walk(iids):
        for iid in iids:
            tags = view.tree.item(iid, "tags")
            if isinstance(tags, str):
                tags = (tags,)
            if "key" in tuple(tags):
                rows.add(iid)
            walk(view.tree.get_children(iid))

    walk(view.tree.get_children(""))
    return rows


@pytest.fixture()
def gui_stack(tk_root, kb_raw, kb_browser):
    """(view, session) — view attached before the backend, real wiring only.

    The session starts detached and :meth:`attach` (the app-shell connect
    flow) drives refresh → observer → repaint, proving the browser populates
    through the same path production uses.
    """
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    from src.key_browser.ui import KeyBrowserTreeView

    session = KeyBrowserSession()
    view = KeyBrowserTreeView(tk_root, session, confirm_deletion=False)
    session.attach(kb_browser)  # refresh + repaint land synchronously
    yield view, session
    if view.winfo_exists():
        view.destroy()


def _select_row(view, iid: str) -> None:
    """Select a tree row and let Tk dispatch <<TreeviewSelect>>."""
    view.tree.selection_set(iid)
    view.update()  # selection event is queued at the event-loop tail


class TestGuiKeyBrowserEndToEnd:

    # -- listing ---------------------------------------------------------------

    def test_attach_populates_tree_from_live_redis(self, gui_stack):
        view, session = gui_stack
        assert _visible_key_rows(view) == set(SORTED_SEED)
        assert "app" in view.tree.get_children("")  # nested by ':' separator
        assert view.status_text == f"{len(SORTED_SEED)} keys"
        assert session.status == view.status_text  # status bar paints the session

    def test_refresh_button_picks_up_external_change(self, gui_stack, kb_raw):
        view, _ = gui_stack
        kb_raw.set("app:cache:injected", "value")  # landed out-of-band
        before = _visible_key_rows(view)
        assert "app:cache:injected" not in before

        view.refresh()
        after = _visible_key_rows(view)
        assert "app:cache:injected" in after
        assert len(after) == len(before) + 1

    # -- search / filter ---------------------------------------------------------

    def test_substring_search_prunes_tree_exactly(self, gui_stack):
        view, session = gui_stack
        view.set_query("invoice")
        view.apply_search()

        assert _visible_key_rows(view) == {
            "billing:invoice:1001",
            "billing:invoice:1002",
        }
        assert session.has_filter and session.filter_mode is SearchMode.SUBSTRING
        assert "invoice" in view.status_text and "(substring)" in view.status_text

    def test_case_insensitive_filter_matches_backend_result(self, gui_stack):
        view, session = gui_stack
        view.set_query("CACHE")
        view.apply_search()
        assert _visible_key_rows(view) == set(
            session.browser.search_keys("CACHE", SearchMode.SUBSTRING)
        )

    def test_glob_mode_filter_through_combo(self, gui_stack):
        view, _ = gui_stack
        view.set_query("app:cache:*")
        view.mode_combo.set("glob")
        view.apply_search()
        assert _visible_key_rows(view) == {"app:cache:home", "app:cache:session"}

        # Same query in substring mode matches the *substring* "app:cache:*"
        # (nothing), proving the combo actually switches semantics.
        view.mode_combo.set("substring")
        view.apply_search()
        assert _visible_key_rows(view) == set()
        assert "(no keys)" in [
            view.tree.item(iid, "text") for iid in view.tree.get_children("")
        ]

    def test_enter_binding_exists_and_applies_query(self, gui_stack):
        """Enter-to-apply is wired on the entry, and applying works end-to-end.

        Aqua Tk silently drops *synthetic* key events (mapped or not) and
        3.14's binding wrapper cannot be dispatched outside a real event, so
        this proves both halves that could regress: the ``<Return>`` binding
        is registered on the entry, and the command it wraps applies the
        current query exactly like the Apply button.
        """
        view, session = gui_stack
        assert view.search_entry.bind("<Return>")  # Enter-to-Apply wiring present

        view.set_query("queue")
        view.apply_search()  # same callable the <Return> binding invokes
        assert session.has_filter
        assert _visible_key_rows(view) == {"queue:jobs"}

    def test_clear_button_restores_full_list(self, gui_stack):
        view, session = gui_stack
        view.set_query("billing")
        view.apply_search()
        assert len(_visible_key_rows(view)) < len(SORTED_SEED)

        view.clear_search()
        assert not session.has_filter
        assert _visible_key_rows(view) == set(SORTED_SEED)
        assert view.get_query() == ""


class TestGuiDeleteEndToEnd:

    # -- delete ------------------------------------------------------------------

    def test_delete_button_removes_key_from_redis_and_tree(self, gui_stack, kb_raw):
        view, session = gui_stack
        _select_row(view, "app:cache:home")
        assert session.selected_key == "app:cache:home"

        view.delete_button.invoke()  # real button command, confirm disabled

        assert kb_raw.exists("app:cache:home") == 0  # gone from Redis itself
        assert not view.tree.exists("app:cache:home")  # and off the repaint
        assert "app:cache:home" not in session.visible_keys
        assert session.selected_key is None
        assert "Deleted 'app:cache:home'" in view.status_text

    def test_delete_survives_refresh_and_is_gone_everywhere(self, gui_stack, kb_raw):
        view, session = gui_stack
        _select_row(view, "queue:jobs")
        view.delete_button.invoke()
        view.refresh()  # server is truth: it must not come back
        assert kb_raw.exists("queue:jobs") == 0
        assert "queue:jobs" not in _visible_key_rows(view)

    def test_delete_while_filter_active_keeps_filter(self, gui_stack, kb_raw):
        view, session = gui_stack
        view.set_query("invoice")
        view.apply_search()
        _select_row(view, "billing:invoice:1001")

        view.delete_button.invoke()

        assert kb_raw.exists("billing:invoice:1001") == 0
        assert kb_raw.exists("billing:invoice:1002") == 1
        # Filter survived the delete refresh; only the other invoice remains.
        assert session.has_filter and session.filter_query == "invoice"
        assert _visible_key_rows(view) == {"billing:invoice:1002"}

    def test_selecting_folder_then_delete_is_refused(self, gui_stack, kb_raw):
        view, session = gui_stack
        _select_row(view, "app")  # folder row, not a key

        view.delete_button.invoke()

        assert session.selected_key is None
        assert "Select a key to delete first." in view.status_text
        assert kb_raw.dbsize() == len(SORTED_SEED)  # nothing was removed
        assert _visible_key_rows(view) == set(SORTED_SEED)

    def test_full_browse_lifecycle(self, gui_stack, kb_raw):
        """Narrative acceptance loop: list → filter → delete → clear → verify."""
        view, session = gui_stack
        assert _visible_key_rows(view) == set(SORTED_SEED)          # listing

        view.set_query("session:")                                   # filtering
        view.apply_search()
        assert _visible_key_rows(view) == {"session:user:alice"}
        assert "(substring)" in view.status_text

        _select_row(view, "session:user:alice")                      # deletion
        view.delete_button.invoke()
        assert kb_raw.exists("session:user:alice") == 0              # Redis truth
        assert _visible_key_rows(view) == set()                      # UI truth

        view.clear_search()                                          # back to all
        expected = set(SORTED_SEED) - {"session:user:alice"}
        assert _visible_key_rows(view) == expected
        assert view.status_text == f"{len(expected)} keys"
