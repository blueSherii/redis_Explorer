"""Visualisation dashboard: M5 charts embedded in the Tkinter UI (card ``t_aec601e1``).

Composes the two public chart APIs — :class:`~src.visualization.memory_chart.MemoryChart`
and :class:`~src.visualization.key_dist_chart.KeyDistChart` — into one live
dashboard window (MANIFEST §5 M5, §2 architecture):

* **Embedding** — each chart's persistent ``Figure`` (``chart.fig``) is handed
  to a :class:`~matplotlib.backends.backend_tkagg.FigureCanvasTkAgg`, exactly
  the integration path both chart modules document.  ``FigureCanvasTkAgg``
  rewires ``fig.canvas``; because the charts never recreate their Figure on
  :meth:`update`, the embedded canvases stay connected for the widget's life
  even though the chart modules force the headless ``Agg`` backend for
  ``pyplot``.
* **Refresh action** — :meth:`ChartDashboardController.refresh` calls each
  chart's ``update()`` with the current sample window; the Tk view exposes it
  as a *Refresh* button plus an optional auto-refresh tick.  All work is
  in-memory artist updates plus coalesced ``draw_idle()`` calls, so the UI
  thread is never blocked beyond short Matplotlib draw calls.
* **Live data** — the controller takes an injectable ``sample_fn``
  (``() -> (memory_series, key_counts)``).  The default is a deterministic
  simulator; a live producer polling ``INFO memory`` / ``DBSIZE`` can be
  dropped in unchanged.

Headless safety: ``tkinter`` and the TkAgg backend import are guarded (same
pattern as ``src/visualization/dashboard.py``). Importing this module, using
:class:`ChartDashboardController`, and running the test suite need no
display; constructing :class:`ChartDashboard` without Tk raises a clear
``RuntimeError``. No Tk mainloop is started at import time.

Run the GUI with::

    uv run python -m src.ui.chart_dashboard
"""

from __future__ import annotations

import random
import time
from typing import Callable, Optional, Tuple

from src.visualization.key_dist_chart import BucketData, KeyDistChart, create_key_dist_chart
from src.visualization.memory_chart import MemoryChart, SeriesData, create_memory_chart

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk

    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    FigureCanvasTkAgg = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "ChartDashboard",
    "ChartDashboardController",
    "LiveChartFeed",
    "SampleFeed",
    "TK_AVAILABLE",
    "main",
]

#: Default window of samples kept and re-plotted on every refresh.
DEFAULT_MAX_SAMPLES = 40
#: Points pre-filled before the dashboard first renders, so both charts show
#: meaningful curves immediately at launch.
DEFAULT_INITIAL_POINTS = 12
#: Milliseconds between auto-refresh ticks while auto-refresh is enabled.
DEFAULT_REFRESH_MS = 2000

WINDOW_TITLE = "Redis Explorer — Visualisation Dashboard"

#: Signature of a data source: returns the *entire current sample window*
#: ``(memory_series, key_counts)`` in the shapes the charts' ``update()``
#: methods accept (:data:`SeriesData` / :data:`BucketData`).
SampleFn = Callable[[], Tuple[SeriesData, BucketData]]

#: Default key buckets shown by the simulator.
KEY_BUCKETS = ("string", "hash", "list", "zset", "set")


class SampleFeed:
    """Default sample source: a bounded random-walk simulation.

    Maintains rolling windows of memory usage (``used`` / ``peak`` in MB) and
    per-type key counts, and is callable with the zero-argument
    :data:`SampleFn` contract the controller expects — each call returns the
    current window (chart-ready snapshot) and advances the simulation by one
    point for the next caller.

    Args:
        seed: Optional RNG seed; pass one for deterministic runs (tests).
        max_samples: Rolling-window length per series (older points are slid
            out once the window is full).
        initial_points: Number of points generated up front so freshly
            constructed charts already show history.
    """

    def __init__(
        self,
        *,
        seed: int | None = None,
        max_samples: int = DEFAULT_MAX_SAMPLES,
        initial_points: int = DEFAULT_INITIAL_POINTS,
    ) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be >= 1")
        if not 0 <= initial_points <= max_samples:
            raise ValueError("initial_points must be between 0 and max_samples")
        self._rng = random.Random(seed)
        self._max_samples = max_samples
        self._used: list[float] = []
        self._keys: dict[str, list[float]] = {b: [] for b in KEY_BUCKETS}
        self._memory = 24.0
        self._counts = {"string": 140.0, "hash": 60.0, "list": 25.0,
                        "zset": 12.0, "set": 35.0}
        for _ in range(initial_points):
            self._advance()

    # ------------------------------------------------------------------ #
    def _advance(self) -> None:
        """Append one simulated sample to every rolling window."""
        self._memory = min(96.0, max(4.0, self._memory + self._rng.uniform(-1.5, 1.7)))
        self._used.append(round(self._memory, 2))
        for bucket, count in self._counts.items():
            self._counts[bucket] = max(0.0, count + self._rng.uniform(-4.0, 6.0))
            self._keys[bucket].append(round(self._counts[bucket], 1))
        if len(self._used) > self._max_samples:
            del self._used[0]
        for values in self._keys.values():
            if len(values) > self._max_samples:
                del values[0]

    def __call__(self) -> Tuple[SeriesData, BucketData]:
        peak = max(self._used) if self._used else 0.0
        memory = {"used": list(self._used), "peak": [peak] * len(self._used)}
        keys = {bucket: values[-1] for bucket, values in self._keys.items()}
        self._advance()
        return memory, keys


