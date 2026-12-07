"""Command runner UI behaviour tests (card t_18a6c651).

User-journey coverage of the M4 console through the public integration
API (:func:`src.command_runner.integration.build_command_console`) — the
single surface the app shell uses to get a working console.

The card's acceptance criteria, verified here end-to-end:

* a user can **type a Redis command** and **see formatted output**
  (echo / reply / footer chunks in order, tagged for styling),
* **history persists across sessions** (multiple build/close cycles
  sharing one JSON file: restore at startup, ↑ recall, dedup across
  session boundaries, autosave durability without a shutdown flush).

Plus the UI-behaviour areas the card names:

* auto-completion through the wired console (insert → common prefix →
  cycling, empty prefix, runtime provider swap, broken provider),
* Pygments highlighting invocation (lexer spans through the session,
  custom lexer injection, dark palette coverage),
* structured result rendering edge cases (empty command → no echo,
  multi-line errors, transcript cap via widget kwargs, ``on_render``
  observer, ``(empty reply)`` placeholder),
* error handling for invalid commands and disconnected Redis rendered
  as in-transcript error lines (never a dialog, never a raise).

Everything except :class:`TestTkWidgetUserJourney` runs headless (no
Tkinter, no live Redis — a dict-backed fake client reached through
``execute_command``); the Tk journey reuses the session-wide ``tk_root``
fixture and skips cleanly when no display exists.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import time

import pytest
from pygments.lexer import RegexLexer
from pygments.token import Number

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner.completion import CompletionCandidate  # noqa: E402
from src.command_runner.history import HISTORY_FILE_VERSION  # noqa: E402
from src.command_runner.integration import build_command_console  # noqa: E402
from src.command_runner.results import CommandResult  # noqa: E402
from src.command_runner.ui.console import (  # noqa: E402
    KIND_ARRAY,
    KIND_ECHO,
    KIND_ERROR,
    KIND_FOOTER,
    KIND_OUTPUT,
    TK_AVAILABLE,
    RedisHighlighter,
    default_tag_styles,
    format_result,
)


# ---------------------------------------------------------------------------
# Fakes: a minimal redis-py-shaped client + collaborators
# ---------------------------------------------------------------------------


class ResponseError(Exception):
    """Named like redis.exceptions.ResponseError so _error_text sees it."""


class FakeClient:
    """Dict-backed redis double reached through execute_command()."""

    def __init__(self, raises: Exception | None = None) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.values: dict[str, object] = {
            "greeting": b"hello world",
            "missing": None,
        }
        self.raises = raises

    def execute_command(self, verb: str, *args):
        self.calls.append((verb, args))
        if self.raises is not None:
            raise self.raises
        if verb == "PING":
            return b"PONG"
        if verb == "SET":
            value = args[1]
            self.values[args[0]] = value.encode() if isinstance(value, str) else value
            return b"OK"
        if verb == "GET":
            return self.values.get(args[0])
        if verb == "HGETALL":
            return {"name": "sherif", "role": "admin"}
        if verb == "DBSIZE":
            return 3
        if verb == "DEL":
            return 1
        return None


class ScriptedProvider:
    """CompletionProvider over a fixed command list (contract-honouring)."""

    def __init__(self, commands: tuple[str, ...], *, raises: bool = False) -> None:
        self.commands = commands
        self.raises = raises
        self.prefixes: list[str] = []

    def candidates(self, prefix: str, *, limit: int = 25):
        self.prefixes.append(prefix)
        if self.raises:
            raise RuntimeError("provider exploded")
        up = prefix.upper()
        out = tuple(
            CompletionCandidate(text=name, kind="command")
            for name in self.commands
            if name.upper().startswith(up)
        )
        return out[:limit]


class StubExecutor:
    """CommandExecutor double returning an empty successful reply."""

    def is_available(self) -> bool:
        return True

    def execute(self, command: str) -> CommandResult:
        return CommandResult.success(command.strip())


class AllNumbersLexer(RegexLexer):
    """Proves RedisHighlighter uses the *injected* lexer, not the default.

    The default lexer would tag a bare word like ``abc`` as a Keyword
    (verb); this lexer tags every non-whitespace run as a number.
    """

    name = "AllNumbers"
    tokens = {"root": [(r"\S+", Number.Integer)]}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def chunk_kinds(setup) -> list[str]:
    return [chunk.kind for chunk in setup.console.transcript]


def chunk_texts(setup, kind: str) -> list[str]:
    return [chunk.text for chunk in setup.console.transcript if chunk.kind == kind]


def _require_display(tk_root):
    if not TK_AVAILABLE:
        pytest.skip("tkinter unavailable on this interpreter")
    if tk_root is None:
        pytest.skip("no display available")


# ---------------------------------------------------------------------------
# Acceptance criterion 1: type a command -> see formatted output
# ---------------------------------------------------------------------------


class TestTypedCommandJourney:
    def make(self, tmp_path):
        return build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json"
        )

    def test_ping_renders_echo_reply_footer_in_order(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit("PING")
        assert result.ok
        # Exactly the contract shape: echo -> reply body -> timing footer.
        assert chunk_kinds(setup) == [KIND_ECHO, KIND_OUTPUT, KIND_FOOTER]
        assert chunk_texts(setup, KIND_ECHO) == ["redis> PING"]
        assert chunk_texts(setup, KIND_OUTPUT) == ["PONG"]
        # Success footer: bare duration, never the "failed after" variant.
        footer = chunk_texts(setup, KIND_FOOTER)[0]
        assert footer.endswith(" ms") and not footer.startswith("failed")

    def test_lowercase_verb_dispatches_uppercase(self, tmp_path):
        client = FakeClient()
        setup = build_command_console(lambda: client, history=None)
        result = setup.submit("ping")
        assert result.ok
        assert client.calls[-1] == ("PING", ())
        assert chunk_texts(setup, KIND_OUTPUT) == ["PONG"]

    def test_quoted_value_is_one_argument(self, tmp_path):
        client = FakeClient()
        setup = build_command_console(lambda: client, history=None)
        result = setup.submit('SET greeting "hello world"')
        assert result.ok
        assert client.calls[-1] == ("SET", ("greeting", "hello world"))
        assert chunk_texts(setup, KIND_OUTPUT) == ["OK"]

    def test_missing_key_renders_nil(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit("GET missing")
        assert result.ok
        assert chunk_texts(setup, KIND_OUTPUT) == ["(nil)"]

    def test_hash_reply_renders_numbered_field_value_chunks(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit("HGETALL user:1")
        assert result.ok
        kinds = chunk_kinds(setup)
        assert kinds[0] == KIND_ECHO
        assert kinds[1:5] == [KIND_ARRAY] * 4  # RESP2 map: flat pairs
        assert kinds[-1] == KIND_FOOTER
        assert chunk_texts(setup, KIND_ARRAY) == [
            '1) "name"',
            '2) "sherif"',
            '3) "role"',
            '4) "admin"',
        ]

    def test_transcript_text_exposes_formatted_output(self, tmp_path):
        setup = self.make(tmp_path)
        setup.submit("PING")
        text = setup.console.transcript_text()
        assert "redis> PING" in text
        assert "PONG" in text


# ---------------------------------------------------------------------------
# Acceptance criterion 2: history persists across simulated sessions
# ---------------------------------------------------------------------------


class TestHistoryAcrossSimulatedSessions:
    def test_three_session_journey_with_recall(self, tmp_path):
        path = tmp_path / "h.json"
        # Session 1: type two commands, shut down cleanly.
        first = build_command_console(lambda: FakeClient(), history_path=path)
        first.submit("SET a 1")
        first.submit("GET a")
        assert first.close() is None

        # Session 2: last session's commands are recallable before typing.
        second = build_command_console(lambda: FakeClient(), history_path=path)
        assert second.console.history_previous("") == "GET a"
        assert second.console.history_previous("GET a") == "SET a 1"
        second.submit("DEL a")
        assert second.close() is None

        # Session 3: the full list survived; ↑ walks to the oldest and
        # clamps there (no wrap-around).
        third = build_command_console(lambda: FakeClient(), history_path=path)
        assert third.history_store.commands() == ("SET a 1", "GET a", "DEL a")
        assert third.console.history_previous("") == "DEL a"
        assert third.console.history_previous("DEL a") == "GET a"
        assert third.console.history_previous("GET a") == "SET a 1"
        assert third.console.history_previous("SET a 1") == "SET a 1"
        assert third.close() is None

    def test_recall_after_restart_starts_at_newest(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text(
            json.dumps({"version": 1, "commands": ["PING", "DBSIZE"]}),
            encoding="utf-8",
        )
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        assert setup.console.history_previous("") == "DBSIZE"
        assert setup.close() is None

    def test_consecutive_duplicate_across_session_boundary_stored_once(self, tmp_path):
        path = tmp_path / "h.json"
        first = build_command_console(lambda: FakeClient(), history_path=path)
        first.submit("PING")
        assert first.close() is None

        second = build_command_console(lambda: FakeClient(), history_path=path)
        second.submit("PING")  # identical to the newest entry of last session
        assert second.history_store.commands() == ("PING",)
        assert second.close() is None
        assert json.loads(path.read_text(encoding="utf-8"))["commands"] == ["PING"]

    def test_autosave_persists_without_close(self, tmp_path):
        path = tmp_path / "h.json"
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        try:
            setup.submit("PING")
            # The debounced autosave timer (~0.5 s) must land the write
            # even if the process never gets a clean close().
            deadline = time.monotonic() + 5.0
            while not path.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert path.exists(), "autosave never wrote the history file"
            payload = json.loads(path.read_text(encoding="utf-8"))
            assert payload["commands"] == ["PING"]
        finally:
            setup.close()

    def test_history_file_schema_is_versioned_and_ordered(self, tmp_path):
        path = tmp_path / "h.json"
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        setup.submit("SET a 1")
        setup.submit("GET a")
        assert setup.close() is None
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["version"] == HISTORY_FILE_VERSION
        assert payload["commands"] == ["SET a 1", "GET a"]  # oldest first

    def test_submit_resets_recall_navigation(self, tmp_path):
        setup = build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json"
        )
        setup.submit("PING")
        assert setup.console.history_previous("") == "PING"
        setup.submit("DBSIZE")  # submission resets ↑/↓ navigation
        assert setup.console.history_previous("") == "DBSIZE"
        assert setup.close() is None


# ---------------------------------------------------------------------------
# Auto-completion behaviour through the wired console
# ---------------------------------------------------------------------------


class TestCompletionThroughWiredConsole:
    COMMANDS = ("GET ", "GETEX ", "SET ")

    def make(self, tmp_path, **kwargs):
        provider = kwargs.pop("provider", ScriptedProvider(self.COMMANDS))
        return build_command_console(
            lambda: FakeClient(), history=None, completion_provider=provider, **kwargs
        )

    def test_first_tab_inserts_longest_common_prefix(self, tmp_path):
        setup = self.make(tmp_path)
        outcome = setup.console.complete("ge", 2)
        assert outcome.text == "GET"  # common prefix of GET/GETEX, first casing
        assert outcome.cursor == 3
        assert outcome.selected is None  # prefix stage: nothing chosen yet
        assert len(outcome.candidates) == 2

    def test_further_tabs_cycle_in_place(self, tmp_path):
        setup = self.make(tmp_path)
        first = setup.console.complete("ge", 2)
        assert first.text == "GET"
        second = setup.console.complete(first.text, first.cursor)
        assert second.text == "GET "
        assert second.selected is not None and second.selected.text == "GET "
        third = setup.console.complete(second.text, second.cursor)
        assert third.text == "GETEX "
        assert third.selected is not None and third.selected.text == "GETEX "

    def test_empty_prefix_offers_first_candidate(self, tmp_path):
        setup = self.make(tmp_path)
        outcome = setup.console.complete("", 0)
        assert outcome.text == "GET "  # no common prefix -> first candidate
        assert outcome.selected is not None and outcome.selected.text == "GET "
        assert len(outcome.candidates) == 3

    def test_no_provider_keeps_line_untouched(self, tmp_path):
        setup = build_command_console(lambda: FakeClient(), history=None)
        outcome = setup.console.complete("ge", 2)
        assert outcome.text == "ge"
        assert outcome.cursor == 2
        assert outcome.candidates == ()

    def test_provider_swap_at_runtime_takes_effect(self, tmp_path):
        setup = build_command_console(lambda: FakeClient(), history=None)
        assert setup.console.complete("ge", 2).text == "ge"  # nothing wired yet
        setup.console.attach_completion_provider(ScriptedProvider(("GET ",)))
        outcome = setup.console.complete("ge", 2)
        assert outcome.text == "GET "  # unique match inserted outright
        assert outcome.selected is not None and outcome.selected.text == "GET "

    def test_broken_provider_yields_no_popup(self, tmp_path):
        setup = self.make(tmp_path, provider=ScriptedProvider(self.COMMANDS, raises=True))
        outcome = setup.console.complete("ge", 2)
        assert outcome.text == "ge"  # line untouched, no crash, no popup
        assert outcome.candidates == ()


# ---------------------------------------------------------------------------
# Pygments highlighting invocation / output styling
# ---------------------------------------------------------------------------


class TestHighlightingInvocation:
    def make(self, tmp_path, **kwargs):
        return build_command_console(
            lambda: FakeClient(), history=None, **kwargs
        )

    def test_session_highlight_spans_tag_command_line(self, tmp_path):
        setup = self.make(tmp_path)
        line = 'SET greeting "hi" 42'
        spans = setup.console.highlight_spans(line)
        # Spans tile the line exactly (no gaps, no overlaps).
        assert "".join(line[s.start : s.end] for s in spans) == line
        pairs = [(line[s.start : s.end], s.tag) for s in spans]
        assert ("SET", "keyword") in pairs
        assert ("greeting", "argument") in pairs
        assert ('"hi"', "string") in pairs
        assert ("42", "number") in pairs

    def test_whitespace_stays_untagged(self, tmp_path):
        setup = self.make(tmp_path)
        line = "SET  k"
        spans = setup.console.highlight_spans(line)
        # The double space between SET and k is emitted as an untagged span.
        assert any(
            span.tag == "" and line[span.start : span.end] == "  " for span in spans
        )

    def test_custom_lexer_injection_is_used(self):
        # The default lexer would tag a bare word like "abc" as a Keyword
        # (verb); the injected lexer tags it as a number — proof the
        # highlighter actually uses the lexer it was given.
        highlighter = RedisHighlighter(AllNumbersLexer())
        spans = highlighter.spans("abc")
        assert [(span.tag) for span in spans] == ["number"]

    def test_build_command_console_accepts_custom_highlighter(self, tmp_path):
        setup = self.make(tmp_path, highlighter=RedisHighlighter(AllNumbersLexer()))
        spans = setup.console.highlight_spans("abc")
        assert [(span.tag) for span in spans] == ["number"]

    def test_dark_palette_covers_chunk_kinds_and_input_tags(self):
        palette = default_tag_styles(dark=True)
        for kind in (KIND_ECHO, "output", "array", "error", "footer"):
            assert kind in palette
        for tag in ("keyword", "subcommand", "string", "number", "argument", "error"):
            assert tag in palette
        for style in palette.values():
            assert style.get("foreground")


# ---------------------------------------------------------------------------
# Structured result rendering edge cases
# ---------------------------------------------------------------------------


class TestStructuredResultRendering:
    def test_empty_command_produces_no_echo_chunk(self):
        for result in (
            CommandResult.success(""),
            CommandResult.failure("", "boom"),
        ):
            kinds = [chunk.kind for chunk in format_result(result)]
            assert KIND_ECHO not in kinds

    def test_multiline_error_renders_as_single_error_chunk(self):
        result = CommandResult.failure("X", "line1\nline2", duration_ms=1.0)
        chunks = format_result(result)
        errors = [chunk for chunk in chunks if chunk.kind == KIND_ERROR]
        assert len(errors) == 1
        assert errors[0].text == "line1\nline2"  # inner newlines preserved

    def test_transcript_limit_via_build_command_console(self, tmp_path):
        setup = build_command_console(
            lambda: FakeClient(), history=None, transcript_limit=4
        )
        setup.submit("PING")  # 3 chunks
        setup.submit("DBSIZE")  # +3 -> oldest evicted down to 4
        transcript = setup.console.transcript
        assert len(transcript) == 4
        text = setup.console.transcript_text()
        assert "redis> DBSIZE" in text  # newest survived
        assert "redis> PING" not in text  # oldest evicted

    def test_on_render_observer_via_build_command_console(self, tmp_path):
        seen: list[tuple[CommandResult, tuple]] = []
        setup = build_command_console(
            lambda: FakeClient(),
            history=None,
            on_render=lambda result, chunks: seen.append((result, chunks)),
        )
        result = setup.submit("PING")
        assert len(seen) == 1
        observed_result, observed_chunks = seen[0]
        assert observed_result is result
        assert observed_chunks[0].kind == KIND_ECHO

    def test_empty_success_renders_placeholder_through_stub_executor(self, tmp_path):
        setup = build_command_console(lambda: FakeClient(), history=None)
        setup.console.attach_executor(StubExecutor())
        setup.submit("PING")
        assert "(empty reply)" in chunk_texts(setup, KIND_OUTPUT)


# ---------------------------------------------------------------------------
# Error handling: invalid commands and disconnected Redis (UI surface)
# ---------------------------------------------------------------------------


class TestErrorHandlingThroughUI:
    def make(self, tmp_path, get_client=None):
        return build_command_console(
            get_client if get_client is not None else (lambda: FakeClient()),
            history_path=tmp_path / "h.json",
        )

    def test_invalid_verb_renders_actionable_error_without_footer_or_history(
        self, tmp_path
    ):
        setup = self.make(tmp_path)
        result = setup.submit("123bad x")
        assert not result.ok
        assert result.error == (
            "Invalid command name '123bad': must start with a letter "
            "and contain only letters, digits, '_', '.', '-' or '|'."
        )
        kinds = chunk_kinds(setup)
        assert KIND_ERROR in kinds
        assert KIND_FOOTER not in kinds  # local validation is not timed
        # The typed line is still echoed, and garbage never reaches history.
        assert chunk_texts(setup, KIND_ECHO) == ["redis> 123bad x"]
        assert setup.history_store.commands() == ()

    def test_unbalanced_quote_renders_parse_error(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit('SET "unclosed')
        assert not result.ok
        assert result.error == "Could not parse command: No closing quotation."
        assert KIND_ERROR in chunk_kinds(setup)
        assert KIND_FOOTER not in chunk_kinds(setup)
        assert setup.history_store.commands() == ()

    def test_blank_and_whitespace_input_rejected(self, tmp_path):
        setup = self.make(tmp_path)
        for blank in ("", "   ", "\t"):
            result = setup.submit(blank)
            assert not result.ok
            assert result.error == (
                "Empty command — type a Redis command (e.g. PING) and press Enter."
            )
        assert KIND_FOOTER not in chunk_kinds(setup)
        assert setup.history_store.commands() == ()

    def test_non_string_submit_renders_empty_command_failure(self, tmp_path):
        setup = self.make(tmp_path)
        for bad in (None, 42, b"PING"):
            result = setup.submit(bad)
            assert not result.ok
            assert result.error == (
                "Empty command — type a Redis command (e.g. PING) and press Enter."
            )
            assert result.command == ""  # coerced to the empty line
        assert setup.history_store.commands() == ()

    def test_disconnected_renders_error_with_footer_and_records_attempt(
        self, tmp_path
    ):
        setup = self.make(tmp_path, get_client=lambda: None)
        assert setup.is_available() is False
        result = setup.submit("PING")
        assert not result.ok
        assert result.error == (
            "Not connected to Redis. Open a connection first, then retry."
        )
        kinds = chunk_kinds(setup)
        assert KIND_ERROR in kinds
        # Connection failures are timed: the footer marks them as failures.
        footer = chunk_texts(setup, KIND_FOOTER)
        assert len(footer) == 1
        assert re.match(r"^failed after \d", footer[0])
        # "Attempted commands count": the attempt reached history.
        assert setup.history_store.commands() == ("PING",)

    def test_raising_provider_surfaces_exception_class_name(self, tmp_path):
        def provider():
            raise RuntimeError("boom")

        setup = self.make(tmp_path, get_client=provider)
        result = setup.submit("PING")
        assert not result.ok
        assert result.error == "RuntimeError: boom"
        assert KIND_ERROR in chunk_kinds(setup)
        assert re.match(r"^failed after \d", chunk_texts(setup, KIND_FOOTER)[0])

    def test_server_response_error_shown_raw_and_recorded(self, tmp_path):
        client = FakeClient(
            raises=ResponseError("ERR wrong number of arguments for 'get' command")
        )
        setup = self.make(tmp_path, get_client=lambda: client)
        result = setup.submit("GET")
        assert not result.ok
        # Server complaints are shown verbatim, redis-cli style (no class prefix).
        assert result.error == "ERR wrong number of arguments for 'get' command"
        assert re.match(r"^failed after \d", chunk_texts(setup, KIND_FOOTER)[0])
        assert setup.history_store.commands() == ("GET",)


# ---------------------------------------------------------------------------
# Tk widget user journey — display required (shared session tk_root fixture)
# ---------------------------------------------------------------------------


class TestTkWidgetUserJourney:
    def test_widget_user_types_command_and_sees_formatted_output(
        self, tk_root, tmp_path
    ):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json", parent=host
        )
        try:
            widget = setup.console
            assert widget.__class__.__name__ == "CommandConsoleWidget"
            widget.input.insert("1.0", "PING")
            assert widget._on_submit(event=None) == "break"
            assert widget.input.get("1.0", "end-1c") == ""  # input cleared
            text = widget.output.get("1.0", "end-1c")
            assert "redis> PING" in text and "PONG" in text
            lines = text.split("\n")
            echo_no = next(
                i for i, t in enumerate(lines, 1) if t.startswith("redis>")
            )
            assert "echo" in widget.output.tag_names(f"{echo_no}.0")
            assert str(widget.output.cget("state")) == "disabled"
        finally:
            setup.close()
            host.destroy()

    def test_widget_error_line_is_styled_as_error(self, tk_root, tmp_path):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json", parent=host
        )
        try:
            widget = setup.console
            widget.input.insert("1.0", "123bad x")
            widget._on_submit(event=None)
            text = widget.output.get("1.0", "end-1c")
            assert "Invalid command name" in text  # in-transcript, no dialog
            lines = text.split("\n")
            err_no = next(
                i for i, t in enumerate(lines, 1) if "Invalid command name" in t
            )
            assert "error" in widget.output.tag_names(f"{err_no}.0")
        finally:
            setup.close()
            host.destroy()

    def test_widget_history_persists_across_two_widget_sessions(
        self, tk_root, tmp_path
    ):
        _require_display(tk_root)
        import tkinter as tk

        path = tmp_path / "h.json"
        host = tk.Frame(tk_root)
        first = build_command_console(
            lambda: FakeClient(), history_path=path, parent=host
        )
        assert first.console.__class__.__name__ == "CommandConsoleWidget"
        first.submit("SET a 1")
        first.submit("GET a")
        assert first.close() is None
        host.destroy()

        host2 = tk.Frame(tk_root)
        second = build_command_console(
            lambda: FakeClient(), history_path=path, parent=host2
        )
        try:
            assert second.history_store.commands() == ("SET a 1", "GET a")
            assert second.console.history_previous("") == "GET a"
            second.submit("PING")
            assert second.close() is None
            assert json.loads(path.read_text(encoding="utf-8"))["commands"] == [
                "SET a 1",
                "GET a",
                "PING",
            ]
        finally:
            second.close()
            host2.destroy()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))