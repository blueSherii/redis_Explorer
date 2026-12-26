"""Headless pytest coverage for the Flet Key Browser pane (t_fcc20343).

Drives :class:`src.flet_key_browser.KeyBrowserPane` end-to-end with a real
:class:`src.key_browser.ui.session.KeyBrowserSession` over a dict-backed
redis double — no display, no Redis server, no real profile store.

Covers: connect/disconnect lifecycle, tree rendering (delimiter folders +
keys), substring/glob search, clear/refresh, key selection + value
inspection, TTL set/clear with the snapshot refresh, delete (direct and
confirm-dialog paths), status rendering, and the observer repaint contract.
"""

from __future__ import annotations

import asyncio
import fnmatch
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flet as ft  # noqa: E402

from src.connection.client import ConnectionTestResult  # noqa: E402
from src.connection.profiles import ConnectionProfile  # noqa: E402
from src.connection.ui.manager import ConnectionManager  # noqa: E402
from src.flet_key_browser import KeyBrowserPane  # noqa: E402
from src.key_browser.browser import KeyBrowser  # noqa: E402
from src.key_browser.ui.session import KeyBrowserSession  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeRedis:
    """Dict-backed redis double covering the KeyBrowser client contract."""

    def __init__(self) -> None:
        # key -> (type, payload); payload shape depends on type.
        self.data: dict[str, tuple[str, object]] = {}
        self.ttls: dict[str, int] = {}
        self.closed = False

    # -- helpers ---------------------------------------------------------
    def set_string(self, key: str, value: str) -> None:
        self.data[key] = ("string", value.encode())

    def set_hash(self, key: str, mapping: dict[str, str]) -> None:
        self.data[key] = ("hash", {k.encode(): v.encode() for k, v in mapping.items()})

    def set_list(self, key: str, values: list[str]) -> None:
        self.data[key] = ("list", [v.encode() for v in values])

    # -- read paths ------------------------------------------------------
    def scan(self, cursor: int = 0, match: str = "*", count: int = 100):
        keys = sorted(k for k in self.data if fnmatch.fnmatchcase(k, match))
        return 0, [k.encode() for k in keys]  # single batch, cursor 0

    def type(self, key):  # noqa: A003 — redis method name
        entry = self.data.get(key)
        return entry[0].encode() if entry else b"none"

    def ttl(self, key):
        if key not in self.data:
            return -2
        return self.ttls.get(key, -1)

    def get(self, key):
        entry = self.data.get(key)
        if entry is None or entry[0] != "string":
            return None
        return entry[1]

    def hgetall(self, key):
        entry = self.data.get(key)
        return entry[1] if entry and entry[0] == "hash" else {}

    def lrange(self, key, start, stop):
        entry = self.data.get(key)
        return entry[1] if entry and entry[0] == "list" else []

    def smembers(self, key):
        entry = self.data.get(key)
        if entry and entry[0] == "set":
            return set(entry[1])
        return set()

    def zrange(self, key, start, stop, withscores: bool = False):
        entry = self.data.get(key)
        if entry and entry[0] == "zset":
            return entry[1]
        return []

    def xlen(self, key):
        entry = self.data.get(key)
        return len(entry[1]) if entry and entry[0] == "stream" else 0

    # -- write paths -----------------------------------------------------
    def delete(self, key):
        existed = key in self.data
        self.data.pop(key, None)
        self.ttls.pop(key, None)
        return int(existed)

    def expire(self, key, seconds):
        if key not in self.data:
            return 0
        self.ttls[key] = int(seconds)
        return 1

    def persist(self, key):
        if key not in self.data or key not in self.ttls:
            return 0
        del self.ttls[key]
        return 1

    def close(self) -> None:
        self.closed = True


class FakePage:
    """Minimal flet.Page double: records updates and dialogs."""

    def __init__(self) -> None:
        self.updates = 0
        self.dialogs: list = []

    def update(self) -> None:
        self.updates += 1

    def show_dialog(self, dialog) -> None:
        self.dialogs.append(dialog)