class LiveChartFeed:
    """Live sample producer polling ``INFO memory`` / ``DBSIZE`` (card ``t_77324c5b``).

    Implements the same :data:`SampleFn` contract as :class:`SampleFeed` so
    the controller accepts it unchanged — the M5 charts then show real data
    from the connected Redis instead of the deterministic simulator.

    Args:
        client: A redis-py client (or compatible) exposing ``info()`` and
            ``dbsize()``.  The app's lazy ``_get_client`` hook is the natural
            source; pass ``None`` to fall back to the simulator.
        fallback: Optional :class:`SampleFeed` used when *client* is
            ``None`` or a poll raises (transient disconnects must never
            blank the dashboard — the controller's error contract also
            keeps the previous plot on failure).
        max_samples: Rolling-window length per memory series.

    Each call returns ``(memory_series, key_counts)``:

    * ``memory_series`` — ``{"used": [...MB], "peak": [...]}`` from
      ``INFO memory``'s ``used_memory`` / ``used_memory_peak`` (bytes
      converted to MB, matching the chart's Y-axis label);
    * ``key_counts`` — a single ``{"keys": DBSIZE}`` bucket.  Per-type
      counts would need a full keyspace scan, which is too heavy for a
      periodic poll; ``DBSIZE`` is the cheap live signal.
    """

    def __init__(
        self,
        client,
        *,
        fallback: "SampleFeed | None" = None,
        max_samples: int = DEFAULT_MAX_SAMPLES,
    ) -> None:
        self._get_client = client  # callable -> client | None
        if fallback is None:
            # Clamp initial_points so a small max_samples window is valid.
            initial = min(DEFAULT_INITIAL_POINTS, max_samples)
            fallback = SampleFeed(max_samples=max_samples, initial_points=initial)
        self._fallback = fallback
        self._used: list[float] = []
        self._peak: list[float] = []
        self._max_samples = max_samples

    @staticmethod
    def _to_mb(value) -> float:
        """Coerce an ``INFO memory`` byte count to MB (float)."""
        try:
            return round(float(value) / (1024.0 * 1024.0), 2)
        except (TypeError, ValueError):
            return 0.0

    def __call__(self) -> Tuple[SeriesData, BucketData]:
        client = self._get_client()
        if client is None:
            return self._fallback()
        info = client.info("memory")
        used = self._to_mb(info.get("used_memory", 0))
        peak = self._to_mb(info.get("used_memory_peak", used * 1024 * 1024))
        self._used.append(used)
        self._peak.append(peak)
        if len(self._used) > self._max_samples:
            del self._used[0]
            del self._peak[0]
        try:
            total = float(client.dbsize())
        except Exception:
            total = 0.0
        return {"used": list(self._used), "peak": list(self._peak)}, {"keys": total}


