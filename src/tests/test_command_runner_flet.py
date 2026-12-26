"""Headless pytest coverage for the Flet Command Runner pane (t_fcc20343).

Drives :class:`src.flet_command_runner.CommandRunnerPane` end-to-end with an
in-process flet ``Page`` double and a dict-backed redis client reached through
``execute_command`` — no display, no Redis server, no real history file.

Covers the Tk-parity contract: profile connect/disconnect, Enter-to-submit,
incremental transcript painting, ↑/↓ history recall, Tab inline completion
(insert + cycling + suggestion strip), Clear, the focus and busy input gates,
transcript capping, and history flush on close.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flet as ft  # noqa: E402

from src.command_runner.completion import CompletionCandidate  # noqa: E402
from src.connection.client import ConnectionTestResult  # noqa: E402
from src.connection.profiles import ConnectionProfile  # noqa: E402
from src.connection.ui.manager import ConnectionManager  # noqa: E402
from src.flet_command_runner import CommandRunnerPane  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeClient:
    """Dict-backed redis double reached through execute_command()."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.values: dict[bytes, bytes] = {}
        self.closed = False

    def execute_command(self, verb: str, *args):
        self.calls.append((verb.upper(), args))
        verb = verb.upper()
        if verb == "PING":
            return b"PONG"
        if verb == "SET":
            key, value = args[0], args[1]
            self.values[key] = value.encode() if isinstance(value, str) else bytes(value)
            return b"OK"
        if verb == "GET":
            return self.values.get(args[0])
        if verb == "DEL":
            return int(self.values.pop(args[0], None) is not None)
        if verb == "TYPE":
            return b"string" if args[0] in self.values else b"none"
        if verb == "ECHO":
            return args[0]
        return None

    def close(self) -> None:
        self.closed = True


class FakePage:
    """Minimal flet.Page double: records updates and keyboard binding."""

    def __init__(self) -> None:
        self.updates = 0
        self.on_keyboard_event = None

    def update(self) -> None:
        self.updates += 1


class ScriptedProvider:
    """CompletionProvider over a fixed command list (contract-honouring)."""

    def __init__(self, commands: tuple[str, ...]) -> None:
        self.commands = commands

    def candidates(self, prefix: str, *, limit: int = 25):
        up = prefix.upper()
        out = tuple(
            CompletionCandidate(text=name, kind="command")
            for name in self.commands
            if name.upper().startswith(up)
        )
        return out[:limit]


def make_manager(tmp_path: Path) -> ConnectionManager:
    """ConnectionManager backed by a temp-dir store (never the real one)."""
    return ConnectionManager(
        path=tmp_path / "connections.json",
        tester=lambda profile: ConnectionTestResult(True, "ok"),
    )


def key_event(key: str, *, shift: bool = False) -> SimpleNamespace:
    return SimpleNamespace(key=key, shift=shift, ctrl=False, meta=False)


@pytest.fixture()
def pane(tmp_path):
    """A CommandRunnerPane wired to a fake client + temp history store."""
    client = FakeClient()
    manager = make_manager(tmp_path)
    pane = CommandRunnerPane(
        connection_manager=manager,
        connect=lambda profile: client,
        history_path=tmp_path / "history.json",
    )
    pane.build()  # headless build — controls exist without a page
    return pane


@pytest.fixture()
def attached(pane):
    page = FakePage()
    pane.attach(page)
    # Connect so the executor has a client to run commands against.
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    return pane, page


def profile_named(name: str) -> ConnectionProfile:
    return ConnectionProfile(name=name, host="localhost")


# ---------------------------------------------------------------------------
# Construction + lifecycle
# ---------------------------------------------------------------------------


def test_build_headless_returns_column(pane):
    """build() needs no page — the headless-import contract (t_fcc20343)."""
    root = pane.build()
    assert isinstance(root, ft.Column)
    assert pane._input is not None
    assert pane._output_list is not None


def test_attach_registers_keyboard_handler(pane):
    page = FakePage()
    pane.attach(page)
    assert page.on_keyboard_event is pane._key_handler
    assert page.updates >= 1


def test_detach_unregisters_only_own_handler(pane):
    page = FakePage()
    pane.attach(page)
    other = lambda e: None  # noqa: E731
    page.on_keyboard_event = other
    pane.detach()
    assert page.on_keyboard_event is other  # not clobbered


def test_detach_without_attach_is_safe(pane):
    pane.detach()  # no page, no handler — must not raise


