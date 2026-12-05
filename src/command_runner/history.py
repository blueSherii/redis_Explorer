"""Command-history storage contract (MANIFEST §5 M4).

Backend task t_852ca43f provides a persistent implementation (JSON file on
disk); the console widget consumes only this protocol for ↑/↓ recall. The
store is *not* thread-safe by contract: callers on the UI thread serialize
access, and persistence implementations do their I/O however they like as
long as :meth:`append` stays cheap (see constraints below).

Ordering is part of the contract: :meth:`commands` returns chronological
order, oldest first. The widget walks backwards for ↑ recall — implement a
different order in a custom store and the console history inverts.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

#: Default cap on retained entries (oldest evicted first). Implementations
#: accept an override; consumers must not assume a larger cap is honoured.
DEFAULT_HISTORY_LIMIT = 200


@runtime_checkable
class HistoryStore(Protocol):
    """Ordered command history with dedup, cap, and persistence hooks.

    Implementations MUST apply these semantics inside :meth:`append`:

    * strip surrounding whitespace; ignore blank lines entirely;
    * drop a command identical to the current newest entry (consecutive
      repeats are never stored twice);
    * evict oldest entries once the cap is exceeded;
    * stay cheap — no blocking I/O on the calling (UI) thread. Persistence
      may be deferred (:meth:`save` flushes explicitly; an implementation
      may also autosave in the background).

    Loading happens at startup and must tolerate a missing/corrupt backing
    file by starting empty rather than raising into the GUI.
    """

    def commands(self) -> tuple[str, ...]:
        """All retained commands, oldest first (snapshot, safe to iterate)."""
        ...

    def append(self, command: str) -> None:
        """Record an attempted command (success or failure both count).

        Applies trim/blank-filter/dedup/cap semantics; idempotent for the
        same consecutive input.
        """
        ...

    def save(self) -> None:
        """Persist current state now. Safe to call repeatedly, including
        when nothing changed; raise only on unrecoverable I/O errors."""
        ...

    def clear(self) -> None:
        """Forget all entries (and persist the clearing if already saved)."""
        ...


__all__ = ["DEFAULT_HISTORY_LIMIT", "HistoryStore"]
