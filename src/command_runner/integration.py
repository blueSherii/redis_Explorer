"""Console integration: wire backend + history into the console UI (M4).

This is the glue card (t_b5449574) made importable: the single place the
application shell calls to get a *working* console — execution through
:class:`~src.command_runner.executor.CommandRunner`, durable ↑/↓ history via
:class:`~src.command_runner.history.JsonFileHistoryStore`, rendering and
recall via :class:`~src.command_runner.ui.console.ConsoleSession` (or its Tk
subclass when a parent widget is supplied).

Everything the two parent cards left open at the seam closes here:

* **One store, two consumers.** The history store is built *before* the
  console and handed to both the executor (which owns appending — exactly
  once per attempted command) and the session (which only reads it for
  ↑/↓ recall). That preserves the protocol's append-exactly-once invariant
  no matter how many views share the session.
* **Startup restore.** The store loads from disk at construction, so a
  freshly built console already recalls last session's commands before the
  first submission; :meth:`ConsoleSetup.close` flushes pending writes so
  this session's commands are there on next startup.
* **Graceful degradation everywhere.** Disconnected Redis and invalid
  command lines come back as failure results (backend contract). A missing
  Pygments style falls back to the built-in palette (:func:`resolve_tag_styles`).
  A broken history path (unwritable directory, read-only disk) still yields
  a fully working console — execution never blocks on history I/O and
  :meth:`ConsoleSetup.close` reports persistence errors instead of raising.

Importing this module pulls in neither Tkinter nor redis-py; only passing a
Tk ``parent`` reaches for the widget layer (guarded by ``TK_AVAILABLE``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .completion import CompletionProvider
from .executor import CommandRunner
from .history import DEFAULT_HISTORY_LIMIT, HistoryStore, JsonFileHistoryStore, default_history_path
from .results import CommandResult
from .ui.console import TK_AVAILABLE, ConsoleSession, default_tag_styles
from .widget import CommandRunnerUI

logger = logging.getLogger(__name__)

__all__ = [
    "ConsoleSetup",
    "build_command_console",
    "resolve_tag_styles",
]

#: Distinguishes "caller did not choose" from an explicit ``history=None``
#: (which means "no history backend", e.g. in tests or read-only kiosk mode).
_UNSET: Any = object()


# ---------------------------------------------------------------------------
# Pygments style resolution (graceful on missing styles)
# ---------------------------------------------------------------------------

#: tag key -> Pygments token type sampled from the requested style. Keys not
#: listed here keep their built-in colours; a token whose colour the style
#: does not define also falls back to the built-in palette entry.
def _style_token_map() -> dict[str, Any]:
    """Lazily map console tag keys to representative Pygments token types.

    Import of ``pygments.token`` is deferred so style *resolution* (not just
    failure) can degrade to the built-in palette on any error.
    """
    from pygments.token import Comment, Error, Generic, Keyword, Name, Number, String, Text

    return {
        "echo": Generic.Prompt,      # the ``redis> CMD`` replay line
        "output": Text,              # flat bulk replies
        "array": Name.Function,      # numbered ``1) …`` element lines
        "error": Error,              # failure text
        "footer": Comment,           # timing footer
        "keyword": Keyword,          # input: command verb
        "subcommand": Name.Function,  # input: ALL-CAPS subcommand/flag
        "string": String,            # input: quoted spans
        "number": Number,            # input: numerics
        "argument": Name.Variable,   # input: plain arguments
    }


def resolve_tag_styles(
    style_name: str | None = None, *, dark: bool = False
) -> dict[str, dict[str, str]]:
    """Per-tag colour dict for the console, from a named Pygments *style*.

    Unknown/None *style_name*, an unimportable Pygments package, or any
    failure inside style introspection yields the built-in
    :func:`~src.command_runner.ui.console.default_tag_styles` palette
    unchanged — a missing style must never stop the console from rendering.
    When the style resolves, only ``foreground`` values it actually defines
    override the defaults; fonts and unfixed keys survive.
    """
    base = default_tag_styles(dark)
    if not style_name:
        return base
    try:  # noqa: SIM105 - any import/lookup failure degrades to defaults
        from pygments.styles import get_style_by_name

        style = get_style_by_name(style_name)
    except Exception as exc:
        # StyleNotFound (pygments.util.ClassNotFound), ImportError, ...
        logger.warning(
            "Pygments style %r unavailable (%s); falling back to the "
            "built-in console palette",
            style_name,
            exc,
        )
        return base

    try:
        token_map = _style_token_map()
        for tag, token_type in token_map.items():
            colours = style.style_for_token(token_type) or {}
            colour = colours.get("color")
            if colour:
                base[tag] = {**base.get(tag, {}), "foreground": f"#{colour}"}
    except Exception as exc:
        logger.warning(
            "Pygments style %r could not be introspected (%s); falling "
            "back to the built-in console palette",
            style_name,
            exc,
        )
        return default_tag_styles(dark)
    return base


# ---------------------------------------------------------------------------
# Wired console setup
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class ConsoleSetup:
    """A fully wired console: the UI plus the collaborators built for it.

    Returned by :func:`build_command_console`. ``console`` satisfies the
    :class:`~src.command_runner.widget.CommandRunnerUI` protocol and is what
    the shell places/attaches further collaborators to; ``runner`` and
    ``history_store`` are exposed for advanced consumers (status pills,
    "clear history" menu items) that need the backend objects directly.
    """

    console: CommandRunnerUI
    runner: CommandRunner
    history_store: HistoryStore | None = None
    tag_styles: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def persistent_history(self) -> bool:
        """True when ↑/↓ recall is backed by an on-disk store."""
        return self.history_store is not None

    def is_available(self) -> bool:
        """Whether the execution backend currently has a live connection."""
        return self.runner.is_available()

    def submit(self, command_text: str) -> CommandResult:
        """Delegate one Enter-press to the console (execute/render/return)."""
        return self.console.submit(command_text)

    def close(self) -> str | None:
        """Flush history at shutdown. Never raises.

        Returns ``None`` on success (or when nothing needs flushing) and an
        actionable error string when persistence failed, so the shell can
        log or toast without try/except scaffolding. In-memory state stays
        intact either way — a broken disk costs durability, not the session.
        """
        store = self.history_store
        if store is None:
            return None
        close = getattr(store, "close", None)
        try:
            if callable(close):
                close()  # stops autosave timer + synchronous flush
            else:  # exotic store without close(): best-effort save
                store.save()
        except OSError as exc:
            logger.warning("command history could not be saved: %s", exc)
            return f"Command history could not be saved: {exc}"
        except Exception as exc:  # a foreign store's failure must not kill shutdown
            logger.warning(
                "command history could not be saved: %s: %s",
                type(exc).__name__,
                exc,
            )
            return f"Command history could not be saved: {type(exc).__name__}: {exc}"
        return None


# ---------------------------------------------------------------------------
# Factory: the app shell's single entry point
# ---------------------------------------------------------------------------

def build_command_console(
    get_client: Callable[[], Any] | None = None,
    *,
    history: HistoryStore | None = _UNSET,
    history_path: str | Path | None = None,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
    completion_provider: CompletionProvider | None = None,
    parent: Any = None,
    dark: bool = False,
    style_name: str | None = None,
    **widget_kwargs: Any,
) -> ConsoleSetup:
    """Construct a console wired end-to-end; the shell only places it.

    * ``get_client`` — the connection layer's ``() -> redis-like | None``
      provider (consulted per command, so reconnects need no re-wiring);
      ``None`` keeps a working console that reports "not connected".
    * ``history`` / ``history_path`` — supply your own
      :class:`HistoryStore`, or let the factory load a
      :class:`JsonFileHistoryStore` from *history_path* (default
      :func:`~src.command_runner.history.default_history_path`) **now**, so
      last session's commands are already recallable at startup. Pass
      ``history=None`` explicitly to run with no history backend at all. If
      opening the store fails, the console builds anyway with no history
      backend.
    * ``parent`` — a Tk master turns this into the full
      :class:`~src.command_runner.ui.console.CommandConsoleWidget` (rendered
      output pane, popup completion); omit it for the headless
      :class:`ConsoleSession` that tests and automation drive.
    * ``style_name`` — optional Pygments style name for the palette; an
      unknown name falls back to the built-in colours (see
      :func:`resolve_tag_styles`).

    Extra *widget_kwargs* pass through to the widget constructor (e.g.
    ``height=20``, or ConsoleSession knobs like ``transcript_limit``).
    """
    if history is _UNSET:
        try:
            history = JsonFileHistoryStore(
                history_path if history_path is not None else default_history_path(),
                limit=history_limit,
            )
        except Exception as exc:
            # Unwritable/odd history location: a console without durable
            # history beats no console at all. Recall degrades to no-op and
            # close() reports nothing — execution is unaffected either way.
            logger.warning(
                "command history store could not be opened (%s); "
                "continuing without persistent history",
                exc,
            )
            history = None

    runner = CommandRunner(get_client, history=history)
    tag_styles = resolve_tag_styles(style_name, dark=dark)

    shared: dict[str, Any] = {
        "executor": runner,
        "history_store": history,
        "completion_provider": completion_provider,
        **widget_kwargs,
    }
    if parent is not None and TK_AVAILABLE:
        from .ui.console import CommandConsoleWidget

        console: CommandRunnerUI = CommandConsoleWidget(
            parent, dark=dark, tag_styles=tag_styles, **shared
        )
    else:
        # No display (or none requested): headless session. A caller who
        # passed a Tk parent on a Tk-less build silently gets the headless
        # console — the shell keeps running; only painting is lost.
        console = ConsoleSession(**shared)

    return ConsoleSetup(
        console=console, runner=runner, history_store=history, tag_styles=tag_styles
    )
