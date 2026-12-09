"""Command runner entry-point tests (src.command_runner).

Two scopes live in this module:

1. The package-level command registry (``src.command_runner.__init__``):
   registration, dispatch, menu attachment, and the connection-provider
   bridge. The dialog *flows* themselves are covered by
   ``test_export_import_ui``; the shared ``FakeHost`` is reused from there.
2. Command entry through the runner itself (task t_9b2d812a): simulated
   command entry via :meth:`CommandRunner.execute` with the formatted
   output verified against the MANIFEST §5 M4 expectations — the rendering
   table and error table of ``COMMAND_RUNNER_CONTRACT.md`` (§4/§7/§8), the
   transcript timing nuance (§5), and the history semantics (§6): addition,
   ordering, retrieval/replay, and edge cases (empty input, repeated
   commands). Everything runs headless: duck-typed fake clients stand in
   for redis-py and history stores write to ``tmp_path`` only.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src import command_runner  # noqa: E402
from src.command_runner import (  # noqa: E402
    CommandResult,
    CommandRunner,
    CommandStatus,
    JsonFileHistoryStore,
)
from src.command_runner.history import (  # noqa: E402
    HISTORY_FILE_VERSION,
    default_history_path,
)
from src.command_runner.ui import export_import_ui as ui  # noqa: E402
from src.tests.test_export_import_ui import FakeHost  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes: a minimal redis-py-shaped client (decode_responses semantics)
# ---------------------------------------------------------------------------


class FakePipeline:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.ops: list[tuple[str, object]] = []

    def set(self, key: str, value: object) -> None:
        self.ops.append((key, value))

    def execute(self) -> list[bool]:
        for key, value in self.ops:
            self.client.store[key] = value
        return [True] * len(self.ops)


class FakeClient:
    """Just enough redis.Redis for the provider bridge."""

    def __init__(self, store: dict) -> None:
        self.store = dict(store)

    def scan_iter(self, pattern: str) -> iter:
        assert pattern == "*"
        return iter(sorted(self.store))

    def get(self, key: str) -> object:
        return self.store.get(key)

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)


@pytest.fixture(autouse=True)
def _clean_registry():
    command_runner.reset_registry()
    yield
    command_runner.reset_registry()


# ---------------------------------------------------------------------------
# Registration / listing
# ---------------------------------------------------------------------------


def test_install_registers_both_commands():
    installed = command_runner.install_export_import_commands(host=FakeHost())

    assert set(installed) == {command_runner.COMMAND_EXPORT, command_runner.COMMAND_IMPORT}
    ids = [spec.id for spec in command_runner.list_commands()]
    assert ids == ["export_keys", "import_snapshot"]  # sorted, stable for menus
    titles = [spec.title for spec in command_runner.list_commands()]
    assert any("Export" in t for t in titles) and any("Import" in t for t in titles)


def test_duplicate_registration_requires_force():
    command_runner.install_export_import_commands(host=FakeHost())
    with pytest.raises(ValueError, match="already registered"):
        command_runner.install_export_import_commands(host=FakeHost())
    command_runner.install_export_import_commands(  # must not raise
        host=FakeHost(), force=True
    )


def test_dispatch_unknown_id_is_actionable():
    with pytest.raises(KeyError, match=r"Unknown command 'nope'.*<none registered>"):
        command_runner.dispatch("nope")


# ---------------------------------------------------------------------------
# Dispatch: end-to-end through the registry
# ---------------------------------------------------------------------------


def test_dispatch_export_writes_snapshot(tmp_path):
    client = FakeClient({"a": "1", "b": {"x": 2}})
    out = tmp_path / "snap.json"
    host = FakeHost(select_result=["a"], export_path=str(out))
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.ok and result.key_count == 1
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    assert snapshot["data"] == {"a": "1"}
    assert snapshot["version"] == 1


def test_dispatch_import_round_trips_through_provider(tmp_path):
    client = FakeClient({"keep": "me"})
    src_store = {"user:1": {"n": 1}, "user:2": "two"}
    snap = tmp_path / "in.json"
    from src.command_runner import export_import as backend

    backend.export_selected_keys(
        sorted(src_store), str(snap), get_value_callable=src_store.__getitem__
    )

    host = FakeHost(import_path=str(snap))
    command_runner.install_export_import_commands(lambda: client, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_IMPORT)

    assert result.ok and result.key_count == 2
    assert client.store["user:1"] == {"n": 1}
    assert client.store["user:2"] == "two"
    assert client.store["keep"] == "me"  # untouched


# ---------------------------------------------------------------------------
# Connection-provider bridge semantics
# ---------------------------------------------------------------------------


def test_disconnected_provider_reports_error_not_crash():
    host = FakeHost()
    command_runner.install_export_import_commands(lambda: None, host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)

    assert result.status == "error"
    assert host.errors and "Connect first" in host.errors[0][1]


def test_provider_is_consulted_on_every_command():
    """(Re)connections are picked up without reinstalling commands."""
    holder = {"client": FakeClient({"only_a": "1"})}
    host = FakeHost(select_result=None)
    command_runner.install_export_import_commands(lambda: holder["client"], host=host)

    command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert host.available_seen == ["only_a"]

    holder["client"] = FakeClient({"fresh_1": "x", "fresh_2": "y"})
    command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert host.available_seen == ["fresh_1", "fresh_2"]


def test_install_without_provider_yields_connect_first_flows():
    host = FakeHost()
    command_runner.install_export_import_commands(host=host)

    result = command_runner.dispatch(command_runner.COMMAND_EXPORT)
    assert result.status == "error"
    assert host.errors and "No key source" in host.errors[0][1]


# ---------------------------------------------------------------------------
# Menu attachment
# ---------------------------------------------------------------------------


class FakeMenu:
    def __init__(self) -> None:
        self.items: list[tuple[str, object]] = []

    def add_command(self, *, label, command):
        self.items.append((label, command))


def test_attach_menus_before_install_fails_actionably():
    with pytest.raises(KeyError, match="install_export_import_commands"):
        command_runner.attach_menus(FakeMenu())


def test_attach_menus_uses_spec_titles_and_dispatches_lazily(tmp_path):
    client = FakeClient({"k": "v"})
    out = tmp_path / "m.json"
    host = FakeHost(select_result=["k"], export_path=str(out))
    command_runner.install_export_import_commands(lambda: client, host=host)

    menu = FakeMenu()
    added = command_runner.attach_menus(menu)

    assert added == [
        ("export_keys", "Export Keys\u2026"),
        ("import_snapshot", "Import Snapshot\u2026"),
    ]
    assert [label for label, _ in menu.items] == [t for _, t in added]

    # Invoking the recorded menu callback runs the live flow (late binding:
    # it dispatches through the registry at click time).
    export_cb = dict(menu.items)["Export Keys\u2026"]
    export_cb()
    assert out.exists()


def test_menu_callback_surfaces_error_status_without_raising(capsys):
    host = FakeHost()  # no selection script -> cancelled? no: no source -> error
    command_runner.install_export_import_commands(host=host)
    menu = FakeMenu()
    command_runner.attach_menus(menu)

    export_cb = dict(menu.items)["Export Keys\u2026"]
    export_cb()  # must not raise into the Tk mainloop

    captured = capsys.readouterr()
    assert "[export_keys] error:" in captured.out


def test_menu_callback_stays_quiet_on_cancellation(capsys):
    client = FakeClient({"k": "v"})
    host = FakeHost(select_result=None)  # user cancelled the picker
    command_runner.install_export_import_commands(lambda: client, host=host)
    menu = FakeMenu()
    command_runner.attach_menus(menu)

    dict(menu.items)["Export Keys\u2026"]()

    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# Default host resolution (GUI toolkit availability)
# ---------------------------------------------------------------------------


def test_default_host_requires_gui_toolkit(monkeypatch):
    monkeypatch.setattr(ui, "TK_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="tkinter is unavailable"):
        command_runner.install_export_import_commands()  # no explicit host


@pytest.mark.skipif(
    not getattr(ui, "TK_AVAILABLE", False), reason="needs tkinter to reach root check"
)
def test_default_host_requires_root_window():
    with pytest.raises(ValueError, match="No dialog backend"):
        command_runner.install_export_import_commands()  # toolkit ok, no root/host


# ---------------------------------------------------------------------------
# Registry lookup + successful default-host construction (t_eb3afde7, P1-B)
# ---------------------------------------------------------------------------


def test_get_command_returns_registered_spec_or_none():
    assert command_runner.get_command("export_keys") is None  # fresh registry

    command_runner.install_export_import_commands(host=FakeHost())
    spec = command_runner.get_command("export_keys")
    assert spec is not None and spec.id == "export_keys"
    assert spec is command_runner.get_command(command_runner.COMMAND_EXPORT)
    assert command_runner.get_command("no_such_command") is None


def test_default_host_builds_tk_dialog_host_with_given_root(monkeypatch):
    seen = {}

    class Recorder:  # stands in for ui.TkDialogHost (a thin Tk adapter)
        def __init__(self, root):
            seen["root"] = root

    monkeypatch.setattr(ui, "TK_AVAILABLE", True)
    monkeypatch.setattr(ui, "TkDialogHost", Recorder)
    host = command_runner._build_default_host("SENTINEL-ROOT")
    assert isinstance(host, Recorder)
    assert seen == {"root": "SENTINEL-ROOT"}  # root window passed through


# ---------------------------------------------------------------------------
# Command entry & output (t_9b2d812a): fakes and fixtures
#
# Simulated command entry goes through CommandRunner.execute — the exact
# call the console widget makes on Enter. The fakes below stand in for
# redis-py (duck-typed execute_command) and the on-disk history file, so
# every test in the sections that follow runs headless with no real I/O.
# ---------------------------------------------------------------------------


class ResponseError(Exception):
    """Named like ``redis.exceptions.ResponseError`` so the executor's
    class-name detection treats it as a server-side complaint (shown raw,
    redis-cli style) instead of an environment failure."""


class MiniRedis:
    """Tiny in-memory Redis for the MANIFEST §7 safe example invocations."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.calls: list[tuple[str, tuple]] = []

    def execute_command(self, verb: str, *args):
        verb = verb.upper()
        self.calls.append((verb, tuple(args)))
        if verb == "PING":
            return "PONG"
        if verb == "SET":
            self.data[args[0]] = args[1]
            return "OK"
        if verb == "GET":
            return self.data.get(args[0])
        if verb == "DBSIZE":
            return len(self.data)
        raise ResponseError(f"ERR unknown command '{verb}'")


