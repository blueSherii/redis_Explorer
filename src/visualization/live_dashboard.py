"""Live visualisation dashboard controller (Tk→Flet port of the M5 surface).

GUI-agnostic brain behind :class:`src.flet_visualization.VisualizationPane`
— the Flet equivalent of the Tkinter ``src.ui.chart_dashboard`` layer, with
real Redis data instead of the simulator and two extra surfaces (TTL
analysis, server-info rows) that the Tk dashboard never had:

* :class:`VisualizationController` owns the three persistent chart objects
  (:class:`~src.visualization.memory_chart.MemoryChart`,
  :class:`~src.visualization.key_dist_chart.KeyDistChart` for key types and
  a second ``KeyDistChart`` instance for the fixed TTL histogram) plus the
  curated ``INFO`` rows, and exposes one :meth:`refresh` action per UI tick.
* The data source is a zero-argument ``get_client()`` hook (live client or
  ``None`` when disconnected), exactly like
  ``src.ui.chart_dashboard.LiveChartFeed`` — the app's lazy connection is
  the natural provider.
* Error contract (dashboard convention, see ``src/visualization/
  dashboard.py``): no exception ever escapes :meth:`refresh`; a failing poll
  keeps the previous plots on screen and records ``last_error`` instead.
* :func:`render_figure_png` encodes a chart's persistent ``Figure`` to PNG
  bytes through the headless Agg backend — the Flet pane feeds the result to
  ``ft.Image(src=...)`` (raw bytes), replacing Tk's ``FigureCanvasTkAgg``.

Headless-safe: imports neither tkinter nor flet; figures are Agg-only, so
construction, :meth:`refresh` and PNG encoding all run without a display::

    uv run python -c "from src.visualization.live_dashboard import VisualizationController"
"""

from __future__ import annotations

import io
import time
from typing import Any, Callable, Optional

from matplotlib.figure import Figure

from src.visualization.key_dist_chart import KeyDistChart, create_key_dist_chart
from src.visualization.memory_chart import MemoryChart, create_memory_chart
from src.visualization.metrics import (
    DEFAULT_MAX_KEYS,
    DEFAULT_SCAN_COUNT,
    KeyspaceSnapshot,
    scan_keyspace,
    server_info_summary,
)

__all__ = [
    "DEFAULT_WINDOW",
    "VisualizationController",
    "render_figure_png",
]

#: Rolling window length for the memory series (samples kept per chart).
DEFAULT_WINDOW = 40

#: Figure size shared by all three dashboard charts — wide enough to read,
#: small enough that three stacked charts fit a scrollable Flet column.
CHART_FIGSIZE: tuple[float, float] = (6.2, 3.1)


def render_figure_png(fig: Figure, *, dpi: int = 110) -> bytes:
    """Encode *fig* to PNG bytes via the headless Agg backend.

    Used by the Flet pane on every repaint (``ft.Image.src`` takes raw
    bytes).  Cheap artist-level redraws keep this comfortably interactive
    for dashboard-sized figures.
    """
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=dpi)
    return buffer.getvalue()


