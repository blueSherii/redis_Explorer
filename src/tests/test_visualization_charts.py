"""Headless tests for the M5 visualisation chart modules (card ``t_411c25ef``).

Covers ``src.visualization.memory_chart`` and ``src.visualization.key_dist_chart``
directly (the dashboard layer has its own suite in ``test_chart_dashboard.py``):

* headless import — both modules force the non-interactive ``Agg`` backend,
  verified in a fresh subprocess so no other test's matplotlib state leaks in;
* sample-data rendering — lines/bars, title/axis labels, legend, area fills;
* ``update()`` changes plotted values in place (cheap path and label-change
  re-render path) while Figure/canvas identity is preserved;
* refresh draw-wiring with a mocked canvas ``draw_idle`` (the same signal a
  Tk-embedded ``FigureCanvasTkAgg`` relies on), so no display is required;
* ``save()`` raster export, data-contract errors, and ``close()`` cleanup.

No test is skipped or deselected to reach green; everything runs headless.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
from unittest.mock import patch

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import matplotlib  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402

from src.visualization import key_dist_chart as kdc  # noqa: E402
from src.visualization import memory_chart as mc  # noqa: E402


@pytest.fixture
def chart():
    """Yield a chart factory that auto-closes every chart it creates."""
    created: list = []

    def _make(cls, data, **kwargs):
        obj = cls(data, **kwargs)
        created.append(obj)
        return obj

    yield _make
    for obj in created:
        obj.close()


# ---------------------------------------------------------------------------
# Headless import (fresh subprocess — independent matplotlib state)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module",
    ["src.visualization.memory_chart", "src.visualization.key_dist_chart"],
)
def test_module_imports_headless_on_agg(module):
    """Each chart module imports with no display and pins the Agg backend."""
    probe = (
        f"import matplotlib, {module} as m;"
        "print(matplotlib.get_backend())"
    )
    env = {"PATH": "/usr/bin:/bin", "HOME": str(pathlib.Path.home())}
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        env=env,
        cwd=_ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Agg"


def test_public_api_exports():
    assert set(mc.__all__) >= {"MemoryChart", "create_memory_chart"}
    assert set(kdc.__all__) >= {"KeyDistChart", "create_key_dist_chart"}
    # Factories return the classes without needing direct class imports.
    assert callable(mc.create_memory_chart) and callable(kdc.create_key_dist_chart)


def test_backend_is_agg_in_this_process():
    """The chart modules forced Agg before pyplot was usable here too."""
    assert matplotlib.get_backend().lower() == "agg"


# ---------------------------------------------------------------------------
# MemoryChart — render sample data
# ---------------------------------------------------------------------------


class TestMemoryChartRender:
    def test_flat_sequence_renders_single_named_series(self, chart):
        c = chart(mc.MemoryChart, [10.0, 12.5, 11.0, 13.2])
        assert list(c.lines) == ["memory"]
        assert c.get_series()["memory"] == [10.0, 12.5, 11.0, 13.2]
        # X axis is the sample index.
        assert list(c.lines["memory"].get_xdata()) == [0, 1, 2, 3]

    def test_multi_series_mapping_renders_one_line_per_label(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0], "peak": [2.0, 2.0]})
        assert list(c.lines) == ["used", "peak"]
        labels = {line.get_label() for line in c.lines.values()}
        legend_texts = {t.get_text() for t in c.ax.get_legend().get_texts()}
        assert labels == legend_texts == {"used", "peak"}

    def test_title_and_axis_labels_applied(self, chart):
        c = chart(mc.MemoryChart, [1.0], title="T", xlabel="X", ylabel="Y")
        assert c.ax.get_title() == "T"
        assert c.ax.get_xlabel() == "X"
        assert c.ax.get_ylabel() == "Y"

    def test_area_mode_fills_under_lines(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0, 1.5]}, area=True)
        fills = [
            art for art in c.ax.collections
            if isinstance(art, PolyCollection)
        ]
        assert len(fills) == 1

    def test_factory_forwards_kwargs(self, chart):
        c = chart(mc.create_memory_chart, [1.0], title="From factory", area=True)
        assert c.ax.get_title() == "From factory"
        assert c.area is True


# ---------------------------------------------------------------------------
# MemoryChart — update() changes plotted values
# ---------------------------------------------------------------------------


class TestMemoryChartUpdate:
    def test_update_changes_values_in_place(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0, 3.0]})
        line_before = c.lines["used"]
        fig_before = c.fig

        c.update({"used": [4.0, 5.0, 6.0]})

        assert c.get_series() == {"used": [4.0, 5.0, 6.0]}
        # Same Figure/canvas and same Line2D artist: cheap refresh path.
        assert c.fig is fig_before
        assert c.lines["used"] is line_before

    def test_update_can_grow_or_shrink_the_window(self, chart):
        c = chart(mc.MemoryChart, [1.0, 2.0, 3.0])
        c.update([9.0])
        assert c.get_series()["memory"] == [9.0]
        c.update([7.0, 8.0, 9.0, 10.0])
        assert c.get_series()["memory"] == [7.0, 8.0, 9.0, 10.0]

    def test_label_set_change_rerenders_but_keeps_figure(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0]})
        fig_before = c.fig
        c.update({"used": [2.0], "peak": [3.0]})
        assert c.get_series() == {"used": [2.0], "peak": [3.0]}
        assert c.fig is fig_before

    def test_area_fills_are_refreshed_not_duplicated(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0]}, area=True)
        c.update({"used": [3.0, 4.0]})
        fills = [
            art for art in c.ax.collections
            if isinstance(art, PolyCollection)
        ]
        assert len(fills) == 1
        assert c.get_series()["used"] == [3.0, 4.0]

    def test_update_notifies_canvas_via_draw_idle(self, chart):
        """Refresh wiring: update() must poke the canvas (mocked, headless)."""
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0]})
        with patch.object(c.fig.canvas, "draw_idle") as draw:
            c.update({"used": [3.0, 4.0]})
            draw.assert_called_once()
        # Re-render path (label change) notifies too.
        with patch.object(c.fig.canvas, "draw_idle") as draw:
            c.update({"used": [3.0], "peak": [5.0]})
            draw.assert_called_once()

    def test_get_series_label_helpers(self, chart):
        c = chart(mc.MemoryChart, {"used": [1.0], "peak": [2.0]})
        assert c.get_series("used") == {"used": [1.0]}
        assert c.get_series("nope") == {}


# ---------------------------------------------------------------------------
# KeyDistChart — render sample data
# ---------------------------------------------------------------------------


class TestKeyDistChartRender:
    def test_mapping_renders_bar_per_bucket(self, chart):
        c = chart(kdc.KeyDistChart, {"hash": 42, "string": 128, "zset": 7})
        assert list(c.bars) == ["hash", "string", "zset"]
        assert c.get_counts() == {"hash": 42.0, "string": 128.0, "zset": 7.0}

    def test_sequence_gets_auto_bucket_labels(self, chart):
        c = chart(kdc.KeyDistChart, [5, 6, 7])
        assert c.get_counts() == {"b0": 5.0, "b1": 6.0, "b2": 7.0}

    def test_title_axis_labels_and_legend(self, chart):
        c = chart(
            kdc.KeyDistChart,
            {"a": 1},
            title="KD",
            xlabel="Bucket X",
            ylabel="Count Y",
            series_name="MyKeys",
        )
        assert c.ax.get_title() == "KD"
        assert c.ax.get_xlabel() == "Bucket X"
        assert c.ax.get_ylabel() == "Count Y"
        assert c.ax.get_legend().get_texts()[0].get_text() == "MyKeys"

    def test_long_bucket_labels_stay_readable(self, chart):
        c = chart(kdc.KeyDistChart, {"very_long_bucket_name": 3, "short": 4})
        rotations = {t.get_rotation() for t in c.ax.get_xticklabels()}
        assert any(rot != 0 for rot in rotations)

    def test_factory_forwards_kwargs(self, chart):
        c = chart(kdc.create_key_dist_chart, {"a": 1}, title="From factory")
        assert c.ax.get_title() == "From factory"


# ---------------------------------------------------------------------------
# KeyDistChart — update() changes plotted values
# ---------------------------------------------------------------------------


class TestKeyDistChartUpdate:
    def test_update_changes_bar_heights_in_place(self, chart):
        c = chart(kdc.KeyDistChart, {"hash": 10, "string": 20})
        bar_before = c.bars["hash"]
        fig_before = c.fig

        c.update({"hash": 15, "string": 40})

        assert c.get_counts() == {"hash": 15.0, "string": 40.0}
        # Same Figure and same bar artists: cheap set_height path.
        assert c.fig is fig_before
        assert c.bars["hash"] is bar_before

    def test_label_set_change_rerenders_but_keeps_figure(self, chart):
        c = chart(kdc.KeyDistChart, {"a": 1})
        fig_before = c.fig
        c.update({"a": 2, "b": 5})
        assert c.get_counts() == {"a": 2.0, "b": 5.0}
        assert c.fig is fig_before

    def test_update_notifies_canvas_via_draw_idle(self, chart):
        c = chart(kdc.KeyDistChart, {"a": 1, "b": 2})
        with patch.object(c.fig.canvas, "draw_idle") as draw:
            c.update({"a": 3, "b": 4})
            draw.assert_called_once()
        with patch.object(c.fig.canvas, "draw_idle") as draw:
            c.update({"a": 3, "c": 9})  # label change -> re-render path
            draw.assert_called_once()

    def test_update_accepts_shape_switch_mapping_to_sequence(self, chart):
        c = chart(kdc.KeyDistChart, {"x": 1.0, "y": 2.0})
        c.update([3.0, 4.0])  # labels differ -> re-render with b0/b1
        assert c.get_counts() == {"b0": 3.0, "b1": 4.0}


# ---------------------------------------------------------------------------
# Shared contracts — export, data errors, teardown
# ---------------------------------------------------------------------------


class TestSharedContracts:
    @pytest.mark.parametrize(
        "cls,data",
        [
            (mc.MemoryChart, 42),
            (mc.MemoryChart, None),
            (kdc.KeyDistChart, object()),
            (kdc.KeyDistChart, 3.5),
        ],
    )
    def test_bad_data_type_raises_typeerror(self, cls, data):
        with pytest.raises(TypeError):
            cls(data)

    def test_memory_chart_saves_nonempty_png(self, chart, tmp_path):
        c = chart(mc.MemoryChart, {"used": [1.0, 2.0, 3.0]})
        out = tmp_path / "memory.png"
        assert c.save(str(out)) == str(out)
        assert out.stat().st_size > 1_000

    def test_key_dist_chart_saves_nonempty_png(self, chart, tmp_path):
        c = chart(kdc.KeyDistChart, {"a": 1, "b": 2})
        out = tmp_path / "keys.png"
        assert c.save(str(out)) == str(out)
        assert out.stat().st_size > 1_000

    def test_close_removes_figure_from_pyplot_registry(self):
        c1 = mc.MemoryChart([1.0])
        c2 = kdc.KeyDistChart({"a": 1})
        nos = (c1.fig.number, c2.fig.number)
        assert all(plt.fignum_exists(n) for n in nos)
        c1.close()
        c2.close()
        assert not any(plt.fignum_exists(n) for n in nos)
