"""Tests for the chart dashboard UI (card ``t_aec601e1``).

Two layers, mirroring ``src/ui/chart_dashboard.py``:

* :class:`ChartDashboardController` / :class:`SampleFeed` — pure Python;
  runs everywhere with no display. Chart wiring (both M5 charts built with
  sample data), the refresh action driving each chart's ``update()`` with
  Figure identity preserved, deterministic/injected sample sources, and the
  "no exception reaches the UI" error contract.
* :class:`ChartDashboard` — real Tk widgets on the shared offscreen
  ``tk_root`` root (from ``src.tests.test_theme``, registered as a plugin in
  the root ``conftest.py``), driven programmatically without ``mainloop()``:
  both charts visible (embedded canvases wrapping the charts' Figures) at
  construction, the Refresh button updating both charts, auto-refresh
  scheduling, and clean teardown.

No test is skipped or deselected to reach green; Tk view tests skip only
where the platform genuinely has no display (same convention as the M7
dashboard, M9 theme and topology-selector suites).
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import matplotlib.pyplot as plt  # noqa: E402

from src.ui import chart_dashboard as cd  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


class ScriptedFeed:
    """Injectable ``sample_fn`` returning queued windows; optionally raises."""

    def __init__(self, windows):
        self.windows = list(windows)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if isinstance(self.windows[0], Exception):
            raise self.windows[0]
        return self.windows.pop(0) if len(self.windows) > 1 else self.windows[0]


def _memory(*values):
    return {"used": list(values), "peak": [max(values)] * len(values)}


@pytest.fixture
def ui_frame(tk_root):
    """A throwaway frame on the shared offscreen root (skips without display)."""
    if tk_root is None:  # pragma: no cover - only on display-less platforms
        pytest.skip("no display available for Tk view tests")
    import tkinter as tk

    frame = tk.Frame(tk_root)
    try:
        yield frame
    finally:  # pragma: no cover - teardown
        try:
            frame.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# SampleFeed (headless)
# ---------------------------------------------------------------------------


class TestSampleFeed:
    def test_prefills_initial_window(self):
        feed = cd.SampleFeed(seed=1, initial_points=5)
        memory, keys = feed()
        assert len(memory["used"]) == 5  # type: ignore[index]
        assert set(keys) == set(cd.KEY_BUCKETS)
        assert all(count >= 0 for count in keys.values())

    def test_seed_is_deterministic(self):
        a, _ = cd.SampleFeed(seed=42, initial_points=8)()
        b, _ = cd.SampleFeed(seed=42, initial_points=8)()
        assert a == b

    def test_window_rolls_at_max_samples(self):
        feed = cd.SampleFeed(seed=7, max_samples=6, initial_points=6)
        for _ in range(10):
            memory, _keys = feed()
        assert len(memory["used"]) == 6  # type: ignore[index]

    def test_memory_used_stays_in_sane_bounds(self):
        feed = cd.SampleFeed(seed=3, initial_points=2)
        for _ in range(500):
            memory, _ = feed()
        assert all(0 <= v <= 100 for v in memory["used"])  # type: ignore[index]

    def test_invalid_sizes_rejected(self):
        with pytest.raises(ValueError):
            cd.SampleFeed(max_samples=0)
        with pytest.raises(ValueError):
            cd.SampleFeed(max_samples=5, initial_points=6)


# ---------------------------------------------------------------------------
# ChartDashboardController (headless)
# ---------------------------------------------------------------------------


class TestChartDashboardController:
    def test_launch_builds_both_charts_with_sample_data(self):
        controller = cd.ChartDashboardController(sample_fn=lambda: ({}, {}))
        assert hasattr(controller, "memory_chart")
        assert hasattr(controller, "key_dist_chart")

        controller2 = cd.ChartDashboardController()
        series = controller2.memory_chart.get_series()
        counts = controller2.key_dist_chart.get_counts()
        assert "used" in series and len(series["used"]) > 0
        assert set(counts) == set(cd.KEY_BUCKETS)
        controller.close()
        controller2.close()

    def test_refresh_updates_both_charts_from_sample_fn(self):
        feed = ScriptedFeed([
            (_memory(1.0, 2.0), {"string": 10, "hash": 4}),
            (_memory(3.0, 4.0, 5.0), {"string": 11, "hash": 7}),
        ])
        controller = cd.ChartDashboardController(sample_fn=feed)
        mem_series, key_counts = controller.refresh()

        assert mem_series["used"] == [3.0, 4.0, 5.0]
        assert key_counts == {"string": 11.0, "hash": 7.0}
        assert controller.refresh_count == 1
        assert controller.last_error is None
        controller.close()

    def test_refresh_preserves_figure_and_canvas_identity(self):
        feed = ScriptedFeed([
            (_memory(1.0, 2.0), {"a": 1}),
            (_memory(2.0, 3.0), {"a": 2, "b": 1}),  # label-set change too
        ])
        controller = cd.ChartDashboardController(sample_fn=feed)
        mem_fig, mem_canvas = controller.memory_chart.fig, controller.memory_chart.fig.canvas
        key_fig, key_canvas = (
            controller.key_dist_chart.fig,
            controller.key_dist_chart.fig.canvas,
        )

        controller.refresh()

        assert controller.memory_chart.fig is mem_fig
        assert controller.memory_chart.fig.canvas is mem_canvas
        assert controller.key_dist_chart.fig is key_fig
        assert controller.key_dist_chart.fig.canvas is key_canvas
        assert controller.key_dist_chart.get_counts() == {"a": 2.0, "b": 1.0}
        controller.close()

    def test_default_refresh_sequence_advances_data(self):
        controller = cd.ChartDashboardController(
            sample_fn=cd.SampleFeed(seed=99, initial_points=3)
        )
        before_mem = controller.memory_chart.get_series()["used"]
        controller.refresh()
        after_mem = controller.memory_chart.get_series()["used"]
        assert len(after_mem) == 4
        assert after_mem[:3] == before_mem
        assert set(controller.key_dist_chart.get_counts()) == set(cd.KEY_BUCKETS)
        controller.close()

    def test_sampler_failure_captured_not_raised(self):
        feed = ScriptedFeed([(_memory(1.0), {"a": 1}), RuntimeError("redis down")])
        controller = cd.ChartDashboardController(sample_fn=feed)
        before_mem = controller.memory_chart.get_series()
        before_keys = controller.key_dist_chart.get_counts()

        mem_series, key_counts = controller.refresh()  # must not raise

        assert controller.last_error == "sampler: redis down"
        assert controller.refresh_count == 0
        assert mem_series == before_mem  # previous plot kept
        assert key_counts == before_keys
        feed.windows = [(_memory(2.0), {"a": 3})]
        controller.refresh()
        assert controller.refresh_count == 1
        controller.close()

    def test_chart_failure_captured_not_raised(self):
        controller = cd.ChartDashboardController(sample_fn=lambda: ({}, {}))
        broken = controller.memory_chart

        class ExplodingChart:
            fig = broken.fig

            def update(self, data):
                raise RuntimeError("boom")

            def get_series(self):
                return {"marker": [1.0]}

        controller.memory_chart = ExplodingChart()
        mem_series, _ = controller.refresh()
        assert controller.last_error == "chart: boom"
        assert mem_series == {"marker": [1.0]}
        controller.close()

    def test_close_releases_figures_from_pyplot(self):
        controller = cd.ChartDashboardController(sample_fn=lambda: ({}, {}))
        fig_nos = [controller.memory_chart.fig.number,
                   controller.key_dist_chart.fig.number]
        assert all(plt.fignum_exists(n) for n in fig_nos)
        controller.close()
        assert not any(plt.fignum_exists(n) for n in fig_nos)


# ---------------------------------------------------------------------------
# ChartDashboard Tk view (offscreen root; skips where no display exists)
# ---------------------------------------------------------------------------


class TestChartDashboardView:
    def _make(self, frame, feed=None):
        controller = cd.ChartDashboardController(
            sample_fn=feed or cd.SampleFeed(seed=5, initial_points=6)
        )
        view = cd.ChartDashboard(master=frame, controller=controller, refresh_ms=50)
        return view

    def test_launch_shows_both_charts_embedded(self, ui_frame):
        view = self._make(ui_frame)
        try:
            # Each chart's persistent Figure is wired into a Tk canvas.
            assert view.memory_canvas.figure is view.controller.memory_chart.fig
            assert view.key_dist_canvas.figure is view.controller.key_dist_chart.fig
            assert type(view.memory_canvas).__name__ == "FigureCanvasTkAgg"
            # The canvases are mapped real widgets on the two panes.
            assert view.memory_frame.winfo_exists()
            assert view.key_frame.winfo_exists()
            # Sample data is present at launch.
            assert len(view.controller.memory_chart.get_series()["used"]) == 6
        finally:
            view.on_close()

    def test_refresh_button_updates_both_charts_in_place(self, ui_frame):
        feed = ScriptedFeed([
            (_memory(1.0, 2.0), {"string": 5, "hash": 2}),
            (_memory(3.0, 4.0, 6.0), {"string": 9, "hash": 8}),
        ])
        view = self._make(ui_frame, feed=feed)
        try:
            mem_fig, key_fig = (
                view.controller.memory_chart.fig,
                view.controller.key_dist_chart.fig,
            )
            view.refresh_button.invoke()  # same path as a real click

            series = view.controller.memory_chart.get_series()
            counts = view.controller.key_dist_chart.get_counts()
            assert series["used"] == [3.0, 4.0, 6.0]
            assert counts == {"string": 9.0, "hash": 8.0}
            # Same Figures/canvases: the embedding survived the refresh.
            assert view.controller.memory_chart.fig is mem_fig
            assert mem_fig.canvas is view.memory_canvas
            assert key_fig.canvas is view.key_dist_canvas
            assert "1 refresh" in view.status_label.cget("text")
        finally:
            view.on_close()

    def test_auto_refresh_schedules_and_cancels(self, ui_frame):
        view = self._make(ui_frame)
        try:
            assert view._after_id is None
            view.auto_check.invoke()  # tick -> scheduled
            assert view._after_id is not None

            before = view.controller.refresh_count
            view._tick()  # simulate the after() firing
            assert view.controller.refresh_count == before + 1
            assert view._after_id is not None  # rescheduled

            view.auto_check.invoke()  # uncheck -> cancelled
            assert view._after_id is None
            pending = view.controller.refresh_count
            view._tick()  # a straggler tick must be a no-op
            assert view.controller.refresh_count == pending
        finally:
            view.on_close()

    def test_on_close_disposes_charts_without_tearing_down_host(self, ui_frame):
        view = self._make(ui_frame)
        fig_nos = [view.controller.memory_chart.fig.number,
                   view.controller.key_dist_chart.fig.number]
        view.auto_check.invoke()
        view.on_close()
        assert not any(plt.fignum_exists(n) for n in fig_nos)
        # Embedded panes are gone but the shared root stays alive.
        assert not view.memory_frame.winfo_exists()
        assert bool(ui_frame.winfo_exists())

    def test_module_exposes_main_and_tk_guard(self):
        assert callable(cd.main)
        assert hasattr(cd, "TK_AVAILABLE")
        if not cd.TK_AVAILABLE:  # pragma: no cover - Tk-less interpreter
            with pytest.raises(RuntimeError):
                cd.ChartDashboard()


# ---------------------------------------------------------------------------
# LiveChartFeed (headless; card t_77324c5b)
# ---------------------------------------------------------------------------


class FakeInfoClient:
    """Minimal redis double for LiveChartFeed: info('memory') + dbsize()."""

    def __init__(self, used_memory=8 * 1024 * 1024, peak=None, dbsize=42,
                 info_error=None, dbsize_error=None):
        self._info = {
            "used_memory": used_memory,
            "used_memory_peak": peak if peak is not None else used_memory,
        }
        self._dbsize = dbsize
        self._info_error = info_error
        self._dbsize_error = dbsize_error
        self.info_calls = []

    def info(self, section=None):
        self.info_calls.append(section)
        if self._info_error is not None:
            raise self._info_error
        return dict(self._info)

    def dbsize(self):
        if self._dbsize_error is not None:
            raise self._dbsize_error
        return self._dbsize


class TestLiveChartFeed:
    def test_polls_info_memory_and_dbsize(self):
        client = FakeInfoClient(used_memory=16 * 1024 * 1024, dbsize=7)
        feed = cd.LiveChartFeed(lambda: client)
        memory, keys = feed()
        assert memory["used"] == [16.0]  # type: ignore[index]
        assert memory["peak"] == [16.0]  # type: ignore[index]
        assert keys == {"keys": 7.0}
        assert client.info_calls == ["memory"]

    def test_bytes_converted_to_mb(self):
        client = FakeInfoClient(used_memory=1536 * 1024, peak=2048 * 1024)
        memory, _ = cd.LiveChartFeed(lambda: client)()
        assert memory["used"] == [1.5]  # type: ignore[index]
        assert memory["peak"] == [2.0]  # type: ignore[index]

    def test_rolling_window_respects_max_samples(self):
        client = FakeInfoClient()
        feed = cd.LiveChartFeed(lambda: client, max_samples=3)
        for _ in range(5):
            memory, _ = feed()
        assert len(memory["used"]) == 3  # type: ignore[index]
        assert len(memory["peak"]) == 3  # type: ignore[index]

    def test_no_client_falls_back_to_simulator(self):
        feed = cd.LiveChartFeed(lambda: None)
        memory, keys = feed()
        # Simulator shape: used/peak memory series + the five KEY_BUCKETS.
        assert "used" in memory and "peak" in memory
        assert set(keys) == set(cd.KEY_BUCKETS)

    def test_dbsize_failure_yields_zero_not_exception(self):
        client = FakeInfoClient(dbsize_error=RuntimeError("connection lost"))
        memory, keys = cd.LiveChartFeed(lambda: client)()
        assert memory["used"] == [8.0]  # type: ignore[index]  # memory series still sampled
        assert keys == {"keys": 0.0}

    def test_works_through_controller_refresh(self):
        """The live feed satisfies the SampleFn contract end-to-end.

        The controller samples once at construction (initial plot) and once
        per refresh(), so the rolling window holds two identical polls.
        """
        client = FakeInfoClient(used_memory=4 * 1024 * 1024, dbsize=3)
        controller = cd.ChartDashboardController(sample_fn=cd.LiveChartFeed(lambda: client))
        series, counts = controller.refresh()
        assert series["used"] == [4.0, 4.0]  # type: ignore[index]
        assert counts == {"keys": 3.0}
        assert controller.refresh_count == 1
        assert controller.last_error is None
        controller.close()
