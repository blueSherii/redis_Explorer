"""Tests for the Flet visualization dashboard stack (t_f30a2af9).

Covers the three layers landed for the Tk→Flet visualization port:

* :mod:`src.visualization.metrics` — TTL bucketing, bounded keyspace scans
  (pipeline + fallback paths), curated ``INFO`` summaries;
* :mod:`src.visualization.live_dashboard` — the controller contract:
  rolling memory window, chart updates, error containment, reset;
* :class:`src.flet_visualization.VisualizationPane` — headless build,
  profile attach, connect → immediate refresh → real PNG payloads,
  charts refreshing when data changes, auto-refresh task lifecycle.

Headless by construction (Agg figures + plain flet control objects).  The
live class spins up a private ``redis-server`` on an ephemeral port using
the exact convention of :mod:`src.tests.test_key_browser_integration` — a
missing server binary fails loudly (no skips), and the shared ``:6379``
instance is never touched.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import flet as ft
import matplotlib.pyplot as plt
import pytest

from src.connection.profiles import ConnectionProfile, save_profiles
from src.connection.ui.manager import ConnectionManager
from src.flet_visualization import VisualizationPane
from src.visualization.live_dashboard import VisualizationController, render_figure_png
from src.visualization.metrics import (
    NO_EXPIRY_BUCKET,
    TTL_BUCKETS,
    bucket_ttl,
    format_uptime,
    scan_keyspace,
    server_info_summary,
)

PNG_MAGIC = b"\x89PNG"


@pytest.fixture(autouse=True)
def _no_figures_leak():
    """Every chart owns a pyplot Figure; make sure none accumulate across tests."""
    yield
    plt.close("all")


# --------------------------------------------------------------------------- #
# Fakes (redis-py-shaped; same contract the Tk LiveChartFeed relied on)       #
# --------------------------------------------------------------------------- #


class FakePipeline:
    def __init__(self, client: "FakeRedisClient") -> None:
        self.client = client
        self.ops: list[tuple[str, str]] = []

    def type(self, key: str) -> None:  # noqa: A003 - mirrors redis-py
        self.ops.append(("type", key))

    def ttl(self, key: str) -> None:
        self.ops.append(("ttl", key))

    def execute(self) -> list:
        out: list = []
        for op, key in self.ops:
            entry = self.client.store.get(key)
            if entry is None:  # vanished between SCAN and the lookup
                # One reply per queued command (like real redis), never two.
                out.append(b"none" if op == "type" else -2)
                continue
            key_type, ttl, _value = entry
            out.append(key_type.encode() if op == "type" else ttl)
        return out


class FakeRedisClient:
    """Minimal redis-py surface: info/scan/type/ttl/dbsize/pipeline/ping."""

    def __init__(self) -> None:
        self.store: dict[str, tuple[str, int, str]] = {}
        self.used_memory = 10 * 1024 * 1024
        self.fail_info = False
        self.closed = False

    def pipeline(self, transaction: bool = False) -> FakePipeline:
        return FakePipeline(self)

    def scan(self, cursor=0, match="*", count=10):  # noqa: A002
        keys = list(self.store)
        half = len(keys) // 2 + len(keys) % 2
        if cursor in (0, "0"):
            return (1 if half < len(keys) else 0), keys[:half]
        return 0, keys[half:]

    def type(self, key: str) -> str:  # noqa: A003 - mirrors redis-py
        entry = self.store.get(key)
        return entry[0] if entry else "none"

    def ttl(self, key: str) -> int:
        entry = self.store.get(key)
        return entry[1] if entry else -2

    def dbsize(self) -> int:
        return len(self.store)

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        self.closed = True

    def info(self, section=None) -> dict:
        if self.fail_info:
            raise ConnectionError("connection reset by peer")
        return {
            "redis_version": "7.4.0",
            "uptime_in_seconds": 90000,
            "connected_clients": "5",
            "maxclients": "10000",
            "used_memory": self.used_memory,
            "used_memory_peak": max(self.used_memory, 12 * 1024 * 1024),
            "used_memory_human": f"{self.used_memory / (1024 * 1024):.2f}M",
            "used_memory_peak_human": "12.00M",
            "maxmemory": "0",
            "maxmemory_human": "0B",
            "instantaneous_ops_per_sec": "42",
            "keyspace_hits": "80",
            "keyspace_misses": "20",
            "evicted_keys": "0",
            "expired_keys": "3",
            "total_connections_received": "77",
            "keyspace": {"db0": {"keys": len(self.store), "expires": 1}},
        }


def seeded_client() -> FakeRedisClient:
    client = FakeRedisClient()
    client.store = {
        "app:a": ("string", -1, "1"),        # persistent
        "app:b": ("string", 3600, "2"),      # 1-24 h
        "app:h": ("hash", 30, ""),           # <1 min
        "app:z": ("zset", -1, ""),           # persistent
    }
    return client


class NoPipelineClient(FakeRedisClient):
    """Client without pipeline support (fallback path)."""

    def pipeline(self, transaction: bool = False):  # pragma: no cover - guard
        raise AttributeError("pipeline unsupported")


class FakePage:
    """Stands in for flet.Page — the pane only ever calls update()."""

    def __init__(self) -> None:
        self.updates = 0

    def update(self) -> None:
        self.updates += 1


def make_pane(tmp_path, client=None, **kwargs) -> tuple[VisualizationPane, FakeRedisClient]:
    """Pane wired to a temp-dir profile store and an injected connect()."""
    client = client if client is not None else seeded_client()
    profiles_path = Path(tmp_path) / "connections.json"
    save_profiles(
        [{"name": "lab", "host": "127.0.0.1", "port": 6399, "db": 0}], profiles_path
    )
    pane = VisualizationPane(
        connection_manager=ConnectionManager(path=profiles_path),
        connect=lambda profile: client,
        **kwargs,
    )
    return pane, client


# --------------------------------------------------------------------------- #
# metrics.py — pure data functions                                            #
# --------------------------------------------------------------------------- #


class TestBucketTtl:
    @pytest.mark.parametrize(
        ("seconds", "bucket"),
        [
            (None, NO_EXPIRY_BUCKET),
            (-1, NO_EXPIRY_BUCKET),   # persistent
            (-2, NO_EXPIRY_BUCKET),   # already gone
            (0, "<1 min"),
            (59, "<1 min"),
            (60, "1-10 min"),
            (599, "1-10 min"),
            (600, "10-60 min"),
            (3599, "10-60 min"),
            (3600, "1-24 h"),
            (86399, "1-24 h"),
            (86400, ">24 h"),
        ],
    )
    def test_boundaries(self, seconds, bucket):
        assert bucket_ttl(seconds) == bucket


class TestScanKeyspace:
    def test_counts_and_buckets(self):
        snap = scan_keyspace(seeded_client())
        assert snap.type_counts == {"string": 2, "hash": 1, "zset": 1}
        assert list(snap.type_counts) == ["string", "hash", "zset"]  # canonical order
        assert snap.ttl_buckets == {
            "no expiry": 2, "<1 min": 1, "1-10 min": 0,
            "10-60 min": 0, "1-24 h": 1, ">24 h": 0,
        }
        assert list(snap.ttl_buckets) == list(TTL_BUCKETS)  # fixed order
        assert snap.dbsize == 4
        assert snap.scanned == 4
        assert snap.truncated is False

    def test_max_keys_cap_marks_truncated(self):
        client = seeded_client()
        snap = scan_keyspace(client, max_keys=2)
        assert snap.truncated is True
        assert sum(snap.type_counts.values()) == 2
        assert snap.scanned == 2

    def test_pipeline_fallback_without_pipeline(self):
        base = seeded_client()
        client = NoPipelineClient()
        client.store = dict(base.store)
        snap = scan_keyspace(client)
        assert snap.type_counts == {"string": 2, "hash": 1, "zset": 1}

    def test_vanished_keys_skipped(self):
        client = seeded_client()
        real_scan = client.scan

        def scan_with_ghost(cursor=0, match="*", count=10):
            next_cursor, keys = real_scan(cursor=cursor, match=match, count=count)
            if cursor in (0, "0") and keys:
                keys = ["ghost"] + keys  # expires before TYPE runs
            return next_cursor, keys

        client.scan = scan_with_ghost
        snap = scan_keyspace(client)
        assert snap.scanned == 4  # ghost contributes nothing

    def test_dbsize_failure_tolerated(self):
        client = seeded_client()

        def boom():
            raise RuntimeError("dbsize not allowed")

        client.dbsize = boom
        snap = scan_keyspace(client)
        assert snap.dbsize is None
        assert snap.scanned == 4


class TestServerInfoSummary:
    def test_curated_rows(self):
        rows = dict(server_info_summary(seeded_client().info()))
        assert rows["Redis version"] == "7.4.0"
        assert rows["Uptime"] == "1d 1h 0m"
        assert rows["Connected clients"] == "5 / 10000"
        assert rows["Max memory"] == "no limit"          # maxmemory 0
        assert rows["Hits / misses"] == "80 / 20 (80.0%)"
        assert rows["Keyspace"].startswith("db0: keys=4")

    def test_missing_fields_render_na(self):
        rows = dict(server_info_summary({}))
        assert rows["Redis version"] == "n/a"
        assert rows["Uptime"] == "n/a"
        assert rows["Hits / misses"] == "n/a"
        assert rows["Keyspace"] == "n/a"
        # row set stays stable so the panel layout never jumps
        assert len(rows) == 12

    def test_cluster_mode_annotated(self):
        rows = dict(server_info_summary({"redis_version": "7.4.0", "redis_mode": "cluster"}))
        assert rows["Redis version"] == "7.4.0 (cluster)"

    def test_format_uptime_shapes(self):
        assert format_uptime(45) == "45s"
        assert format_uptime(125) == "2m 5s"
        assert format_uptime(3725) == "1h 2m"
        assert format_uptime("bogus") == "n/a"


# --------------------------------------------------------------------------- #
# live_dashboard.py — controller contract                                     #
# --------------------------------------------------------------------------- #


class TestVisualizationController:
    def test_refresh_updates_all_surfaces(self):
        client = seeded_client()
        ctl = VisualizationController(lambda: client)
        try:
            state = ctl.refresh()
            assert state["error"] is None
            assert state["keys"] == pytest.approx({"string": 2, "hash": 1, "zset": 1})
            assert state["memory"]["used"] == [pytest.approx(10.0)]
            assert ctl.server_rows[0] == ("Redis version", "7.4.0")
        finally:
            ctl.close()

    def test_rolling_window_capped(self):
        client = seeded_client()
        ctl = VisualizationController(lambda: client, max_samples=3)
        try:
            for i in range(5):
                client.used_memory = (10 + i) * 1024 * 1024
                ctl.refresh()
            window = ctl.memory_chart.get_series()["used"]
            assert len(window) == 3
            assert window[-1] == pytest.approx(14.0)
        finally:
            ctl.close()

    def test_error_contained_and_previous_plots_survive(self):
        client = seeded_client()
        ctl = VisualizationController(lambda: client)
        try:
            ctl.refresh()
            before = ctl.key_dist_chart.get_counts()
            client.fail_info = True
            state = ctl.refresh()
            assert state["error"] and "connection reset" in state["error"]
            assert ctl.refresh_count == 1  # failed poll does not count
            assert ctl.key_dist_chart.get_counts() == before  # plots survive
            client.fail_info = False
            ctl.refresh()
            assert ctl.last_error is None  # next success clears it
            assert ctl.refresh_count == 2
        finally:
            ctl.close()

    def test_disconnected_raises_then_contains(self):
        ctl = VisualizationController(lambda: None)
        try:
            with pytest.raises(ConnectionError):
                ctl.poll()
            state = ctl.refresh()
            assert "not connected" in state["error"]
        finally:
            ctl.close()

    def test_reset_clears_everything(self):
        client = seeded_client()
        ctl = VisualizationController(lambda: client)
        try:
            ctl.refresh()
            ctl.reset()
            assert ctl.refresh_count == 0
            assert ctl.memory_chart.get_series() == {}
            assert ctl.key_dist_chart.get_counts() == {}
            assert ctl.server_rows == []
            assert ctl.keyspace_snapshot is None
        finally:
            ctl.close()

    def test_render_figure_png_is_real_png(self):
        client = seeded_client()
        ctl = VisualizationController(lambda: client)
        try:
            ctl.refresh()
            png = render_figure_png(ctl.memory_chart.fig)
            assert png.startswith(PNG_MAGIC)
            assert len(png) > 1000
        finally:
            ctl.close()


# --------------------------------------------------------------------------- #
# flet_visualization.py — the pane (headless; fake page)                      #
# --------------------------------------------------------------------------- #


class TestVisualizationPaneHeadless:
    def test_build_is_headless_and_idempotent(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        root = pane.build()
        assert isinstance(root, ft.Column)
        assert pane.build() is root  # same tree returned

    def test_attach_loads_profiles(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        options = [o.key if hasattr(o, "key") else o.value for o in pane._profiles.options]
        assert options == ["lab"]
        assert pane._profiles.value == "lab"

    def test_connect_refreshes_and_renders_pngs(self, tmp_path):
        pane, client = make_pane(tmp_path)
        page = FakePage()
        pane.build()
        pane.attach(page)
        asyncio.run(pane._on_connect_click())
        assert pane._controller.refresh_count == 1
        for holder in (pane._memory_holder, pane._key_dist_holder, pane._ttl_holder):
            image = holder.content
            assert isinstance(image, ft.Image)
            payload = image.src if isinstance(image.src, bytes) else image.src_bytes
            assert payload and bytes(payload).startswith(PNG_MAGIC)
        assert page.updates > 0

    def test_charts_refresh_when_data_changes(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert pane._controller.key_dist_chart.get_counts()["hash"] == 1

        # Server-side data changes → the next refresh must show it.
        client.store["app:newhash"] = ("hash", -1, "")
        client.store.pop("app:z")
        client.used_memory = 99 * 1024 * 1024
        before_png = bytes(pane._key_dist_holder.content.src)
        asyncio.run(pane._on_refresh_click())

        counts = pane._controller.key_dist_chart.get_counts()
        assert counts["hash"] == 2
        assert "zset" not in counts
        memory_window = pane._controller.memory_chart.get_series()["used"]
        assert len(memory_window) == 2
        assert memory_window[-1] == pytest.approx(99.0)
        after_png = bytes(pane._key_dist_holder.content.src)
        assert after_png != before_png  # repainted image, not stale pixels

    def test_ttl_buckets_refresh_with_data(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert pane._controller.ttl_chart.get_counts()["no expiry"] == 2
        client.store["app:a"] = ("string", 7200, "1")  # no expiry -> 1-24 h
        asyncio.run(pane._refresh_btn.on_click(None))
        buckets = pane._controller.ttl_chart.get_counts()
        assert buckets["no expiry"] == 1
        assert buckets["1-24 h"] == 2

    def test_poll_failure_keeps_charts_and_reports_status(self, tmp_path):
        pane, client = make_pane(tmp_path)
        page = FakePage()
        pane.build()
        pane.attach(page)
        asyncio.run(pane._on_connect_click())
        good_counts = pane._controller.key_dist_chart.get_counts()

        client.fail_info = True
        asyncio.run(pane._on_refresh_click())
        assert pane._controller.key_dist_chart.get_counts() == good_counts
        status_text = pane._status.controls[1].value
        assert "sample:" in status_text  # error surfaced on the status bar

    def test_connect_failure_reported_without_crash(self, tmp_path):
        pane_path = Path(tmp_path) / "connections.json"
        save_profiles([{"name": "lab", "host": "127.0.0.1", "port": 6399}], pane_path)

        def refuse(profile):
            raise ConnectionError("Connection refused")

        pane = VisualizationPane(
            connection_manager=ConnectionManager(path=pane_path), connect=refuse
        )
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert pane._client is None
        status_text = pane._connection_status.controls[1].value
        assert "Connect failed" in status_text
        assert pane._connect_btn.disabled is False  # ready to retry

    def test_disconnect_resets_state(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert pane._controller.refresh_count == 1
        asyncio.run(pane._on_disconnect_click())
        assert pane._client is None
        assert client.closed is True
        assert pane._controller.refresh_count == 0
        assert pane._controller.server_rows == []

    def test_auto_refresh_loops_then_stops(self, tmp_path):
        pane, _ = make_pane(tmp_path, refresh_seconds=0.01)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        start_count = pane._controller.refresh_count

        async def drive():
            pane._auto_checkbox.value = True
            await pane._on_auto_toggled()
            assert pane._auto_task is not None
            await asyncio.sleep(0.06)
            pane._auto_checkbox.value = False
            await pane._on_auto_toggled()

        asyncio.run(drive())
        assert pane._controller.refresh_count > start_count
        assert pane._auto_task is None  # stopped cleanly

    def test_detach_stops_background_poll(self, tmp_path):
        pane, _ = make_pane(tmp_path, refresh_seconds=0.01)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())

        async def drive():
            pane._auto_checkbox.value = True
            await pane._on_auto_toggled()
            task = pane._auto_task
            pane.detach()  # leaving the section must cancel the task
            with pytest.raises(asyncio.CancelledError):
                await task  # settles as cancelled, no stray poll after detach

        asyncio.run(drive())
        # detach() does not drop the connection or the cached data
        assert pane._client is not None

    def test_reconnect_starts_fresh_window(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        asyncio.run(pane._on_disconnect_click())
        client2 = seeded_client()
        client2.used_memory = 7 * 1024 * 1024
        pane._connect = lambda profile: client2
        asyncio.run(pane._on_connect_click())
        window = pane._controller.memory_chart.get_series()["used"]
        assert window == [pytest.approx(7.0)]  # old server's curve not inherited


# --------------------------------------------------------------------------- #
# Live redis-server integration (private instance; same convention as the     #
# key-browser integration tests — loud failure when the binary is missing)    #
# --------------------------------------------------------------------------- #


def _find_redis_server_binary() -> str | None:
    candidates = []
    env = os.environ.get("REDIS_SERVER_BINARY")
    if env:
        candidates.append(env)
    found = shutil.which("redis-server")
    if found:
        candidates.append(found)
    candidates += ["/opt/homebrew/bin/redis-server", "/usr/local/bin/redis-server"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


@pytest.fixture(scope="module")
def live_viz_server():
    """Private redis-server on an ephemeral port (never :6379)."""
    import redis as redis_py

    binary = _find_redis_server_binary()
    if not binary:
        pytest.fail(
            "redis-server binary not found — install Redis or set "
            "REDIS_SERVER_BINARY (repo policy: no silent skips)"
        )
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()

    process = subprocess.Popen(
        [binary, "--port", str(free_port), "--bind", "127.0.0.1",
         "--save", "", "--appendonly", "no"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 8.0
        client = redis_py.Redis(host="127.0.0.1", port=free_port)
        while True:
            try:
                client.ping()
                break
            except Exception:
                if time.time() >= deadline:
                    raise AssertionError(
                        f"redis-server on:{free_port} never became ready"
                    )
                time.sleep(0.1)
        yield client
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()


class TestLiveRedisDashboard:
    def test_real_server_renders_all_surfaces(self, live_viz_server):
        client = live_viz_server
        client.flushdb()
        client.set("live:s1", "v")               # persistent string
        client.set("live:s2", "v", ex=3600)      # 1-24 h string
        client.hset("live:h1", "f", "v")         # <1 min hash
        client.expire("live:h1", 45)
        client.zadd("live:z1", {"m": 1})         # persistent zset

        ctl = VisualizationController(lambda: client)
        try:
            state = ctl.refresh()
            assert state["error"] is None
            counts = {k: int(v) for k, v in state["keys"].items()}
            assert counts == {"string": 2, "hash": 1, "zset": 1}
            buckets = {k: int(v) for k, v in state["ttl"].items()}
            assert buckets == {
                "no expiry": 2, "<1 min": 1, "1-10 min": 0,
                "10-60 min": 0, "1-24 h": 1, ">24 h": 0,
            }
            snap = ctl.keyspace_snapshot
            assert snap.dbsize == 4 and snap.scanned == 4

            rows = dict(ctl.server_rows)
            info = client.info()
            assert rows["Redis version"] == str(info["redis_version"])
            assert rows["Used memory"] != "n/a"
            used_mb = ctl.memory_chart.get_series()["used"][0]
            assert used_mb > 0  # real allocated memory, not a placeholder

            pngs = [
                render_figure_png(chart.fig)
                for chart in (ctl.memory_chart, ctl.key_dist_chart, ctl.ttl_chart)
            ]
            assert all(p.startswith(PNG_MAGIC) for p in pngs)

            # Charts refresh when data changes: mutate + re-poll.
            client.set("live:s3", "v")
            client.delete("live:z1")
            state2 = ctl.refresh()
            counts2 = {k: int(v) for k, v in state2["keys"].items()}
            assert counts2 == {"string": 3, "hash": 1}
            assert len(ctl.memory_chart.get_series()["used"]) == 2
        finally:
            ctl.close()


# --------------------------------------------------------------------------- #
# VisualizationPane — edge branches (guards, default topology connect, teardown)
# --------------------------------------------------------------------------- #


class TestVisualizationPaneEdgeBranches:
    def test_connect_guard_when_already_connected(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert pane._client is not None

        def no_reconnect(profile):  # pragma: no cover - must not run
            raise AssertionError("second connect must be guarded")

        pane._connect = no_reconnect
        asyncio.run(pane._on_connect_click())  # guard: client already set
        assert pane._client is not None

    def test_connect_without_profile_selected(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        pane._profiles.value = None
        asyncio.run(pane._on_connect_click())
        assert pane._client is None
        assert "No profile selected" in pane._connection_status.controls[1].value

    def test_connect_unknown_profile(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        pane._profiles.value = "ghost"
        asyncio.run(pane._on_connect_click())
        assert pane._client is None
        assert "not found" in pane._connection_status.controls[1].value

    def test_do_refresh_skipped_while_busy(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())

        async def drive():
            pane._busy = True
            await pane._do_refresh()  # must return without refreshing
            assert pane._controller.refresh_count == 0

        asyncio.run(drive())

    def test_disconnect_guard_when_not_connected(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_disconnect_click())  # no-op, must not raise
        assert pane._client is None

    def test_disconnect_via_topology_manager_invalidates(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        assert client.closed is False  # not yet disconnected

        invalidated = []

        class FakeTopologyManager:
            def invalidate(self):
                invalidated.append(True)

        pane._topology_manager = FakeTopologyManager()
        asyncio.run(pane._on_disconnect_click())
        assert invalidated == [True]
        assert client.closed is False  # raw client untouched on this path

    def test_disconnect_swallows_client_close_error(self, tmp_path):
        pane, client = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())

        def boom():
            raise RuntimeError("close failed")

        client.close = boom
        asyncio.run(pane._on_disconnect_click())  # must not raise
        assert pane._client is None

    def test_close_releases_figures(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())
        pane.close()  # cancel auto + controller.close()
        assert pane._auto_task is None

    def test_attach_resumes_auto_when_still_enabled(self, tmp_path):
        pane, _ = make_pane(tmp_path, refresh_seconds=0.01)
        pane.build()
        page = FakePage()
        pane.attach(page)
        asyncio.run(pane._on_connect_click())

        async def drive():
            pane._auto_checkbox.value = True
            await pane._on_auto_toggled()
            task = pane._auto_task
            pane.detach()  # stops the task but keeps the intent
            with pytest.raises(asyncio.CancelledError):
                await task
            assert pane._auto_enabled is True
            pane.attach(page)  # re-attach resumes polling
            resumed = pane._auto_task
            assert resumed is not None
            pane.detach()
            with pytest.raises(asyncio.CancelledError):
                await resumed

        asyncio.run(drive())

    def test_start_auto_is_idempotent(self, tmp_path):
        pane, _ = make_pane(tmp_path, refresh_seconds=0.05)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())

        async def drive():
            pane._start_auto()
            task = pane._auto_task
            pane._start_auto()  # no-op while a poll task is running
            assert pane._auto_task is task
            pane._cancel_auto()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(drive())

    def test_auto_loop_breaks_when_client_gone(self, tmp_path):
        pane, _ = make_pane(tmp_path, refresh_seconds=0.01)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())

        async def drive():
            pane._auto_checkbox.value = True
            await pane._on_auto_toggled()
            await asyncio.sleep(0.004)  # let the loop reach its sleep
            pane._client = None  # connection vanished mid-loop
            await asyncio.sleep(0.05)  # loop exits on its own
            assert pane._auto_task is None or pane._auto_task.done()

        asyncio.run(drive())

    def test_safe_update_swallows_page_errors(self, tmp_path):
        pane, _ = make_pane(tmp_path)
        pane.build()

        class ExplodingPage(FakePage):
            def update(self):
                raise RuntimeError("page gone")

        pane.attach(ExplodingPage())  # must not raise
        pane._safe_update()  # must not raise

    def test_snapshot_info_lines(self, tmp_path):
        from src.visualization.metrics import KeyspaceSnapshot

        pane, _ = make_pane(tmp_path)
        pane.build()
        pane.attach(FakePage())
        asyncio.run(pane._on_connect_click())

        pane._controller.keyspace_snapshot = KeyspaceSnapshot(
            dbsize=None, scanned=500, truncated=True
        )
        pane._paint()
        texts = [c.value for c in pane._info_rows.controls if isinstance(c, ft.Text)]
        assert any("dbsize n/a" in t and "capped scan" in t for t in texts)

        pane._controller.keyspace_snapshot = KeyspaceSnapshot(dbsize=42, scanned=4)
        pane._paint()
        texts = [c.value for c in pane._info_rows.controls if isinstance(c, ft.Text)]
        assert any(t == "dbsize 42" for t in texts)

    def test_default_connect_profile_uses_topology_manager(self, tmp_path, monkeypatch):
        """The default connect factory goes through TopologyConnectionManager."""
        profiles_path = Path(tmp_path) / "connections.json"
        save_profiles(
            [{"name": "lab", "host": "127.0.0.1", "port": 6399, "db": 0}], profiles_path
        )
        pane = VisualizationPane(connection_manager=ConnectionManager(path=profiles_path))
        pane.build()
        pane.attach(FakePage())

        created = []

        class FakeTopologyManager:
            def __init__(self, profile):
                created.append(self)
                self.profile = profile
                self.invalidated = False
                self._client = seeded_client()

            def client(self):
                return self._client

            def invalidate(self):
                self.invalidated = True

        import src.connection.topology as topology_mod

        monkeypatch.setattr(topology_mod, "TopologyConnectionManager", FakeTopologyManager)
        asyncio.run(pane._on_connect_click())
        assert pane._client is not None
        assert pane._topology_manager is created[0]

        # Failure path: client()/ping raises → invalidate + status error.
        class FailingTopologyManager(FakeTopologyManager):
            def client(self):
                raise ConnectionError("boom")

        pane2 = VisualizationPane(connection_manager=ConnectionManager(path=profiles_path))
        pane2.build()
        pane2.attach(FakePage())
        monkeypatch.setattr(topology_mod, "TopologyConnectionManager", FailingTopologyManager)
        asyncio.run(pane2._on_connect_click())
        assert pane2._client is None
        assert "Connect failed" in pane2._connection_status.controls[1].value
        assert created[-1].invalidated is True
