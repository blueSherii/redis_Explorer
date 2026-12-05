"""Auto-completion contract for the console (MANIFEST §5 M4).

The console widget (t_60dd634f) asks a :class:`CompletionProvider` for
candidates on Tab/Ctrl-Space; provider implementations (Redis COMMAND DOCS
table, static command list, history-derived suggestions) are backend-side
concerns wired in by the app shell. Neither Tkinter nor redis-py is needed
to import this module.

Latency is part of the contract: ``candidates()`` runs synchronously on the
UI thread's keystroke path — implementations must answer from memory (load
the command table beforehand) and never block on the network here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

#: Default maximum number of candidates a provider returns per request.
DEFAULT_COMPLETION_LIMIT = 25


@dataclass(frozen=True, slots=True)
class CompletionCandidate:
    """One completion suggestion.

    * ``text`` — what actually gets inserted at the cursor (e.g. ``"MSET "``;
      include trailing space/placeholder when that is the right insertion).
    * ``display`` — label shown in the popup; defaults to ``text`` when
      ``None``.
    * ``info`` — one-line tooltip for the detail pane: arity, usage, or a
      history-frequency hint. ``None`` renders no tooltip.
    * ``kind`` — provenance tag so widgets can group/style entries. The
      baseline vocabulary is ``"command"``, ``"key"``, and ``"history"``;
      providers may add their own tags but must keep these three stable.
    """

    text: str
    display: str | None = None
    info: str | None = None
    kind: str = "command"


@runtime_checkable
class CompletionProvider(Protocol):
    """Supplies ranked completion candidates for the console input line.

    Implementations MUST:

    * match case-insensitively on ``prefix`` (the current token under the
      cursor; ``""`` means "show the top of the list");
    * return at most ``limit`` candidates, best match first, deduplicated
      by :attr:`CompletionCandidate.text`;
    * never raise — an unknown prefix or internal hiccup yields an empty
      tuple (the widget treats empty as "no popup", not as an error);
    * be fast: pure in-memory lookups on the keystroke path.

    Multi-token context (completing a key name after ``GET ``) is resolved
    by the widget passing the *current token* as ``prefix``; providers do
    not parse the whole line. If richer context is ever needed, extend the
    protocol in a new card rather than overloading ``prefix``.
    """

    def candidates(
        self, prefix: str, *, limit: int = DEFAULT_COMPLETION_LIMIT
    ) -> tuple[CompletionCandidate, ...]:
        """Ranked candidates for *prefix*; empty tuple when none apply."""
        ...


__all__ = ["CompletionCandidate", "CompletionProvider", "DEFAULT_COMPLETION_LIMIT"]