class ChartDashboardController:
    """GUI-agnostic state and lifecycle for the embedded M5 charts.

    Owns one :class:`MemoryChart` and one :class:`KeyDistChart`, both built
    with initial sample data so the dashboard renders at launch, and exposes
    a single :meth:`refresh` action that feeds each chart its ``update()``
    method with the current window from the injected ``sample_fn``.  Neither
    chart's ``Figure`` is ever recreated (chart-module contract), so any Tk
    canvas embedding ``chart.fig`` stays valid across refreshes.

    Args:
        sample_fn: Data source following the :data:`SampleFn` contract;
            defaults to a fresh :class:`SampleFeed`. Inject a live-data
            producer (``INFO memory`` / ``DBSIZE`` polling) in production.
        memory_chart / key_dist_chart: Optional pre-built charts (dependency
            injection for tests).  When supplied, their current series are
            replaced by the first sample window.
        max_samples / initial_points: Forwarded to the default
            :class:`SampleFeed` when no ``sample_fn`` is injected.

    Attributes:
        memory_chart / key_dist_chart: The live chart objects (``.fig`` is
            what the view embeds).
        refresh_count: Number of completed refreshes.
        last_error: Most recent sampler/chart error text, or ``None`` —
            errors never propagate to the UI (M7 dashboard convention).
    """

    def __init__(
        self,
        *,
        sample_fn: Optional[SampleFn] = None,
        memory_chart: Optional[MemoryChart] = None,
        key_dist_chart: Optional[KeyDistChart] = None,
        max_samples: int = DEFAULT_MAX_SAMPLES,
        initial_points: int = DEFAULT_INITIAL_POINTS,
    ) -> None:
        if sample_fn is None:
            sample_fn = SampleFeed(max_samples=max_samples,
                                   initial_points=initial_points)
        self.sample_fn: SampleFn = sample_fn
        self.refresh_count = 0
        self.last_error: Optional[str] = None

        memory, keys = self._sample() or ({}, {})
        self.memory_chart = memory_chart or create_memory_chart(memory, area=True)
        self.key_dist_chart = key_dist_chart or create_key_dist_chart(keys)

    # ------------------------------------------------------------------ #
    def _sample(self) -> Optional[Tuple[SeriesData, BucketData]]:
        """Pull one window from the data source; ``None`` (plus
        :attr:`last_error`) if the sampler raised."""
        try:
            return self.sample_fn()
        except Exception as exc:  # sampler errors never reach the UI
            self.last_error = f"sampler: {exc}"
            return None

    def refresh(self) -> Tuple[dict, dict]:
        """Refresh both charts once with the current sample data.

        Calls :meth:`MemoryChart.update` and :meth:`KeyDistChart.update` —
        in-place artist updates on the persistent Figures — and returns the
        charts' resulting state snapshots (``get_series()`` /
        ``get_counts()``) for status reporting and tests.  The Tk view only
        needs a short ``draw_idle()`` on each embedded canvas afterwards.
        A failing sampler or chart leaves the previous plot untouched and is
        recorded in :attr:`last_error` instead of raising (dashboard
        convention: no exception propagates to the UI).

        Returns:
            ``(memory_series, key_counts)`` currently plotted.
        """
        sample = self._sample()
        if sample is not None:
            memory, keys = sample
            try:
                self.memory_chart.update(memory)
                self.key_dist_chart.update(keys)
                self.refresh_count += 1
            except Exception as exc:  # chart errors never reach the UI either
                self.last_error = f"chart: {exc}"
        return self.memory_chart.get_series(), self.key_dist_chart.get_counts()

    def close(self) -> None:
        """Dispose both charts (removes their Figures from pyplot)."""
        for chart in (self.memory_chart, self.key_dist_chart):
            try:
                chart.close()
            except Exception:  # pragma: no cover - already-closed figures
                pass


