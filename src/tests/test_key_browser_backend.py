"""Tests for the key browser data layer ``src/key_browser`` (card t_9e68c32a).

Two layers, matching the repo's established test conventions:

1. **Hermetic unit tests** — ``KeyBrowser`` driven through its dependency-
   injection seam by redis-py-shaped fakes: sorting, de-duplication, glob vs
   substring search, limits, idempotent delete, validation errors, connection
   error wrapping, close semantics. No network, no server.
2. **Live layer** — a *real* Redis instance: a temporary, per-test-session
   ``redis-server`` spawned on a private localhost port (the same ephemeral
   fixture pattern as ``test_monitoring.py``; no production Redis touched).
   Covers the real-``connect`` path, genuine SCAN glob/substring behaviour
   and delete-through-to-the-server. Nothing is skipped: a missing server
   binary fails loudly with the probed paths (no-skip contract).
"""

from __future__ import annotations

import fnmatch
import pathlib
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import redis  # noqa: E402

from src.key_browser import (  # noqa: E402
    InvalidKeyOperationError,
    KeyBrowser,
    KeyBrowserConnectionError,
    KeyBrowserError,
    KeyInfo,
    SearchMode,
)


# ---------------------------------------------------------------------------
# Scripted fakes (redis-py-shaped, driven through the DI seam)
# ---------------------------------------------------------------------------

Store = Dict[str, Tuple[str, int]]  # key -> (type name, ttl seconds; -1 persistent)


class FakeRedis:
    """Single-page ``scan`` + ``type``/``ttl``/``delete`` over a dict store."""

    def __init__(self, keys: "Store | None" = None) -> None:
        self.store: Store = dict(keys or {})
        self.closed = False
        self.close_calls = 0
        self.scan_calls: List[Tuple[int, Optional[str], int]] = []

    # Redis-py-compatible surface used by KeyBrowser ------------------------
    def scan(self, cursor: int = 0, match: "str | None" = None, count: int = 10):
        self.scan_calls.append((cursor, match, count))
        names = sorted(k for k in self.store if fnmatch.fnmatchcase(k, match or "*"))
        return 0, names

    def type(self, key: str) -> str:  # noqa: A002 - redis-py method name
        return self.store.get(key, ("none", -2))[0]

    def ttl(self, key: str) -> int:
        if key not in self.store:
            return -2
        return self.store[key][1]

    def delete(self, key: str) -> int:
        if key in self.store:
            del self.store[key]
            return 1
        return 0

    def close(self) -> None:
        self.close_calls += 1
        self.closed = True


class ChunkedFake(FakeRedis):
    """Multi-page ``scan``: serves pages of *count* keys, cursors = index."""

    def scan(self, cursor: int = 0, match: "str | None" = None, count: int = 10):
        self.scan_calls.append((cursor, match, count))
        names = sorted(k for k in self.store if fnmatch.fnmatchcase(k, match or "*"))
        page = names[cursor: cursor + max(1, count)]
        nxt = cursor + len(page)
        return (nxt % len(names) if nxt < len(names) else 0), page


class RepeatingCursorFake(FakeRedis):
    """Misbehaving client: never advances the cursor (loop guard must trip)."""

    def scan(self, cursor: int = 0, match: "str | None" = None, count: int = 10):
        names = sorted(k for k in self.store if fnmatch.fnmatchcase(k, match or "*"))
        return 7, names[:1]


class BrokenConnectionFake(FakeRedis):
    """Every command raises a redis-py connection error."""

    def _boom(self, *_a: Any, **_k: Any) -> None:
        raise redis.ConnectionError("connection refused")

    scan = type = ttl = delete = close = _boom  # type: ignore[assignment]


class BytesFake(FakeRedis):
    """Client without ``decode_responses``: everything comes back as bytes."""

    def scan(self, cursor: int = 0, match: "str | None" = None, count: int = 10):
        names = sorted(k for k in self.store if fnmatch.fnmatchcase(k, match or "*"))
        return 0, [k.encode("utf-8") for k in names]

    def type(self, key: str) -> bytes:
        return self.store.get(key, ("none", -2))[0].encode("utf-8")


SAMPLE: Store = {
    "user:1001": ("string", -1),
    "user:1002": ("hash", 300),
    "session:alpha": ("string", 60),
    "Session:beta": ("string", -1),
    "config:max": ("string", -1),
}


