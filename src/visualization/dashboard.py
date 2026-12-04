"""Redis server dashboard: M7 monitoring widgets integration.

Composes :class:`~src.visualization.pubsub_widget.PubSubWidget` and
:class:`~src.visualization.slowlog_widget.SlowLogWidget` into one live
dashboard (MANIFEST §5 M7, contract ``MANIFEST_CONTRACTS_M7.md``):

* **Lifecycle** — one Start/Stop action drives both widget threads
  (:meth:`DashboardController.start` / :meth:`~DashboardController.stop`).
* **Shared state** — the controller keeps bounded live-tail buffers
  (``pubsub_lines`` / ``slowlog_lines``) the UI renders from; widgets are
  polled, never called into from Tk callbacks.
* **Live refresh** — :meth:`DashboardController.refresh` drains each widget's
  queue exactly as the M7 contract specifies; the Tk view re-schedules it via
  ``after()`` so the main loop is never blocked.
* **Filters** — slow-log ``min_duration`` / ``command_contains`` are forwarded
  to :meth:`SlowLogWidget.set_filter`.

Headless safety: ``tkinter`` import is guarded (same pattern as
``src/command_runner/ui/export_import_ui.py``). Importing this module, using
:class:`DashboardController`, and running the test suite need no display;
constructing :class:`ServerDashboard` without Tk raises a clear
``RuntimeError``. No Tk mainloop is started at import time.

Run the GUI with::

    uv run python -m src.visualization.dashboard
"""

from __future__ import annotations

import collections
from typing import Deque, List, Optional, Sequence, Tuple

from src.visualization.pubsub_widget import PubSubWidget
from src.visualization.slowlog_widget import SlowLogWidget

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk
    from tkinter import ttk
    from tkinter.scrolledtext import ScrolledText

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    ScrolledText = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "DashboardController",
    "ServerDashboard",
    "TK_AVAILABLE",
    "main",
]

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 6379
DEFAULT_CHANNELS = ("alerts",)
#: Seconds between slow-log polls (widget default; dashboard keeps parity).
DEFAULT_POLL_INTERVAL = 2.0
#: Maximum lines kept per pane (live tail; older lines are dropped).
DEFAULT_MAX_LINES = 500
#: Milliseconds between UI refresh ticks while monitoring is running.
DEFAULT_REFRESH_MS = 250

_STATUS_STOPPED = "stopped"
_STATUS_RUNNING = "running"


class DashboardController:
    """GUI-agnostic shared state and lifecycle for the two M7 widgets.

    The controller owns exactly one :class:`PubSubWidget` and one
    :class:`SlowLogWidget` (injectable for tests), mirrors their formatted
    output into bounded dequeues buffers, and exposes single start/stop
    actions plus filter passthroughs. All widget errors are captured into
    :attr:`last_error` and never propagate to the caller (M7 contract:
    "no exception propagates to the UI").
    """

    def __init__(
        self,
        pubsub: Optional[PubSubWidget] = None,
        slowlog: Optional[SlowLogWidget] = None,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        channels: Sequence[str] = DEFAULT_CHANNELS,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        max_lines: int = DEFAULT_MAX_LINES,
    ) -> None:
        self._pubsub = pubsub if pubsub is not None else PubSubWidget(
            host=host, port=port, channels=list(channels)
        )
        self._slowlog = slowlog if slowlog is not None else SlowLogWidget(
            host=host, port=port, poll_interval=poll_interval
        )
        self.max_lines = max_lines
        self.pubsub_lines: Deque[str] = collections.deque(maxlen=max_lines)
        self.slowlog_lines: Deque[str] = collections.deque(maxlen=max_lines)
        self.running = False
        self.last_error: Optional[str] = None

    # -- widget access -----------------------------------------------------
    @property
    def pubsub(self):
        return self._pubsub

    @property
    def slowlog(self):
        return self._slowlog

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        """Start both widget threads (idempotent)."""
        self._pubsub.start()
        self._slowlog.start()
        self.running = True

    def stop(self) -> None:
        """Stop both widget threads (idempotent; safe before any start)."""
        try:
            self._pubsub.stop()
        finally:
            self._slowlog.stop()
            self.running = False

    # -- live refresh --------------------------------------------------------
    def refresh(self) -> Tuple[List[str], List[str]]:
        """Drain both widget queues once.

        Returns ``(new_pubsub_lines, new_slowlog_lines)`` exactly as the M7
        contract formats them, and appends the same lines to the bounded
        buffers the UI renders from.
        """
        new_pub: List[str] = []
        new_slow: List[str] = []
        try:
            new_pub = list(self._pubsub.get_formatted_messages())
        except Exception as exc:  # widget errors never reach the UI
            self.last_error = f"pubsub: {exc}"
        try:
            new_slow = list(self._slowlog.get_formatted_entries())
        except Exception as exc:
            self.last_error = f"slowlog: {exc}"
        self.pubsub_lines.extend(new_pub)
        self.slowlog_lines.extend(new_slow)
        return new_pub, new_slow

    # -- shared controls ------------------------------------------------------
    def set_slowlog_filter(
        self, *, min_duration: Optional[int] = None, command_contains: Optional[str] = None
    ) -> None:
        """Forward filter criteria to the slow-log widget."""
        self._slowlog.set_filter(
            min_duration=min_duration, command_contains=command_contains
        )

    def subscribe(self, *channels: str) -> None:
        self._pubsub.subscribe(*channels)

    def unsubscribe(self, *channels: str) -> None:
        self._pubsub.unsubscribe(*channels)

    def rebuild(
        self, *, host: str, port: int, channels: Sequence[str]
    ) -> None:
        """Re-create the default widgets against a (possibly new) server.

        Used by the dashboard UI when the connection fields change while
        stopped. Injected test doubles are replaced by fresh real widgets
        here, so callers must re-inject if they rely on doubles.
        """
        self.stop()
        self._pubsub = PubSubWidget(host=host, port=port, channels=list(channels))
        self._slowlog = SlowLogWidget(host=host, port=port)