class ChartDashboard:
    """Tk dashboard embedding the memory and key-distribution charts.

    Parameters
    ----------
    master:
        A ``tk.Tk`` root or ``tk.Frame`` to build inside; a private root is
        created (and destroyed with the window) when omitted.
    controller:
        Optional pre-configured :class:`ChartDashboardController`
        (dependency injection for tests).
    refresh_ms:
        Milliseconds between auto-refresh ticks while auto-refresh is on.

    Threading / responsiveness
    --------------------------
    Every action runs on the Tk thread and does only in-memory artist
    updates plus coalesced ``draw_idle()`` calls — no I/O, no sleeps, no
    second interpreter loop — so the mainloop stays responsive; heavy data
    sources belong behind the injectable ``sample_fn`` or their own worker,
    feeding the controller the same way the M7 dashboard polls its widgets.
    """

    def __init__(
        self,
        master=None,
        controller: Optional[ChartDashboardController] = None,
        refresh_ms: int = DEFAULT_REFRESH_MS,
    ) -> None:
        if not TK_AVAILABLE:  # pragma: no cover - only on Tk-less interpreters
            raise RuntimeError(
                "ChartDashboard requires tkinter, which is unavailable in this "
                "interpreter (install python3-tk). The headless "
                "ChartDashboardController remains usable."
            )
        self.controller = controller if controller is not None else ChartDashboardController()
        self.refresh_ms = refresh_ms
        self._owns_root = master is None
        self.root = tk.Tk() if master is None else master
        self._after_id: Optional[str] = None

        self._build_ui()
        # Paint once so both charts are visible before the first interaction.
        self.memory_canvas.draw_idle()
        self.key_dist_canvas.draw_idle()
        self._set_status("ready")
        if self._owns_root and hasattr(self.root, "protocol"):
            self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- UI construction ---------------------------------------------------
    def _build_ui(self) -> None:
        bar = tk.Frame(self.root)
        bar.pack(fill="x", padx=6, pady=(6, 0))
        self.refresh_button = tk.Button(bar, text="Refresh", command=self.refresh_now)
        self.refresh_button.pack(side="left")
        self._auto_var = tk.BooleanVar(value=False)
        self.auto_check = tk.Checkbutton(
            bar, text="Auto-refresh", variable=self._auto_var, command=self._on_auto_toggle
        )
        self.auto_check.pack(side="left", padx=(8, 0))

        panes = tk.PanedWindow(self.root, orient="vertical", sashrelief="raised")
        panes.pack(fill="both", expand=True, padx=6, pady=6)
        self.memory_frame, self.memory_canvas = self._embed_chart(
            panes, "Memory Usage", self.controller.memory_chart.fig
        )
        self.key_frame, self.key_dist_canvas = self._embed_chart(
            panes, "Key Distribution", self.controller.key_dist_chart.fig
        )

        self.status_label = tk.Label(self.root, anchor="w", relief="sunken")
        self.status_label.pack(fill="x", side="bottom")

    def _embed_chart(self, parent, title: str, figure):
        """Wrap *figure* in a labelled pane with a Tk-embedded canvas."""
        frame = tk.LabelFrame(parent, text=title)
        canvas = FigureCanvasTkAgg(figure, master=frame)
        canvas.get_tk_widget().pack(fill="both", expand=True)
        parent.add(frame)
        return frame, canvas

    # -- status --------------------------------------------------------------
    def _set_status(self, detail: str = "") -> None:
        text = (
            f"{self.controller.refresh_count} refresh(es)"
            + (f" - {detail}" if detail else "")
        )
        self.status_label.configure(text=text)

    # -- behaviour -------------------------------------------------------------
    def refresh_now(self) -> Tuple[dict, dict]:
        """Refresh-button callback: update data, then redraw both canvases.

        ``update()`` mutates existing artists on the persistent Figures and
        ``draw_idle()`` coalesces the repaint into the Tk event loop — the
        callback returns as soon as the short Matplotlib draw calls are
        queued, leaving the UI responsive.
        """
        memory_series, key_counts = self.controller.refresh()
        self.memory_canvas.draw_idle()
        self.key_dist_canvas.draw_idle()
        detail = time.strftime("last refresh %H:%M:%S") if not self.controller.last_error \
            else self.controller.last_error
        self._set_status(detail)
        return memory_series, key_counts

    # -- auto-refresh scheduling -----------------------------------------------
    def _on_auto_toggle(self) -> None:
        if self._auto_var.get():
            self._schedule()
        else:
            self._unschedule()

    def _schedule(self) -> None:
        if self._after_id is None:
            self._after_id = self.root.after(self.refresh_ms, self._tick)

    def _unschedule(self) -> None:
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None

    def _tick(self) -> None:
        self._after_id = None
        if not self._auto_var.get():
            return
        self.refresh_now()
        self._schedule()

    # -- teardown -----------------------------------------------------------
    def on_close(self) -> None:
        """Window close hook: cancel ticks, dispose charts, destroy widgets."""
        self._unschedule()
        self.controller.close()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                for frame in (self.memory_frame, self.key_frame):
                    frame.destroy()
        except Exception:  # pragma: no cover - already-destroyed widgets
            pass


def main() -> int:
    """Entry point: open the visualisation dashboard and run the Tk mainloop."""
    if not TK_AVAILABLE:  # pragma: no cover - only on Tk-less interpreters
        raise RuntimeError(
            "tkinter is unavailable in this interpreter; install python3-tk "
            "to run the Redis Explorer visualisation dashboard."
        )
    app = ChartDashboard()
    app.root.title(WINDOW_TITLE)
    app.root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover - manual launch only
    raise SystemExit(main())