def make_manager(tmp_path: Path) -> ConnectionManager:
    return ConnectionManager(
        path=tmp_path / "connections.json",
        tester=lambda profile: ConnectionTestResult(True, "ok"),
    )


def profile_named(name: str) -> ConnectionProfile:
    return ConnectionProfile(name=name, host="localhost")


@pytest.fixture()
def redis_client():
    client = FakeRedis()
    client.set_string("user:1:name", "alice")
    client.set_string("user:2:name", "bob")
    client.set_string("config:theme", "dark")
    client.set_hash("session:1", {"user": "alice", "role": "admin"})
    client.set_list("queue:jobs", ["a", "b"])
    client.expire("user:1:name", 3600)
    return client


@pytest.fixture()
def pane(tmp_path, redis_client):
    """KeyBrowserPane over a real session + injected fake browser factory."""
    browser = KeyBrowser(redis_client)
    session = KeyBrowserSession(include_metadata=True)
    pane = KeyBrowserPane(
        session=session,
        connection_manager=make_manager(tmp_path),
        connect=lambda profile: browser,
        confirm_deletion=False,  # direct delete path by default
    )
    pane.build()
    pane._redis = redis_client  # explicit seam for assertions
    return pane


@pytest.fixture()
def connected(pane):
    page = FakePage()
    pane.attach(page)
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    return pane, page


# ---------------------------------------------------------------------------
# Construction + lifecycle
# ---------------------------------------------------------------------------


def test_build_headless_returns_column(pane):
    root = pane.build()
    assert isinstance(root, ft.Column)
    assert pane._tree_list is not None
    assert pane._inspector_host is not None


def test_session_property_exposes_session(pane):
    assert isinstance(pane.session, KeyBrowserSession)
    assert pane.session.connected is False


def test_attach_registers_observer(pane):
    page = FakePage()
    pane.attach(page)
    assert pane._session._observers  # observer subscribed
    assert page.updates >= 1


def test_connect_requires_profile(pane):
    pane.refresh_profiles()
    assert pane._profiles == []
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    assert "Select a connection profile first" in pane._status_text.value


def test_connect_success_paints_tree(connected):
    pane, page = connected
    assert pane.session.connected is True
    assert "Connected" in pane._conn_status.value
    # Tree rows rendered for the fake keys (folders + keys).
    assert len(pane._tree_list.controls) > 0
    assert page.updates >= 1


