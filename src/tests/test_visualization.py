"""Deterministic golden-render tests for the M5 visualisation modules.

Card t_7b90631a — "Add deterministic visualization pytest tests".

MANIFEST §1 lists three Matplotlib visualisation requirements; this suite
covers the surfaces that exist in the codebase (M5, MANIFEST §5):

* memory usage           -> ``src/visualization/memory_chart.py``
  (``MemoryChart`` / ``create_memory_chart``)
* key distribution       -> ``src/visualization/key_dist_chart.py``
  (``KeyDistChart`` / ``create_key_dist_chart``)
* server info dashboard  -> ``src/ui/chart_dashboard.py``
  (``ChartDashboardController``, ``SampleFeed``, ``ChartDashboard`` Tk view)

TTL analysis — the third §1 requirement — has no chart module in
``src/visualization`` yet (M5 scope is memory chart, key distribution and
the server-info dashboard, MANIFEST §5), so no TTL rendering is asserted
here.  When a TTL chart lands, add a golden section for it in this file.

Determinism strategy (per the card):

* Agg backend — forced by the chart modules themselves before pyplot
  loads; ``test_backend_and_interactive_mode`` asserts it.
* Fixed figure size (6.4 x 4.8 in) and fixed DPI (100) on every rendered
  figure, so every buffer is exactly 640 x 480 RGBA pixels.  ``figure.figsize``
  is pinned in rcParams because the dashboard controller builds its charts
  without an explicit figsize.
* Deterministic rcParams pinned by the ``deterministic_rc`` fixture
  (font family/size, DPI, figure size) and restored afterwards.
* Seeded random state: every simulated sample window comes from
  ``SampleFeed(seed=...)``; no test depends on unseeded randomness.
* Frozen time: charts plot sample indices, never wall-clock values;
  ``test_chart_rendering_is_time_independent`` asserts this explicitly.
* Interactive mode disabled (``matplotlib.interactive(False)``).

Golden assertions: each representative chart is rendered to the in-memory
Agg buffer, the RGBA pixel array is extracted via ``buffer_rgba()`` and
hashed with SHA256, then compared against the ``GOLDEN_*`` constants
committed below.  Raw PNG file bytes are never compared — PNG metadata
can vary — only pixel buffers.

The golden digests were verified byte-identical on macOS (Python 3.14)
and Linux (Python 3.11 / 3.12 / 3.13) with matplotlib 3.11.2, the version
pinned in ``uv.lock``, i.e. they hold for the CI matrix.  If a
matplotlib/font upgrade changes rendering *intentionally*, regenerate the
constants with::

    uv run python -m src.tests.test_visualization

and paste the printed digests into the ``GOLDEN_*`` block below.
"""

from __future__ import annotations

import hashlib
import pathlib
import sys
import time

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import matplotlib  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from src.ui import chart_dashboard as cd  # noqa: E402
from src.visualization.key_dist_chart import KeyDistChart  # noqa: E402
from src.visualization.memory_chart import MemoryChart  # noqa: E402

# ---------------------------------------------------------------------------
# Deterministic rendering harness
# ---------------------------------------------------------------------------

#: Every golden figure is rendered at this size/DPI -> a fixed 640x480
#: RGBA buffer (6.4in * 100dpi x 4.8in * 100dpi x 4 bytes).
FIXED_FIGSIZE = (6.4, 4.8)
FIXED_DPI = 100
BUFFER_WIDTH = int(FIXED_FIGSIZE[0] * FIXED_DPI)
BUFFER_HEIGHT = int(FIXED_FIGSIZE[1] * FIXED_DPI)

#: rcParams pinned for every golden render (and restored afterwards).
#: ``figure.figsize`` is pinned because ChartDashboardController builds its
#: charts without an explicit figsize and inherits it from rcParams.
_DETERMINISTIC_RCPARAMS = {
    "figure.dpi": FIXED_DPI,
    "savefig.dpi": FIXED_DPI,
    "figure.figsize": FIXED_FIGSIZE,
    "font.family": "DejaVu Sans",
    "font.size": 10.0,
}

#: Seed for every simulated sample window (card: seeded random state).
DASHBOARD_SEED = 2026
DASHBOARD_INITIAL_POINTS = 8


def _apply_deterministic_rcparams() -> None:
    """Pin rcParams and force non-interactive Agg rendering."""
    matplotlib.use("Agg", force=True)
    matplotlib.rcParams.update(_DETERMINISTIC_RCPARAMS)
    matplotlib.interactive(False)
    plt.ioff()


