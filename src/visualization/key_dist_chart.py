"""Key distribution chart component (MANIFEST §5 M5 — visualisation core).

A reusable Matplotlib component that renders the distribution of Redis keys
over buckets (e.g. key-type counts, per-prefix totals, size-range buckets)
as a bar chart with title, axis labels and a legend.  The module forces the
non-interactive ``Agg`` backend before importing ``pyplot`` so importing it,
rendering sample data and running tests all work headless — no display and
no ``tkinter`` import required.

Public API
----------
:class:`KeyDistChart`
    Stateful chart object.  Holds one :class:`~matplotlib.figure.Figure` for
    its lifetime; :meth:`KeyDistChart.update` refreshes the plotted values in
    place (the Figure/canvas objects are never recreated, so external
    references — e.g. a Tk frame that already embedded ``chart.fig`` via
    ``FigureCanvasTkAgg`` — stay valid across updates).
:func:`create_key_dist_chart`
    Convenience factory: ``chart = create_key_dist_chart(counts)``.

Data contract
-------------
Both the constructor and :meth:`KeyDistChart.update` accept::

    data: Mapping[str | int, float]  -> bucket label -> count (bar per label)
    data: Sequence[float]            -> plain counts; bucket labels are
                                        auto-generated ("b0", "b1", ...)

Typical producers: ``DBSIZE`` grouped by key pattern, ``INFO keyspace`` per
database, or the bucketed output of a ``MEMORY USAGE`` scan.

Usage::

    chart = KeyDistChart({"hash": 42, "string": 128, "zset": 7})
    chart.update({"hash": 45, "string": 130, "zset": 9})  # same Figure
    chart.save("/tmp/key_dist.png")                        # optional export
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
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import Patch, Rectangle  # noqa: E402

__all__ = ["KeyDistChart", "create_key_dist_chart", "BucketData"]

#: Accepted shape of ``data`` arguments: a mapping of ``bucket -> count`` or
#: a flat numeric sequence of counts (labels auto-generated).
BucketData = Mapping[str | int, float] | Sequence[float]

#: Legend handle name for the bar series when the caller does not override it.
DEFAULT_SERIES_NAME = "Keys"


def _normalise(data: BucketData) -> dict[str, float]:
    """Coerce *data* into an ordered ``{label: count}`` mapping.

    Raises:
        TypeError: if *data* is neither a mapping nor a sequence.
    """
    if isinstance(data, Mapping):
        return {str(label): float(count) for label, count in data.items()}
    if isinstance(data, Sequence):
        return {f"b{i}": float(value) for i, value in enumerate(data)}
    raise TypeError(
        "data must be a mapping of label -> count or a sequence of "
        f"counts, got {type(data).__name__}"
    )


class KeyDistChart:
    """Reusable key-distribution bar chart bound to a single Figure.

    Args:
        data: Initial bucket counts — see the module docstring /
            :data:`BucketData`.
        title: Plot title (default ``"Key Distribution"``).
        xlabel: X-axis label (default ``"Bucket"``).
        ylabel: Y-axis label (default ``"Count"``).
        series_name: Legend entry name for the bar series (default
            ``"Keys"``).
        color: Bar fill colour forwarded to :meth:`~matplotlib.axes.Axes.bar`
            (defaults to Matplotlib's first colour cycle entry).
        figsize: Optional figure size forwarded to :func:`matplotlib.pyplot.figure`.

    Attributes:
        fig: The :class:`~matplotlib.figure.Figure` this chart draws into.
            Never replaced by :meth:`update`.
        ax: The single axes inside :attr:`fig`.
        bars: Mapping of bucket label -> bar artist (a
            :class:`~matplotlib.patches.Rectangle`).
    """

    def __init__(
        self,
        data: BucketData,
        *,
        title: str = "Key Distribution",
        xlabel: str = "Bucket",
        ylabel: str = "Count",
        series_name: str = DEFAULT_SERIES_NAME,
        color: str | None = None,
        figsize: tuple[float, float] | None = None,
    ) -> None:
        self.title = title
        self.xlabel = xlabel
        self.ylabel = ylabel
        self.series_name = series_name
        self.color = color
        self.fig: Figure = plt.figure(figsize=figsize)
        self.ax = self.fig.add_subplot(1, 1, 1)
        self.bars: dict[str, Rectangle] = {}
        self._legend_handle: Patch | None = None
        self._render(_normalise(data))

    # ------------------------------------------------------------------ #
    # Internal rendering helpers                                          #
    # ------------------------------------------------------------------ #

    def _style(self) -> None:
        """(Re)apply title and axis labels to the axes."""
        self.ax.set_title(self.title)
        self.ax.set_xlabel(self.xlabel)
        self.ax.set_ylabel(self.ylabel)

    def _format_ticks(self, labels: list[str]) -> None:
        """Keep bucket tick labels readable even when they are long."""
        ticks = self.ax.get_xticks()
        texts = self.ax.get_xticklabels()
        # Only cosmetic; skip if the locator produced a mismatch (safe no-op).
        if len(ticks) == len(labels) and labels:
            long_labels = any(len(label) > 8 for label in labels)
            for text in texts:
                text.set_rotation(30 if long_labels else 0)
                text.set_ha("right" if long_labels else "center")

    def _render(self, buckets: dict[str, float]) -> None:
        """Clear the axes and draw all *buckets* from scratch.

        Only the axes content is rebuilt — the Figure and canvas objects
        persist.  Used by :meth:`__init__` and whenever the set of bucket
        labels changes on :meth:`update`.
        """
        self.ax.clear()
        self.bars.clear()
        self._style()

        labels = list(buckets.keys())
        counts = list(buckets.values())
        bars = self.ax.bar(labels, counts, color=self.color)
        # ``bar`` returns a BarContainer; iterate it to map label -> bar.
        self.bars = dict(zip(labels, bars))

        if labels:
            self._legend_handle = Patch(
                facecolor=next(iter(self.bars.values())).get_facecolor(),
                edgecolor=next(iter(self.bars.values())).get_edgecolor(),
                label=self.series_name,
            )
            self.ax.legend(handles=[self._legend_handle], loc="best")
            self._format_ticks(labels)
        self.fig.tight_layout()
        self.fig.canvas.draw_idle()

    # ------------------------------------------------------------------ #
    # Public API                                                          #
    # ------------------------------------------------------------------ #

    def update(self, data: BucketData) -> None:
        """Refresh the plotted values in place — no Figure is recreated.

        Accepts exactly the same ``data`` formats as the constructor.  When
        the bucket labels are unchanged, existing bar artists get new heights
        via ``set_height`` (cheap refresh path); when the labels changed, only
        the axes content is rebuilt.  In both cases :attr:`fig` and
        :attr:`fig.canvas` keep their identity, so any external widget that
        embedded them stays connected.

        Args:
            data: New bucket counts in one of the :data:`BucketData` shapes.
        """
        buckets = _normalise(data)

        if buckets.keys() == self.bars.keys():
            for label, count in buckets.items():
                self.bars[label].set_height(count)
            self.ax.relim()
            self.ax.autoscale_view()
            self.fig.canvas.draw_idle()
        else:
            self._render(buckets)

    def get_counts(self) -> dict[str, float]:
        """Return currently plotted counts (``{bucket: height}``).

        Handy for tests and for widgets that mirror the chart state.
        """
        return {label: bar.get_height() for label, bar in self.bars.items()}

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


def create_key_dist_chart(data: BucketData, **kwargs: object) -> KeyDistChart:
    """Convenience factory returning a :class:`KeyDistChart` instance.

    ``kwargs`` are forwarded verbatim to :class:`KeyDistChart`.  Exists so
    callers can write ``chart = create_key_dist_chart(counts)`` without
    importing the class directly.
    """
    return KeyDistChart(data, **kwargs)  # type: ignore[arg-type]