def test_connect_failure_is_redacted(pane, tmp_path):
    pane._connection_manager.save_profile(profile_named("bad"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "bad"

    def exploding_connect(p):
        raise RuntimeError("connection refused")

    pane._connect = exploding_connect
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    assert "Connect failed" in pane._status_text.value
    assert pane._session.connected is False


def test_disconnect_clears_session(connected):
    pane, _ = connected
    pane._on_disconnect_click(SimpleNamespace(control=None))
    assert pane.session.connected is False
    assert pane._browser is None
    assert pane._selected_path is None
    assert pane._snapshot is None
    assert "Not connected" in pane._conn_status.value


def test_disconnect_closes_browser(connected):
    pane, _ = connected
    redis = pane._redis
    pane._on_disconnect_click(SimpleNamespace(control=None))
    assert redis.closed is True


# ---------------------------------------------------------------------------
# Tree rendering
# ---------------------------------------------------------------------------


def test_tree_renders_folders_and_keys(connected):
    pane, _ = connected
    labels = [
        c.content.controls[1].value
        for c in pane._tree_list.controls
        if isinstance(c, ft.Container)
    ]
    # Delimiter folders and leaf keys both present.
    assert any("/" in label for label in labels)
    assert "config:theme" in labels or any("theme" in label for label in labels)


def test_tree_shows_type_and_ttl_info(connected):
    pane, _ = connected
    # user:1:name has a TTL (3600s) — the info text must show it.
    info_texts = [
        c.content.controls[2].value
        for c in pane._tree_list.controls
        if isinstance(c, ft.Container)
    ]
    assert any("3600s" in t for t in info_texts if t)


def test_folder_toggle_collapses_and_expands(connected):
    pane, _ = connected
    # Find a folder row and toggle it.
    folder_paths = [
        node.path
        for node in pane.session.tree
        if not node.is_key
    ]
    assert folder_paths, "expected at least one folder node"
    path = folder_paths[0]
    before = len(pane._tree_list.controls)
    pane._toggle_folder(path)
    collapsed_count = len(pane._tree_list.controls)
    pane._toggle_folder(path)
    assert len(pane._tree_list.controls) == before
    assert collapsed_count <= before


def test_empty_tree_text_when_disconnected(pane):
    pane.attach(FakePage())
    pane._render_tree()
    assert "Not connected" in pane._tree_list.controls[0].value


# ---------------------------------------------------------------------------
# Search / filter / refresh
# ---------------------------------------------------------------------------


def test_substring_search_filters_tree(connected):
    pane, _ = connected
    pane._search_field.value = "user"
    asyncio.run(pane._on_apply_search(SimpleNamespace(control=None)))
    assert pane.session.has_filter is True
    assert pane.session.filter_mode.name == "SUBSTRING"
    # Only user:* keys remain visible.
    assert all("user" in k for k in pane.session.visible_keys)


def test_glob_search_filters_tree(connected):
    pane, _ = connected
    pane._search_field.value = "user:*"
    pane._mode_dropdown.value = "glob"
    asyncio.run(pane._on_apply_search(SimpleNamespace(control=None)))
    assert pane.session.filter_mode.name == "GLOB"
    assert all(k.startswith("user:") for k in pane.session.visible_keys)


def test_search_without_connection_is_rejected(pane):
    pane.attach(FakePage())
    pane._search_field.value = "user"
    asyncio.run(pane._on_apply_search(SimpleNamespace(control=None)))
    # No filter applied while disconnected.
    assert pane.session.has_filter is False


def test_clear_search_restores_all_keys(connected):
    pane, _ = connected
    all_keys = pane.session.visible_keys
    pane._search_field.value = "user"
    asyncio.run(pane._on_apply_search(SimpleNamespace(control=None)))
    assert pane.session.visible_keys != all_keys
    asyncio.run(pane._on_clear_search_click(SimpleNamespace(control=None)))
    assert pane.session.has_filter is False
    assert pane.session.visible_keys == all_keys


def test_refresh_reloads_keys(connected):
    pane, _ = connected
    before = pane.session.visible_keys
    pane._redis.set_string("new:key", "v")
    asyncio.run(pane._on_refresh_click(SimpleNamespace(control=None)))
    assert "new:key" in pane.session.visible_keys
    assert len(pane.session.visible_keys) > len(before)


# ---------------------------------------------------------------------------
# Key selection + inspection
# ---------------------------------------------------------------------------


def test_key_click_selects_and_inspects(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("config:theme"))
    assert pane.session.selected_key == "config:theme"
    assert pane._selected_path == "config:theme"
    assert pane._snapshot is not None
    assert pane._snapshot.value == "dark"
    # Inspector rendered with the TTL row.
    assert len(pane._inspector_host.controls) >= 4


def test_key_click_fills_ttl_field(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("user:1:name"))  # TTL 3600
    assert pane._ttl_field.value == "3600"
    asyncio.run(pane._on_key_click("config:theme"))  # persistent
    assert pane._ttl_field.value == ""


def test_key_click_hash_value(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("session:1"))
    assert pane._snapshot is not None
    assert pane._snapshot.key_type == "hash"
    assert pane._snapshot.value == {"user": "alice", "role": "admin"}


def test_key_click_list_value(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("queue:jobs"))
    assert pane._snapshot is not None
    assert pane._snapshot.value == ["a", "b"]


def test_inspector_placeholder_without_selection(connected):
    pane, _ = connected
    pane._snapshot = None
    pane._render_inspector()
    assert "Select a key" in pane._inspector_host.controls[0].value


# ---------------------------------------------------------------------------
# TTL editing
# ---------------------------------------------------------------------------


def test_set_ttl_requires_selection(connected):
    pane, _ = connected
    pane._ttl_field.value = "60"
    asyncio.run(pane._on_set_ttl_click(SimpleNamespace(control=None)))
    assert "Select a key" in pane._status_text.value


def test_set_ttl_rejects_non_integer(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("config:theme"))
    pane._ttl_field.value = "abc"
    asyncio.run(pane._on_set_ttl_click(SimpleNamespace(control=None)))
    assert "whole number" in pane._status_text.value
    assert "config:theme" not in pane._redis.ttls


def test_set_ttl_applies_and_refreshes_snapshot(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("config:theme"))
    pane._ttl_field.value = "120"
    asyncio.run(pane._on_set_ttl_click(SimpleNamespace(control=None)))
    assert pane._redis.ttls.get("config:theme") == 120
    # Snapshot refreshed: TTL field now shows the new TTL.
    assert pane._ttl_field.value == "120"
    assert pane._snapshot.ttl == 120


def test_clear_ttl_removes_expiry(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("user:1:name"))  # TTL 3600
    asyncio.run(pane._on_clear_ttl_click(SimpleNamespace(control=None)))
    assert "user:1:name" not in pane._redis.ttls
    assert pane._ttl_field.value == ""
    assert pane._snapshot.ttl is None


def test_clear_ttl_requires_selection(connected):
    pane, _ = connected
    asyncio.run(pane._on_clear_ttl_click(SimpleNamespace(control=None)))
    assert "Select a key" in pane._status_text.value


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_without_selection_records_hint(connected):
    pane, _ = connected
    asyncio.run(pane._on_delete_click(SimpleNamespace(control=None)))
    # The session records the "select a key first" hint (Tk parity).
    assert "Select a key" in pane._status_text.value


def test_delete_key_direct_path(connected):
    pane, _ = connected
    asyncio.run(pane._on_key_click("config:theme"))
    asyncio.run(pane._on_delete_click(SimpleNamespace(control=None)))
    assert "config:theme" not in pane._redis.data
    assert pane._selected_path is None
    assert pane._snapshot is None


def test_delete_key_dialog_path(pane, tmp_path, redis_client):
    # confirm_deletion=True + a page → dialog shown, delete on confirm.
    browser = KeyBrowser(redis_client)
    pane = KeyBrowserPane(
        session=KeyBrowserSession(),
        connection_manager=make_manager(tmp_path),
        connect=lambda profile: browser,
        confirm_deletion=True,
    )
    pane.build()
    page = FakePage()
    pane.attach(page)
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    asyncio.run(pane._on_key_click("config:theme"))
    asyncio.run(pane._on_delete_click(SimpleNamespace(control=None)))
    assert len(page.dialogs) == 1
    assert "config:theme" in redis_client.data  # not deleted yet
    # Confirm via the dialog's Delete action.
    confirm = page.dialogs[0].actions[1].on_click
    asyncio.run(confirm(SimpleNamespace(control=None)))
    assert "config:theme" not in redis_client.data


def test_delete_key_cancel_dialog_keeps_key(pane, tmp_path, redis_client):
    browser = KeyBrowser(redis_client)
    pane = KeyBrowserPane(
        session=KeyBrowserSession(),
        connection_manager=make_manager(tmp_path),
        connect=lambda profile: browser,
        confirm_deletion=True,
    )
    pane.build()
    page = FakePage()
    pane.attach(page)
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    asyncio.run(pane._on_key_click("config:theme"))
    asyncio.run(pane._on_delete_click(SimpleNamespace(control=None)))
    cancel = page.dialogs[0].actions[0].on_click
    cancel(SimpleNamespace(control=None))  # Cancel is sync
    assert "config:theme" in redis_client.data
    assert pane._dialog is None


# ---------------------------------------------------------------------------
# Status rendering
# ---------------------------------------------------------------------------


def test_status_error_detection(connected):
    pane, _ = connected
    pane._set_status("Something failed", kind="info")
    assert pane._status_text.value == "Something failed"
    # _render_status derives kind from the session status text.
    pane._session._status = "delete failed"
    pane._render_status()
    # error kind maps to the error colour token.
    from src.flet_key_browser import _STATUS_COLORS

    assert pane._status_text.color == _STATUS_COLORS["error"]