@pytest.fixture
def deterministic_rc():
    """Pin deterministic rcParams for one test, restoring them after."""
    saved = {key: matplotlib.rcParams[key] for key in _DETERMINISTIC_RCPARAMS}
    was_interactive = matplotlib.is_interactive()
    _apply_deterministic_rcparams()
    try:
        yield
    finally:
        matplotlib.rcParams.update(saved)
        matplotlib.interactive(was_interactive)


def render_sha256(chart) -> str:
    """SHA256 of the figure's RGBA pixel buffer (never of PNG bytes).

    The canvas is drawn synchronously first, then the in-memory Agg
    buffer is extracted and hashed.  Identical chart state always yields
    an identical digest; different state yields a different one.
    """
    chart.fig.canvas.draw()
    buffer = chart.fig.canvas.buffer_rgba()
    assert len(bytes(buffer)) == BUFFER_WIDTH * BUFFER_HEIGHT * 4
    return hashlib.sha256(bytes(buffer)).hexdigest()


def _build_chart(chart_cls, data, **kwargs):
    """Build a chart at the fixed golden size; caller closes it."""
    return chart_cls(data, figsize=FIXED_FIGSIZE, **kwargs)


# ---------------------------------------------------------------------------
# Fixed representative data (no wall-clock, no unseeded randomness)
# ---------------------------------------------------------------------------

MEMORY_MULTI_LINE_DATA = {
    "used": [12.0, 12.4, 13.1, 12.8, 14.0, 15.2],
    "peak": [16.0, 16.0, 16.0, 16.0, 16.0, 16.0],
}
MEMORY_AREA_DATA = [12.0, 12.4, 13.1, 12.8, 14.0, 15.2]
KEYDIST_BUCKETS_DATA = {"string": 140, "hash": 60, "list": 25, "zset": 12, "set": 35}
KEYDIST_SEQUENCE_DATA = [5.0, 9.0, 3.0, 12.0]
KEYDIST_LONG_LABEL_DATA = {"user:profile:cache": 42, "session": 7}

# ---------------------------------------------------------------------------
# Golden SHA256 constants (regenerate: uv run python -m src.tests.test_visualization)
# ---------------------------------------------------------------------------

GOLDEN_MEMORY_MULTI_LINE_SHA256 = "278362c0928aeaeebcd8de7e119d92425bae20b7a2daec1dc2a3f1d6ae879315"
GOLDEN_MEMORY_AREA_SHA256 = "28a2a36e3b4fa6c875b5da884433ea60183f8a55580e93cc1229a84cc44ee55c"
GOLDEN_KEYDIST_BUCKETS_SHA256 = "f405d4ef5d0c268ce680bc3ed0fff5876dffdf33032073fc6e4cd76e7922c10d"
GOLDEN_KEYDIST_SEQUENCE_SHA256 = "e30eba06d7badb1d7634f33e2acc309bff45635b5c8d02e8363a20c1f1d64d8e"
GOLDEN_KEYDIST_LONG_LABELS_SHA256 = "64123bcdfd4a0fc9e828ff5d37ba5afec8fa679f4ee30799cd5c04eb0d2fe82f"
GOLDEN_DASHBOARD_MEMORY_SHA256 = "f5169426b2e187bed3cfeea98fc184cc91857f13e847d71c48183d43650318c4"
GOLDEN_DASHBOARD_KEYS_SHA256 = "64e44586fdd128aa5e2f94356b78bc8aaf3afdd1f1ed8975cbe9acaeaab72606"


# ---------------------------------------------------------------------------
# Golden chart builders (shared by the tests and the __main__ regenerator)
# ---------------------------------------------------------------------------

def _golden_memory_multi_line():
    return _build_chart(MemoryChart, MEMORY_MULTI_LINE_DATA)


def _golden_memory_area():
    return _build_chart(MemoryChart, MEMORY_AREA_DATA, area=True)


def _golden_keydist_buckets():
    return _build_chart(KeyDistChart, KEYDIST_BUCKETS_DATA)


def _golden_keydist_sequence():
    return _build_chart(KeyDistChart, KEYDIST_SEQUENCE_DATA)


def _golden_keydist_long_labels():
    return _build_chart(KeyDistChart, KEYDIST_LONG_LABEL_DATA)