class ScriptedClient:
    """Duck-typed client returning one scripted reply/exception per call.

    Script entries are returned as-is; ``BaseException`` instances are
    raised (use :class:`ResponseError` for server-side complaints). The
    call log records ``(verb, args)`` exactly as dispatched.
    """

    def __init__(self, script: list | None = None) -> None:
        self._script = list(script) if script else []
        self.calls: list[tuple[str, tuple]] = []

    def execute_command(self, verb: str, *args):
        self.calls.append((verb, tuple(args)))
        if not self._script:
            raise AssertionError("ScriptedClient ran out of scripted replies")
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def mini_redis() -> MiniRedis:
    return MiniRedis()


@pytest.fixture
def history_store(tmp_path) -> JsonFileHistoryStore:
    """Deterministic JSON history store: no autosave timers, tmp_path only."""
    return JsonFileHistoryStore(tmp_path / "command_history.json", autosave=False)


@pytest.fixture
def make_runner():
    """Build a CommandRunner over a client provider (default: disconnected).

    The provider is a fixed closure — tests that need reconnect semantics
    construct ``CommandRunner`` with a mutable holder directly.
    """

    def _make(client=None, history=None) -> CommandRunner:
        return CommandRunner(lambda: client, history=history)

    return _make


class TestCommandEntrySmoke:
    """MANIFEST §7 safe example invocations, end-to-end through the runner."""

    def test_ping_returns_pong(self, make_runner, mini_redis):
        result = make_runner(mini_redis).execute("PING")
        assert result.ok
        assert result.output == "PONG"
        assert mini_redis.calls == [("PING", ())]

    def test_set_then_get_round_trips_quoted_argument(self, make_runner, mini_redis):
        runner = make_runner(mini_redis)
        assert runner.execute('SET demo:greeting "hello world"').output == "OK"
        assert runner.execute("GET demo:greeting").output == "hello world"
        # shlex/POSIX quoting: the quoted pair is ONE argument.
        assert mini_redis.calls[0] == ("SET", ("demo:greeting", "hello world"))

    def test_get_missing_renders_nil(self, make_runner, mini_redis):
        assert make_runner(mini_redis).execute("GET demo:missing").output == "(nil)"

    def test_dbsize_renders_bare_integer(self, make_runner, mini_redis):
        runner = make_runner(mini_redis)
        runner.execute("SET demo:k v")
        assert runner.execute("DBSIZE").output == "1"


