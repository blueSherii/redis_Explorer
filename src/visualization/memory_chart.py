"""Memory usage chart component (MANIFEST §5 M5 — visualisation core).

A reusable Matplotlib component that renders Redis memory usage over time as
a line or filled-area chart with axis labels, a title and a legend.  The
module forces the non-interactive ``Agg`` backend before importing ``pyplot``
so importing it, rendering sample data and running tests all work headless —
no display and no ``tkinter`` import required.

Public API
----------
:class:`MemoryChart`
    Stateful chart object.  Holds one :class:`~matplotlib.figure.Figure` for
    its lifetime; :meth:`MemoryChart.update` refreshes the plotted values in
    place (the Figure/canvas objects are never recreated, so external
    references — e.g. a Tk frame that already embedded ``chart.fig`` via
    ``FigureCanvasTkAgg`` — stay valid across updates).
:func:`create_memory_chart`
    Convenience factory: ``chart = create_memory_chart(series)``.

Data contract
-------------
Both the constructor and :meth:`MemoryChart.update` accept::

    data: Sequence[float]                    -> single series ("memory")
    data: Mapping[str, Sequence[float]]      -> one line per label
                                                (e.g. {"used": [...],
                                                       "peak": [...]})

The x axis is the sample index.  Typical producers: ``INFO memory`` polled
over time (``used_memory`` in MB), or any equally-spaced numeric samples.

Usage::

    chart = MemoryChart({"used": [12.0, 12.4, 13.1]}, area=True)
    chart.update({"used": [13.1, 13.9, 14.0]})   # same Figure, new values
    chart.save("/tmp/memory.png")                # optional raster export
"""

from __future__ import annotations

import matplotlib

# Force the headless-safe Agg backend *before* pyplot is imported; CI and the
# pytest suite run without a display.  Host GUI apps that want to embed the
# chart pass ``chart.fig`` to ``FigureCanvasTkAgg`` instead of relying on
# ``plt.show()``.
matplotlib.use("Agg")

from collections.abc import Mapping, Sequence  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

__all__ = ["MemoryChart", "create_memory_chart", "SeriesData"]

#: Accepted shape of ``data`` arguments: a flat numeric sequence (single
#: unnamed series) or a mapping of ``label -> numeric sequence``.
SeriesData = Sequence[float] | Mapping[str, Sequence[float]]


def _normalise(data: SeriesData) -> dict[str, list[float]]:
    """Coerce *data* into an ordered ``{label: [values]}`` mapping.

    Raises:
        TypeError: if *data* is neither a sequence nor a label->sequence
            mapping.
    """
    if isinstance(data, Mapping):
        return {str(label): list(series) for label, series in data.items()}
    if isinstance(data, Sequence):
        return {"memory": list(data)}
    raise TypeError(
        "data must be a sequence of numbers or a mapping of "
        f"label -> sequence, got {type(data).__name__}"
    )


