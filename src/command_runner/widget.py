"""Console-widget integration points (MANIFEST §5 M4).

This module defines what the application shell may rely on from *any*
command-runner console implementation — the surface task t_60dd634f builds
and task t_852ca43f wires against. Like the rest of the contract modules it
imports neither Tkinter nor redis-py: it exists so both sides can be built
and unit-tested against stubs before integration.

Integration conventions (following :mod:`src.command_runner.ui.export_import_ui`):

* A concrete widget imports ``tkinter`` lazily / guarded and must be safe to
  *construct* headlessly where possible; only ``mainloop()`` needs a display.
* The shell owns lifecycle: it constructs the widget, calls the
  ``attach_*`` hooks with backend collaborators (any of which may be
  ``None`` while disconnected), and never touches Tk internals.
* ``attach_*`` are re-callable at runtime — reconnecting Redis swaps in a
  fresh executor without rebuilding the console.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .completion import CompletionProvider
from .executor import CommandExecutor
from .history import HistoryStore
from .results import CommandResult


@runtime_checkable
class CommandRunnerUI(Protocol):
    """The command console as the application shell sees it.

    A conforming widget:

    * routes user submissions (Enter key or programmatic :meth:`submit`)
      through its attached :class:`~src.command_runner.executor.CommandExecutor`
      — one execution, one history append (attempted commands count, even
      failures), one :meth:`render_result`;
    * degrades gracefully with nothing attached: ``submit`` returns a
      :meth:`CommandResult.failure` ("no backend wired") instead of raising,
      completion shows no popup, history recall is a no-op — the widget must
      never crash an unconnected app;
    * renders results through the single :meth:`render_result` path so tests
      can drive it headlessly without synthesising key events.
    """

    def attach_executor(self, executor: CommandExecutor | None) -> None:
        """Set (or clear with ``None``) the execution backend."""
        ...

    def attach_history_store(self, store: HistoryStore | None) -> None:
        """Set (or clear with ``None``) the ↑/↓ recall source."""
        ...

    def attach_completion_provider(self, provider: CompletionProvider | None) -> None:
        """Set (or clear with ``None``) the Tab-completion source."""
        ...

    def submit(self, command_text: str) -> CommandResult:
        """Programmatic Enter: execute, record in history, render.

        Returns the exact result that was rendered — tests assert on it
        instead of scraping the output pane. Never raises for expected
        failures; see the protocol docstring for the no-backend contract.
        """
        ...

    def render_result(self, result: CommandResult) -> None:
        """Paint *result* into the output pane (success/error/array styling
        is the widget's business; this contract only fixes the entry point)."""
        ...


__all__ = ["CommandRunnerUI"]
