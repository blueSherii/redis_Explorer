"""Tests for the M4 command console widget (MANIFEST §5 M4, card t_60dd634f).

Coverage follows the card's acceptance criteria:

* Pygments highlighting of typed Redis commands (spans, tags, degrade-safe),
* completion candidate offering/insertion via the ``CompletionProvider``
  contract (common prefix, cycling, no-provider = no popup),
* structured result rendering (echo / reply / array lines / error / footer
  chunk kinds) through the single ``render_result`` path,
* the *no backend wired* contract: ``submit`` returns a failure result and
  nothing crashes when no collaborators are attached.

Everything except the :class:`CommandConsoleWidget` display tests runs fully
headless (no Tkinter needed). Display tests reuse the session-wide
``tk_root`` fixture from :mod:`src.tests.test_theme` (skipped when no display
exists) and never call ``mainloop()``.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner.completion import CompletionCandidate  # noqa: E402
from src.command_runner.results import CommandResult, CommandStatus  # noqa: E402
from src.command_runner.ui import console as console_mod  # noqa: E402
from src.command_runner.ui.console import (  # noqa: E402
    KIND_ARRAY,
    KIND_ECHO,
    KIND_ERROR,
    KIND_FOOTER,
    KIND_OUTPUT,
    ConsoleSession,
    HistoryRecall,
    InlineCompleter,
    RedisHighlighter,
    TK_AVAILABLE,
    default_tag_styles,
    format_result,
    tag_for_token,
)
from src.command_runner.widget import CommandRunnerUI  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes for the backend contracts (consumed, never implemented here)
# ---------------------------------------------------------------------------

class StubExecutor:
    """Minimal CommandExecutor double; records calls, returns canned results."""

    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.calls: list[str] = []

    def is_available(self) -> bool:
        return self.available

    def execute(self, command: str) -> CommandResult:
        self.calls.append(command)
        if command.upper() == "BAD":
            return CommandResult.failure(command, "ERR syntax error", duration_ms=2.0)
        return CommandResult.success(command, "PONG", reply="PONG", duration_ms=1.5)


class ExplodingExecutor:
    def is_available(self) -> bool:
        return True

    def execute(self, command: str) -> CommandResult:  # noqa: ARG002
        raise RuntimeError("boom")


class InMemoryHistory:
    """In-memory HistoryStore double (persistence is backend business)."""

    def __init__(self, commands=()) -> None:
        self._commands = list(commands)

    def commands(self):
        return tuple(self._commands)

    def append(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        if self._commands and self._commands[-1] == command:
            return
        self._commands.append(command)

    def save(self) -> None:  # pragma: no cover - not exercised here
        pass

    def clear(self) -> None:
        self._commands.clear()


class FlakyHistory(InMemoryHistory):
    def commands(self):  # noqa: D102 - misbehave on purpose
        raise OSError("disk gone")


class StaticProvider:
    """CompletionProvider double over a fixed command table."""

    def __init__(self, texts=()):
        self.texts = list(texts)
        self.requested: list[tuple[str, int]] = []

    def candidates(self, prefix: str, *, limit: int = 25):
        self.requested.append((prefix, limit))
        want = prefix.lower()
        return tuple(
            CompletionCandidate(text=t, kind="command")
            for t in self.texts
            if t.lower().startswith(want)
        )[:limit]


COMMANDS = ("GET ", "SET ", "MGET ", "MSET ", "CONFIG GET", "CONFIG SET")


# ---------------------------------------------------------------------------
# RedisHighlighter / lexer
# ---------------------------------------------------------------------------

class TestHighlighter:
    def test_command_verb_is_keyword_span(self):
        spans = RedisHighlighter().spans("get key")
        assert spans[0].start == 0 and spans[0].tag == "keyword"
        assert sum(s.end - s.start for s in spans if s.tag == "keyword") == len("get")

    def test_quoted_argument_is_string_span(self):
        text = 'SET key "hello world"'
        spans = RedisHighlighter().spans(text)
        strings = [(s.start, s.end) for s in spans if s.tag == "string"]
        assert strings == [(text.index('"'), len(text))]

    def test_numbers_and_floats_numbered(self):
        spans = RedisHighlighter().spans("SET k 42")
        numbers = [s for s in spans if s.tag == "number"]
        assert len(numbers) == 1
        text = "SET k 42"
        assert text[numbers[0].start : numbers[0].end] == "42"

    def test_all_caps_subcommand_span(self):
        spans = RedisHighlighter().spans("CONFIG GET maxmemory")
        sub = [s for s in spans if s.tag == "subcommand"]
        assert len(sub) == 1

    def test_spans_cover_and_tile_the_line(self):
        text = 'HSET user:name "joe" age 41'
        spans = RedisHighlighter().spans(text)
        pos = 0
        for span in spans:  # contiguous tiling, no gaps/overlaps
            assert span.start == pos
            pos = span.end
        assert pos == len(text)

    def test_empty_line_yields_no_spans(self):
        assert RedisHighlighter().spans("") == ()

    def test_junk_start_is_error_tag(self):
        spans = RedisHighlighter().spans("123abc")
        assert any(s.tag == "error" for s in spans)

    def test_unterminated_quote_does_not_raise(self):
        # Graceful degradation: something is still rendered, no exception.
        spans = RedisHighlighter().spans('SET key "unclosed')
        assert sum((s.end - s.start) for s in spans) == len('SET key "unclosed')


class TestTagForToken:
    def test_walks_parent_chain(self):
        from pygments.token import String

        assert tag_for_token(String.Double) == "string"
        assert tag_for_token(String) == "string"

    def test_whitespace_untagged(self):
        from pygments.token import Text

        assert tag_for_token(Text.Whitespace) == ""


# ---------------------------------------------------------------------------
# HistoryRecall
# ---------------------------------------------------------------------------

class TestHistoryRecall:
    def test_no_store_is_silent_noop(self):
        recall = HistoryRecall(None)
        assert recall.previous("typing") is None
        assert recall.next("typing") is None
        assert not recall.active

    def test_previous_walks_newest_first(self):
        recall = HistoryRecall(InMemoryHistory(["PING", "GET a", "SET b 1"]))
        assert recall.previous("") == "SET b 1"
        assert recall.previous("SET b 1") == "GET a"
        assert recall.previous("GET a") == "PING"

    def test_clamps_at_oldest_without_wrapping(self):
        recall = HistoryRecall(InMemoryHistory(["A", "B"]))
        recall.previous("")
        recall.previous("B")
        assert recall.previous("A") == "A"  # stays at oldest

    def test_draft_restored_past_newest(self):
        recall = HistoryRecall(InMemoryHistory(["A", "B"]))
        draft = "half-typed"
        assert recall.previous(draft) == "B"
        assert recall.previous("B") == "A"
        assert recall.next("A") == "B"  # back down
        assert recall.next("B") == draft  # past newest -> back to the draft
        assert not recall.active

    def test_next_without_previous_is_noop(self):
        recall = HistoryRecall(InMemoryHistory(["A"]))
        assert recall.next("x") is None

    def test_flaky_store_never_raises(self):
        recall = HistoryRecall(FlakyHistory())
        assert recall.previous("x") is None
        assert recall.next("x") is None


# ---------------------------------------------------------------------------
# InlineCompleter
# ---------------------------------------------------------------------------

class TestInlineCompleter:
    def test_no_provider_returns_line_untouched(self):
        completer = InlineCompleter(None)
        outcome = completer.complete("SET k", 5)
        assert outcome.text == "SET k" and outcome.cursor == 5
        assert outcome.candidates == ()

    def test_no_candidates_yields_no_popup(self):
        completer = InlineCompleter(StaticProvider(COMMANDS))
        outcome = completer.complete("Zzz", 3)
        assert outcome.text == "Zzz"
        assert outcome.candidates == ()

    def test_single_match_inserts_with_trailing_space(self):
        completer = InlineCompleter(StaticProvider(("GET ", "SET ")))
        outcome = completer.complete("ge", 2)
        assert outcome.text == "GET "
        assert outcome.cursor == len(outcome.text)
        assert outcome.selected is not None and outcome.selected.text == "GET "

    def test_case_insensitive_match_preserves_candidate_case(self):
        completer = InlineCompleter(StaticProvider(COMMANDS))
        outcome = completer.complete("gEt", 3)
        assert outcome.text == "GET "

    def test_common_prefix_then_cycling(self):
        provider = StaticProvider(("MGET ", "MSET "))
        completer = InlineCompleter(provider)
        first = completer.complete("M", 1)
        assert first.text == "MGET "  # shared prefix adds nothing -> insert first
        second = completer.complete(first.text, first.cursor)
        assert second.text == "MSET "
        third = completer.complete(second.text, second.cursor)
        assert third.text == "MGET "  # wraps around

    def test_common_prefix_extension_before_cycling(self):
        provider = StaticProvider(("CONFIG GET", "CONFIG SET"))
        completer = InlineCompleter(provider)
        first = completer.complete("con", 3)
        assert first.text.startswith("CONFIG ")  # common prefix inserted
        second = completer.complete(first.text, first.cursor)
        assert second.text == "CONFIG GET"
        third = completer.complete(second.text, second.cursor)
        assert third.text == "CONFIG SET"

    def test_edit_between_tabs_restarts_cycle(self):
        provider = StaticProvider(("MGET ", "MSET "))
        completer = InlineCompleter(provider)
        one = completer.complete("M", 1)
        two = completer.complete(one.text, one.cursor)  # cycles once
        # User replaces the line entirely: Tab must re-request, not keep cycling.
        three = completer.complete("XYZ", 3)
        assert three.text == "XYZ" and three.candidates == ()
        assert provider.requested[-1][0] == "XYZ"

    def test_completion_respects_suffix_after_cursor(self):
        provider = StaticProvider(("GET ", "GETDEL "))
        completer = InlineCompleter(provider)
        outcome = completer.complete("GET key", 3)
        assert outcome.text.startswith("GET ")
        assert outcome.text.endswith("key")

    def test_provider_exception_degrades_to_no_popup(self):
        class Boom:
            def candidates(self, prefix, *, limit=25):  # noqa: ARG002
                raise RuntimeError("provider down")

        completer = InlineCompleter(Boom())
        outcome = completer.complete("SET", 3)
        assert outcome.text == "SET" and outcome.candidates == ()

    def test_raw_token_is_passed_as_prefix(self):
        provider = StaticProvider(COMMANDS)
        completer = InlineCompleter(provider)
        completer.complete('SET g', 5)
        assert provider.requested[-1][0] == "g"


# ---------------------------------------------------------------------------
# format_result — structured output chunks
# ---------------------------------------------------------------------------

class TestFormatResult:
    def test_success_chunks(self):
        result = CommandResult.success("PING", "PONG", duration_ms=1.5)
        kinds = [c.kind for c in format_result(result)]
        assert kinds == [KIND_ECHO, KIND_OUTPUT, KIND_FOOTER]

    def test_echo_replays_command(self):
        (echo, *_) = format_result(CommandResult.success("PING", "PONG"))
        assert echo.text == "redis> PING"

    def test_error_distinct_from_output(self):
        result = CommandResult.failure("BAD", "ERR syntax error", output="partial")
        kinds = [c.kind for c in format_result(result)]
        assert KIND_ERROR in kinds and KIND_OUTPUT in kinds
        # Partial stdout renders *above* the error (results.py contract).
        assert kinds.index(KIND_OUTPUT) < kinds.index(KIND_ERROR)

    def test_array_lines_styled_distinctly(self):
        output = "1) one\n2) two\n   1) nested"
        chunks = format_result(CommandResult.success("KEYS *", output))
        body = [c for c in chunks if c.kind in (KIND_OUTPUT, KIND_ARRAY)]
        assert all(c.kind == KIND_ARRAY for c in body)

    def test_mixed_output_splits_per_line(self):
        output = "count\n1) a"
        kinds = [
            c.kind
            for c in format_result(CommandResult.success("X", output))
            if c.kind in (KIND_OUTPUT, KIND_ARRAY)
        ]
        assert kinds == [KIND_OUTPUT, KIND_ARRAY]

    def test_empty_success_shows_placeholder(self):
        chunks = format_result(CommandResult.success("ECHO", ""))
        assert any(c.text == "(empty reply)" for c in chunks)

    def test_footer_formats_duration(self):
        (footer,) = [
            c
            for c in format_result(CommandResult.success("PING", "PONG", duration_ms=12.5))
            if c.kind == KIND_FOOTER
        ]
        assert footer.text == "12.5 ms"

    def test_failure_footer_marks_failure(self):
        (footer,) = [
            c
            for c in format_result(CommandResult.failure("X", "err", duration_ms=3))
            if c.kind == KIND_FOOTER
        ]
        assert footer.text == "failed after 3 ms"

    def test_no_footer_when_duration_unmeasured(self):
        kinds = [c.kind for c in format_result(CommandResult.success("PING", "PONG"))]
        assert KIND_FOOTER not in kinds


# ---------------------------------------------------------------------------
# ConsoleSession — the CommandRunnerUI surface, headless
# ---------------------------------------------------------------------------

class TestConsoleSession:
    def test_conforms_to_command_runner_ui_protocol(self):
        assert isinstance(ConsoleSession(), CommandRunnerUI)

    def test_submit_without_backend_returns_failure_and_renders(self):
        session = ConsoleSession()
        result = session.submit("PING")
        assert result.status is CommandStatus.ERROR
        assert "no backend" in (result.error or "").lower()
        transcript = session.transcript_text()
        assert "redis> PING" in transcript and "No backend" in transcript

    def test_submit_with_stub_executor_round_trips_result(self):
        executor = StubExecutor()
        session = ConsoleSession(executor=executor)
        result = session.submit("PING")
        assert result.ok and result.output == "PONG"
        assert executor.calls == ["PING"]
        # The exact rendered result is the returned one (same transcript).
        assert "PONG" in session.transcript_text()

    def test_exploding_executor_does_not_kill_the_widget(self):
        session = ConsoleSession(executor=ExplodingExecutor())
        result = session.submit("PING")
        assert not result.ok and "boom" in (result.error or "")
        assert session.history_store is None  # widget still usable afterwards

    def test_render_result_is_single_paint_path(self):
        session = ConsoleSession()
        before = len(session.transcript)
        session.render_result(CommandResult.success("PING", "PONG"))
        assert len(session.transcript) - before >= 2

    def test_on_render_observer_receives_batches(self):
        seen: list[tuple[CommandResult, tuple]] = []
        session = ConsoleSession(on_render=lambda r, c: seen.append((r, c)))
        result = session.submit("PING")
        assert len(seen) == 1 and seen[0][0] is result

    def test_transcript_capped_dropping_oldest(self):
        session = ConsoleSession(transcript_limit=4)
        for i in range(5):
            session.submit(f"PING {i}")  # each failure renders echo+error = 2 chunks
        assert len(session.transcript) == 4
        assert "PING 4" in session.transcript_text()
        assert "PING 0" not in session.transcript_text()

    def test_attach_hooks_re_callable_and_clearable(self):
        session = ConsoleSession()
        executor = StubExecutor()
        session.attach_executor(executor)
        assert session.submit("PING").ok
        session.attach_executor(None)  # disconnect at runtime
        assert not session.submit("PING").ok

    def test_history_recall_through_attached_store(self):
        store = InMemoryHistory(["PING", "GET a"])
        session = ConsoleSession(history_store=store)
        assert session.history_previous("") == "GET a"
        assert session.history_previous("GET a") == "PING"

    def test_no_backend_submit_still_resets_recall_navigation(self):
        store = InMemoryHistory(["A", "B"])
        session = ConsoleSession(history_store=store)
        assert session.history_previous("") == "B"
        session.submit("X")  # resets: next ↑ starts fresh from newest again
        assert session.history_previous("") == "B"

    def test_completion_wiring_and_removal(self):
        provider = StaticProvider(("GET ", "SET "))
        session = ConsoleSession(completion_provider=provider)
        assert session.complete("g", 1).text == "GET "
        session.attach_completion_provider(None)
        outcome = session.complete("g", 1)
        assert outcome.text == "g" and outcome.candidates == ()

    def test_highlight_spans_available_without_tk(self):
        spans = ConsoleSession().highlight_spans("SET k v")
        assert spans and spans[0].tag == "keyword"

    def test_clear_output_forgets_transcript_only(self):
        store = InMemoryHistory(["PING"])
        session = ConsoleSession(history_store=store)
        session.submit("PING")
        session.clear_output()
        assert session.transcript == ()
        assert session.history_previous("") == "PING"

    def test_widget_default_styles_cover_all_chunk_kinds(self):
        for palette in (default_tag_styles(dark=False), default_tag_styles(dark=True)):
            for kind in (KIND_ECHO, KIND_OUTPUT, KIND_ARRAY, KIND_ERROR, KIND_FOOTER):
                assert kind in palette


# ---------------------------------------------------------------------------
# Tk widget view — display required (shared session tk_root fixture)
# ---------------------------------------------------------------------------

def _require_display(tk_root):
    if not TK_AVAILABLE:
        pytest.skip("tkinter unavailable on this interpreter")
    if tk_root is None:
        pytest.skip("no display available")


class TestCommandConsoleWidget:
    @pytest.fixture()
    def widget(self, tk_root):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        host.pack()
        widget = console_mod.CommandConsoleWidget(host)
        yield widget
        host.destroy()
        # Tk auto-destroys children with the frame; nothing else pending.

    def test_constructs_and_conforms_to_protocol(self, widget):
        assert isinstance(widget, CommandRunnerUI)
        assert widget.input.winfo_exists() and widget.output.winfo_exists()

    def test_output_pane_is_read_only_after_render(self, widget):
        widget.submit("PING")  # no backend: failure result, must not crash
        text = widget.output.get("1.0", "end-1c")
        assert "redis> PING" in text and "No backend" in text
        assert str(widget.output.cget("state")) == "disabled"

    def test_error_line_carries_error_tag(self, widget):
        widget.submit("PING")
        lines = widget.output.get("1.0", "end-1c").split("\n")
        error_line = next(i for i, t in enumerate(lines, start=1) if "No backend" in t)
        assert "error" in widget.output.tag_names(f"{error_line}.0")

    def test_executor_results_render_with_reply_styling(self, widget):
        widget.attach_executor(StubExecutor())
        result = widget.submit("PING")
        assert result.ok
        lines = widget.output.get("1.0", "end-1c").split("\n")
        reply_line_no = next(i for i, t in enumerate(lines, start=1) if t == "PONG")
        assert "output" in widget.output.tag_names(f"{reply_line_no}.0")

    def test_return_key_submits_and_clears_input(self, widget):
        widget.attach_executor(StubExecutor())
        widget.input.insert("1.0", "  PING  ")
        assert widget._on_submit(event=None) == "break"
        assert widget.input.get("1.0", "end-1c") == ""
        assert "PONG" in widget.output.get("1.0", "end-1c")

    def test_input_highlighting_applied_as_tags(self, widget):
        widget.input.insert("1.0", 'SET key "v" 5')
        widget._refresh_input_highlighting()
        ranges = {str(i) for i in widget.input.tag_ranges("keyword")}
        assert {"1.0", "1.3"} <= ranges
        assert "1.12" in {str(i) for i in widget.input.tag_ranges("number")}

    def test_tab_completion_updates_input_and_shows_popup(self, widget):
        widget.attach_completion_provider(StaticProvider(("GET ", "SET ")))
        widget.input.insert("1.0", "ge")
        widget.input.mark_set("insert", "end")
        assert widget._on_tab(event=None) == "break"
        assert widget.input.get("1.0", "end-1c") == "GET "
        assert widget._popup is not None
        widget._dismiss_popup()
        assert widget._popup is None

    def test_tab_without_provider_leaves_input_unchanged(self, widget):
        widget.input.insert("1.0", "nothinghere")
        widget.input.mark_set("insert", "end")
        widget._on_tab(event=None)
        assert widget.input.get("1.0", "end-1c") == "nothinghere"
        assert widget._popup is None

    def test_history_recall_key_navigation(self, widget):
        widget.attach_history_store(InMemoryHistory(["PING", "GET a"]))
        widget.input.insert("1.0", "draft")
        widget._on_history_previous(event=None)
        assert widget.input.get("1.0", "end-1c") == "GET a"
        widget._on_history_previous(event=None)
        assert widget.input.get("1.0", "end-1c") == "PING"
        widget._on_history_next(event=None)
        widget._on_history_next(event=None)  # past newest -> draft restored
        assert widget.input.get("1.0", "end-1c") == "draft"

    def test_history_navigation_without_store_is_noop(self, widget):
        widget.input.insert("1.0", "typing")
        widget._on_history_previous(event=None)
        assert widget.input.get("1.0", "end-1c") == "typing"
