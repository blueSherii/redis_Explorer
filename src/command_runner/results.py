"""Structured result shape for one executed console command (MANIFEST §5 M4).

This is the single currency between the command-runner backend (task
t_852ca43f: executor) and the console widget (task t_60dd634f: renderer).
Both sides depend only on this module — never on each other — so the console
can render Redis replies, validation failures, and timing without importing
the redis client, and the backend can run headless without Tkinter.

Design notes (contract, not implementation):

* :class:`CommandResult` is immutable; build one per execution attempt.
* ``output`` is *presentation-ready text* the widget may render as-is
  (stdout-like, already stringified/line-split by the producer).
* ``reply`` carries the raw Redis reply for consumers that want to format
  richer views (array panes, colourised bulk strings); it may be ``bytes``
  when the connection is not decoded.
* ``duration_ms`` is wall-clock timing suitable for a footer like
  ``"12.3 ms"``; ``None`` means "not measured", never zero-as-lie.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime


class CommandStatus(str, enum.Enum):
    """Outcome class of one command execution attempt.

    ``SUCCESS`` covers every reply the server accepted (including Redis
    ``-MOVED``/``-ASK`` redirects handled transparently by redis-py).
    ``ERROR`` covers *everything* the user must see as a failure: local
    validation, disconnected state, and server-side ``-ERR`` replies.
    The distinction between those error classes is encoded in
    :attr:`CommandResult.error`, not in extra enum members — renderers keep
    a single failure path.
    """

    SUCCESS = "success"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Immutable outcome of executing ``command`` in the console.

    ``command`` echoes the exact user input (trimmed by the producer is
    fine) so results survive being queued or logged out of band.
    """

    command: str
    status: CommandStatus
    output: str = ""
    reply: object | None = None
    error: str | None = None
    duration_ms: float | None = None
    timestamp: datetime | None = field(default=None, compare=False)

    @property
    def ok(self) -> bool:
        """True for :attr:`CommandStatus.SUCCESS` — the renderer's branch point."""
        return self.status is CommandStatus.SUCCESS

    # -- convenience constructors -----------------------------------------
    # Producers should use these instead of hand-assembling fields, so the
    # success/failure invariants below stay true by construction:
    #   SUCCESS => error is None; ERROR => error is non-empty.

    @classmethod
    def success(
        cls,
        command: str,
        output: str = "",
        *,
        reply: object | None = None,
        duration_ms: float | None = None,
        timestamp: datetime | None = None,
    ) -> CommandResult:
        """Build a successful result for *command*."""
        return cls(
            command=command,
            status=CommandStatus.SUCCESS,
            output=output,
            reply=reply,
            duration_ms=duration_ms,
            timestamp=timestamp,
        )

    @classmethod
    def failure(
        cls,
        command: str,
        error: str,
        *,
        output: str = "",
        duration_ms: float | None = None,
        timestamp: datetime | None = None,
    ) -> CommandResult:
        """Build a failed result; *error* is user-facing and must be non-empty.

        ``output`` may still carry partial stdout produced before the failure
        (e.g. a pipelined batch); renderers show it above the error styling.
        """
        if not error.strip():
            raise ValueError(
                "failure() needs a user-facing error message; use success() otherwise"
            )
        return cls(
            command=command,
            status=CommandStatus.ERROR,
            output=output,
            error=error,
            duration_ms=duration_ms,
            timestamp=timestamp,
        )


__all__ = ["CommandResult", "CommandStatus"]
