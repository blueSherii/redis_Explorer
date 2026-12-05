"""Backend tests for the M4 command runner (task t_852ca43f).

Covers :class:`CommandRunner` (execution over the duck-typed connection
abstraction) and :class:`JsonFileHistoryStore` (JSON history persisted
across sessions), plus :func:`format_reply` rendering. No Tkinter, no
live Redis: a fake client mimics redis-py's ``execute_command`` dispatch.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner import (  # noqa: E402
    CommandExecutor,
    CommandRunner,
    CommandStatus,
    HistoryStore,
    JsonFileHistoryStore,
    format_reply,
)
from src.command_runner.history import HISTORY_FILE_VERSION  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes: a minimal redis-py-shaped client (duck-typed execute_command)
# ---------------------------------------------------------------------------


class ResponseError(Exception):
    """Named like redis.exceptions.ResponseError so _error_text sees it."""


class FakeRedisClient:
    """Just enough redis.Redis for the executor: execute_command(verb, *args)."""

    def __init__(self, data: dict | None = None, failures: set[str] = frozenset()):
        self.data = dict(data or {})
        self.failures = {verb.upper() for verb in failures}
        self.calls: list[tuple[str, tuple]] = []

    def execute_command(self, verb: str, *args):
        self.calls.append((verb, args))
        if verb in self.failures:
            raise ResponseError(f"ERR simulated failure for {verb}")
        if verb == "PING":
            return "PONG"
        if verb == "GET":
            return self.data.get(args[0])
        if verb == "SET":
            self.data[args[0]] = args[1]
            return "OK"
        if verb == "DEL":
            return int(self.data.pop(args[0], None) is not None)
        if verb == "INCR":
            self.data[args[0]] = int(self.data.get(args[0], 0)) + 1
            return self.data[args[0]]
        if verb == "LRANGE":
            return list(self.data.get(args[0], []))
        if verb == "HGETALL":
            return dict(self.data.get(args[0], {}))
        raise ResponseError(f"ERR unknown command '{verb}'")


def make_runner(client=None, history=None):
    """Runner over a fixed client (or a None provider when disconnected)."""
    return CommandRunner(lambda: client, history=history)


# ---------------------------------------------------------------------------
# CommandRunner — structured execution
# ---------------------------------------------------------------------------


class TestCommandRunnerExecution:
    def test_conforms_to_executor_protocol(self):
        assert isinstance(make_runner(FakeRedisClient()), CommandExecutor)

    def test_success_returns_structured_output_and_timing(self):
        client = FakeRedisClient()
        result = make_runner(client).execute("  ping  ")
        assert result.ok
        assert result.status is CommandStatus.SUCCESS
        assert result.error is None
        assert result.command == "ping"  # echoed trimmed, casing as typed
        assert result.output == "PONG"
        assert result.reply == "PONG"
        assert result.duration_ms is not None and result.duration_ms >= 0.0
        assert result.timestamp is not None
        assert client.calls == [("PING", ())]

    def test_quoted_argument_is_one_token(self):
        client = FakeRedisClient()
        result = make_runner(client).execute('SET greeting "hello world"')
        assert result.ok and result.output == "OK"
        assert client.calls == [("SET", ("greeting", "hello world"))]
        assert client.data["greeting"] == "hello world"

    def test_nil_reply(self):
        result = make_runner(FakeRedisClient()).execute("GET missing")
        assert result.ok and result.output == "(nil)" and result.reply is None

    def test_integer_reply(self):
        result = make_runner(FakeRedisClient()).execute("INCR counter")
        assert result.ok and result.output == "1" and result.reply == 1

    def test_empty_input_fails_without_raising(self):
        runner = make_runner(FakeRedisClient())
        for bad in ("", "   ", "\t\n"):
            result = runner.execute(bad)
            assert result.status is CommandStatus.ERROR
            assert result.error and "Empty command" in result.error

    def test_non_string_input_fails_without_raising(self):
        result = make_runner(FakeRedisClient()).execute(None)  # type: ignore[arg-type]
        assert result.status is CommandStatus.ERROR

    def test_unbalanced_quotes_produce_parse_error(self):
        result = make_runner(FakeRedisClient()).execute('SET k "unclosed')
        assert result.status is CommandStatus.ERROR
        assert "parse" in result.error.lower()

    def test_invalid_command_name_rejected(self):
        runner = make_runner(FakeRedisClient())
        for bad in ("1bad cmd", '""', "!SHOUT"):
            result = runner.execute(bad)
            assert result.status is CommandStatus.ERROR
            assert "Invalid command name" in result.error

    def test_disconnected_provider_yields_failure(self):
        runner = make_runner(None)  # provider returns None => disconnected
        assert not runner.is_available()
        result = runner.execute("PING")
        assert result.status is CommandStatus.ERROR
        assert "Not connected" in result.error
        assert result.duration_ms is not None

    def test_provider_exception_reported_as_error(self):
        def boom() -> object:
            raise RuntimeError("manager is down")

        runner = CommandRunner(boom)
        assert not runner.is_available()
        result = runner.execute("PING")
        assert result.status is CommandStatus.ERROR
        assert "RuntimeError: manager is down" in result.error

    def test_server_response_error_shown_raw(self):
        client = FakeRedisClient(failures={"FLUSHALL"})
        result = make_runner(client).execute("FLUSHALL")
        assert result.status is CommandStatus.ERROR
        # ResponseError payloads are surfaced without a class-name prefix,
        # exactly like redis-cli shows server -ERR replies.
        assert result.error == "ERR simulated failure for FLUSHALL"
        assert result.duration_ms is not None

    def test_no_retry_single_round_trip(self):
        client = FakeRedisClient(failures={"GET"})
        make_runner(client).execute("GET k")
        assert len(client.calls) == 1

    def test_no_provider_defaults_to_disconnected(self):
        runner = CommandRunner()
        assert not runner.is_available()
        result = runner.execute("PING")
        assert result.status is CommandStatus.ERROR


# ---------------------------------------------------------------------------
# format_reply — stdout-like rendering
# ---------------------------------------------------------------------------


class TestFormatReply:
    def test_scalars(self):
        assert format_reply(None) == "(nil)"
        assert format_reply("OK") == "OK"
        assert format_reply(b"raw bulk") == "raw bulk"
        assert format_reply(42) == "42"
        assert format_reply(True) == "True"

    def test_array_numbered(self):
        assert format_reply(["a", "b"]) == '1) "a"\n2) "b"'
        assert format_reply([]) == "(empty array)"

    def test_nested_array_indented(self):
        out = format_reply([["a", "b"], "c"])
        assert out == '1) 1) "a"\n   2) "b"\n2) "c"'

    def test_dict_alternates_fields_and_values(self):
        assert format_reply({"f1": "v1", "f2": "v2"}) == (
            '1) "f1"\n2) "v1"\n3) "f2"\n4) "v2"'
        )

    def test_bulk_strings_escaped_in_arrays(self):
        assert format_reply(['has "quotes"']) == '1) "has \\"quotes\\""'
        assert format_reply(["two\nlines"]) == '1) "two\\nlines"'


# ---------------------------------------------------------------------------
# History wiring on the runner
# ---------------------------------------------------------------------------


class TestRunnerHistoryWiring:
    def test_attempted_commands_recorded_success_and_failure(self, tmp_path):
        store = JsonFileHistoryStore(tmp_path / "h.json", autosave=False)
        client = FakeRedisClient(failures={"FLUSHALL"})
        runner = make_runner(client, history=store)
        assert runner.history is store

        assert runner.execute("PING").ok
        assert runner.execute("FLUSHALL").status is CommandStatus.ERROR
        assert store.commands() == ("PING", "FLUSHALL")

    def test_history_is_literal_not_case_folded(self, tmp_path):
        store = JsonFileHistoryStore(tmp_path / "h.json", autosave=False)
        runner = make_runner(FakeRedisClient(), history=store)
        runner.execute("PING")
        runner.execute("ping ")  # strips to "ping" — different literal, kept
        assert store.commands() == ("PING", "ping")

    def test_garbage_never_reaches_history(self, tmp_path):
        store = JsonFileHistoryStore(tmp_path / "h.json", autosave=False)
        runner = make_runner(FakeRedisClient(), history=store)
        runner.execute("")
        runner.execute('SET k "unclosed')
        runner.execute("1bad")
        assert store.commands() == ()

    def test_history_exception_does_not_break_execution(self):
        class ExplodingStore:
            def append(self, command):  # pragma: no cover - trivial
                raise RuntimeError("disk on fire")

            def commands(self):
                return ()

            def save(self):
                pass

            def clear(self):
                pass

        result = make_runner(FakeRedisClient(), history=ExplodingStore()).execute("PING")
        assert result.ok


# ---------------------------------------------------------------------------
# JsonFileHistoryStore — semantics
# ---------------------------------------------------------------------------


def make_store(tmp_path, **kw):
    kw.setdefault("autosave", False)
    return JsonFileHistoryStore(tmp_path / "history.json", **kw)


class TestHistorySemantics:
    def test_conforms_to_history_store_protocol(self, tmp_path):
        assert isinstance(make_store(tmp_path), HistoryStore)

    def test_order_oldest_first_and_strip(self, tmp_path):
        store = make_store(tmp_path)
        store.append("SET a 1")
        store.append("GET a")
        store.append("  DEL a  ")
        assert store.commands() == ("SET a 1", "GET a", "DEL a")

    def test_blank_ignored(self, tmp_path):
        store = make_store(tmp_path)
        for junk in ("", "   ", "\n\t"):
            store.append(junk)
        assert store.commands() == ()

    def test_non_string_ignored(self, tmp_path):
        store = make_store(tmp_path)
        store.append(None)  # type: ignore[arg-type]
        store.append(42)  # type: ignore[arg-type]
        assert store.commands() == ()

    def test_consecutive_repeats_deduped(self, tmp_path):
        store = make_store(tmp_path)
        for cmd in ("PING", "PING", "PING"):
            store.append(cmd)
        assert store.commands() == ("PING",)

    def test_non_consecutive_repeat_allowed(self, tmp_path):
        store = make_store(tmp_path)
        for cmd in ("A", "B", "A"):
            store.append(cmd)
        assert store.commands() == ("A", "B", "A")

    def test_cap_evicts_oldest(self, tmp_path):
        store = make_store(tmp_path, limit=3)
        for cmd in ("c1", "c2", "c3", "c4", "c5"):
            store.append(cmd)
        assert store.commands() == ("c3", "c4", "c5")
        assert len(store) == 3

    def test_clear_empties_store(self, tmp_path):
        store = make_store(tmp_path)
        store.append("PING")
        store.clear()
        assert store.commands() == ()


# ---------------------------------------------------------------------------
# JsonFileHistoryStore — persistence across restarts
# ---------------------------------------------------------------------------


class TestHistoryPersistence:
    def test_saved_history_restored_by_new_instance(self, tmp_path):
        path = tmp_path / "history.json"
        first = JsonFileHistoryStore(path, autosave=False)
        for cmd in ("SET a 1", "GET a", "DEL a"):
            first.append(cmd)
        first.save()

        second = JsonFileHistoryStore(path, autosave=False)
        assert second.commands() == ("SET a 1", "GET a", "DEL a")

    def test_file_is_json_with_version_and_commands(self, tmp_path):
        path = tmp_path / "history.json"
        store = JsonFileHistoryStore(path, autosave=False)
        store.append("PING")
        store.save()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload == {"version": HISTORY_FILE_VERSION, "commands": ["PING"]}

    def test_persistence_survives_real_process_restart(self, tmp_path):
        """Two separate interpreter processes — the acceptance criterion."""
        path = tmp_path / "history.json"
        env_python = str(pathlib.Path(sys.executable))
        write = (
            "from src.command_runner import JsonFileHistoryStore;"
            f"s = JsonFileHistoryStore({str(path)!r}, autosave=False);"
            "s.append('SET answer 42'); s.append('GET answer'); s.save()"
        )
        read = (
            "from src.command_runner import JsonFileHistoryStore;"
            f"s = JsonFileHistoryStore({str(path)!r});"
            "print('|'.join(s.commands()))"
        )
        for code in (write, read):
            proc = subprocess.run(
                [env_python, "-c", code],
                cwd=_ROOT,
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert proc.returncode == 0, proc.stderr
            last_read = proc.stdout.strip()
        assert last_read.split("|")[-1] == "GET answer"
        assert "SET answer 42" in last_read

    def test_autosave_flushes_in_background_without_blocking(self, tmp_path):
        path = tmp_path / "history.json"
        store = JsonFileHistoryStore(path, autosave=True, autosave_delay_s=0.05)
        start = time.perf_counter()
        store.append("PING")
        assert time.perf_counter() - start < 0.05  # no I/O on the caller
        deadline = time.time() + 3.0
        while not path.exists() and time.time() < deadline:
            time.sleep(0.02)
        assert path.exists(), "debounced autosave never wrote the file"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["commands"] == ["PING"]
        store.close()

    def test_close_flushes_pending_change(self, tmp_path):
        path = tmp_path / "history.json"
        store = JsonFileHistoryStore(path, autosave=True, autosave_delay_s=3600)
        store.append("BGSAVE")
        store.close()  # must flush now instead of waiting an hour
        assert json.loads(path.read_text(encoding="utf-8"))["commands"] == ["BGSAVE"]

    def test_clear_is_persisted(self, tmp_path):
        path = tmp_path / "history.json"
        first = JsonFileHistoryStore(path, autosave=False)
        first.append("PING")
        first.save()
        first.clear()
        first.save()
        assert json.loads(path.read_text(encoding="utf-8"))["commands"] == []

    def test_missing_file_starts_empty(self, tmp_path):
        store = JsonFileHistoryStore(tmp_path / "nested" / "history.json")
        assert store.commands() == ()

    def test_corrupt_file_starts_empty_not_raise(self, tmp_path):
        path = tmp_path / "history.json"
        path.write_text("{not json at all", encoding="utf-8")
        store = JsonFileHistoryStore(path)
        assert store.commands() == ()

    def test_malformed_entries_are_skipped(self, tmp_path):
        path = tmp_path / "history.json"
        path.write_text(
            json.dumps({"version": 1, "commands": ["OK", 7, "", "  ", "PING"]}),
            encoding="utf-8",
        )
        store = JsonFileHistoryStore(path)
        assert store.commands() == ("OK", "PING")

    def test_load_respects_limit(self, tmp_path):
        path = tmp_path / "history.json"
        path.write_text(
            json.dumps({"version": 1, "commands": [f"c{i}" for i in range(10)]}),
            encoding="utf-8",
        )
        store = JsonFileHistoryStore(path, limit=4)
        assert store.commands() == ("c6", "c7", "c8", "c9")

    def test_save_is_repeatable_when_nothing_changed(self, tmp_path):
        store = make_store(tmp_path)
        store.append("PING")
        store.save()
        store.save()  # idempotent, no error
        assert len(store) == 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))
