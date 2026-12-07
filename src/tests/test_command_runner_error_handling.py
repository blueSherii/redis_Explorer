"""Error-handling acceptance matrix for the command console (card t_1ef3856b).

Every condition the card names must be **caught** (no exception escapes into
the shell or Tk's mainloop), **logged** (under the ``src.command_runner.*``
loggers — the degradation contract used to be silent), and **handled** (a
clear user-facing error line in the transcript and/or a safe-default
fallback). Conditions covered:

* disconnected Redis (provider returns ``None`` or raises),
* invalid command syntax (empty line, unbalanced quote, invalid verb),
* missing Pygments styles (unknown style name),
* persistence failures (corrupt/unreadable history file, unwritable save
  path, store whose appends raise, store construction failure),
* plus the two paranoia paths: a raising executor and a destroyed Tk pane.

Level policy asserted here (documented on :class:`CommandRunner`):
``debug`` for user-caused, transcript-visible failures; ``warning`` for
environment breakage the user cannot fix by typing differently.

Everything except the Tk widget tests runs headless; the widget tests reuse
the session-wide ``tk_root`` fixture and skip cleanly when no display exists.
"""

from __future__ import annotations

import logging
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner.executor import CommandRunner  # noqa: E402
from src.command_runner.history import JsonFileHistoryStore  # noqa: E402
from src.command_runner.integration import build_command_console  # noqa: E402
from src.command_runner.ui.console import (  # noqa: E402
    KIND_ERROR,
    TK_AVAILABLE,
    ConsoleSession,
    default_tag_styles,
)
from src.command_runner.integration import resolve_tag_styles  # noqa: E402

EXECUTOR_LOGGER = "src.command_runner.executor"
HISTORY_LOGGER = "src.command_runner.history"
INTEGRATION_LOGGER = "src.command_runner.integration"
CONSOLE_LOGGER = "src.command_runner.ui.console"


# ---------------------------------------------------------------------------
# Fakes for the connection layer (duck-typed redis-py client, per contract)
# ---------------------------------------------------------------------------

class ResponseError(Exception):
    """Stands in for ``redis.exceptions.ResponseError`` (matched by name)."""


class FakeClient:
    """Minimal dict-backed redis double reached through execute_command()."""

    def execute_command(self, verb: str, *args):
        if verb == "PING":
            return b"PONG"
        if verb == "GET":
            return b"hello"
        if verb == "BOOM":
            raise ResponseError("ERR unknown command 'BOOM'")
        return None


def records(caplog, logger_name: str, level: int) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.name == logger_name and r.levelno == level
    ]


def error_texts(setup) -> list[str]:
    return [c.text for c in setup.console.transcript if c.kind == KIND_ERROR]


def _require_display(tk_root):
    if not TK_AVAILABLE:
        pytest.skip("tkinter unavailable")
    if tk_root is None:
        pytest.skip("no display available for Tk widget tests")


# ---------------------------------------------------------------------------
# 1. Disconnected Redis connections
# ---------------------------------------------------------------------------

