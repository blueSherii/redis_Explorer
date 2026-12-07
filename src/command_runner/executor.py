"""Execution port: how the console reaches Redis (MANIFEST §5 M4).

The backend task (t_852ca43f) implements :class:`CommandExecutor` over the
connection layer's client abstraction; the console widget
(t_60dd634f) only ever talks to this protocol. That keeps the widget
testable with a stub executor and lets the app run headless — importing this
module pulls in neither Tkinter nor redis-py.

Wiring convention mirrors :mod:`src.command_runner.ui.export_import_ui`:
the executor is built around an ``() -> redis.Redis | None`` provider owned
by the connection layer, so reconnects are picked up without re-wiring.
"""

from __future__ import annotations

import logging
import re
import shlex
import time
from datetime import datetime
from typing import Any, Callable, Protocol, runtime_checkable

from .history import HistoryStore
from .results import CommandResult

logger = logging.getLogger(__name__)


@runtime_checkable
class CommandExecutor(Protocol):
    """Executes single Redis command lines entered in the console.

    Implementations MUST:

    * never raise for expected failure modes — empty/whitespace input, a
      disconnected provider, or a server ``-ERR`` reply all come back as a
      :meth:`CommandResult.failure` with an actionable ``error`` message;
    * parse the command line into (verb, args) themselves (shlex-style
      quoting: ``SET key "hello world"`` is one argument);
    * be safe to call from the UI thread for fast commands; long-running
      callers own their threading/queueing, not this contract;
    * time execution and fill ``duration_ms`` when practical.

    Implementations MUST NOT mutate or re-run the command implicitly
    (no automatic retries) — one :meth:`execute` call is exactly one server
    round trip batch as the user typed it.
    """

    def is_available(self) -> bool:
        """Whether a live Redis connection backs execution right now.

        Used to grey out the input or show a status pill; ``False`` does not
        forbid :meth:`execute`, which will answer with a failure result.
        """
        ...

    def execute(self, command: str) -> CommandResult:
        """Run *command* (one line, as typed) and return its structured result.

        Returns within the lifetime of this call; cancellation is out of
        scope for M4. ``result.command`` echoes the input line.
        """
        ...


# ---------------------------------------------------------------------------
# Concrete implementation (M4 backend, task t_852ca43f)
# ---------------------------------------------------------------------------

#: Redis command names are letters/digits plus a few punctuation verbs
#: (``CLIENT|INFO`` style piping is included on purpose).
_VERB_RE = re.compile(r"[A-Z][A-Z0-9._|-]*")

_NOT_CONNECTED = "Not connected to Redis. Open a connection first, then retry."


def _error_text(exc: BaseException) -> str:
    """User-facing error string for an exception raised during execution.

    Server-side ``-ERR`` replies surface from redis-py as
    ``redis.exceptions.ResponseError`` whose ``str()`` is exactly the
    server message — shown raw, redis-cli style. Anything else (local or
    transport errors) keeps its class name so users can tell a server
    complaint from a broken environment. Detection is by class *name*
    because this module must not import redis-py (headless contract).
    """
    message = str(exc).strip() or repr(exc)
    if type(exc).__name__ == "ResponseError":
        return message
    return f"{type(exc).__name__}: {message}"


