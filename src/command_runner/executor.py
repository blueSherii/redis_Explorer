"""Execution port: how the console reaches Redis (MANIFEST §5 M4).

The backend task (t_852ca43f) implements :class:`CommandExecutor` over the
connection layer's client abstraction; the console widget
(t_60dd634f) only ever talks to this protocol. That keeps the widget
testable with a stub executor and lets the app run headless — importing this
module pulls in neither Tkinter nor redis-py.

Wiring convention mirrors :mod:`src.command_runner.ui.export_import_ui`:
the executor is built around an ``() -> redis.Redis | None`` provider owned
by the connection layer, so reconnects are picked up without re-wiring.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .results import CommandResult


@runtime_checkable
class CommandExecutor(Protocol):
    """Executes single Redis command lines entered in the console.

    Implementations MUST:

    * never raise for expected failure modes — empty/whitespace input, a
      disconnected provider, or a server ``-ERR`` reply all come back as a
      :meth:`CommandResult.failure` with an actionable ``error`` message;
    * parse the command line into (verb, args) themselves (shlex-style
      quoting: ``SET key "hello world"`` is one argument);
    * be safe to call from the UI thread for fast commands; long-running
      callers own their threading/queueing, not this contract;
    * time execution and fill ``duration_ms`` when practical.

    Implementations MUST NOT mutate or re-run the command implicitly
    (no automatic retries) — one :meth:`execute` call is exactly one server
    round trip batch as the user typed it.
    """

    def is_available(self) -> bool:
        """Whether a live Redis connection backs execution right now.

        Used to grey out the input or show a status pill; ``False`` does not
        forbid :meth:`execute`, which will answer with a failure result.
        """
        ...

    def execute(self, command: str) -> CommandResult:
        """Run *command* (one line, as typed) and return its structured result.

        Returns within the lifetime of this call; cancellation is out of
        scope for M4. ``result.command`` echoes the input line.
        """
        ...


__all__ = ["CommandExecutor"]