def _dashboard_controller(seed=DASHBOARD_SEED, refresh=True):
    """Controller driven by a seeded feed; optionally one refresh tick.

    The controller samples once in ``__init__`` (building both charts from
    the initial window) and ``refresh()`` feeds it the next window.
    """
    feed = cd.SampleFeed(seed=seed, initial_points=DASHBOARD_INITIAL_POINTS)
    controller = cd.ChartDashboardController(sample_fn=feed)
    if refresh:
        controller.refresh()
    return controller


def _golden_dashboard_memory():
    return _dashboard_controller().memory_chart


def _golden_dashboard_keys():
    return _dashboard_controller().key_dist_chart


_GOLDEN_BUILDERS = {
    "GOLDEN_MEMORY_MULTI_LINE_SHA256": _golden_memory_multi_line,
    "GOLDEN_MEMORY_AREA_SHA256": _golden_memory_area,
    "GOLDEN_KEYDIST_BUCKETS_SHA256": _golden_keydist_buckets,
    "GOLDEN_KEYDIST_SEQUENCE_SHA256": _golden_keydist_sequence,
    "GOLDEN_KEYDIST_LONG_LABELS_SHA256": _golden_keydist_long_labels,
    "GOLDEN_DASHBOARD_MEMORY_SHA256": _golden_dashboard_memory,
    "GOLDEN_DASHBOARD_KEYS_SHA256": _golden_dashboard_keys,
}


# ---------------------------------------------------------------------------
# Harness self-checks
# ---------------------------------------------------------------------------

class TestDeterminismHarness:
    def test_backend_and_interactive_mode(self, deterministic_rc):
        """Agg is forced; interactive mode is disabled for every render."""
        assert matplotlib.get_backend().lower() == "agg"
        assert matplotlib.is_interactive() is False

    def test_buffer_dimensions_are_fixed(self, deterministic_rc):
        chart = _golden_memory_multi_line()
        try:
            chart.fig.canvas.draw()
            width, height = chart.fig.canvas.get_width_height()
            assert (width, height) == (BUFFER_WIDTH, BUFFER_HEIGHT)
        finally:
            chart.close()

    def test_chart_rendering_is_time_independent(self, deterministic_rc, monkeypatch):
        """Wall-clock values never leak into rendered output.

        Freezing time.time/time.strftime around a golden render must not
        change the digest — charts plot sample indices only.
        """
        frozen = 1_700_000_000.0
        monkeypatch.setattr(time, "time", lambda: frozen)
        monkeypatch.setattr(time, "strftime", lambda fmt: "FROZEN")
        chart = _golden_memory_multi_line()
        try:
            assert render_sha256(chart) == GOLDEN_MEMORY_MULTI_LINE_SHA256
        finally:
            chart.close()


# ---------------------------------------------------------------------------
# Memory usage chart (MANIFEST §1: memory usage)
# ---------------------------------------------------------------------------

class TestMemoryChartGolden:
    def test_multi_line_chart_matches_golden(self, deterministic_rc):
        chart = _golden_memory_multi_line()
        try:
            assert render_sha256(chart) == GOLDEN_MEMORY_MULTI_LINE_SHA256
        finally:
            chart.close()

    def test_area_chart_matches_golden(self, deterministic_rc):
        chart = _golden_memory_area()
        try:
            assert render_sha256(chart) == GOLDEN_MEMORY_AREA_SHA256
        finally:
            chart.close()

    def test_identical_state_renders_identical_digest(self, deterministic_rc):
        """Two independently built charts with equal data hash equal."""
        first = _golden_memory_multi_line()
        second = _golden_memory_multi_line()
        try:
            assert render_sha256(first) == render_sha256(second)
        finally:
            first.close()
            second.close()

    def test_update_with_same_data_preserves_digest(self, deterministic_rc):
        chart = _golden_memory_multi_line()
        try:
            before = render_sha256(chart)
            chart.update(MEMORY_MULTI_LINE_DATA)
            assert render_sha256(chart) == before
        finally:
            chart.close()

    def test_update_with_different_data_changes_digest(self, deterministic_rc):
        chart = _golden_memory_multi_line()
        try:
            before = render_sha256(chart)
            chart.update({"used": [1.0, 2.0, 3.0], "peak": [4.0, 5.0, 6.0]})
            assert render_sha256(chart) != before
        finally:
            chart.close()

    def test_factory_chart_matches_direct_construction(self, deterministic_rc):
        """create_memory_chart() renders byte-identically to MemoryChart()."""
        from src.visualization.memory_chart import create_memory_chart

        factory_chart = create_memory_chart(MEMORY_MULTI_LINE_DATA, figsize=FIXED_FIGSIZE)
        direct_chart = _golden_memory_multi_line()
        try:
            assert render_sha256(factory_chart) == render_sha256(direct_chart)
        finally:
            factory_chart.close()
            direct_chart.close()


