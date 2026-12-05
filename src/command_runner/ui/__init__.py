"""Command-runner UI package (MANIFEST §5 M4/M8 surfaces, core-development).

Two UI surfaces live here, both following the same layering convention —
pure headless logic plus an optional Tk view behind ``TK_AVAILABLE``:

* :mod:`.export_import_ui` — M8 export/import dialogs and command wiring.
* :mod:`.console` — M4 interactive console: Pygments highlighting, Tab
  completion, ↑/↓ history recall, and structured result rendering on top of
  the ``CommandExecutor`` / ``HistoryStore`` / ``CompletionProvider`` /
  ``CommandRunnerUI`` contracts from :mod:`src.command_runner`.

Importing this package never requires a display; only constructing the Tk
widgets (or running ``mainloop()``) does.
"""

from __future__ import annotations

from .console import (
    KIND_ARRAY,
    KIND_ECHO,
    KIND_ERROR,
    KIND_FOOTER,
    KIND_OUTPUT,
    ConsoleSession,
    CompletionOutcome,
    HistoryRecall,
    HighlightSpan,
    InlineCompleter,
    RedisCommandLexer,
    RedisHighlighter,
    RenderedChunk,
    TK_AVAILABLE,
    default_tag_styles,
    format_result,
    tag_for_token,
)

__all__ = [
    "KIND_ARRAY",
    "KIND_ECHO",
    "KIND_ERROR",
    "KIND_FOOTER",
    "KIND_OUTPUT",
    "TK_AVAILABLE",
    "ConsoleSession",
    "CompletionOutcome",
    "HistoryRecall",
    "HighlightSpan",
    "InlineCompleter",
    "RedisCommandLexer",
    "RedisHighlighter",
    "RenderedChunk",
    "default_tag_styles",
    "format_result",
    "tag_for_token",
]

if TK_AVAILABLE:  # pragma: no cover - export only when the class exists
    from .console import CommandConsoleWidget

    __all__ += ["CommandConsoleWidget"]