def _escape_bulk(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _as_text(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")


def _format_element(value: object, depth: int) -> str:
    """Element-level rendering (inside an array): bulk strings quoted so
    types stay visible; nested collections recurse with deeper indent."""
    if value is None:
        return "(nil)"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return f'"{_escape_bulk(_as_text(bytes(value)))}"'
    if isinstance(value, str):
        return f'"{_escape_bulk(value)}"'
    if isinstance(value, (list, tuple)):
        return _format_array(list(value), depth)
    if isinstance(value, set):
        # Stable order for presentation; RESP has no native set anyway.
        return _format_array(sorted(value, key=repr), depth)
    if isinstance(value, dict):
        # Exactly how RESP2 transports maps: flat field, value, field...
        flat: list[object] = []
        for key, item in value.items():
            flat.extend([key, item])
        return _format_array(flat, depth)
    return f'"{_escape_bulk(str(value))}"'


def _format_array(items: list, depth: int) -> str:
    if not items:
        return "(empty array)"
    lines = []
    for index, item in enumerate(items, start=1):
        rendered = _format_element(item, depth + 1)
        head, *rest = rendered.split("\n")
        pad = " " * (len(str(index)) + 2 + 3 * depth)
        lines.append(f"{index}) {head}")
        lines.extend(f"{pad}{cont}" for cont in rest)
    return "\n".join(lines)


def format_reply(reply: object) -> str:
    """Render a Redis reply as stdout-like console text (redis-cli flavour).

    * status/bulk strings print raw at the top level, ``nil`` becomes
      ``(nil)``, integers/floats print as numbers;
    * arrays print as numbered lines, nested arrays indent three spaces per
      level, empty arrays print ``(empty array)``;
    * dicts print as numbered field/value alternation — the same shape
      redis-cli shows for RESP2 maps (``HGETALL`` output).
    """
    if reply is None:
        return "(nil)"
    if isinstance(reply, bool):
        return str(reply)
    if isinstance(reply, (int, float)):
        return str(reply)
    if isinstance(reply, (bytes, bytearray)):
        return _as_text(bytes(reply))
    if isinstance(reply, str):
        return reply
    if isinstance(reply, (list, tuple)):
        return _format_array(list(reply), 0)
    if isinstance(reply, set):
        return _format_array(sorted(reply, key=repr), 0)
    if isinstance(reply, dict):
        flat: list[object] = []
        for key, item in reply.items():
            flat.extend([key, item])
        return _format_array(flat, 0)
    return str(reply)


class CommandRunner:
    """Concrete :class:`CommandExecutor` over the connection abstraction.

    Wiring follows the established convention (see
    :func:`src.command_runner.install_export_import_commands`): *get_client*
    is an ``() -> redis-like client | None`` provider owned by the
    connection layer, consulted on **every** execution so reconnects are
    picked up without re-wiring. A provider that raises (its manager is
    down) is treated as an execution error with the provider's message.

    The client is used duck-typed through ``execute_command(verb, *args)``
    — redis-py's generic dispatch — so neither Tkinter nor redis-py needs
    to be imported for this module to load or run against fakes in tests.

    History: when a *history* store is attached, every command that parses
    into a valid verb is appended exactly once per :meth:`execute`,
    whether the server accepted it or not ("attempted commands count").
    Blank lines and unparseable/invalid-verb garbage never reach history —
    they were never Redis command attempts worth recalling.

    Like the protocol demands: :meth:`execute` never raises for expected
    failure modes; one call performs exactly one ``execute_command`` call,
    no retries, and fills ``duration_ms`` from a monotonic clock.

    Every handled failure is also *logged* (card t_1ef3856b), under the
    ``src.command_runner.executor`` logger, with a deliberate level policy:

    * ``debug`` — user-caused, high-frequency, already shown verbatim in the
      transcript: empty input, parse errors, invalid verbs, the disconnected
      state, and server ``-ERR`` replies;
    * ``warning`` — environment breakage the user cannot fix by typing
      differently: the client provider raising, transport exceptions during
      execution, and history-append trouble.
    """

    def __init__(
        self,
        get_client: Callable[[], Any] | None = None,
        *,
        history: HistoryStore | None = None,
    ) -> None:
        self._get_client = get_client if get_client is not None else (lambda: None)
        self._history = history
        # Failure-episode flag: a store that raises on *every* append must
        # not spam one warning per command; reset once an append succeeds.
        self._history_append_warned = False

    @property
    def history(self) -> HistoryStore | None:
        """The attached history store, if any."""
        return self._history

    def is_available(self) -> bool:
        try:
            return self._get_client() is not None
        except Exception:
            return False

    def execute(self, command: str) -> CommandResult:
        timestamp = datetime.now()
        started = time.perf_counter()

        def elapsed_ms() -> float:
            return round((time.perf_counter() - started) * 1000.0, 3)

        if not isinstance(command, str):
            logger.debug("non-string command input rejected: %r", command)
            return CommandResult.failure(
                str(command), "Command must be a string.", timestamp=timestamp
            )
        line = command.strip()
        if not line:
            logger.debug("empty command line rejected")
            return CommandResult.failure(
                "",
                "Empty command — type a Redis command (e.g. PING) and press Enter.",
                timestamp=timestamp,
            )
        try:
            tokens = shlex.split(line, posix=True)
        except ValueError as exc:  # e.g. "No closing quotation"
            logger.debug("command line failed to parse: %r (%s)", line, exc)
            return CommandResult.failure(
                line, f"Could not parse command: {exc}.", timestamp=timestamp
            )
        verb_raw, *args = tokens if tokens else [""]
        verb = verb_raw.upper()
        if not _VERB_RE.fullmatch(verb):
            logger.debug("invalid command name rejected: %r", verb_raw)
            return CommandResult.failure(
                line,
                f"Invalid command name {verb_raw!r}: must start with a letter "
                "and contain only letters, digits, '_', '.', '-' or '|'.",
                timestamp=timestamp,
            )

        # From here on this counts as an *attempted* command.
        if self._history is not None:
            try:
                self._history.append(line)
                self._history_append_warned = False
            except Exception:
                # History trouble must never block execution — but a store
                # that raises on append is broken infrastructure, so say so
                # (once per failure episode, not once per command).
                if not self._history_append_warned:
                    logger.warning(
                        "history append failed for %r; execution continues "
                        "without it",
                        line,
                        exc_info=True,
                    )
                    self._history_append_warned = True

        try:
            client = self._get_client()
        except Exception as exc:
            logger.warning(
                "connection provider raised while resolving client: %s", exc,
                exc_info=True,
            )
            return CommandResult.failure(
                line, _error_text(exc), duration_ms=elapsed_ms(), timestamp=timestamp
            )
        if client is None:
            logger.debug("command %r rejected: not connected to Redis", line)
            return CommandResult.failure(
                line, _NOT_CONNECTED, duration_ms=elapsed_ms(), timestamp=timestamp
            )
        try:
            reply = client.execute_command(verb, *args)
        except Exception as exc:
            if type(exc).__name__ == "ResponseError":
                # Server-side complaint: expected, shown raw in the transcript.
                logger.debug("server rejected %r: %s", line, exc)
            else:
                logger.warning(
                    "transport error executing %r: %s", line, exc, exc_info=True
                )
            return CommandResult.failure(
                line, _error_text(exc), duration_ms=elapsed_ms(), timestamp=timestamp
            )
        return CommandResult.success(
            line,
            format_reply(reply),
            reply=reply,
            duration_ms=elapsed_ms(),
            timestamp=timestamp,
        )


__all__ = ["CommandExecutor", "CommandRunner", "format_reply"]