# ---------------------------------------------------------------------------
# Formatted output: the reply-rendering table (contract §4) as seen through
# CommandResult.output — the presentation-ready text the transcript renders.
# ---------------------------------------------------------------------------


class TestFormattedOutput:
    def test_status_reply_renders_raw(self, make_runner):
        result = make_runner(ScriptedClient(["OK"])).execute("SET k v")
        assert result.ok and result.output == "OK"

    def test_bulk_string_reply_renders_raw(self, make_runner):
        result = make_runner(ScriptedClient([b"raw bulk"])).execute("GET k")
        assert result.ok and result.output == "raw bulk"

    def test_nil_reply_renders_parenthesized(self, make_runner):
        result = make_runner(ScriptedClient([None])).execute("GET missing")
        assert result.ok and result.output == "(nil)" and result.reply is None

    def test_integer_and_float_replies_render_bare(self, make_runner):
        assert make_runner(ScriptedClient([42])).execute("DBSIZE").output == "42"
        assert make_runner(ScriptedClient([2.5])).execute("HINCRBYFLOAT k f 2.5").output == "2.5"

    def test_boolean_reply_renders_as_word(self, make_runner):
        assert make_runner(ScriptedClient([True])).execute("EXPIRE k 0").output == "True"

    def test_array_reply_is_numbered_with_quoted_bulk_elements(self, make_runner):
        result = make_runner(ScriptedClient([[b"alpha", b"beta"]])).execute("MGET a b")
        assert result.output == '1) "alpha"\n2) "beta"'

    def test_nested_array_indents_three_spaces_per_level(self, make_runner):
        # The contract §4 verified LRANGE sample: a nested array inside a
        # numbered list indents three spaces per level.
        reply = [b"alpha", b"beta", [b"nested", 1]]
        result = make_runner(ScriptedClient([reply])).execute("LRANGE demo:list 0 -1")
        assert result.output == '1) "alpha"\n2) "beta"\n3) 1) "nested"\n   2) 1'

    def test_empty_array_renders_placeholder(self, make_runner):
        assert make_runner(ScriptedClient([[]])).execute("LRANGE k 0 -1").output == (
            "(empty array)"
        )

    def test_bulk_elements_are_quoted_and_escaped(self, make_runner):
        # Escapes keep types visible: quotes escaped, real newlines shown \n.
        reply = [b'has "quotes"', b"two\nlines"]
        result = make_runner(ScriptedClient([reply])).execute("MGET a b")
        assert result.output == '1) "has \\"quotes\\""\n2) "two\\nlines"'

    def test_dict_reply_flattens_to_resp2_field_value_pairs(self, make_runner):
        # HGETALL shape: flat numbered field/value alternation (contract §4).
        reply = {"name": b"sherif", "role": b"admin"}
        result = make_runner(ScriptedClient([reply])).execute("HGETALL demo:user:1")
        assert result.output == '1) "name"\n2) "sherif"\n3) "role"\n4) "admin"'

    def test_set_reply_sorts_for_stable_display(self, make_runner):
        result = make_runner(ScriptedClient([{b"beta", b"alpha"}])).execute("SMEMBERS s")
        assert result.output == '1) "alpha"\n2) "beta"'

    def test_raw_reply_is_carried_alongside_output(self, make_runner):
        reply = [b"x"]
        result = make_runner(ScriptedClient([reply])).execute("MGET a")
        assert result.reply is reply  # rich views consume the raw reply


