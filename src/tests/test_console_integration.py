"""Tests for the M4 console integration glue (MANIFEST §5 M4, card t_b5449574).

Covers the seam between the command-execution/history backend
(t_852ca43f) and the console widget (t_60dd634f), i.e. everything
:func:`src.command_runner.integration.build_command_console` promises:

* typing a Redis command executes through the backend and renders as
  formatted, tagged output chunks (the acceptance criterion),
* history appends exactly once per attempted command into the shared
  store and is restored at application startup from disk,
* graceful degradation: disconnected Redis, invalid command lines, server
  ``-ERR`` replies, missing Pygments styles, persistence failures — none
  may raise into the shell.

Everything except the Tk widget test runs headless (no display, no
``mainloop()``); the widget test reuses the session-wide ``tk_root``
fixture and skips cleanly when no display exists.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner.completion import CompletionCandidate  # noqa: E402
from src.command_runner.integration import (  # noqa: E402
    ConsoleSetup,
    build_command_console,
    resolve_tag_styles,
)
from src.command_runner.ui.console import (  # noqa: E402
    KIND_ARRAY,
    KIND_ECHO,
    KIND_ERROR,
    KIND_FOOTER,
    KIND_OUTPUT,
    TK_AVAILABLE,
    ConsoleSession,
    default_tag_styles,
)
from src.command_runner.widget import CommandRunnerUI  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes for the connection layer (duck-typed redis-py client, per contract)
# ---------------------------------------------------------------------------

class ResponseError(Exception):
    """Stands in for ``redis.exceptions.ResponseError`` (matched by name)."""


class FakeClient:
    """Dict-backed redis double reached through execute_command()."""

    def __init__(self, raises: Exception | None = None) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.values = {"greeting": b"hello", "counter": b"7"}
        self.raises = raises

    def execute_command(self, verb: str, *args):
        self.calls.append((verb, args))
        if self.raises is not None:
            raise self.raises
        if verb == "PING":
            return b"PONG"
        if verb == "SET":
            return b"OK"
        if verb == "GET":
            return self.values.get(args[0])
        if verb == "SMEMBERS":
            return [b"alpha", b"beta"]
        if verb == "DBSIZE":
            return 3
        if verb == "DEL":
            return 1
        return None


class StubCompletionProvider:
    """Command-name provider honouring the CompletionProvider contract."""

    COMMANDS = ("GET ", "SET ", "SMEMBERS ", "DBSIZE")

    def candidates(self, prefix: str, *, limit: int = 25):
        up = prefix.upper()
        out = [
            CompletionCandidate(text=name, kind="command")
            for name in self.COMMANDS
            if name.upper().startswith(up)
        ]
        return tuple(out[:limit])


def chunk_kinds(setup: ConsoleSetup) -> set[str]:
    return {chunk.kind for chunk in setup.console.transcript}


def chunk_texts(setup: ConsoleSetup, kind: str) -> list[str]:
    return [c.text for c in setup.console.transcript if c.kind == kind]


# ---------------------------------------------------------------------------
# End-to-end: type a command -> execute -> formatted output
# ---------------------------------------------------------------------------

class TestTypedCommandEndToEnd:
    def make(self, tmp_path, client=None, **kw):
        holder = {"client": FakeClient() if client is None else client}
        setup = build_command_console(
            lambda: holder["client"], history_path=tmp_path / "h.json", **kw
        )
        return setup, holder

    def test_built_console_conforms_to_ui_protocol(self, tmp_path):
        setup, _ = self.make(tmp_path)
        assert isinstance(setup.console, CommandRunnerUI)
        assert isinstance(setup.console, ConsoleSession)

    def test_ping_executes_and_renders_formatted_output(self, tmp_path):
        setup, holder = self.make(tmp_path)
        result = setup.submit("PING")
        assert result.ok and result.output == "PONG"
        assert holder["client"].calls == [("PING", ())]
        # formatted shape: echo line, output body, timing footer
        assert chunk_texts(setup, KIND_ECHO) == ["redis> PING"]
        assert chunk_texts(setup, KIND_OUTPUT) == ["PONG"]
        assert any(t.endswith(" ms") for t in chunk_texts(setup, KIND_FOOTER))

    def test_quoted_argument_is_one_argument(self, tmp_path):
        setup, holder = self.make(tmp_path)
        setup.submit('SET greeting "hello world"')
        assert holder["client"].calls[-1] == ("SET", ("greeting", "hello world"))

    def test_array_reply_renders_numbered_array_chunks(self, tmp_path):
        setup, _ = self.make(tmp_path)
        result = setup.submit("SMEMBERS s")
        assert result.ok
        arrays = chunk_texts(setup, KIND_ARRAY)
        assert any('"alpha"' in line for line in arrays)
        assert any('"beta"' in line for line in arrays)

    def test_nil_and_integer_replies_render(self, tmp_path):
        setup, _ = self.make(tmp_path)
        setup.submit("GET missing")
        setup.submit("DBSIZE")
        outputs = chunk_texts(setup, KIND_OUTPUT)
        assert "(nil)" in outputs and "3" in outputs

    def test_history_appends_exactly_once_per_attempt(self, tmp_path):
        setup, _ = self.make(tmp_path)
        setup.submit("PING")
        setup.submit("PING")  # consecutive repeat dedups
        setup.submit("DBSIZE")
        assert setup.history_store.commands() == ("PING", "DBSIZE")

    def test_shared_store_reaches_recall_immediately(self, tmp_path):
        setup, _ = self.make(tmp_path)
        setup.submit("SET a 1")
        setup.submit("GET a")
        assert setup.console.history_previous("") == "GET a"
        assert setup.console.history_previous("GET a") == "SET a 1"

    def test_completion_provider_wired_through_session(self, tmp_path):
        setup, _ = self.make(tmp_path, completion_provider=StubCompletionProvider())
        outcome = setup.console.complete("SE", 2)
        assert outcome.text.startswith("SET ")
        assert outcome.candidates

    def test_setup_exposes_backend_handles(self, tmp_path):
        setup, holder = self.make(tmp_path)
        assert setup.runner.is_available() is True
        assert setup.persistent_history is True
        assert setup.tag_styles  # palette resolved at build time

    def test_close_flushes_and_returns_none(self, tmp_path):
        path = tmp_path / "h.json"
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        setup.submit("SET a 1")
        assert setup.close() is None
        assert json.loads(path.read_text())["commands"] == ["SET a 1"]


# ---------------------------------------------------------------------------
# Graceful degradation: disconnected Redis
# ---------------------------------------------------------------------------

class TestDisconnectedRedis:
    def test_no_client_reports_not_connected_without_raising(self, tmp_path):
        setup = build_command_console(lambda: None, history_path=tmp_path / "h.json")
        result = setup.submit("PING")
        assert not result.ok
        assert "Not connected" in result.error
        assert KIND_ERROR in chunk_kinds(setup)

    def test_no_provider_at_all_still_works(self, tmp_path):
        setup = build_command_console(history_path=tmp_path / "h.json")
        result = setup.submit("PING")
        assert not result.ok and "Not connected" in result.error

    def test_exploding_provider_surfaces_its_message(self, tmp_path):
        def bad_provider():
            raise RuntimeError("connection manager is down")

        setup = build_command_console(bad_provider, history_path=tmp_path / "h.json")
        result = setup.submit("PING")
        assert not result.ok and "connection manager is down" in result.error
        assert setup.is_available() is False

    def test_reconnect_needs_no_rewiring(self, tmp_path):
        holder = {"client": None}
        setup = build_command_console(
            lambda: holder["client"], history_path=tmp_path / "h.json"
        )
        assert not setup.submit("PING").ok
        holder["client"] = FakeClient()  # shell just swapped the provider's value
        assert setup.submit("PING").ok


# ---------------------------------------------------------------------------
# Graceful degradation: invalid commands
# ---------------------------------------------------------------------------

class TestInvalidCommands:
    def make(self, tmp_path):
        return build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json"
        )

    def test_unterminated_quote_reports_parse_error(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit('SET k "unclosed')
        assert not result.ok and "parse" in result.error.lower()

    def test_invalid_verb_is_actionable(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit("!1bad cmd")
        assert not result.ok and "Invalid command name" in result.error

    def test_blank_line_rejected(self, tmp_path):
        setup = self.make(tmp_path)
        result = setup.submit("   ")
        assert not result.ok

    def test_invalid_commands_never_reach_history(self, tmp_path):
        setup = self.make(tmp_path)
        for bad in ('SET k "oops', "!bad x", "  ", ""):
            setup.submit(bad)
        assert setup.history_store.commands() == ()

    def test_console_still_usable_after_bad_input(self, tmp_path):
        setup = self.make(tmp_path)
        setup.submit("!bad")
        assert setup.submit("PING").ok


# ---------------------------------------------------------------------------
# Server-side errors pass through raw (redis-cli style)
# ---------------------------------------------------------------------------

class TestServerErrors:
    def test_response_error_shown_raw_and_history_keeps_attempt(self, tmp_path):
        client = FakeClient(raises=ResponseError("ERR wrong number of arguments"))
        setup = build_command_console(lambda: client, history_path=tmp_path / "h.json")
        result = setup.submit("GET")
        assert not result.ok and "wrong number of arguments" in result.error
        assert chunk_texts(setup, KIND_ERROR) == ["ERR wrong number of arguments"]
        # attempted commands count, even failures
        assert setup.history_store.commands() == ("GET",)

    def test_transport_error_keeps_class_name(self, tmp_path):
        client = FakeClient(raises=ConnectionResetError("connection reset by peer"))
        setup = build_command_console(lambda: client, history_path=tmp_path / "h.json")
        result = setup.submit("PING")
        assert not result.ok
        assert result.error.startswith("ConnectionResetError")


# ---------------------------------------------------------------------------
# History restored at application startup (the persistence criterion)
# ---------------------------------------------------------------------------

class TestStartupRestore:
    def test_preexisting_file_is_recalled_before_first_submit(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text(
            json.dumps({"version": 1, "commands": ["PING", "SET a 1", "GET a"]}),
            encoding="utf-8",
        )
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        assert setup.history_store.commands() == ("PING", "SET a 1", "GET a")
        # ↑ starts from the newest entry restored at startup
        assert setup.console.history_previous("") == "GET a"

    def test_round_trip_across_console_instances(self, tmp_path):
        path = tmp_path / "h.json"
        first = build_command_console(lambda: FakeClient(), history_path=path)
        first.submit("SET a 1")
        first.submit("DEL a")
        assert first.close() is None

        second = build_command_console(lambda: FakeClient(), history_path=path)
        assert second.history_store.commands() == ("SET a 1", "DEL a")
        second.submit("PING")
        assert second.close() is None
        payload = json.loads(path.read_text())
        assert payload["commands"] == ["SET a 1", "DEL a", "PING"]

    def test_corrupt_history_file_starts_empty(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text("{not json at all", encoding="utf-8")
        setup = build_command_console(lambda: FakeClient(), history_path=path)
        assert setup.history_store.commands() == ()
        assert setup.submit("PING").ok  # console fully functional

    def test_history_limit_honoured_from_disk(self, tmp_path):
        path = tmp_path / "h.json"
        cmds = [f"CMD{i}" for i in range(10)]
        path.write_text(
            json.dumps({"version": 1, "commands": cmds}), encoding="utf-8"
        )
        setup = build_command_console(
            lambda: FakeClient(), history_path=path, history_limit=4
        )
        assert setup.history_store.commands() == ("CMD6", "CMD7", "CMD8", "CMD9")

    def test_custom_history_store_object_is_adopted(self, tmp_path):
        class MemoryStore:
            def __init__(self):
                self.items: list[str] = []

            def commands(self):
                return tuple(self.items)

            def append(self, command):
                self.items.append(command)

            def save(self):
                pass

            def clear(self):
                self.items.clear()

        store = MemoryStore()
        setup = build_command_console(lambda: FakeClient(), history=store)
        setup.submit("PING")
        assert store.items == ["PING"]
        assert setup.history_store is store


# ---------------------------------------------------------------------------
# Graceful degradation: persistence failures
# ---------------------------------------------------------------------------

class TestPersistenceFailures:
    def test_unwritable_history_path_still_yields_working_console(self, tmp_path):
        # The history path must be unwritable on the current platform
        # (t_8779627f):
        # * POSIX — a 0o500 directory cannot have files created inside it
        #   (write fails with PermissionError).
        # * Windows — chmod cannot make a directory unwritable (the read-only
        #   attribute does not gate directory writes), so the blocker is a
        #   regular file standing where the parent directory should be:
        #   creating h.json inside it fails with FileExistsError on every
        #   platform.
        blocker = tmp_path / "readonly"
        if os.name == "posix":
            blocker.mkdir()
            blocker.chmod(0o500)
        else:
            blocker.write_text("not a directory")
        history_path = blocker / "h.json"
        try:
            setup = build_command_console(
                lambda: FakeClient(), history_path=history_path
            )
            result = setup.submit("PING")
            assert result.ok  # execution never blocks on persistence
            message = setup.close()
            assert message is not None and "history" in message.lower()
        finally:
            if os.name == "posix":
                blocker.chmod(0o700)  # let tmp_path cleanup remove it

    def test_store_whose_saves_raise_never_breaks_shutdown(self, tmp_path):
        class ExplodingStore:
            def commands(self):
                return ("PING",)

            def append(self, command):
                pass

            def save(self):
                raise OSError(30, "read-only file system")

            def clear(self):
                pass

        setup = build_command_console(
            lambda: FakeClient(), history=ExplodingStore()
        )
        assert setup.submit("PING").ok
        message = setup.close()  # must not raise
        assert message is not None and "read-only file system" in message

    def test_store_close_falls_back_to_save_without_close(self):
        class NoCloseStore:
            saved = 0

            def commands(self):
                return ()

            def append(self, command):
                pass

            def save(self):
                type(self).saved += 1

            def clear(self):
                pass

        setup = build_command_console(lambda: FakeClient(), history=NoCloseStore())
        assert setup.close() is None
        assert NoCloseStore.saved == 1

    def test_foreign_store_raising_non_oserror_is_still_swallowed(self):
        class WeirdStore:
            def commands(self):
                return ()

            def append(self, command):
                pass

            def save(self):
                raise ValueError("schema drift")

            def clear(self):
                pass

        setup = build_command_console(lambda: FakeClient(), history=WeirdStore())
        message = setup.close()
        assert message is not None and "ValueError" in message

    def test_no_history_store_close_is_a_noop(self):
        setup = build_command_console(lambda: FakeClient(), history=None)
        # Explicit history=None means "no history backend" (the _UNSET
        # sentinel distinguishes it from the omitted default, which
        # auto-builds the JSON store); close() must be a silent success.
        assert setup.history_store is None
        assert setup.close() is None


# ---------------------------------------------------------------------------
# History backend selection: omitted default vs explicit None
# ---------------------------------------------------------------------------

class TestHistoryBackendSelection:
    def test_omitted_history_auto_builds_json_store(self, tmp_path):
        setup = build_command_console(
            lambda: FakeClient(), history_path=tmp_path / "h.json"
        )
        try:
            assert setup.history_store is not None
            assert setup.persistent_history is True
            setup.submit("PING")
        finally:
            setup.close()
        assert (tmp_path / "h.json").exists()

    def test_explicit_none_disables_history_backend(self, tmp_path):
        path = tmp_path / "h.json"
        setup = build_command_console(
            lambda: FakeClient(), history=None, history_path=path
        )
        try:
            assert setup.history_store is None
            assert setup.persistent_history is False
            # Execution works; the path is never even touched.
            result = setup.submit("PING")
            assert result.ok and result.output == "PONG"
            assert not path.exists()
        finally:
            setup.close()

    def test_explicit_none_survives_recall_and_render(self, tmp_path):
        setup = build_command_console(lambda: FakeClient(), history=None)
        try:
            setup.submit("PING")
            assert setup.console.history_previous("PONG") is None
            assert chunk_texts(setup, KIND_OUTPUT) == ["PONG"]
        finally:
            assert setup.close() is None


# ---------------------------------------------------------------------------
# Graceful degradation: missing Pygments styles
# ---------------------------------------------------------------------------

class TestStyleResolution:
    def test_no_style_name_returns_builtin_palette(self):
        assert resolve_tag_styles(None) == default_tag_styles()
        assert resolve_tag_styles(None, dark=True) == default_tag_styles(dark=True)

    def test_unknown_style_falls_back_without_raising(self):
        assert resolve_tag_styles("definitely-not-a-pygments-style") == (
            default_tag_styles()
        )
        assert resolve_tag_styles("", dark=True) == default_tag_styles(dark=True)

    def test_valid_style_overrides_foregrounds_only(self):
        base = default_tag_styles(dark=True)
        styled = resolve_tag_styles("monokai", dark=True)
        assert styled is not base
        assert styled != base  # monokai actually re-colours something
        for key, style in styled.items():
            assert style["foreground"].startswith("#")
            assert set(style) <= set(base[key])  # fonts etc. survive

    def test_console_builds_with_unknown_style_name(self, tmp_path):
        setup = build_command_console(
            lambda: FakeClient(),
            history_path=tmp_path / "h.json",
            style_name="no-such-style",
        )
        assert setup.tag_styles == default_tag_styles()

    def test_known_style_reaches_setup_palette(self, tmp_path):
        setup = build_command_console(
            lambda: FakeClient(),
            history_path=tmp_path / "h.json",
            dark=True,
            style_name="monokai",
        )
        assert setup.tag_styles == resolve_tag_styles("monokai", dark=True)


# ---------------------------------------------------------------------------
# Tk view variant (skipped without a display; never runs mainloop)
# ---------------------------------------------------------------------------

def _require_display(tk_root):
    if not TK_AVAILABLE:
        pytest.skip("tkinter unavailable")
    if tk_root is None:
        pytest.skip("no display available for Tk widget tests")


class TestWiredTkWidget:
    def test_widget_variant_renders_into_pane_and_recalls_history(
        self, tk_root, tmp_path
    ):
        _require_display(tk_root)
        import tkinter as tk

        path = tmp_path / "h.json"
        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: FakeClient(), history_path=path, parent=host
        )
        assert setup.console.__class__.__name__ == "CommandConsoleWidget"

        setup.submit("PING")
        output_text = setup.console.output.get("1.0", "end")
        assert "redis> PING" in output_text and "PONG" in output_text

        # recall uses the store wired at startup, after this session's append
        setup.submit("DBSIZE")
        assert setup.console.history_previous("") == "DBSIZE"

        assert setup.close() is None
        assert json.loads(path.read_text())["commands"] == ["PING", "DBSIZE"]

    def test_widget_survives_disconnected_backend(self, tk_root, tmp_path):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: None, parent=host, history_path=tmp_path / "h.json"
        )
        result = setup.submit("PING")
        assert not result.ok
        assert "Not connected" in setup.console.output.get("1.0", "end")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))