class ServerDashboard:
    """Tk server dashboard wiring the M7 widgets into one window.

    Parameters
    ----------
    master:
        A ``tk.Tk`` root or ``tk.Frame`` to build inside; a private root is
        created (and destroyed with the window) when omitted.
    controller:
        Optional pre-configured :class:`DashboardController` (dependency
        injection for tests). When omitted, one is built from the entry
        fields' defaults and rebuilt by :meth:`_on_start_stop` if the user
        edits host/port/channels while stopped.
    refresh_ms:
        Milliseconds between ``after()`` refresh ticks while running.
    """

    def __init__(self, master=None, controller=None, refresh_ms: int = DEFAULT_REFRESH_MS):
        if not TK_AVAILABLE:  # pragma: no cover - only on Tk-less interpreters
            raise RuntimeError(
                "ServerDashboard requires tkinter, which is unavailable in this "
                "interpreter (install python3-tk). The headless DashboardController "
                "remains usable."
            )
        self.controller = controller if controller is not None else DashboardController()
        self.refresh_ms = refresh_ms
        self._owns_root = master is None
        self.root = tk.Tk() if master is None else master
        self._after_id: Optional[str] = None

        self._host_var = tk.StringVar(value=str(self.controller.pubsub.host))
        port = getattr(self.controller.pubsub, "port", DEFAULT_PORT)
        self._port_var = tk.StringVar(value=str(port))
        channels = sorted(getattr(self.controller.pubsub, "_channels", set()))
        self._channels_var = tk.StringVar(value=",".join(channels) or "alerts")
        self._min_duration_var = tk.StringVar(value="")
        self._contains_var = tk.StringVar(value="")

        self._build_ui()
        if self._owns_root and hasattr(self.root, "protocol"):
            self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._set_status()

    # -- UI construction -------------------------------------------------------
    def _build_ui(self) -> None:
        bar = tk.Frame(self.root)
        bar.pack(fill="x", padx=6, pady=(6, 0))

        def labelled(parent, text, var, width):
            tk.Label(parent, text=text).pack(side="left")
            return tk.Entry(parent, textvariable=var, width=width)

        labelled(bar, "host:", self._host_var, 12).pack(side="left", padx=(2, 6))
        labelled(bar, "port:", self._port_var, 6).pack(side="left", padx=(0, 6))
        labelled(bar, "channels:", self._channels_var, 18).pack(side="left", padx=(0, 6))
        self.toggle_button = tk.Button(
            bar, text="Start", command=self._on_start_stop, width=7
        )
        self.toggle_button.pack(side="left", padx=(0, 12))

        tk.Label(bar, text="min duration (ms):").pack(side="left")
        tk.Entry(bar, textvariable=self._min_duration_var, width=6).pack(
            side="left", padx=(2, 6)
        )
        tk.Label(bar, text="command contains:").pack(side="left")
        tk.Entry(bar, textvariable=self._contains_var, width=10).pack(
            side="left", padx=(2, 6)
        )
        tk.Button(bar, text="Apply filters", command=self._apply_filters).pack(side="left")

        # Neither ``add(weight=...)`` (not an option) nor ttk's
        # ``paneconfigure`` exists portably across Tk 8.6/9 (Tk 9 removed
        # ``paneconfigure`` and widget ``-weights`` entirely).  A classic
        # ``tk.PanedWindow`` stretches both children equally by default.
        self.panes = tk.PanedWindow(self.root, orient="vertical", sashrelief="raised")
        self.panes.pack(fill="both", expand=True, padx=6, pady=6)
        self.pubsub_pane, self.pubsub_text = self._make_pane("Pub/Sub messages")
        self.slowlog_pane, self.slowlog_text = self._make_pane("Slow log (filtered)")

        self.status_label = tk.Label(self.root, anchor="w", relief="sunken")
        self.status_label.pack(fill="x", side="bottom")

    def _make_pane(self, title: str):
        frame = ttk.Labelframe(self.panes, text=title)
        # ScrolledText copies its wrapper frame's geometry methods, so packing
        # the text widget packs its internal (text + scrollbar) frame.
        text = ScrolledText(frame, height=12, wrap="none", state="disabled")
        text.pack(fill="both", expand=True)
        self.panes.add(frame)
        return frame, text

    # -- status ------------------------------------------------------------------
    def _set_status(self, error: Optional[str] = None) -> None:
        state = _STATUS_RUNNING if self.controller.running else _STATUS_STOPPED
        counts = f"{len(self.controller.pubsub_lines)} pub/sub, {len(self.controller.slowlog_lines)} slow-log"
        text = f"{state} - {counts}"
        if error:
            text = f"{text} - {error}"
        self.status_label.configure(text=text)

    # -- behaviour -----------------------------------------------------------------
    def _on_start_stop(self) -> None:
        """Toggle monitoring for both widgets at once."""
        if self.controller.running:
            self._unschedule()
            self.controller.stop()
            self.tick_once()  # drain anything still queued
            self.toggle_button.configure(text="Start")
            self._set_status()
            return

        host = self._host_var.get().strip() or DEFAULT_HOST
        channels = [c.strip() for c in self._channels_var.get().split(",") if c.strip()]
        try:
            port = int(self._port_var.get())
        except ValueError:
            self._set_status(f"invalid port {self._port_var.get()!r}")
            return
        # Apply connection edits to the default (owned) widgets before start.
        if getattr(self.controller.pubsub, "host", None) != host or getattr(
            self.controller.pubsub, "port", None
        ) != port:
            self.controller.rebuild(host=host, port=port, channels=channels)
        elif channels:
            self.controller.subscribe(*channels)
        self.controller.start()
        self.toggle_button.configure(text="Stop")
        self._schedule()
        self._set_status()

    def _apply_filters(self) -> None:
        """Push the filter entry fields to the slow-log widget."""
        raw = self._min_duration_var.get().strip()
        min_duration: Optional[int] = None
        if raw:
            try:
                min_duration = int(raw)
            except ValueError:
                self._set_status(f"invalid min duration {raw!r}")
                return
        contains = self._contains_var.get().strip() or None
        self.controller.set_slowlog_filter(
            min_duration=min_duration, command_contains=contains
        )
        self._set_status()

    def tick_once(self) -> Tuple[List[str], List[str]]:
        """One live-update pass: drain the widgets and paint both panes."""
        new_pub, new_slow = self.controller.refresh()
        self._append_lines(self.pubsub_text, new_pub)
        self._append_lines(self.slowlog_text, new_slow)
        self._set_status(self.controller.last_error)
        return new_pub, new_slow

    def _append_lines(self, text_widget, lines: Sequence[str]) -> None:
        if not lines:
            return
        text_widget.configure(state="normal")
        for line in lines:
            text_widget.insert("end", line + "\n")
        # Trim the live tail to controller.max_lines rows.
        current_rows = int(text_widget.index("end-1c").split(".")[0]) - 1
        overflow = current_rows - self.controller.max_lines
        if overflow > 0:
            text_widget.delete("1.0", f"{overflow + 1}.0")
        text_widget.configure(state="disabled")
        text_widget.see("end")

    # -- refresh scheduling ----------------------------------------------------------
    def _schedule(self) -> None:
        self._after_id = self.root.after(self.refresh_ms, self._tick)

    def _unschedule(self) -> None:
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None

    def _tick(self) -> None:
        self._after_id = None
        if not self.controller.running:
            return
        self.tick_once()
        self._schedule()

    def on_close(self) -> None:
        """Window close hook: stop widget threads, cancel ticks, destroy."""
        self._unschedule()
        self.controller.stop()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                for pane in (self.pubsub_pane, self.slowlog_pane):
                    pane.destroy()
        except Exception:  # pragma: no cover - already-destroyed widgets
            pass


def main() -> int:
    """Entry point: open the dashboard window and run the Tk mainloop."""
    if not TK_AVAILABLE:  # pragma: no cover - only on Tk-less interpreters
        raise RuntimeError(
            "tkinter is unavailable in this interpreter; install python3-tk "
            "to run the Redis Explorer dashboard."
        )
    app = ServerDashboard()
    app.root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover - manual launch only
    raise SystemExit(main())