def test_refresh_profiles_lists_saved(tmp_path):
    manager = make_manager(tmp_path)
    manager.save_profile(profile_named("local"))
    pane = CommandRunnerPane(connection_manager=manager)
    pane.refresh_profiles()
    assert [p.name for p in pane._profiles] == ["local"]


def test_refresh_profiles_store_error_is_safe(tmp_path):
    store = tmp_path / "connections.json"
    store.write_text("{not json", encoding="utf-8")
    manager = ConnectionManager(path=str(store))
    pane = CommandRunnerPane(connection_manager=manager)
    pane.refresh_profiles()  # must not raise
    assert pane._profiles == []


# ---------------------------------------------------------------------------
# Connect / disconnect
# ---------------------------------------------------------------------------


def test_connect_requires_profile(pane):
    pane.refresh_profiles()
    assert pane._profiles == []
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    assert "Select a profile first" in pane._status_text.value


def test_connect_success_stores_client_and_label(pane, tmp_path):
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    assert "Connected" in pane._status_text.value
    assert "local" in pane._status_text.value
    # The injected factory result is stored (init contract: _client holds it).
    assert pane._get_client() is pane._client


def test_connect_failure_is_redacted(pane, tmp_path):
    pane._connection_manager.save_profile(profile_named("bad"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "bad"

    def exploding_connect(p):
        raise RuntimeError("connection refused")

    pane._connect = exploding_connect
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    assert "Connection failed" in pane._status_text.value


def test_disconnect_clears_client(pane, tmp_path):
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    pane._on_disconnect_click(SimpleNamespace(control=None))
    assert "Disconnected" in pane._status_text.value
    assert pane._get_client() is None


# ---------------------------------------------------------------------------
# Submit + transcript
# ---------------------------------------------------------------------------


def test_submit_runs_command_and_paints(attached):
    pane, page = attached
    pane._input.value = "PING"
    asyncio.run(pane._on_submit())
    assert "PONG" in pane._setup.console.transcript_text()
    assert pane._input.value == ""
    assert page.updates >= 1


def test_submit_set_then_get(attached):
    pane, _ = attached
    pane._input.value = "SET greeting hello"
    asyncio.run(pane._on_submit())
    pane._input.value = "GET greeting"
    asyncio.run(pane._on_submit())
    text = pane._setup.console.transcript_text()
    assert "hello" in text


def test_submit_error_command_reports(attached):
    pane, _ = attached
    pane._input.value = "NOTACOMMAND foo"
    asyncio.run(pane._on_submit())
    # An error chunk rendered (transcript non-empty).
    assert pane._setup.console.transcript_text()


def test_submit_empty_line_is_rejected(attached):
    pane, _ = attached
    pane._input.value = "   "
    asyncio.run(pane._on_submit())
    # The executor rejects the empty line (error chunk) and never runs it.
    assert "Empty command" in pane._setup.console.transcript_text()
    assert pane._client.calls == []


def test_transcript_chunks_have_controls(attached):
    pane, _ = attached
    for cmd in ("SET a 1", "SET b 2", "GET a"):
        pane._input.value = cmd
        asyncio.run(pane._on_submit())
    # Every transcript chunk has a matching control (incremental paint).
    assert len(pane._output_list.controls) >= len(pane._setup.console.transcript)


def test_transcript_limit_caps_chunks(tmp_path):
    client = FakeClient()
    manager = make_manager(tmp_path)
    pane = CommandRunnerPane(
        connection_manager=manager,
        connect=lambda p: client,
        history_path=tmp_path / "history.json",
        transcript_limit=2,
    )
    pane.build()
    pane.attach(FakePage())
    pane._connection_manager.save_profile(profile_named("local"))
    pane.refresh_profiles()
    pane._profile_dropdown.value = "local"
    asyncio.run(pane._on_connect_click(SimpleNamespace(control=None)))
    for cmd in ("SET a 1", "SET b 2", "SET c 3"):
        pane._input.value = cmd
        asyncio.run(pane._on_submit())
    assert len(pane._setup.console.transcript) <= 2


# ---------------------------------------------------------------------------
# History recall
# ---------------------------------------------------------------------------


def test_history_recall_up_and_down(attached):
    pane, _ = attached
    for cmd in ("SET a 1", "GET a"):
        pane._input.value = cmd
        asyncio.run(pane._on_submit())
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    assert pane._input.value == "GET a"
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    assert pane._input.value == "SET a 1"
    asyncio.run(pane._on_key_down(key_event("arrowdown")))
    assert pane._input.value == "GET a"


def test_history_recall_saves_draft(attached):
    pane, _ = attached
    pane._input.value = "SET a 1"
    asyncio.run(pane._on_submit())
    pane._input.value = "typ"
    pane._input_focused = True
    # First ↑ saves the draft and moves to the newest entry.
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    assert pane._input.value == "SET a 1"
    # ↓ past the newest restores the draft.
    asyncio.run(pane._on_key_down(key_event("arrowdown")))
    assert pane._input.value == "typ"


def test_clear_output_keeps_history(attached):
    pane, _ = attached
    pane._input.value = "PING"
    asyncio.run(pane._on_submit())
    pane._on_clear_click(SimpleNamespace(control=None))
    assert pane._setup.console.transcript_text() == ""
    # Back to the empty hint (the only control left).
    assert len(pane._output_list.controls) == 1
    # History survives the clear.
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    assert pane._input.value == "PING"


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------


def test_tab_completes_unique_match(attached):
    pane, _ = attached
    pane._input.value = "PI"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    assert pane._input.value.upper().startswith("PING")


def test_tab_shows_suggestion_strip(attached):
    pane, _ = attached
    pane._input.value = "PI"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    assert pane._suggestion_host.visible is True
    assert len(pane._suggestion_host.controls) >= 1


def test_selected_candidate_is_highlighted(attached):
    """Tk parity: the inserted candidate's strip row is highlighted.

    Regression guard for the ``index == selected`` mismatch — the session
    returns a CompletionCandidate, so the pane must resolve it to an index.
    """
    pane, _ = attached
    pane._input.value = "PI"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    highlighted = [
        row
        for row in pane._suggestion_host.controls
        if getattr(row, "bgcolor", None) == ft.Colors.PRIMARY_CONTAINER
    ]
    assert len(highlighted) == 1


def test_tab_cycles_candidates(attached, tmp_path):
    client = FakeClient()
    manager = make_manager(tmp_path)
    pane = CommandRunnerPane(
        connection_manager=manager,
        connect=lambda p: client,
        history_path=tmp_path / "history.json",
        completion_provider=ScriptedProvider(("GET", "GEX")),
    )
    pane.build()
    pane.attach(FakePage())
    pane._input.value = "G"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    first = pane._input.value
    asyncio.run(pane._on_key_down(key_event("tab")))
    second = pane._input.value
    assert first != second  # cycling advanced through the candidates


def test_insert_candidate_replaces_trailing_token(attached):
    pane, _ = attached
    pane._input.value = "SE"
    candidate = CompletionCandidate(text="SET", kind="command")
    asyncio.run(pane._insert_candidate(candidate))
    assert pane._input.value == "SET"


def test_typing_dismisses_suggestions(attached):
    pane, _ = attached
    pane._input.value = "PI"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    assert pane._suggestion_host.visible is True
    pane._on_input_change(SimpleNamespace())
    assert pane._suggestion_host.visible is False


def test_escape_dismisses_suggestions(attached):
    pane, _ = attached
    pane._input.value = "PI"
    pane._input_focused = True
    asyncio.run(pane._on_key_down(key_event("tab")))
    assert pane._suggestion_host.visible is True
    asyncio.run(pane._on_key_down(key_event("escape")))
    assert pane._suggestion_host.visible is False


# ---------------------------------------------------------------------------
# Input gates
# ---------------------------------------------------------------------------


def test_keys_ignored_when_input_unfocused(attached):
    pane, _ = attached
    pane._input_focused = False
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    asyncio.run(pane._on_key_down(key_event("tab")))
    assert pane._input.value == ""


def test_keys_ignored_when_busy(attached):
    pane, _ = attached
    pane._input_focused = True
    pane._busy = True
    asyncio.run(pane._on_key_down(key_event("arrowup")))
    assert pane._input.value == ""


def test_submit_blocked_while_busy(attached):
    pane, _ = attached
    pane._busy = True
    pane._input.value = "PING"
    asyncio.run(pane._on_submit())
    assert pane._setup.console.transcript_text() == ""


# ---------------------------------------------------------------------------
# Close / flush
# ---------------------------------------------------------------------------


def test_close_flushes_history_without_raising(attached):
    pane, _ = attached
    pane._input.value = "PING"
    asyncio.run(pane._on_submit())
    pane.close()  # must not raise; flushes the temp history store