# ---------------------------------------------------------------------------
# Command syntax (contract §2): verb casing, shlex quoting, piped verbs
# ---------------------------------------------------------------------------


class TestCommandSyntax:
    def test_verb_is_case_insensitive_and_echoes_as_typed(self, make_runner, mini_redis):
        result = make_runner(mini_redis).execute("  get demo:greeting  ")
        assert result.ok
        assert result.command == "get demo:greeting"  # echoed trimmed, casing as typed
        assert mini_redis.calls == [("GET", ("demo:greeting",))]  # verb uppercased

    def test_piped_subcommand_verb_is_valid(self, make_runner):
        client = ScriptedClient(["{}"])
        result = make_runner(client).execute("CLIENT|INFO")
        assert result.ok
        assert client.calls == [("CLIENT|INFO", ())]

    def test_backslash_escaped_space_is_one_argument(self, make_runner):
        client = ScriptedClient(["v"])
        make_runner(client).execute(r"GET a\ b")
        assert client.calls == [("GET", ("a b",))]

    def test_escaped_quote_survives_as_literal_character(self, make_runner, mini_redis):
        runner = make_runner(mini_redis)
        assert runner.execute('SET k "say \\"hi\\""').output == "OK"
        assert mini_redis.data["k"] == 'say "hi"'
        assert runner.execute("GET k").output == 'say "hi"'