class VisualizationController:
    """State + lifecycle for the live charts and the server-info panel.

    Args:
        get_client: Zero-argument hook returning a redis-py-shaped client or
            ``None`` (disconnected).  Resolved on every :meth:`refresh`, so
            connecting/reconnecting behind the controller needs no rewiring.
        max_samples: Rolling window length for the memory series.
        scan_count / max_keys: Forwarded to
            :func:`~src.visualization.metrics.scan_keyspace` (bounded
            keyspace sample per refresh).

    Attributes:
        memory_chart: ``{"used", "peak"}`` MB line/area chart.
        key_dist_chart: key-type distribution bar chart.
        ttl_chart: TTL-bucket histogram (fixed :data:`~src.visualization.
            metrics.TTL_BUCKETS` x-axis).
        server_rows: latest curated ``INFO`` rows ``(label, value)``;
            empty until the first successful refresh.
        keyspace_snapshot: latest :class:`KeyspaceSnapshot` or ``None``.
        refresh_count / last_error: same contract as the Tk
            ``ChartDashboardController`` (counter of completed refreshes;
            most recent error text, cleared by the next success).
    """

    def __init__(
        self,
        get_client: Optional[Callable[[], Any]] = None,
        *,
        max_samples: int = DEFAULT_WINDOW,
        scan_count: int = DEFAULT_SCAN_COUNT,
        max_keys: int = DEFAULT_MAX_KEYS,
    ) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be >= 1")
        self._get_client = get_client if get_client is not None else (lambda: None)
        self._max_samples = max_samples
        self._scan_count = scan_count
        self._max_keys = max_keys

        self._used: list[float] = []
        self._peak: list[float] = []

        # Charts start empty ({}) so no phantom series/legend shows before
        # the first real sample; label sets swap in on that first update.
        self.memory_chart: MemoryChart = create_memory_chart(
            {}, area=True, title="Memory Usage", figsize=CHART_FIGSIZE
        )
        self.key_dist_chart: KeyDistChart = create_key_dist_chart(
            {}, title="Key Distribution", xlabel="Type", series_name="Keys",
            figsize=CHART_FIGSIZE,
        )
        self.ttl_chart: KeyDistChart = create_key_dist_chart(
            {}, title="TTL Analysis", xlabel="Time to live", series_name="Keys",
            figsize=CHART_FIGSIZE,
        )

        self.server_rows: list[tuple[str, str]] = []
        self.keyspace_snapshot: Optional[KeyspaceSnapshot] = None
        self.refresh_count = 0
        self.last_refresh_at: Optional[float] = None
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ #
    # Polling                                                            #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _to_mb(value: Any) -> float:
        """Coerce an ``INFO memory`` byte count to MB (2-dp rounded)."""
        try:
            return round(float(value) / (1024.0 * 1024.0), 2)
        except (TypeError, ValueError):
            return 0.0

    def poll(self) -> None:
        """One full live sample: INFO + keyspace scan; updates all charts.

        Raises on any client problem (disconnected server, connection
        error); :meth:`refresh` is the UI-facing containment wrapper.
        """
        client = self._get_client()
        if client is None:
            raise ConnectionError("not connected to Redis")

        info = client.info()
        used = self._to_mb(info.get("used_memory", 0))
        peak = self._to_mb(info.get("used_memory_peak", info.get("used_memory", 0)))
        self._used.append(used)
        self._peak.append(peak)
        if len(self._used) > self._max_samples:
            del self._used[0]
            del self._peak[0]

        snapshot = scan_keyspace(
            client, scan_count=self._scan_count, max_keys=self._max_keys
        )

        self.memory_chart.update({"used": list(self._used), "peak": list(self._peak)})
        self.key_dist_chart.update({t: float(c) for t, c in snapshot.type_counts.items()})
        self.ttl_chart.update({b: float(c) for b, c in snapshot.ttl_buckets.items()})

        self.server_rows = server_info_summary(info)
        self.keyspace_snapshot = snapshot
        self.refresh_count += 1
        self.last_refresh_at = time.time()
        self.last_error = None

    def refresh(self) -> dict:
        """UI-facing refresh: one :meth:`poll` with the dashboard error
        contract (never raises; previous plots survive a failure).

        Returns a state snapshot ``{"memory", "keys", "ttl", "rows",
        "error"}`` for status lines and tests.
        """
        try:
            self.poll()
        except Exception as exc:  # dashboard convention: never to the UI
            self.last_error = f"sample: {exc}"
        return {
            "memory": self.memory_chart.get_series(),
            "keys": self.key_dist_chart.get_counts(),
            "ttl": self.ttl_chart.get_counts(),
            "rows": list(self.server_rows),
            "error": self.last_error,
        }

    # ------------------------------------------------------------------ #
    # Lifecycle                                                          #
    # ------------------------------------------------------------------ #

    def reset(self) -> None:
        """Clear all state (called when the pane disconnects).

        Rolling windows empty, charts return to their blank first-frame, and
        counters/error clear — a new connection must not inherit the old
        server's curves.
        """
        self._used.clear()
        self._peak.clear()
        self.memory_chart.update({})
        self.key_dist_chart.update({})
        self.ttl_chart.update({})
        self.server_rows = []
        self.keyspace_snapshot = None
        self.refresh_count = 0
        self.last_refresh_at = None
        self.last_error = None

    def close(self) -> None:
        """Dispose the three chart Figures (pyplot registry cleanup)."""
        for chart in (self.memory_chart, self.key_dist_chart, self.ttl_chart):
            try:
                chart.close()
            except Exception:  # pragma: no cover - already-closed figures
                pass