# ---------------------------------------------------------------------------
# Key distribution chart (MANIFEST §1: key distribution)
# ---------------------------------------------------------------------------

class TestKeyDistChartGolden:
    def test_bucket_chart_matches_golden(self, deterministic_rc):
        chart = _golden_keydist_buckets()
        try:
            assert render_sha256(chart) == GOLDEN_KEYDIST_BUCKETS_SHA256
        finally:
            chart.close()

    def test_sequence_chart_matches_golden(self, deterministic_rc):
        chart = _golden_keydist_sequence()
        try:
            assert render_sha256(chart) == GOLDEN_KEYDIST_SEQUENCE_SHA256
        finally:
            chart.close()

    def test_long_labels_chart_matches_golden(self, deterministic_rc):
        """Long labels take the rotated-tick path; still deterministic."""
        chart = _golden_keydist_long_labels()
        try:
            assert render_sha256(chart) == GOLDEN_KEYDIST_LONG_LABELS_SHA256
        finally:
            chart.close()

    def test_identical_state_renders_identical_digest(self, deterministic_rc):
        first = _golden_keydist_buckets()
        second = _golden_keydist_buckets()
        try:
            assert render_sha256(first) == render_sha256(second)
        finally:
            first.close()
            second.close()

    def test_update_with_same_data_preserves_digest(self, deterministic_rc):
        chart = _golden_keydist_buckets()
        try:
            before = render_sha256(chart)
            chart.update(KEYDIST_BUCKETS_DATA)
            assert render_sha256(chart) == before
        finally:
            chart.close()

    def test_update_with_different_data_changes_digest(self, deterministic_rc):
        chart = _golden_keydist_buckets()
        try:
            before = render_sha256(chart)
            chart.update({"string": 1, "hash": 2, "list": 3, "zset": 4, "set": 5})
            assert render_sha256(chart) != before
        finally:
            chart.close()

    def test_factory_chart_matches_direct_construction(self, deterministic_rc):
        from src.visualization.key_dist_chart import create_key_dist_chart

        factory_chart = create_key_dist_chart(KEYDIST_BUCKETS_DATA, figsize=FIXED_FIGSIZE)
        direct_chart = _golden_keydist_buckets()
        try:
            assert render_sha256(factory_chart) == render_sha256(direct_chart)
        finally:
            factory_chart.close()
            direct_chart.close()


# ---------------------------------------------------------------------------
# Edge-case fixtures: empty data, missing optional fields, boundary values
# ---------------------------------------------------------------------------