@pytest.fixture()
def fake() -> FakeRedis:
    return FakeRedis(SAMPLE)


@pytest.fixture()
def browser(fake: FakeRedis) -> KeyBrowser:
    b = KeyBrowser(fake)
    yield b
    b.close()


# ---------------------------------------------------------------------------
# Layer 1 — hermetic unit tests
# ---------------------------------------------------------------------------

class TestListKeys:
    def test_returns_sorted_deduplicated_keys(self, browser: KeyBrowser, fake: FakeRedis):
        assert browser.list_keys() == sorted(SAMPLE)

    def test_glob_pattern_is_passed_to_scan_match(self, browser: KeyBrowser, fake: FakeRedis):
        assert browser.list_keys("user:*") == ["user:1001", "user:1002"]
        assert fake.scan_calls[-1][:2] == (0, "user:*")

    def test_empty_result_is_empty_list(self, browser: KeyBrowser):
        assert browser.list_keys("nope:*") == []

    def test_multipage_cursor_scan_collects_everything(self):
        data: Store = {f"k{i:03d}": ("string", -1) for i in range(25)}
        with KeyBrowser(ChunkedFake(data), scan_count=10) as b:
            assert b.list_keys() == sorted(data)

    def test_repeating_cursor_terminates_with_guard(self):
        data: Store = {"a": ("string", -1), "b": ("string", -1)}
        with KeyBrowser(RepeatingCursorFake(data)) as b:
            assert b.list_keys() == ["a"]

    def test_bytes_keys_are_decoded(self):
        with KeyBrowser(BytesFake(SAMPLE)) as b:
            assert b.list_keys("Session:*") == ["Session:beta"]

    @pytest.mark.parametrize("bad", ["", None, 123, b"user:*", ["a"]])
    def test_invalid_pattern_rejected(self, browser: KeyBrowser, bad: Any):
        with pytest.raises(InvalidKeyOperationError):
            browser.list_keys(bad)


class TestSearchKeys:
    def test_substring_is_case_insensitive_and_sorted(self, browser: KeyBrowser):
        assert browser.search_keys("SESSION") == ["Session:beta", "session:alpha"]

    def test_glob_mode_uses_redis_pattern(self, browser: KeyBrowser):
        assert browser.search_keys("user:100?", mode=SearchMode.GLOB) == [
            "user:1001",
            "user:1002",
        ]

    def test_mode_accepts_plain_strings_case_insensitively(self, browser: KeyBrowser):
        assert browser.search_keys("config", mode="Substring") == ["config:max"]
        assert browser.search_keys("user:*", mode=" GLOB ") == ["user:1001", "user:1002"]

    def test_limit_keeps_first_n_of_sorted(self, browser: KeyBrowser):
        assert browser.search_keys("*", mode=SearchMode.GLOB, limit=2) == sorted(SAMPLE)[:2]

    def test_substring_with_limit(self, browser: KeyBrowser):
        assert browser.search_keys("s", limit=1) == ["Session:beta"]

    @pytest.mark.parametrize("bad", ["", "   ", None, 42])
    def test_empty_query_rejected(self, browser: KeyBrowser, bad: Any):
        with pytest.raises(InvalidKeyOperationError):
            browser.search_keys(bad)

    def test_unknown_mode_rejected(self, browser: KeyBrowser):
        with pytest.raises(InvalidKeyOperationError, match="search mode"):
            browser.search_keys("x", mode="regex")

    @pytest.mark.parametrize("bad", [0, -1, 2.5, "3", True])
    def test_bad_limit_rejected(self, browser: KeyBrowser, bad: Any):
        with pytest.raises(InvalidKeyOperationError, match="limit"):
            browser.search_keys("user", limit=bad)

    def test_search_mode_parse_round_trip(self):
        assert SearchMode.parse(SearchMode.GLOB) is SearchMode.GLOB
        assert SearchMode.parse("substring") is SearchMode.SUBSTRING