class MemoryChart:
    """Reusable memory-usage line/area chart bound to a single Figure.

    Args:
        data: Initial samples — see the module docstring / :data:`SeriesData`.
        title: Plot title (default ``"Memory Usage"``).
        xlabel: X-axis label (default ``"Time (sample)"``).
        ylabel: Y-axis label (default ``"Memory (MB)"``).
        area: When true the area under each line is filled (area chart);
            when false a plain line chart is drawn.
        figsize: Optional figure size forwarded to :func:`matplotlib.pyplot.figure`.

    Attributes:
        fig: The :class:`~matplotlib.figure.Figure` this chart draws into.
            Never replaced by :meth:`update`.
        ax: The single axes inside :attr:`fig`.
        lines: Mapping of series label -> :class:`~matplotlib.lines.Line2D`.
    """

    def __init__(
        self,
        data: SeriesData,
        *,
        title: str = "Memory Usage",
        xlabel: str = "Time (sample)",
        ylabel: str = "Memory (MB)",
        area: bool = False,
        figsize: tuple[float, float] | None = None,
    ) -> None:
        self.title = title
        self.xlabel = xlabel
        self.ylabel = ylabel
        self.area = area
        self.fig: Figure = plt.figure(figsize=figsize)
        self.ax = self.fig.add_subplot(1, 1, 1)
        self.lines: dict[str, Line2D] = {}
        self._fills: dict[str, PolyCollection] = {}
        self._render(_normalise(data))

    # ------------------------------------------------------------------ #
    # Internal rendering helpers                                          #
    # ------------------------------------------------------------------ #

    def _style(self) -> None:
        """(Re)apply title and axis labels to the axes."""
        self.ax.set_title(self.title)
        self.ax.set_xlabel(self.xlabel)
        self.ax.set_ylabel(self.ylabel)

    def _render(self, series: dict[str, list[float]]) -> None:
        """Clear the axes and draw all *series* from scratch.

        Only the axes content is rebuilt — the Figure and canvas objects
        persist.  Used by :meth:`__init__` and whenever the set of series
        labels changes on :meth:`update`.
        """
        self.ax.clear()
        self.lines.clear()
        self._fills.clear()
        self._style()

        for label, values in series.items():
            xs = list(range(len(values)))
            (line,) = self.ax.plot(xs, values, label=label, marker="o",
                                   markersize=3)
            self.lines[label] = line
            if self.area:
                fill = self.ax.fill_between(xs, values, alpha=0.15)
                self._fills[label] = fill

        if series:
            self.ax.legend(loc="best")
        self.fig.tight_layout()
        self.fig.canvas.draw_idle()

    # ------------------------------------------------------------------ #
    # Public API                                                          #
    # ------------------------------------------------------------------ #

    def update(self, data: SeriesData) -> None:
        """Refresh the plotted values in place — no Figure is recreated.

        Accepts exactly the same ``data`` formats as the constructor.  When
        the series labels are unchanged, existing :class:`Line2D` / fill
        artists get new x/y data via ``set_ydata``/``set_y`` (cheap refresh
        path); when labels changed, only the axes content is rebuilt.  In
        both cases :attr:`fig` and :attr:`fig.canvas` keep their identity,
        so any external widget that embedded them stays connected.

        Args:
            data: New samples in one of the :data:`SeriesData` shapes.
        """
        series = _normalise(data)

        if series.keys() == self.lines.keys():
            for label, values in series.items():
                xs = list(range(len(values)))
                line = self.lines[label]
                line.set_xdata(xs)
                line.set_ydata(values)
                if label in self._fills:
                    # FillBetweenPolyCollection has no public in-place
                    # setter across Matplotlib versions; swapping the
                    # artist is the version-proof refresh for area mode.
                    self._fills[label].remove()
                    self._fills[label] = self.ax.fill_between(
                        xs, values, alpha=0.15
                    )
            self.ax.relim()
            self.ax.autoscale_view()
            self.fig.canvas.draw_idle()
        else:
            self._render(series)

    def get_series(self, label: str | None = None) -> dict[str, list[float]]:
        """Return currently plotted values (``{label: [y, ...]}``).

        Handy for tests and for widgets that mirror the chart state.  If
        *label* is given, returns just that series' values wrapped in a
        single-entry mapping; unknown labels yield an empty mapping.
        """
        if label is not None:
            line = self.lines.get(label)
            return {label: list(line.get_ydata())} if line else {}
        return {lbl: list(line.get_ydata()) for lbl, line in self.lines.items()}

    def save(self, path: str, *, dpi: int = 150) -> str:
        """Render the current chart to an image file (e.g. PNG) at *path*.

        Returns the path written.  Useful for docs screenshots and CI
        artefacts; works fully headless on the Agg backend.
        """
        self.fig.savefig(path, dpi=dpi)
        return str(path)

    def close(self) -> None:
        """Dispose of the Figure so it is removed from pyplot's registry."""
        plt.close(self.fig)


def create_memory_chart(data: SeriesData, **kwargs: object) -> MemoryChart:
    """Convenience factory returning a :class:`MemoryChart` instance.

    ``kwargs`` are forwarded verbatim to :class:`MemoryChart`.  Exists so
    callers can write ``chart = create_memory_chart(series)`` without
    importing the class directly.
    """
    return MemoryChart(data, **kwargs)  # type: ignore[arg-type]