class TestDisconnectedRedis:
    def test_none_provider_fails_actionably_logs_and_renders(self, tmp_path, caplog):
        setup = build_command_console(lambda: None, history=None)
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            result = setup.submit("PING")
        assert not result.ok
        assert result.error == (
            "Not connected to Redis. Open a connection first, then retry."
        )
        assert result.duration_ms is not None  # timed failure -> footer shown
        # UI: clear error line in the transcript, never a dialog or crash.
        assert result.error in error_texts(setup)
        # Logged (debug: expected state, already user-visible in-transcript).
        assert records(caplog, EXECUTOR_LOGGER, logging.DEBUG)

    def test_raising_provider_surfaces_message_and_logs_warning(
        self, tmp_path, caplog
    ):
        def provider():
            raise ConnectionError("connection manager is down")

        setup = build_command_console(provider, history=None)
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            result = setup.submit("PING")
        assert not result.ok
        assert result.error == "ConnectionError: connection manager is down"
        assert result.error in error_texts(setup)
        warnings = records(caplog, EXECUTOR_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert warnings[0].exc_info is not None  # diagnosable traceback kept

    def test_console_stays_usable_after_disconnected_failures(self, tmp_path):
        """No freeze, no wedge: later commands still run after failures."""
        state = {"client": None}
        setup = build_command_console(lambda: state["client"], history=None)
        assert not setup.submit("PING").ok          # disconnected
        assert not setup.submit('SET k "unclosed').ok  # invalid syntax
        state["client"] = FakeClient()              # reconnect, no re-wiring
        result = setup.submit("PING")
        assert result.ok and result.output == "PONG"

    def test_server_response_error_logs_debug_not_warning(self, caplog):
        setup = build_command_console(lambda: FakeClient(), history=None)
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            result = setup.submit("BOOM")
        assert not result.ok
        assert result.error == "ERR unknown command 'BOOM'"  # raw, redis-cli style
        # Server complaints are expected user-visible failures: debug only.
        assert not records(caplog, EXECUTOR_LOGGER, logging.WARNING)
        assert records(caplog, EXECUTOR_LOGGER, logging.DEBUG)


# ---------------------------------------------------------------------------
# 2. Invalid command syntax
# ---------------------------------------------------------------------------

class RecordingStore:
    """HistoryStore double that records appends (for never-reach-history)."""

    def __init__(self):
        self.appended: list[str] = []

    def commands(self):
        return tuple(self.appended)

    def append(self, command):
        self.appended.append(command)

    def save(self):
        pass

    def clear(self):
        self.appended.clear()


class TestInvalidCommandSyntax:
    @pytest.mark.parametrize(
        "line,expected_error",
        [
            ("", "Empty command — type a Redis command (e.g. PING) and press Enter."),
            ('SET k "unclosed', "Could not parse command: No closing quotation."),
            (
                "123bad x",
                "Invalid command name '123bad': must start with a letter and "
                "contain only letters, digits, '_', '.', '-' or '|'.",
            ),
        ],
    )
    def test_bad_lines_fail_log_and_render_without_reaching_history(
        self, line, expected_error, caplog
    ):
        store = RecordingStore()
        setup = build_command_console(lambda: FakeClient(), history=store)
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            result = setup.submit(line)
        assert not result.ok
        assert result.error == expected_error
        assert expected_error in error_texts(setup)
        assert result.duration_ms is None  # local validation is not timed
        assert store.appended == []  # garbage never reaches history
        assert records(caplog, EXECUTOR_LOGGER, logging.DEBUG)
        # Syntax errors are user typos: never escalated to warnings.
        assert not records(caplog, EXECUTOR_LOGGER, logging.WARNING)

    def test_non_string_input_is_caught(self, caplog):
        runner = CommandRunner(lambda: FakeClient())
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            result = runner.execute(42)  # type: ignore[arg-type]
        assert not result.ok
        assert result.error == "Command must be a string."
        assert records(caplog, EXECUTOR_LOGGER, logging.DEBUG)


# ---------------------------------------------------------------------------
# 3. Missing Pygments styles
# ---------------------------------------------------------------------------

class TestMissingPygmentsStyles:
    def test_unknown_style_falls_back_to_builtin_and_logs_warning(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            styles = resolve_tag_styles("no-such-style-xyz")
        assert styles == default_tag_styles(False)  # safe default, unchanged
        warnings = records(caplog, INTEGRATION_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert "no-such-style-xyz" in warnings[0].getMessage()

    def test_console_builds_and_runs_with_unknown_style(self, tmp_path, caplog):
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            setup = build_command_console(
                lambda: FakeClient(),
                history=None,
                style_name="no-such-style-xyz",
            )
        assert setup.tag_styles == default_tag_styles(False)
        assert records(caplog, INTEGRATION_LOGGER, logging.WARNING)
        assert setup.submit("PING").ok  # rendering unaffected by the fallback

    def test_known_style_still_overrides_and_logs_nothing(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            styles = resolve_tag_styles("monokai")
        assert styles != default_tag_styles(False)  # foregrounds overridden
        assert not records(caplog, INTEGRATION_LOGGER, logging.WARNING)

    def test_none_style_is_not_an_error(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            styles = resolve_tag_styles(None)
        assert styles == default_tag_styles(False)
        assert not caplog.records  # absent style name is normal, not a fault


# ---------------------------------------------------------------------------
# 4. Persistence failures
# ---------------------------------------------------------------------------

class TestPersistenceFailures:
    def test_corrupt_history_file_starts_empty_logs_and_console_works(
        self, tmp_path, caplog
    ):
        path = tmp_path / "h.json"
        path.write_text("{ this is not json", encoding="utf-8")
        with caplog.at_level(logging.DEBUG, logger=HISTORY_LOGGER):
            setup = build_command_console(lambda: FakeClient(), history_path=path)
        assert setup.persistent_history
        assert setup.history_store.commands() == ()  # safe default: empty
        warnings = records(caplog, HISTORY_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert "corrupt" in warnings[0].getMessage()
        assert setup.submit("PING").ok  # session survives the broken file

    def test_unreadable_history_file_starts_empty_and_logs(self, tmp_path, caplog):
        # A directory sitting where the history file should be: exists() is
        # True, but read_text() raises IsADirectoryError (OSError branch).
        path = tmp_path / "h.json"
        path.mkdir()
        with caplog.at_level(logging.DEBUG, logger=HISTORY_LOGGER):
            store = JsonFileHistoryStore(path)
        assert len(store) == 0
        warnings = records(caplog, HISTORY_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert "could not be read" in warnings[0].getMessage()

    def test_autosave_failure_logs_once_per_episode_not_per_command(
        self, tmp_path, caplog
    ):
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        store = JsonFileHistoryStore(
            blocker / "h.json", autosave_delay_s=0.01
        )
        # Drive the debounce callback directly: without a Tk root the timer
        # is a no-op by design (the app saves explicitly at shutdown), and
        # the dedup logic lives in the callback itself.
        with caplog.at_level(logging.DEBUG, logger=HISTORY_LOGGER):
            store.append("PING")
            store._autosave_now()  # debounce fires: save fails
            store.append("GET x")
            store._autosave_now()  # second failing save: deduped, no new record
        # (The constructor's load also warns about the unreadable path —
        # legitimate; this test is about the *autosave* dedup.) Filter on
        # the format string, not the formatted message: the tmp path embeds
        # this test's own name.
        autosave_warnings = [
            w for w in records(caplog, HISTORY_LOGGER, logging.WARNING)
            if "autosave" in w.msg
        ]
        assert len(autosave_warnings) == 1  # broken disk must not spam the log
        # In-memory state stayed intact: durability lost, session not.
        assert store.commands() == ("PING", "GET x")

    def test_close_reports_persistence_failure_without_raising(
        self, tmp_path, caplog
    ):
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        setup = build_command_console(
            lambda: FakeClient(), history_path=blocker / "h.json"
        )
        assert setup.submit("PING").ok  # execution unaffected by broken disk
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            message = setup.close()  # never raises
        assert message is not None and message.startswith(
            "Command history could not be saved:"
        )
        assert records(caplog, INTEGRATION_LOGGER, logging.WARNING)

    def test_store_construction_failure_degrades_to_no_history_and_logs(
        self, caplog
    ):
        # An int is not a path: Path(123) raises TypeError inside the store
        # constructor — the factory must catch it and keep building.
        with caplog.at_level(logging.DEBUG, logger=INTEGRATION_LOGGER):
            setup = build_command_console(
                lambda: FakeClient(), history_path=123  # type: ignore[arg-type]
            )
        assert setup.history_store is None
        assert not setup.persistent_history
        warnings = records(caplog, INTEGRATION_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert "could not be opened" in warnings[0].getMessage()
        assert setup.submit("PING").ok  # console fully functional without it
        assert setup.close() is None  # nothing to flush, no error

    def test_store_whose_append_raises_is_logged_once_and_never_blocks(
        self, caplog
    ):
        class BadAppendStore(RecordingStore):
            def append(self, command):
                raise RuntimeError("store is wedged")

        runner = CommandRunner(lambda: FakeClient(), history=BadAppendStore())
        with caplog.at_level(logging.DEBUG, logger=EXECUTOR_LOGGER):
            first = runner.execute("PING")
            second = runner.execute("GET x")
        assert first.ok and second.ok  # execution never blocked by history
        warnings = records(caplog, EXECUTOR_LOGGER, logging.WARNING)
        assert len(warnings) == 1  # one warning per failure episode
        assert "history append failed" in warnings[0].getMessage()


# ---------------------------------------------------------------------------
# 5. Paranoia paths: raising executor, destroyed Tk widgets
# ---------------------------------------------------------------------------

class ExplodingExecutor:
    """Executor that violates its own contract — the session must cope."""

    def is_available(self):
        return True

    def execute(self, command):
        raise ValueError("boom")


class TestExecutorExceptions:
    def test_raising_executor_becomes_a_rendered_error_and_warning(self, caplog):
        session = ConsoleSession(executor=ExplodingExecutor())
        with caplog.at_level(logging.DEBUG, logger=CONSOLE_LOGGER):
            result = session.submit("PING")
        assert not result.ok
        assert result.error == "Executor error: ValueError: boom"
        assert [c.text for c in session.transcript if c.kind == KIND_ERROR] == [
            "Executor error: ValueError: boom"
        ]
        warnings = records(caplog, CONSOLE_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert warnings[0].exc_info is not None

    def test_missing_executor_reports_no_backend_without_raising(self):
        session = ConsoleSession()
        result = session.submit("PING")
        assert not result.ok
        assert "No backend wired" in result.error


# ---------------------------------------------------------------------------
# 6. Tk widget: errors paint as red lines; destroyed widgets never crash
# ---------------------------------------------------------------------------

class TestTkWidgetErrorPaths:
    def test_widget_renders_disconnected_error_as_transcript_line(
        self, tk_root, tmp_path
    ):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: None, parent=host, history=None
        )
        result = setup.submit("PING")
        assert not result.ok
        pane = setup.console.output.get("1.0", "end")
        assert "Not connected to Redis" in pane  # clear message, no dialog

    def test_widget_survives_destroyed_output_pane(self, tk_root, tmp_path):
        """Tab torn down mid-render: TclError stays inside the widget."""
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: FakeClient(), parent=host, history=None
        )
        setup.console.output.destroy()  # simulate teardown racing a render
        result = setup.submit("PING")  # must not raise
        assert result.ok
        # Transcript state kept the chunks even though the paint was lost.
        assert any(c.kind == "output" for c in setup.console.transcript)

    def test_widget_submit_handler_tolerates_destroyed_input(self, tk_root):
        _require_display(tk_root)
        import tkinter as tk

        host = tk.Frame(tk_root)
        setup = build_command_console(
            lambda: FakeClient(), parent=host, history=None
        )
        setup.console.input.destroy()
        assert setup.console._on_submit(None) == "break"  # no TclError escapes


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))