# ---------------------------------------------------------------------------
# Error table (contract §8): exact user-facing messages, never a raise
# ---------------------------------------------------------------------------


class TestFormattedErrors:
    def test_blank_input_error_message(self, make_runner):
        result = make_runner(ScriptedClient()).execute("")
        assert result.status is CommandStatus.ERROR
        assert result.error == (
            "Empty command — type a Redis command (e.g. PING) and press Enter."
        )

    def test_whitespace_only_input_error_message(self, make_runner):
        result = make_runner(ScriptedClient()).execute("   \t \n ")
        assert result.status is CommandStatus.ERROR
        assert "Empty command" in result.error

    def test_unbalanced_quote_error_message(self, make_runner):
        result = make_runner(ScriptedClient()).execute('SET k "unclosed')
        assert result.status is CommandStatus.ERROR
        assert result.error == "Could not parse command: No closing quotation."

    def test_invalid_verb_error_message(self, make_runner):
        result = make_runner(ScriptedClient()).execute("123bad x")
        assert result.status is CommandStatus.ERROR
        assert result.error == (
            "Invalid command name '123bad': must start with a letter and "
            "contain only letters, digits, '_', '.', '-' or '|'."
        )

    def test_not_connected_error_message(self, make_runner):
        result = make_runner(None).execute("PING")  # provider returns None
        assert result.status is CommandStatus.ERROR
        assert result.error == (
            "Not connected to Redis. Open a connection first, then retry."
        )

    def test_server_error_shown_verbatim_without_class_prefix(self, make_runner):
        server_msg = "ERR wrong number of arguments for 'get' command"
        result = make_runner(ScriptedClient([ResponseError(server_msg)])).execute("GET")
        assert result.status is CommandStatus.ERROR
        # redis-cli style: the server message raw, no "ResponseError:" prefix.
        assert result.error == server_msg

    def test_transport_error_keeps_class_name(self, make_runner):
        result = make_runner(ScriptedClient([ConnectionError("broken pipe")])).execute(
            "PING"
        )
        assert result.status is CommandStatus.ERROR
        assert result.error == "ConnectionError: broken pipe"

    def test_non_string_input_fails_without_raising(self, make_runner):
        result = make_runner(ScriptedClient()).execute(None)  # type: ignore[arg-type]
        assert result.status is CommandStatus.ERROR
        assert result.error == "Command must be a string."


