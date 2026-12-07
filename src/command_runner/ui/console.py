"""Interactive command console widget (MANIFEST §1, §5 M4 — card t_60dd634f).

The console is the M4 surface: a text input for Redis commands with
Pygments-based syntax highlighting, Tab completion from an injected
:class:`~src.command_runner.completion.CompletionProvider`, ↑/↓ recall from
an injected :class:`~src.command_runner.history.HistoryStore`, and a
formatted output pane that styles successful replies, errors, and
array/multi-line results distinctly.

Layering (mirrors :mod:`src.command_runner.ui.export_import_ui`):

* **Pure pieces** (always importable headless — no Tkinter):
  :class:`RedisCommandLexer` / :class:`RedisHighlighter` turn one command
  line into tag spans; :class:`HistoryRecall` walks a history store
  backwards/forwards with draft preservation; :class:`InlineCompleter`
  implements common-prefix + cycling Tab completion against the provider
  protocol; :func:`format_result` turns a :class:`CommandResult` into styled
  chunks; :class:`ConsoleSession` wires all of them behind the
  :class:`~src.command_runner.widget.CommandRunnerUI` protocol.
* **The Tk view** :class:`CommandConsoleWidget` (defined only when
  ``TK_AVAILABLE``) subclasses :class:`ConsoleSession`, so submission,
  completion and rendering semantics are implemented once and tested
  headlessly; the widget only paints and binds keys.

Ownership split this card honours (backend interfaces consumed, not built):

* **Execution** goes through an attached
  :class:`~src.command_runner.executor.CommandExecutor` (implemented in card
  t_852ca43f). With nothing attached, :meth:`ConsoleSession.submit` returns a
  ``CommandResult.failure`` ("no backend wired") instead of raising — the
  console never crashes an unconnected app.
* **History appending is owned by the executor**, which receives the same
  :class:`HistoryStore`; that keeps the protocol's "one execution, one
  history append" exactly-once invariant true no matter how many views a
  session has. The widget only *reads* history for ↑/↓ recall and never
  appends.
* **Completion** asks the attached provider for candidates; empty means "no
  popup", per the provider contract (never an error).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable

from pygments.lexer import RegexLexer
from pygments.token import Error, Keyword, Name, Number, String, Text

from ..completion import (
    DEFAULT_COMPLETION_LIMIT,
    CompletionCandidate,
    CompletionProvider,
)
from ..executor import CommandExecutor
from ..history import HistoryStore
from ..results import CommandResult

logger = logging.getLogger(__name__)

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "ConsoleSession",
    "CompletionOutcome",
    "HistoryRecall",
    "HighlightSpan",
    "InlineCompleter",
    "KIND_ARRAY",
    "KIND_ECHO",
    "KIND_ERROR",
    "KIND_FOOTER",
    "KIND_OUTPUT",
    "RedisCommandLexer",
    "RedisHighlighter",
    "RenderedChunk",
    "TK_AVAILABLE",
    "default_tag_styles",
    "format_result",
    "tag_for_token",
]


# ---------------------------------------------------------------------------
# Syntax highlighting (Pygments)
# ---------------------------------------------------------------------------

class RedisCommandLexer(RegexLexer):
    """Highlight one Redis command line as the user types it.

    Approximation of the redis-cli grammar tuned for a single input line:
    the first bare word is the command verb (``Keyword``), quoted spans are
    strings (escapes included), signed integers/floats are numbers, an
    ALL-CAPS token after the verb reads as a subcommand/flag
    (``Name.Function``), and everything else on the line is a plain
    argument. Unterminated quotes degrade to plain text rather than failing.
    """

    name = "Redis"
    aliases = ["redis", "redis-cli"]
    filenames: list[str] = []

    tokens = {
        "root": [
            (r"\s+", Text),
            (r"[A-Za-z][A-Za-z0-9._|-]*", Keyword, "args"),
            (r"\S+", Error),  # line cannot start with a non-verb token
        ],
        "args": [
            (r"\s+", Text),
            (r'"(?:\\.|[^"\\])*"', String.Double),
            (r"'(?:\\.|[^'\\])*'", String.Single),
            (r"[+-]?\d+\.\d+(?:[eE][+-]?\d+)?", Number.Float),
            (r"[+-]?\d+", Number.Integer),
            (r"[A-Z][A-Z0-9._|-]*(?=\s|$)", Name.Function),
            (r"\S+", Name.Variable),
        ],
    }


#: Pygments token type -> console tag name, most specific first. Lookup walks
#: the token-type parent chain, so subclasses of e.g. ``String`` inherit.
_TAG_BY_TOKEN_TYPE: tuple[tuple[object, str], ...] = (
    (Keyword, "keyword"),
    (Name.Function, "subcommand"),
    (Number, "number"),
    (String, "string"),
    (Error, "error"),
    (Name, "argument"),
)

_TAG_BY_TOKEN: dict[object, str] = {tt: tag for tt, tag in _TAG_BY_TOKEN_TYPE}
_TAG_BY_TOKEN[Text] = ""  # whitespace/generic stays untagged


def tag_for_token(token_type) -> str:
    """Console tag name for *token_type* (walks the Pygments parent chain)."""
    tt = token_type
    while tt is not None and tt not in _TAG_BY_TOKEN:
        tt = tt.parent
    return _TAG_BY_TOKEN.get(tt, "")


@dataclass(frozen=True, slots=True)
class HighlightSpan:
    """Half-open range ``[start, end)`` of *text* that carries ``tag``.

    ``tag == ""`` means "no highlighting" — Tk consumers simply skip those
    spans when calling ``tag_add``.
    """

    start: int
    end: int
    tag: str


class RedisHighlighter:
    """Command line -> merged :class:`HighlightSpan` tuples.

    Highlighting is computed as spans (not coloured text) so the Tk widget
    can apply *its own* per-tag colours — which keeps M9 theme switching a
    view concern. Adjacent same-tag runs are merged so tag updates stay cheap
    on the keystroke path.
    """

    def __init__(self, lexer: RegexLexer | None = None) -> None:
        self._lexer = lexer if lexer is not None else RedisCommandLexer()

    def spans(self, text: str) -> tuple[HighlightSpan, ...]:
        """Tag spans covering *text*; never raises (lexer errors degrade to
        a single untagged span)."""
        try:
            raw = list(self._lexer.get_tokens_unprocessed(text))
        except Exception:  # pragma: no cover - lexer paranoia
            logger.debug("highlighting failed for input; degrading to plain text",
                         exc_info=True)
            return ()
        merged: list[HighlightSpan] = []
        for start, token_type, value in raw:
            if not value:
                continue
            tag = tag_for_token(token_type)
            end = start + len(value)
            if merged and merged[-1].tag == tag and merged[-1].end == start:
                last = merged[-1]
                merged[-1] = HighlightSpan(last.start, end, tag)
            else:
                merged.append(HighlightSpan(start, end, tag))
        return tuple(merged)


# ---------------------------------------------------------------------------
# History recall (↑/↓ with draft preservation)
# ---------------------------------------------------------------------------

class HistoryRecall:
    """Walk a :class:`HistoryStore` backwards (↑) and forwards (↓).

    ``commands()`` is chronological oldest-first per the store contract, so
    ↑ moves from the end towards the front. The line being edited when the
    *first* ↑ is pressed is saved as a draft; ↓ past the newest entry
    restores it. With no store attached (or an empty one) every navigation
    returns ``None`` — a silent no-op, never an error.
    """

    def __init__(self, store: HistoryStore | None = None) -> None:
        self._store = store
        self.reset()

    def attach(self, store: HistoryStore | None) -> None:
        """Swap the store (re-callable at runtime); resets navigation."""
        self._store = store
        self.reset()

    @property
    def store(self) -> HistoryStore | None:
        """The attached store, if any."""
        return self._store

    @property
    def active(self) -> bool:
        """True while the user is positioned somewhere inside history."""
        return self._index is not None

    def reset(self) -> None:
        """Back to "editing a fresh line" state."""
        self._index: int | None = None
        self._draft = ""

    def previous(self, current: str) -> str | None:
        """Return the entry one step older than the cursor, or ``None``.

        ``current`` is the text currently in the input; it becomes the draft
        restored when the user walks back down past the newest entry.
        """
        entries = self._entries()
        if not entries:
            return None
        if self._index is None:
            self._draft = current
            self._index = len(entries) - 1
        elif self._index > 0:
            self._index -= 1
        # already at the oldest entry: stay put (shells stop, not wrap)
        return entries[self._index]

    def next(self, current: str) -> str | None:
        """Return the entry one step newer, or the draft past the newest.

        ``None`` means "not inside history" — nothing to move.
        """
        if self._index is None:
            return None
        entries = self._entries()
        self._index += 1
        if self._index >= len(entries):
            self._index = None
            draft, self._draft = self._draft, ""
            return draft if draft else ""
        return entries[self._index]

    def _entries(self) -> tuple[str, ...]:
        if self._store is None:
            return ()
        try:
            return self._store.commands()
        except Exception:
            # A flaky store must never break the input; ↑/↓ silently no-ops.
            logger.debug("history store failed to list commands; recall "
                         "degrades to a no-op", exc_info=True)
            return ()


# ---------------------------------------------------------------------------
# Inline Tab completion (common prefix, then cycle)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CompletionOutcome:
    """Result of one Tab press on the input line.

    ``text``/``cursor`` are the new input state to apply verbatim;
    ``candidates`` is what the view should show in its popup (empty tuple =
    "no popup"); ``selected`` names the candidate that ended up inserted
    (the view can pre-highlight it in the popup).
    """

    text: str
    cursor: int
    candidates: tuple[CompletionCandidate, ...] = ()
    selected: CompletionCandidate | None = None


def _token_span(line: str, cursor: int) -> tuple[int, int]:
    """Maximal non-whitespace run containing/adjacent-left of *cursor*."""
    cursor = max(0, min(cursor, len(line)))
    start = cursor
    while start > 0 and not line[start - 1].isspace():
        start -= 1
    end = cursor
    while end < len(line) and not line[end].isspace():
        end += 1
    return start, end


def _common_prefix(candidates: tuple[CompletionCandidate, ...]) -> str:
    """Longest case-insensitive common prefix (first candidate's casing)."""
    if not candidates:
        return ""
    first = candidates[0].text
    limit = len(first)
    for cand in candidates[1:]:
        text = cand.text
        i = 0
        while i < min(limit, len(text)) and first[i].lower() == text[i].lower():
            i += 1
        limit = i
    return first[:limit]


class InlineCompleter:
    """Tab-completion state machine against the provider protocol.

    * First Tab on a token requests candidates and inserts their longest
      common prefix; if that adds nothing, the first candidate is inserted.
    * Further Tabs **cycle** through the candidates in place.
    * Any change to the line/token (or no provider attached) resets state and
      starts a fresh request; an empty candidate list means "no popup", not
      an error — the line comes back untouched.

    The *raw* token (quotes included) is passed to the provider as
    ``prefix``, per the completion contract ("providers do not parse the
    whole line").
    """

    def __init__(
        self,
        provider: CompletionProvider | None = None,
        *,
        limit: int = DEFAULT_COMPLETION_LIMIT,
    ) -> None:
        self._provider = provider
        self._limit = max(1, int(limit))
        self.reset()

    def attach(self, provider: CompletionProvider | None) -> None:
        """Swap the provider (re-callable at runtime); resets cycling."""
        self._provider = provider
        self.reset()

    def reset(self) -> None:
        """Forget any in-progress completion cycle."""
        self._cycle_candidates: tuple[CompletionCandidate, ...] = ()
        self._cycle_index: int | None = None  # None = fresh; -1 = LCP stage
        self._cycle_expected: str | None = None
        self._cycle_prefix: str | None = None
        self._cycle_suffix: str | None = None
        self._cycle_start: int = 0

    def complete(self, line: str, cursor: int) -> CompletionOutcome:
        """Apply one Tab press; returns the new line/cursor + popup data."""
        if self._provider is None:
            self.reset()
            return CompletionOutcome(line, cursor)

        cycling = self._cycling_state(line)
        if cycling is not None:
            prefix, suffix, start, index = cycling
            candidates = self._cycle_candidates
            index = (index + 1) % len(candidates)  # -1 (LCP stage) -> 0 first
        else:
            start, end = _token_span(line, cursor)
            token = line[start:end]
            prefix, suffix = line[:start], line[end:]
            candidates = self._request(token)
            if not candidates:
                return CompletionOutcome(line, cursor)
            if len(candidates) == 1:
                index = 0  # unique match: insert it outright, marked selected
            else:
                common = _common_prefix(candidates)
                if len(common) > len(token):
                    # Grow the token to the shared prefix; next Tab cycles.
                    self._remember(prefix, suffix, start, common, candidates, -1)
                    new_text = prefix + common + suffix
                    return CompletionOutcome(
                        new_text, start + len(common), candidates, None
                    )
                index = 0

        chosen = candidates[index]
        self._remember(prefix, suffix, start, chosen.text, candidates, index)
        new_text = prefix + chosen.text + suffix
        return CompletionOutcome(new_text, start + len(chosen.text), candidates, chosen)

    # -- internals ----------------------------------------------------------
    def _cycling_state(self, line: str) -> tuple[str, str, int, int] | None:
        """``(prefix, suffix, start, index)`` when *line* is exactly what our
        last insertion produced — i.e. Tab is pressed again without edits.

        Anchored on the saved prefix/expected/suffix geometry (not on token
        boundaries) so candidates with a trailing space — the common
        ``"MSET "`` shape — keep cycling while the cursor sits past it.
        """
        if (
            self._cycle_candidates
            and self._cycle_expected is not None
            and self._cycle_index is not None
            and self._cycle_prefix is not None
            and self._cycle_suffix is not None
            and line
            == self._cycle_prefix + self._cycle_expected + self._cycle_suffix
        ):
            return (
                self._cycle_prefix,
                self._cycle_suffix,
                self._cycle_start,
                self._cycle_index,
            )
        return None

    def _remember(
        self,
        prefix: str,
        suffix: str,
        start: int,
        inserted: str,
        candidates: tuple[CompletionCandidate, ...],
        index: int | None,
    ) -> None:
        self._cycle_prefix = prefix
        self._cycle_suffix = suffix
        self._cycle_start = start
        self._cycle_expected = inserted
        self._cycle_candidates = candidates
        self._cycle_index = index

    def _request(self, token: str) -> tuple[CompletionCandidate, ...]:
        try:
            candidates = tuple(
                self._provider.candidates(token, limit=self._limit)  # type: ignore[union-attr]
            )
        except Exception:
            # Provider contract says never raises; be paranoid — a broken
            # provider means "no popup", never a keystroke-path crash.
            logger.debug("completion provider failed for prefix %r; no popup",
                         token, exc_info=True)
            candidates = ()
        if not candidates:
            self.reset()
        return candidates


# ---------------------------------------------------------------------------
# Result rendering (structured output chunks)
# ---------------------------------------------------------------------------

KIND_ECHO = "echo"  # the command line replayed at the prompt
KIND_OUTPUT = "output"  # successful reply body / partial stdout
KIND_ARRAY = "array"  # numbered array/map element lines (redis-cli shape)
KIND_ERROR = "error"  # failure text, always distinct
KIND_FOOTER = "footer"  # timing footer, e.g. "12.3 ms"

#: Lines like ``1) value`` / ``   2) sub`` — the numbered shape
#: :func:`src.command_runner.executor.format_reply` produces for arrays/maps.
_ARRAY_LINE_RE = re.compile(r"\s*\d+\)")


@dataclass(frozen=True, slots=True)
class RenderedChunk:
    """One styled block of transcript text (``kind`` names the styling tag)."""

    kind: str
    text: str


def format_result(result: CommandResult) -> tuple[RenderedChunk, ...]:
    """Split *result* into styled chunks for the output pane.

    Shape (top to bottom): echo of the command, reply body (or partial
    output), the error line(s) for failures, and a timing footer when the
    producer measured one. Numbered array lines get :data:`KIND_ARRAY` so the
    view can indent/colour elements differently from flat bulk replies; every
    other line keeps :data:`KIND_OUTPUT`. Pure function — safe to unit-test
    without Tkinter, and it never touches fields outside the frozen result.
    """
    chunks: list[RenderedChunk] = []

    command = (result.command or "").strip()
    if command:
        chunks.append(RenderedChunk(KIND_ECHO, f"redis> {command}"))

    body = (result.output or "").rstrip("\n")
    if result.ok and not body.strip() and result.reply is None:
        body = "(empty reply)"
    if body.strip():
        for line in body.split("\n"):
            kind = KIND_ARRAY if _ARRAY_LINE_RE.match(line) else KIND_OUTPUT
            chunks.append(RenderedChunk(kind, line))

    if not result.ok and result.error:
        chunks.append(RenderedChunk(KIND_ERROR, result.error.rstrip("\n")))

    if result.duration_ms is not None:
        prefix = "" if result.ok else "failed after "
        chunks.append(
            RenderedChunk(KIND_FOOTER, f"{prefix}{result.duration_ms:g} ms")
        )
    return tuple(chunks)


# ---------------------------------------------------------------------------
# Session core: the CommandRunnerUI implementation (headless-testable)
# ---------------------------------------------------------------------------

class ConsoleSession:
    """Backend-agnostic console behaviour behind the M4 ``CommandRunnerUI``
    surface — attach hooks, programmatic ``submit``, single ``render_result``
    path, completion, and history recall.

    A Tk view can subclass it (see :class:`CommandConsoleWidget`) or observe
    renders through *on_render*: the callback runs after each chunk batch has
    been appended to the transcript, receiving ``(result, new_chunks)``.

    Headless contract (protocol docstring, restated for implementers):
    with **no executor attached** :meth:`submit` returns a failure result
    mentioning "no backend wired" — it never raises; completion yields an
    empty candidate list (no popup); history recall is a silent no-op. The
    transcript is capped (:data:`DEFAULT_TRANSCRIPT_CHUNK_LIMIT`, oldest
    dropped) so long-lived consoles cannot grow without bound.
    """

    DEFAULT_TRANSCRIPT_CHUNK_LIMIT = 1000

    def __init__(
        self,
        *,
        executor: CommandExecutor | None = None,
        history_store: HistoryStore | None = None,
        completion_provider: CompletionProvider | None = None,
        highlighter: RedisHighlighter | None = None,
        transcript_limit: int | None = None,
        on_render: Callable[[CommandResult, tuple[RenderedChunk, ...]], None]
        | None = None,
    ) -> None:
        self._executor = executor
        self._history = HistoryRecall(history_store)
        self._completer = InlineCompleter(completion_provider)
        self._highlighter = highlighter if highlighter is not None else RedisHighlighter()
        self._transcript_limit = (
            int(transcript_limit)
            if transcript_limit is not None
            else self.DEFAULT_TRANSCRIPT_CHUNK_LIMIT
        )
        self._on_render = on_render
        self.output_chunks: list[RenderedChunk] = []

    # -- collaborators (attach_* hooks; re-callable at runtime) --------------
    def attach_executor(self, executor: CommandExecutor | None) -> None:
        """Set (or clear with ``None``) the execution backend."""
        self._executor = executor

    def attach_history_store(self, store: HistoryStore | None) -> None:
        """Set (or clear with ``None``) the ↑/↓ recall source."""
        self._history.attach(store)

    def attach_completion_provider(self, provider: CompletionProvider | None) -> None:
        """Set (or clear with ``None``) the Tab-completion source."""
        self._completer.attach(provider)

    @property
    def executor(self) -> CommandExecutor | None:
        return self._executor

    @property
    def history_store(self) -> HistoryStore | None:
        return self._history.store

    @property
    def highlighter(self) -> RedisHighlighter:
        return self._highlighter

    # -- transcript -----------------------------------------------------------
    @property
    def transcript(self) -> tuple[RenderedChunk, ...]:
        """Everything rendered so far (oldest first, capped)."""
        return tuple(self.output_chunks)

    def transcript_text(self) -> str:
        """Flattened transcript text (chunk per line) — convenience for
        tests and copy/export consumers."""
        return "\n".join(chunk.text for chunk in self.output_chunks)

    def clear_output(self) -> None:
        """Forget the rendered transcript (does not touch history)."""
        self.output_chunks.clear()

    # -- CommandRunnerUI protocol ---------------------------------------------
    def submit(self, command_text: str) -> CommandResult:
        """Programmatic Enter: execute → render → return that result.

        Never raises for expected failures. History *appending* is owned by
        the attached executor (exactly-once per execution); this method only
        resets ↑/↓ navigation so the next recall starts from the fresh list
        that already contains the just-attempted command.
        """
        line = command_text.strip() if isinstance(command_text, str) else ""
        if self._executor is None:
            result = CommandResult.failure(
                line,
                "No backend wired: attach a CommandExecutor to run commands.",
            )
        else:
            try:
                result = self._executor.execute(line)
            except Exception as exc:  # a buggy executor must not kill the app
                logger.warning("executor raised on %r; surfacing as a "
                               "console error", line, exc_info=True)
                result = CommandResult.failure(
                    line, f"Executor error: {type(exc).__name__}: {exc}"
                )
        self._history.reset()
        self.render_result(result)
        return result

    def render_result(self, result: CommandResult) -> None:
        """The single paint path: chunk the result and append it."""
        chunks = format_result(result)
        self.output_chunks.extend(chunks)
        overflow = len(self.output_chunks) - self._transcript_limit
        if overflow > 0:
            del self.output_chunks[:overflow]
        if self._on_render is not None:
            self._on_render(result, chunks)

    # -- input-side helpers (used by the view, testable headless) --------------
    def history_previous(self, current_text: str) -> str | None:
        """One ↑ step from *current_text* (``None`` = nothing changed)."""
        return self._history.previous(current_text)

    def history_next(self, current_text: str) -> str | None:
        """One ↓ step; the draft returns once past the newest entry."""
        return self._history.next(current_text)

    def complete(self, line: str, cursor: int) -> CompletionOutcome:
        """One Tab press: new line/cursor plus popup candidates."""
        return self._completer.complete(line, cursor)

    def highlight_spans(self, text: str) -> tuple[HighlightSpan, ...]:
        """Tag spans for *text* (view applies them to its input field)."""
        return self._highlighter.spans(text)


# ---------------------------------------------------------------------------
# Tk view (only defined when tkinter is importable; constructing needs no
# display beyond what Tk itself requires — never a mainloop here)
# ---------------------------------------------------------------------------

def default_tag_styles(dark: bool = False) -> dict[str, dict[str, str]]:
    """Baseline per-chunk-kind colours for the output pane and input tags.

    M9 (theme switching) owns palette coordination; this is the sensible
    light/dark default the widget applies unless *tag_styles* overrides it
    key by key. Keys are chunk kinds plus the highlighter tags
    ``keyword`` / ``subcommand`` / ``string`` / ``number`` / ``argument`` /
    ``error``.
    """
    if dark:
        return {
            KIND_ECHO: {"foreground": "#7dd3fc"},
            KIND_OUTPUT: {"foreground": "#e2e8f0"},
            KIND_ARRAY: {"foreground": "#a5b4fc"},
            KIND_ERROR: {"foreground": "#f87171"},
            KIND_FOOTER: {"foreground": "#64748b"},
            "keyword": {"foreground": "#38bdf8"},
            "subcommand": {"foreground": "#818cf8"},
            "string": {"foreground": "#86efac"},
            "number": {"foreground": "#fbbf24"},
            "argument": {"foreground": "#e2e8f0"},
            "error": {"foreground": "#f87171"},
        }
    return {
        KIND_ECHO: {"foreground": "#0369a1", "font": ("TkFixedFont", 0, "bold")},
        KIND_OUTPUT: {"foreground": "#1e293b"},
        KIND_ARRAY: {"foreground": "#4338ca"},
        KIND_ERROR: {"foreground": "#b91c1c", "font": ("TkFixedFont", 0, "bold")},
        KIND_FOOTER: {"foreground": "#64748b", "font": ("TkFixedFont", 0, "italic")},
        "keyword": {"foreground": "#0369a1"},
        "subcommand": {"foreground": "#4338ca"},
        "string": {"foreground": "#15803d"},
        "number": {"foreground": "#b45309"},
        "argument": {"foreground": "#1e293b"},
        "error": {"foreground": "#b91c1c"},
    }


if TK_AVAILABLE:  # pragma: no cover - class body needs a real display

    class CommandConsoleWidget(ConsoleSession):
        """Tk console: highlighted input Text, output pane, Tab popup.

        Construct it with any parent window/frame::

            console = CommandConsoleWidget(root)
            console.attach_executor(executor)      # from t_852ca43f
            console.attach_history_store(history)  # optional
            console.attach_completion_provider(cp) # optional

        Submission (Return), recall (↑/↓), completion (Tab / Ctrl-Space) all
        route through the inherited headless :class:`ConsoleSession` methods,
        so behaviour stays identical under tests that drive ``submit()`` /
        ``complete()`` directly without a display. The popup is a small
        overrideredirect window with a Listbox: Enter/click inserts, Escape or
        focus-out dismisses; typing in the input also closes it.
        """

        def __init__(
            self,
            master,
            *,
            dark: bool = False,
            tag_styles: dict[str, dict] | None = None,
            height: int = 14,
            **session_kwargs,
        ) -> None:
            super().__init__(**session_kwargs)
            self._styles = {**default_tag_styles(dark), **(tag_styles or {})}
            self.frame = tk.Frame(master, borderwidth=1, relief="sunken")

            self.output = tk.Text(
                self.frame,
                height=height,
                width=80,
                state="disabled",
                wrap="none",
                background="#ffffff" if not dark else "#0f172a",
                relief="flat",
                borderwidth=0,
            )
            self.output.pack(side="top", fill="both", expand=True)

            input_frame = tk.Frame(self.frame)
            input_frame.pack(side="bottom", fill="x")
            self.prompt_label = tk.Label(input_frame, text="redis>", width=7, anchor="w")
            self.prompt_label.pack(side="left")
            self.input = tk.Text(
                input_frame,
                height=1,
                wrap="none",
                background="#f8fafc" if not dark else "#1e293b",
                relief="flat",
                borderwidth=0,
            )
            self.input.pack(side="left", fill="x", expand=True)

            for tag, style in self._styles.items():
                self.output.tag_configure(tag, **style)
                if tag not in (KIND_ECHO, KIND_OUTPUT):  # input uses lexer tags
                    self.input.tag_configure(tag, **style)

            self.input.bind("<Return>", self._on_submit)
            self.input.bind("<Up>", self._on_history_previous)
            self.input.bind("<Down>", self._on_history_next)
            self.input.bind("<Tab>", self._on_tab)
            self.input.bind("<Control-space>", self._on_tab)
            self.input.bind("<KeyRelease>", self._on_key_release)

            self._popup: tk.Toplevel | None = None
            self._popup_list: tk.Listbox | None = None
            self._popup_candidates: tuple[CompletionCandidate, ...] = ()
            self.frame.pack(fill="both", expand=True)

        # -- rendering ------------------------------------------------------
        def render_result(self, result: CommandResult) -> None:  # noqa: D102
            chunks = format_result(result)
            super().render_result(result)
            self._paint(chunks)

        def _paint(self, chunks: tuple[RenderedChunk, ...]) -> None:
            """Append already-formatted chunks (oldest first) to the pane.

            A destroyed output pane (tab torn down mid-render) costs the
            paint only — the chunks already live in the session transcript —
            and the ``TclError`` never reaches Tk's mainloop.
            """
            try:
                self.output.configure(state="normal")
                for chunk in chunks:
                    self.output.insert("end", chunk.text + "\n", (chunk.kind,))
                self.output.see("end")
                self.output.configure(state="disabled")
            except tk.TclError:
                logger.debug("console output pane destroyed before paint; "
                             "chunks kept in transcript state only",
                             exc_info=True)

        # -- input handlers ---------------------------------------------------
        def _line_and_cursor(self) -> tuple[str, int]:  # pragma: no cover
            line = self.input.get("1.0", "end-1c").replace("\n", "")
            cursor = int(self.input.index("insert").split(".")[1])
            return line, min(cursor, len(line))

        def _set_line(self, text: str, cursor: int) -> None:  # pragma: no cover
            self.input.delete("1.0", "end")
            self.input.insert("1.0", text)
            self.input.mark_set("insert", f"1.{cursor}")
            self._refresh_input_highlighting()

        def _on_submit(self, event) -> str:  # pragma: no cover - needs display
            try:
                line = self.input.get("1.0", "end-1c").strip()
                self.input.delete("1.0", "end")
                self._dismiss_popup()
                self.submit(line)
            except tk.TclError:
                # Input widget destroyed between event dispatch and handler
                # (e.g. tab teardown): drop the keystroke, keep the app alive.
                logger.debug("console input destroyed during submit",
                             exc_info=True)
            return "break"

        def _on_history_previous(self, event) -> str:  # pragma: no cover
            recalled = self.history_previous(self.input.get("1.0", "end-1c"))
            if recalled is not None:
                self._set_line(recalled, len(recalled))
            return "break"

        def _on_history_next(self, event) -> str:  # pragma: no cover
            recalled = self.history_next(self.input.get("1.0", "end-1c"))
            if recalled is not None:
                self._set_line(recalled, len(recalled))
            return "break"

        def _on_tab(self, event) -> str:  # pragma: no cover - needs display
            line, cursor = self._line_and_cursor()
            outcome = self.complete(line, cursor)
            if outcome.text != line or outcome.candidates:
                self._set_line(outcome.text, outcome.cursor)
            if outcome.candidates:
                self._show_popup(outcome.candidates, outcome.selected)
            else:
                self._dismiss_popup()
            return "break"

        def _on_key_release(self, event) -> None:  # pragma: no cover
            self._refresh_input_highlighting()
            if event.keysym not in ("Tab", "Up", "Down", "Escape"):
                self._dismiss_popup()

        # -- highlighting ------------------------------------------------------
        def _refresh_input_highlighting(self) -> None:  # pragma: no cover
            try:
                text = self.input.get("1.0", "end-1c")
            except tk.TclError:
                return  # input widget gone; nothing left to highlight
            for tag in self._styles:
                self.input.tag_remove(tag, "1.0", "end")
            for span in self.highlight_spans(text):
                if span.tag and span.tag in self._styles:
                    self.input.tag_add(
                        span.tag, f"1.{span.start}", f"1.{span.end}"
                    )

        # -- completion popup ----------------------------------------------------
        def _show_popup(
            self,
            candidates: tuple[CompletionCandidate, ...],
            selected: CompletionCandidate | None,
        ) -> None:  # pragma: no cover - needs display
            self._dismiss_popup()
            toplevel = tk.Toplevel(self.input)
            toplevel.wm_overrideredirect(True)
            try:
                toplevel.attributes("-topmost", True)
            except tk.TclError:
                pass
            anchor = self.input.bbox("insert") or (0, 0)
            x = self.input.winfo_rootx() + anchor[0]
            y = self.input.winfo_rooty() + anchor[1] + anchor[3]
            toplevel.wm_geometry(f"+{x}+{y}")

            listbox = tk.Listbox(
                toplevel,
                exportselection=False,
                height=min(len(candidates), 8),
                activestyle="dotbox",
            )
            for index, cand in enumerate(candidates):
                label = cand.display if cand.display is not None else cand.text
                if cand.info:
                    label = f"{label}    — {cand.info}"
                listbox.insert("end", label)
            if selected is not None:
                texts = [c.text for c in candidates]
                if selected.text in texts:
                    listbox.selection_set(texts.index(selected.text))

            listbox.pack(fill="both", expand=True)
            listbox.bind("<Return>", lambda _e: self._popup_accept())
            listbox.bind("<Double-1>", lambda _e: self._popup_accept())
            listbox.bind("<Escape>", lambda _e: self._dismiss_popup())
            toplevel.bind("<FocusOut>", lambda _e: self._dismiss_popup())
            listbox.focus_set()
            self._popup, self._popup_list = toplevel, listbox
            self._popup_candidates = candidates

        def _popup_accept(self) -> None:  # pragma: no cover - needs display
            if self._popup_list is None:
                return
            selection = self._popup_list.curselection()
            self._dismiss_popup()
            if not selection or selection[0] >= len(self._popup_candidates):
                return
            cand = self._popup_candidates[selection[0]]
            line, cursor = self._line_and_cursor()
            start, end = _token_span(line, cursor)
            self._set_line(
                line[:start] + cand.text + line[end:], start + len(cand.text)
            )

        def _dismiss_popup(self, *_event) -> None:  # pragma: no cover
            if self._popup is not None:
                try:
                    self._popup.destroy()
                except tk.TclError:
                    pass
            self._popup = self._popup_list = None
            self._popup_candidates = ()


if TK_AVAILABLE:  # pragma: no cover - export only when the class exists
    __all__ += ["CommandConsoleWidget"]