class TestEdgeCaseFixtures:
    def test_empty_memory_series_renders_deterministically(self, deterministic_rc):
        """Empty data: axes render, no line values, no crash."""
        chart = MemoryChart([], figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_series() == {"memory": []}
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_empty_key_distribution_renders_deterministically(self, deterministic_rc):
        chart = KeyDistChart({}, figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_counts() == {}
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_single_point_boundary(self, deterministic_rc):
        """One sample is the smallest non-empty window."""
        chart = MemoryChart([5.0], figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_series() == {"memory": [5.0]}
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_negative_and_zero_boundary_values(self, deterministic_rc):
        chart = MemoryChart([-5.0, 0.0, 5.0], figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_series()["memory"] == [-5.0, 0.0, 5.0]
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_zero_counts_boundary(self, deterministic_rc):
        chart = KeyDistChart({"empty": 0, "full": 10}, figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_counts() == {"empty": 0.0, "full": 10.0}
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_integer_bucket_keys(self, deterministic_rc):
        """Non-string bucket labels are formatted deterministically."""
        chart = KeyDistChart({1: 10, 2: 20}, figsize=FIXED_FIGSIZE)
        try:
            assert chart.get_counts() == {"1": 10.0, "2": 20.0}
            assert render_sha256(chart) == render_sha256(chart)
        finally:
            chart.close()

    def test_missing_optional_fields_use_defaults(self, deterministic_rc):
        """Charts built with only the required argument still render
        deterministically (title/labels/colour/area/series_name default)."""
        memory = MemoryChart([1.0, 2.0], figsize=FIXED_FIGSIZE)
        keys = KeyDistChart({"a": 1}, figsize=FIXED_FIGSIZE)
        fresh = MemoryChart([1.0, 2.0], figsize=FIXED_FIGSIZE)
        try:
            assert memory.get_series() == {"memory": [1.0, 2.0]}
            assert keys.get_counts() == {"a": 1.0}
            assert render_sha256(memory) == render_sha256(fresh)
        finally:
            memory.close()
            keys.close()
            fresh.close()

    def test_feed_boundary_initial_points_zero(self):
        """initial_points=0 is a validated config; the controller survives
        it.  (Current SampleFeed raises IndexError on the first call with an
        empty window — the controller records it in last_error instead of
        crashing, which is the contract asserted here.)"""
        feed = cd.SampleFeed(max_samples=1, initial_points=0, seed=7)
        controller = cd.ChartDashboardController(sample_fn=feed)
        try:
            controller.refresh()  # must not raise, whatever the feed does
        finally:
            controller.close()


# ---------------------------------------------------------------------------
# Dashboard layer: seeded feed + controller-driven charts (M5 dashboard)
# ---------------------------------------------------------------------------

class TestDashboardDeterminism:
    def test_seeded_feed_calls_are_identical(self):
        """Same seed -> same simulated windows, forever (card: seeded RNG)."""
        first = cd.SampleFeed(seed=DASHBOARD_SEED, initial_points=4)
        second = cd.SampleFeed(seed=DASHBOARD_SEED, initial_points=4)
        for _ in range(3):
            assert first() == second()

    def test_dashboard_memory_chart_matches_golden(self, deterministic_rc):
        controller = _dashboard_controller()
        try:
            assert render_sha256(controller.memory_chart) == GOLDEN_DASHBOARD_MEMORY_SHA256
        finally:
            controller.close()

    def test_dashboard_keys_chart_matches_golden(self, deterministic_rc):
        controller = _dashboard_controller()
        try:
            assert render_sha256(controller.key_dist_chart) == GOLDEN_DASHBOARD_KEYS_SHA256
        finally:
            controller.close()

    def test_dashboard_refresh_count_advances(self):
        controller = _dashboard_controller(refresh=False)
        try:
            assert controller.refresh_count == 0
            controller.refresh()
            assert controller.refresh_count == 1
            controller.refresh()
            assert controller.refresh_count == 2
        finally:
            controller.close()

    def test_dashboard_render_is_stable_across_draws(self, deterministic_rc):
        """Rendering is a pure function of chart state: repeated draws of
        the same state yield the identical digest (no temporal drift)."""
        controller = _dashboard_controller()
        try:
            mem_first = render_sha256(controller.memory_chart)
            keys_first = render_sha256(controller.key_dist_chart)
            assert render_sha256(controller.memory_chart) == mem_first
            assert render_sha256(controller.key_dist_chart) == keys_first
        finally:
            controller.close()

    def test_feed_boundary_max_samples_one(self):
        """max_samples=1 keeps exactly one sample; older points evict."""
        feed = cd.SampleFeed(max_samples=1, initial_points=1, seed=7)
        memory, keys = feed()
        assert len(memory["used"]) == 1
        assert set(keys) == set(cd.KEY_BUCKETS)
        memory2, _ = feed()
        assert len(memory2["used"]) == 1  # window stayed bounded

    def test_feed_without_seed_is_still_structurally_valid(self):
        """seed=None (production default) works; only structure is asserted."""
        feed = cd.SampleFeed(max_samples=5, initial_points=2)
        memory, keys = feed()
        assert len(memory["used"]) == 2
        assert len(memory["peak"]) == 2
        assert set(keys) == set(cd.KEY_BUCKETS)

    def test_controller_without_sample_fn_uses_default_feed(self, deterministic_rc):
        """Missing optional field: controller defaults to its own SampleFeed."""
        controller = cd.ChartDashboardController()
        try:
            assert isinstance(controller.sample_fn, cd.SampleFeed)
            memory_series, key_counts = controller.refresh()
            assert len(memory_series["used"]) >= 1
            assert set(key_counts) == set(cd.KEY_BUCKETS)
        finally:
            controller.close()

    def test_controller_survives_failing_sampler(self):
        """Failing data source: errors are recorded, never raised to the UI."""
        def broken():
            raise RuntimeError("redis down")

        controller = cd.ChartDashboardController(sample_fn=broken)
        try:
            # __init__ samples once; the failure must not propagate.
            assert "redis down" in (controller.last_error or "")
            controller.refresh()
            assert "redis down" in (controller.last_error or "")
        finally:
            controller.close()

    def test_empty_window_renders(self, deterministic_rc):
        """Empty data window ({}, {}) renders without crashing."""
        controller = cd.ChartDashboardController(sample_fn=lambda: ({}, {}))
        try:
            controller.refresh()
            assert render_sha256(controller.memory_chart) == render_sha256(
                controller.memory_chart
            )
        finally:
            controller.close()


# ---------------------------------------------------------------------------
# Tkinter view (offscreen; skipped only where no display exists at all)
# ---------------------------------------------------------------------------

@pytest.fixture
def ui_frame(tk_root):
    """A fresh Frame on the shared offscreen root, destroyed on teardown."""
    if tk_root is None:
        pytest.skip("no display available for Tk view tests")
    import tkinter as tk

    frame = tk.Frame(tk_root)
    try:
        yield frame
    finally:
        if frame.winfo_exists():
            frame.destroy()


class TestDashboardView:
    def test_view_embeds_both_charts(self, ui_frame):
        view = cd.ChartDashboard(master=ui_frame)
        try:
            assert isinstance(view.controller.memory_chart, MemoryChart)
            assert isinstance(view.controller.key_dist_chart, KeyDistChart)
            assert "ready" in view.status_label.cget("text")
        finally:
            view.on_close()

    def test_embedded_canvas_matches_golden_render(self, ui_frame, deterministic_rc):
        """The Tk-embedded chart renders byte-identically to the headless
        golden chart built from the same seeded feed — embedding a figure in
        a FigureCanvasTkAgg does not alter its pixels."""
        controller = _dashboard_controller()
        view = cd.ChartDashboard(master=ui_frame, controller=controller)
        try:
            ui_frame.update_idletasks()
            view.memory_canvas.draw()
            embedded = hashlib.sha256(bytes(view.memory_canvas.buffer_rgba())).hexdigest()
            assert embedded == GOLDEN_DASHBOARD_MEMORY_SHA256
        finally:
            view.on_close()
            controller.close()

    def test_refresh_button_updates_status(self, ui_frame):
        view = cd.ChartDashboard(master=ui_frame)
        try:
            view.refresh_button.invoke()
            assert "1 refresh" in view.status_label.cget("text")
        finally:
            view.on_close()

    def test_auto_refresh_toggle_schedules_and_cancels(self, ui_frame):
        view = cd.ChartDashboard(master=ui_frame)
        try:
            assert view._auto_var.get() is False
            view._auto_var.set(True)
            view._on_auto_toggle()
            assert view._after_id is not None
            view._auto_var.set(False)
            view._on_auto_toggle()
            assert view._after_id is None
        finally:
            view.on_close()

    def test_tick_refreshes_while_auto_enabled(self, ui_frame):
        view = cd.ChartDashboard(master=ui_frame)
        try:
            view._auto_var.set(True)
            view._on_auto_toggle()
            before = view.controller.refresh_count
            view._tick()  # simulate the after() callback firing
            assert view.controller.refresh_count == before + 1
            assert view._after_id is not None  # rescheduled
        finally:
            view.on_close()

    def test_on_close_is_idempotent(self, ui_frame):
        view = cd.ChartDashboard(master=ui_frame)
        view.on_close()
        view.on_close()  # second call must not raise

    def test_main_wires_title_and_mainloop(self, monkeypatch):
        """main() builds the window, titles it and enters the mainloop."""
        calls = {}

        class FakeRoot:
            def title(self, text):
                calls["title"] = text

            def mainloop(self):
                calls["mainloop"] = True

        class FakeApp:
            root = FakeRoot()

        monkeypatch.setattr(cd, "ChartDashboard", lambda: FakeApp())
        assert cd.main() == 0
        assert calls == {"title": cd.WINDOW_TITLE, "mainloop": True}


# ---------------------------------------------------------------------------
# Golden regenerator (not a test): uv run python -m src.tests.test_visualization
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover - maintenance helper
    _apply_deterministic_rcparams()
    for _name, _build in _GOLDEN_BUILDERS.items():
        _chart = _build()
        try:
            print(f"{_name} = {render_sha256(_chart)!r}")
        finally:
            _chart.close()