# ---------------------------------------------------------------------------
# Timing semantics (contract §5 footer nuance)
# ---------------------------------------------------------------------------


class TestTimingSemantics:
    @pytest.mark.parametrize("line", ["", "   ", 'SET k "unclosed', "123bad x"])
    def test_local_validation_failures_are_not_timed(self, make_runner, line):
        result = make_runner(ScriptedClient()).execute(line)
        assert result.status is CommandStatus.ERROR
        assert result.duration_ms is None  # no footer for local rejections

    def test_success_is_timed(self, make_runner):
        result = make_runner(ScriptedClient(["PONG"])).execute("PING")
        assert result.duration_ms is not None and result.duration_ms >= 0.0

    def test_server_failure_is_timed(self, make_runner):
        result = make_runner(ScriptedClient([ResponseError("ERR boom")])).execute("BOOM")
        assert result.duration_ms is not None and result.duration_ms >= 0.0

    def test_not_connected_is_timed(self, make_runner):
        result = make_runner(None).execute("PING")
        assert result.duration_ms is not None and result.duration_ms >= 0.0


# ---------------------------------------------------------------------------
# Execution discipline (contract §2): one round trip, reconnect-safe wiring
# ---------------------------------------------------------------------------


class TestExecutionDiscipline:
    def test_one_execute_call_is_exactly_one_round_trip(self, make_runner):
        client = ScriptedClient([ResponseError("ERR simulated")])
        make_runner(client).execute("GET k")
        assert len(client.calls) == 1  # no retries, no implicit re-runs

    def test_provider_is_consulted_on_every_execution(self):
        """Reconnects are picked up without re-wiring (contract §10)."""
        holder = {"client": ScriptedClient(["PONG"])}
        runner = CommandRunner(lambda: holder["client"])
        assert runner.execute("PING").ok

        holder["client"] = ScriptedClient(["PONG"])
        assert runner.execute("PING").ok
        assert holder["client"].calls == [("PING", ())]

    def test_is_available_reflects_provider_state(self):
        assert CommandRunner(lambda: ScriptedClient()).is_available()
        assert not CommandRunner(lambda: None).is_available()

        def boom():
            raise RuntimeError("manager is down")

        assert not CommandRunner(boom).is_available()

    def test_raising_provider_is_reported_as_error_result(self):
        def boom():
            raise RuntimeError("manager is down")

        result = CommandRunner(boom).execute("PING")
        assert result.status is CommandStatus.ERROR
        assert result.error == "RuntimeError: manager is down"


# ---------------------------------------------------------------------------
# CommandResult invariants (results.py): the single currency between
# backend and renderers — success carries no error; failure always does.
# ---------------------------------------------------------------------------