class TestDeleteKey:
    def test_delete_removes_key_and_returns_true(self, browser: KeyBrowser, fake: FakeRedis):
        assert browser.delete_key("user:1001") is True
        assert "user:1001" not in fake.store
        assert "user:1001" not in browser.list_keys()

    def test_delete_missing_returns_false_not_error(self, browser: KeyBrowser):
        assert browser.delete_key("ghost") is False

    def test_delete_is_literal_never_glob(self, browser: KeyBrowser, fake: FakeRedis):
        # A glob-looking key is a literal DEL: matches nothing, removes nothing.
        assert browser.delete_key("user:*") is False
        assert "user:1001" in fake.store

    @pytest.mark.parametrize("bad", ["", None, 7, b"k"])
    def test_invalid_key_rejected(self, browser: KeyBrowser, bad: Any):
        with pytest.raises(InvalidKeyOperationError):
            browser.delete_key(bad)

    def test_delete_propagates_glob_pattern_verbatim(self, fake: FakeRedis):
        fake.store["user:*"] = ("string", -1)  # literal star key exists
        with KeyBrowser(fake) as b:
            assert b.delete_key("user:*") is True  # exact match only


class TestDescribeKey:
    def test_string_with_ttl(self, browser: KeyBrowser):
        info = browser.describe_key("session:alpha")
        assert info == KeyInfo(name="session:alpha", key_type="string", ttl=60)

    def test_persistent_key_has_none_ttl(self, browser: KeyBrowser):
        info = browser.describe_key("user:1001")
        assert info.key_type == "string" and info.ttl is None

    def test_hash_type_reported(self, browser: KeyBrowser):
        info = browser.describe_key("user:1002")
        assert info.key_type == "hash" and info.ttl == 300

    def test_missing_key_raises(self, browser: KeyBrowser):
        with pytest.raises(InvalidKeyOperationError, match="does not exist"):
            browser.describe_key("ghost")

    def test_invalid_key_rejected(self, browser: KeyBrowser):
        with pytest.raises(InvalidKeyOperationError):
            browser.describe_key("")


class TestConnectionAndLifecycle:
    def test_constructor_requires_client(self):
        with pytest.raises(InvalidKeyOperationError):
            KeyBrowser(None)

    @pytest.mark.parametrize("bad", [0, -5, 2.5, True, "10"])
    def test_bad_scan_count_rejected(self, bad: Any):
        with pytest.raises(InvalidKeyOperationError, match="scan_count"):
            KeyBrowser(FakeRedis(), scan_count=bad)

    def test_scan_count_passed_through_to_scan(self, fake: FakeRedis):
        with KeyBrowser(fake, scan_count=7) as b:
            b.list_keys()
        assert fake.scan_calls[-1][2] == 7

    def test_connection_errors_wrapped_on_every_command(self):
        broken = BrokenConnectionFake(SAMPLE)
        b = KeyBrowser(broken)
        with pytest.raises(KeyBrowserConnectionError):
            b.list_keys()
        with pytest.raises(KeyBrowserConnectionError):
            b.search_keys("x")
        with pytest.raises(KeyBrowserConnectionError):
            b.describe_key("user:1001")
        with pytest.raises(KeyBrowserConnectionError):
            b.delete_key("user:1001")

    def test_connection_error_is_also_connection_error(self):
        assert issubclass(KeyBrowserConnectionError, ConnectionError)
        assert issubclass(InvalidKeyOperationError, ValueError)
        assert issubclass(KeyBrowserConnectionError, KeyBrowserError)
        assert issubclass(InvalidKeyOperationError, KeyBrowserError)

    def test_close_is_idempotent_and_closes_client(self, fake: FakeRedis):
        b = KeyBrowser(fake)
        b.close()
        b.close()
        assert fake.close_calls == 1 and fake.closed

    def test_operations_after_close_raise_connection_error(self, fake: FakeRedis):
        b = KeyBrowser(fake)
        b.close()
        for op in (
            lambda: b.list_keys(),
            lambda: b.search_keys("x"),
            lambda: b.describe_key("user:1001"),
            lambda: b.delete_key("user:1001"),
        ):
            with pytest.raises(KeyBrowserConnectionError, match="closed"):
                op()

    def test_context_manager_closes(self, fake: FakeRedis):
        with KeyBrowser(fake) as b:
            assert b.list_keys("user:*")
        assert fake.closed

    def test_close_swallows_client_errors(self):
        class NastyClose(FakeRedis):
            def close(self) -> None:
                raise RuntimeError("close exploded")

        b = KeyBrowser(NastyClose(SAMPLE))
        b.close()  # must not raise