class TestResultInvariants:
    def test_success_result_has_no_error(self):
        result = CommandResult.success("PING", "PONG", reply="PONG")
        assert result.ok and result.status is CommandStatus.SUCCESS
        assert result.error is None

    def test_failure_result_always_carries_an_error(self):
        result = CommandResult.failure("PING", "Not connected")
        assert not result.ok and result.status is CommandStatus.ERROR
        assert result.error == "Not connected"

    def test_failure_requires_nonempty_error(self):
        with pytest.raises(ValueError, match="user-facing error message"):
            CommandResult.failure("PING", "   ")


# ---------------------------------------------------------------------------
# History handling (contract §6): addition, ordering, retrieval/replay and
# edge cases — exercised both through the runner ("attempted counts") and
# directly on the JSON store. All persistence goes to tmp_path only.
# ---------------------------------------------------------------------------


class TestHistoryAddition:
    def test_attempted_commands_are_recorded_once_per_execution(
        self, make_runner, history_store
    ):
        client = ScriptedClient(["PONG", ResponseError("ERR denied")])
        runner = make_runner(client, history=history_store)
        assert runner.history is history_store

        assert runner.execute("PING").ok
        # Server -ERR replies count too: "attempted commands count".
        assert runner.execute("FLUSHALL").status is CommandStatus.ERROR
        assert history_store.commands() == ("PING", "FLUSHALL")

    def test_garbage_never_reaches_history(self, make_runner, history_store):
        runner = make_runner(ScriptedClient(["OK"]), history=history_store)
        runner.execute("")  # blank
        runner.execute('SET k "unclosed')  # parse failure
        runner.execute("1bad")  # invalid verb
        assert history_store.commands() == ()

    def test_history_is_literal_not_case_folded(self, make_runner, history_store):
        runner = make_runner(ScriptedClient(["PONG"]), history=history_store)
        runner.execute("PING")
        runner.execute("ping ")  # strips to "ping" — a different literal, kept
        assert history_store.commands() == ("PING", "ping")

    def test_runner_without_history_runs_clean(self, make_runner, mini_redis):
        runner = make_runner(mini_redis, history=None)  # kiosk/test mode
        assert runner.history is None
        assert runner.execute("PING").ok


class TestHistoryOrdering:
    def test_commands_are_oldest_first(self, history_store):
        for cmd in ("SET a 1", "GET a", "  DEL a  "):
            history_store.append(cmd)
        # Chronological order, oldest first — the ↑ recall contract walks
        # backwards over exactly this tuple.
        assert history_store.commands() == ("SET a 1", "GET a", "DEL a")

    def test_snapshot_is_independent_of_later_appends(self, history_store):
        history_store.append("PING")
        snapshot = history_store.commands()
        history_store.append("GET k")
        assert snapshot == ("PING",)


class TestHistoryRetrievalReplay:
    def test_saved_history_replays_in_new_store(self, tmp_path):
        path = tmp_path / "replay.json"
        first = JsonFileHistoryStore(path, autosave=False)
        for cmd in ("SET a 1", "GET a", "DEL a"):
            first.append(cmd)
        first.save()

        second = JsonFileHistoryStore(path, autosave=False)  # next session
        assert second.commands() == ("SET a 1", "GET a", "DEL a")
        # The restored session keeps appending in order.
        second.append("PING")
        assert second.commands() == ("SET a 1", "GET a", "DEL a", "PING")

    def test_file_layout_is_versioned_commands_list(self, tmp_path):
        path = tmp_path / "layout.json"
        store = JsonFileHistoryStore(path, autosave=False)
        store.append("PING")
        store.save()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload == {"version": HISTORY_FILE_VERSION, "commands": ["PING"]}

    def test_default_history_path_points_at_app_directory(self):
        path = default_history_path()
        assert path.is_absolute()
        assert path.parts[-2:] == (".redis_explorer", "command_history.json")


class TestHistoryEdgeCases:
    def test_blank_and_whitespace_inputs_are_ignored(self, history_store):
        for junk in ("", "   ", "\n\t"):
            history_store.append(junk)
        assert history_store.commands() == ()

    def test_consecutive_repeats_are_deduped(self, history_store):
        for _ in range(3):
            history_store.append("PING")
        assert history_store.commands() == ("PING",)

    def test_non_consecutive_repeats_are_kept(self, history_store):
        for cmd in ("A", "B", "A"):
            history_store.append(cmd)
        assert history_store.commands() == ("A", "B", "A")

    def test_cap_evicts_oldest_first(self, tmp_path):
        store = JsonFileHistoryStore(
            tmp_path / "cap.json", limit=3, autosave=False
        )
        for cmd in ("c1", "c2", "c3", "c4", "c5"):
            store.append(cmd)
        assert store.commands() == ("c3", "c4", "c5")
        assert len(store) == 3

    def test_non_string_inputs_are_ignored(self, history_store):
        history_store.append(None)  # type: ignore[arg-type]
        history_store.append(42)  # type: ignore[arg-type]
        assert history_store.commands() == ()

    def test_clear_empties_and_persists(self, tmp_path):
        path = tmp_path / "clear.json"
        store = JsonFileHistoryStore(path, autosave=False)
        store.append("PING")
        store.save()
        store.clear()
        store.save()
        assert json.loads(path.read_text(encoding="utf-8"))["commands"] == []

    def test_save_is_idempotent_when_nothing_changed(self, history_store):
        history_store.append("PING")
        history_store.save()
        history_store.save()  # repeatable, no error
        assert len(history_store) == 1

    def test_missing_file_starts_empty_silently(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="src.command_runner.history"):
            store = JsonFileHistoryStore(tmp_path / "first-run.json")
        assert store.commands() == ()
        assert caplog.text == ""  # first run is the normal state: no noise

    def test_corrupt_json_file_starts_empty_with_warning(self, tmp_path, caplog):
        path = tmp_path / "corrupt.json"
        path.write_text("{not json at all", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="src.command_runner.history"):
            store = JsonFileHistoryStore(path)
        assert store.commands() == ()
        assert "corrupt" in caplog.text

    def test_non_list_payload_starts_empty_with_warning(self, tmp_path, caplog):
        # Valid JSON, wrong shape: the loader must refuse it, not raise.
        path = tmp_path / "shape.json"
        path.write_text(
            json.dumps({"version": 1, "commands": "not-a-list"}), encoding="utf-8"
        )
        with caplog.at_level(logging.WARNING, logger="src.command_runner.history"):
            store = JsonFileHistoryStore(path)
        assert store.commands() == ()
        assert "corrupt" in caplog.text

    def test_store_exposes_path_and_limit(self, tmp_path):
        path = tmp_path / "introspect.json"
        store = JsonFileHistoryStore(path, limit=7, autosave=False)
        assert store.path == path
        assert store.limit == 7

    def test_clear_with_autosave_persists_via_close(self, tmp_path):
        path = tmp_path / "autosave-clear.json"
        store = JsonFileHistoryStore(path, autosave=True, autosave_delay_s=3600)
        store.append("PING")
        store.clear()  # schedules the debounced write (autosave branch)
        store.close()  # synchronous flush instead of waiting an hour
        assert json.loads(path.read_text(encoding="utf-8"))["commands"] == []

    def test_save_failure_with_failed_cleanup_propagates_original_error(
        self, tmp_path, monkeypatch
    ):
        # Atomic write: replace fails -> cleanup (unlink) is best effort ->
        # the ORIGINAL error must still propagate to the caller.
        store = JsonFileHistoryStore(tmp_path / "broken.json", autosave=False)
        store.append("PING")

        def broken_replace(src, dst):
            raise OSError("disk full")

        def broken_unlink(self, missing_ok=False):
            raise OSError("cleanup also failed")

        monkeypatch.setattr(os, "replace", broken_replace)
        monkeypatch.setattr(pathlib.Path, "unlink", broken_unlink)
        with pytest.raises(OSError, match="disk full"):
            store.save()