# ---------------------------------------------------------------------------
# Layer 2 — live ephemeral Redis instance (real connect/SCAN/DEL paths)
# ---------------------------------------------------------------------------

def _find_redis_server_binary() -> str:
    """Locate a ``redis-server`` binary; fail loudly, never skip."""
    candidates = []
    env_bin = __import__("os").environ.get("REDIS_SERVER_BIN")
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
def live_server(tmp_path_factory):
    """Session-scoped ephemeral ``redis-server``; yields host/port dict."""
    binary = _find_redis_server_binary()
    workdir = tmp_path_factory.mktemp("key-browser-test-server")
    proc: Optional[subprocess.Popen] = None
    last_error = ""
    for attempt in range(3):
        port = _free_port()
        log_path = workdir / f"server-{attempt}.log"
        log_file = log_path.open("wb")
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


@pytest.fixture()
def live_raw(live_server):
    """Raw decoded client per test, flushed before and after (isolation)."""
    conn = redis.Redis(host=live_server["host"], port=live_server["port"],
                       decode_responses=True)
    conn.flushdb()
    yield conn
    conn.flushdb()
    conn.close()


@pytest.fixture()
def live_browser(live_server):
    with KeyBrowser.connect(live_server["host"], live_server["port"]) as b:
        yield b


class TestLiveRedisInstance:
    def test_connect_lists_seeded_keys_sorted(self, live_raw, live_browser):
        for name in ["zeta", "alpha", "user:9", "user:10", "session:x"]:
            live_raw.set(name, "v")
        assert live_browser.list_keys() == sorted(
            ["zeta", "alpha", "user:9", "user:10", "session:x"]
        )

    def test_glob_and_substring_filter_on_real_server(self, live_raw, live_browser):
        live_raw.set("cache:item:1", "v")
        live_raw.set("cache:item:2", "v")
        live_raw.hset("Cache:meta", "f", "v")
        live_raw.set("other", "v")

        assert live_browser.list_keys("cache:*") == ["cache:item:1", "cache:item:2"]
        # real Redis glob is case-sensitive; "Cache:meta" must not match
        assert live_browser.search_keys("cache:*", mode="glob") == [
            "cache:item:1", "cache:item:2",
        ]
        # substring is case-insensitive across the real keyspace
        assert live_browser.search_keys("cache:") == [
            "Cache:meta", "cache:item:1", "cache:item:2",
        ]
        assert live_browser.search_keys("item:", mode="substring", limit=1) == [
            "cache:item:1",
        ]

    def test_delete_removes_key_from_the_server(self, live_raw, live_browser):
        live_raw.set("doomed", "v")
        assert live_browser.delete_key("doomed") is True
        assert live_raw.exists("doomed") == 0
        assert live_browser.delete_key("doomed") is False
        assert "doomed" not in live_browser.list_keys()

    def test_describe_reports_type_and_ttl(self, live_raw, live_browser):
        live_raw.set("plain", "v")
        live_raw.set("expiring", "v", ex=100)
        live_raw.hset("ahash", "f", "v")

        assert live_browser.describe_key("plain").ttl is None
        ttl_info = live_browser.describe_key("expiring")
        assert 0 < ttl_info.ttl <= 100
        assert live_browser.describe_key("ahash").key_type == "hash"
        with pytest.raises(InvalidKeyOperationError, match="does not exist"):
            live_browser.describe_key("ghost")

    def test_connect_failure_raises_wrapped_connection_error(self):
        dead_port = _free_port()  # bound and released — nothing listens there
        with pytest.raises(KeyBrowserConnectionError, match="cannot connect"):
            KeyBrowser.connect("127.0.0.1", dead_port, socket_connect_timeout=1.0)

    def test_connect_rejects_bad_arguments_before_socket(self):
        with pytest.raises(InvalidKeyOperationError):
            KeyBrowser.connect("", 6379)
        with pytest.raises(InvalidKeyOperationError):
            KeyBrowser.connect("localhost", 70000)
        with pytest.raises(InvalidKeyOperationError):
            KeyBrowser.connect("localhost", 6379, db=-1)
