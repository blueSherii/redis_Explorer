"""Flet command runner pane — interactive Redis console (Tk→Flet, card t_0e8524a3).

Replaces the Tkinter command console (``src/command_runner/widget.py`` and the
Tk ``Text`` widget in ``src/command_runner/ui/console.py``) with a Flet view
over the SAME Tk-free backend — nothing here re-implements execution, history
or completion:

* ``src/command_runner/executor.py`` — ``CommandRunner``: shlex-style line
  parsing, one ``execute()`` call = one server round trip, expected failures
  (disconnected, parse error, server ``-ERR``) come back as
  ``CommandResult.failure`` and are never raised; the executor is the sole
  history appender (append-once, including failed commands);
* ``src/command_runner/history.py`` — ``JsonFileHistoryStore``: debounced
  autosave (~0.5 s), atomic temp+``os.replace`` writes, 200-command cap,
  corrupt/missing file starts empty instead of raising;
* ``src/command_runner/integration.py`` — ``build_command_console()``: the
  headless ``ConsoleSession`` (``parent=None`` path) this pane drives;
* ``src/command_runner/completion.py`` — ``InlineCompleter``: Tab cycling,
  candidate enumeration and ``CompletionOutcome`` token replacement, driven
  through ``ConsoleSession.complete()``.

Features (the card's done-when list):

* **Command input field** — Enter (``TextField.on_submit``) or the Run button
  submits; blocking execution runs off the UI thread via
  ``asyncio.to_thread`` with the key browser pane's deferred-repaint
  discipline, so a slow command never freezes the window;
* **Output display area** — a ``ListView`` transcript of ``RenderedChunk``s
  with ``auto_scroll`` pinned to the end; per-kind colours mirror the Tk
  console's tag palette (echo blue / body slate / array indigo / error red /
  footer grey-italic);
* **Command history** — ↑/↓ recall via ``ConsoleSession.history_previous`` /
  ``history_next``; persistence across sessions is the shared
  ``JsonFileHistoryStore`` (``~/.redis_explorer/command_history.json``);
* **Auto-completion** — Tab completes/recycles the trailing token using
  :class:`CommonCommandsProvider` (a static table of common Redis commands)
  merged with history-derived suggestions by the backend's
  :class:`~src.command_runner.ui.console.InlineCompleter`; candidates render
  in a clickable suggestion strip (click inserts, matching the Tk popup);
* **Error handling** — invalid verbs, parse failures, "not connected" and
  server ``-ERR`` replies all render as red in-transcript lines (contract
  §8: never a raise, never a dialog).

Keyboard dispatch: ``page.on_keyboard_event`` is the Flet runtime's *global*
hardware-keyboard hook (``HardwareKeyboard.addHandler`` in the Flutter
runtime) — it fires for every keydown regardless of which widget consumed it,
so ↑/↓/Tab work while the command field has focus. The handler is gated on
the input field's focus (``on_focus``/``on_blur``) and unbound in
:meth:`CommandRunnerPane.detach` so keystrokes in other sections never drive
the console. Enter is deliberately NOT handled here — ``TextField.on_submit``
owns it, and double-handling would run the command twice.

Connection: like the key browser pane, the pane owns a profile dropdown and
Connect/Disconnect buttons; ``CommandRunner`` consults the client provider
per command, so reconnects are picked up without re-wiring.

Headless-safe: importing this module pulls in neither Tkinter nor a display;
constructing the pane and calling :meth:`build` touch no disk, no network and
no Flet session (the console — and with it the history store — is built
lazily on :meth:`attach` or first use, and can be injected via ``setup=``).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable

import flet as ft

from src.command_runner.completion import (
    DEFAULT_COMPLETION_LIMIT,
    CompletionCandidate,
)
from src.command_runner.integration import ConsoleSetup, build_command_console
from src.command_runner.ui.console import (
    KIND_ARRAY,
    KIND_ECHO,
    KIND_ERROR,
    KIND_FOOTER,
    KIND_OUTPUT,
)
from src.connection.profiles import ConnectionProfile, ProfileStoreError, redact
from src.connection.ui.manager import ConnectionManager

__all__ = ["COMMON_COMMANDS", "CommandRunnerPane", "CommonCommandsProvider"]

logger = logging.getLogger(__name__)

#: Sentinel distinguishing "caller did not choose a completion provider"
#: (→ :class:`CommonCommandsProvider`) from an explicit ``completion_provider
#: =None`` ("no completion backend", e.g. kiosk mode) — same pattern as
#: ``integration._UNSET``.
_UNSET: Any = object()

#: Transcript palette as semantic Material 3 tokens (M9, t_cedaee86) so the
#: console re-renders correctly under both themes: echo uses the scheme's
#: primary, body text the on-surface colour, array items tertiary, errors the
#: error role, and the timing footer the muted on-surface-variant.  Mirrors
#: the Tk console's ``default_tag_styles()`` roles (integration.py).
_KIND_STYLES: dict[str, dict[str, Any]] = {
    KIND_ECHO: {"color": ft.Colors.PRIMARY, "weight": ft.FontWeight.BOLD},
    KIND_OUTPUT: {"color": ft.Colors.ON_SURFACE},
    KIND_ARRAY: {"color": ft.Colors.TERTIARY},
    KIND_ERROR: {"color": ft.Colors.ERROR, "weight": ft.FontWeight.BOLD},
    KIND_FOOTER: {"color": ft.Colors.ON_SURFACE_VARIANT, "italic": True, "size": 11},
}
_DEFAULT_KIND_STYLE: dict[str, Any] = {"color": ft.Colors.ON_SURFACE}

_MONO = "monospace"
_TEXT_SIZE = 13

_STATUS_COLORS = {"info": "#2563EB", "ok": "#16A34A", "error": "#DC2626"}

_ARROW_UP = frozenset({"arrowup", "up"})
_ARROW_DOWN = frozenset({"arrowdown", "down"})
_ESCAPE = frozenset({"escape", "esc"})

#: (command, usage hint) table for :class:`CommonCommandsProvider` — the
#: "common commands" the card's auto-completion criterion names. Curated to
#: the commands a Redis operator reaches for daily; the provider matches
#: case-insensitively on the command token.
COMMON_COMMANDS: tuple[tuple[str, str], ...] = (
    # Strings
    ("APPEND", "APPEND key value — append to a string"),
    ("DECR", "DECR key — decrement by one"),
    ("DECRBY", "DECRBY key decrement — decrement by an integer"),
    ("GET", "GET key — get the value of a key"),
    ("GETRANGE", "GETRANGE key start end — substring of a string"),
    ("INCR", "INCR key — increment by one"),
    ("INCRBY", "INCRBY key increment — increment by an integer"),
    ("INCRBYFLOAT", "INCRBYFLOAT key increment — increment by a float"),
    ("MGET", "MGET key [key ...] — get multiple values"),
    ("MSET", "MSET key value [key value ...] — set multiple values"),
    ("MSETNX", "MSETNX key value [...] — set only if all keys are new"),
    ("SET", "SET key value [EX s | PX ms | NX | XX] — set a value"),
    ("SETEX", "SETEX key seconds value — set with expiry"),
    ("SETNX", "SETNX key value — set only if the key is new"),
    ("SETRANGE", "SETRANGE key offset value — overwrite part of a string"),
    ("STRLEN", "STRLEN key — string length in bytes"),
    # Keys
    ("COPY", "COPY source destination [DB n] [REPLACE] — copy a key"),
    ("DEL", "DEL key [key ...] — delete keys"),
    ("EXISTS", "EXISTS key [key ...] — count existing keys"),
    ("EXPIRE", "EXPIRE key seconds — set a TTL"),
    ("EXPIREAT", "EXPIREAT key timestamp — set an absolute expiry"),
    ("KEYS", "KEYS pattern — find keys by glob (use SCAN in production)"),
    ("MEMORY", "MEMORY USAGE key [SAMPLES n] — memory report"),
    ("MOVE", "MOVE key db — move a key to another database"),
    ("PERSIST", "PERSIST key — remove the TTL"),
    ("PEXPIRE", "PEXPIRE key milliseconds — set a TTL in ms"),
    ("RANDOMKEY", "RANDOMKEY — return a random key"),
    ("RENAME", "RENAME key newkey — rename a key"),
    ("RENAMENX", "RENAMENX key newkey — rename only if newkey is free"),
    ("SCAN", "SCAN cursor [MATCH p] [COUNT n] [TYPE t] — incremental keyspace scan"),
    ("SORT", "SORT key [BY p] [LIMIT o c] [GET p] [ASC|DESC] [ALPHA] — sort a list/set"),
    ("TTL", "TTL key — remaining time to live in seconds"),
    ("TYPE", "TYPE key — the value's type"),
    ("UNLINK", "UNLINK key [key ...] — delete keys asynchronously"),
    # Hashes
    ("HDEL", "HDEL key field [field ...] — delete hash fields"),
    ("HEXISTS", "HEXISTS key field — does the field exist?"),
    ("HGET", "HGET key field — get one field"),
    ("HGETALL", "HGETALL key — get every field and value"),
    ("HINCRBY", "HINCRBY key field increment — increment a field"),
    ("HINCRBYFLOAT", "HINCRBYFLOAT key field increment — increment by a float"),
    ("HKEYS", "HKEYS key — all field names"),
    ("HLEN", "HLEN key — number of fields"),
    ("HMGET", "HMGET key field [field ...] — get several fields"),
    ("HMSET", "HMSET key field value [...] — set several fields"),
    ("HSCAN", "HSCAN key cursor [MATCH p] [COUNT n] — incremental hash scan"),
    ("HSET", "HSET key field value [field value ...] — set fields"),
    ("HSETNX", "HSETNX key field value — set a field only if new"),
    ("HVALS", "HVALS key — all values"),
    # Lists
    ("BLPOP", "BLPOP key [key ...] timeout — blocking left pop"),
    ("BRPOP", "BRPOP key [key ...] timeout — blocking right pop"),
    ("LINDEX", "LINDEX key index — element at index"),
    ("LINSERT", "LINSERT key BEFORE|AFTER pivot value — insert an element"),
    ("LLEN", "LLEN key — list length"),
    ("LPOP", "LPOP key [count] — pop from the head"),
    ("LPUSH", "LPUSH key element [element ...] — push to the head"),
    ("LRANGE", "LRANGE key start stop — a slice of the list"),
    ("LREM", "LREM key count element — remove elements"),
    ("LSET", "LSET key index element — set an element"),
    ("LTRIM", "LTRIM key start stop — keep only a slice"),
    ("RPOP", "RPOP key [count] — pop from the tail"),
    ("RPOPLPUSH", "RPOPLPUSH source destination — atomically move an element"),
    ("RPUSH", "RPUSH key element [element ...] — push to the tail"),
    # Sets
    ("SADD", "SADD key member [member ...] — add members"),
    ("SCARD", "SCARD key — set cardinality"),
    ("SDIFF", "SDIFF key [key ...] — set difference"),
    ("SINTER", "SINTER key [key ...] — set intersection"),
    ("SISMEMBER", "SISMEMBER key member — is the member in the set?"),
    ("SMEMBERS", "SMEMBERS key — all members"),
    ("SPOP", "SPOP key [count] — remove random members"),
    ("SREM", "SREM key member [member ...] — remove members"),
    ("SUNION", "SUNION key [key ...] — set union"),
    ("SSCAN", "SSCAN key cursor [MATCH p] [COUNT n] — incremental set scan"),
    # Sorted sets
    ("ZADD", "ZADD key [NX|XX] score member [score member ...] — add members"),
    ("ZCARD", "ZCARD key — sorted-set cardinality"),
    ("ZCOUNT", "ZCOUNT key min max — members in a score range"),
    ("ZINCRBY", "ZINCRBY key increment member — increment a score"),
    ("ZPOP", "ZPOP key [count] — remove the top-scoring members"),
    ("ZRANGE", "ZRANGE key start stop [WITHSCORES] — members by rank"),
    ("ZRANGEBYSCORE", "ZRANGEBYSCORE key min max [WITHSCORES] — members by score"),
    ("ZRANK", "ZRANK key member — zero-based rank"),
    ("ZREM", "ZREM key member [member ...] — remove members"),
    ("ZREVRANGE", "ZREVRANGE key start stop [WITHSCORES] — members by reverse rank"),
    ("ZSCORE", "ZSCORE key member — the member's score"),
    # HyperLogLog
    ("PFADD", "PFADD key element [element ...] — add to an HLL"),
    ("PFCOUNT", "PFCOUNT key [key ...] — approximate cardinality"),
    ("PFMERGE", "PFMERGE destkey source [source ...] — merge HLLs"),
    # Streams
    ("XADD", "XADD key [*|id] field value [...] — append an entry"),
    ("XACK", "XACK group key id [id ...] — acknowledge an entry"),
    ("XLEN", "XLEN key — stream length"),
    ("XRANGE", "XRANGE key start end [COUNT n] — entries in a range"),
    ("XREAD", "XREAD [BLOCK ms] STREAMS key id — read from streams"),
    ("XGROUP", "XGROUP CREATE key group id|$ — create a consumer group"),
    # Pub/Sub
    ("PSUBSCRIBE", "PSUBSCRIBE pattern [pattern ...] — subscribe by glob"),
    ("PUBLISH", "PUBLISH channel message — post to a channel"),
    ("PUBSUB", "PUBSUB CHANNELS|NUMSUB|NUMPAT [argument ...] — pub/sub stats"),
    ("PUNSUBSCRIBE", "PUNSUBSCRIBE [pattern ...] — unsubscribe from globs"),
    ("SUBSCRIBE", "SUBSCRIBE channel [channel ...] — subscribe to channels"),
    ("UNSUBSCRIBE", "UNSUBSCRIBE [channel ...] — unsubscribe"),
    # Server / connection
    ("AUTH", "AUTH [username] password — authenticate"),
    ("BGREWRITEAOF", "BGREWRITEAOF — rewrite the AOF in the background"),
    ("BGSAVE", "BGSAVE — save to disk in the background"),
    ("CLIENT", "CLIENT LIST|INFO|SETNAME|GETNAME — client management"),
    ("COMMAND", "COMMAND [COUNT|DOCS|GETKEYS|INFO] — command table introspection"),
    ("CONFIG", "CONFIG GET|SET|RESETOPTION parameter — runtime configuration"),
    ("DBSIZE", "DBSIZE — number of keys in the database"),
    ("ECHO", "ECHO message — return the message"),
    ("FLUSHALL", "FLUSHALL [ASYNC|SYNC] — delete all keys in all databases"),
    ("FLUSHDB", "FLUSHDB [ASYNC|SYNC] — delete all keys in this database"),
    ("HELLO", "HELLO [3] — protocol handshake / connection info"),
    ("INFO", "INFO [section] — server information and statistics"),
    ("LASTSAVE", "LASTSAVE — UNIX time of the last save"),
    ("MONITOR", "MONITOR — stream every command in real time"),
    ("PING", "PING [message] — test connectivity"),
    ("RESET", "RESET — reset the connection state"),
    ("SAVE", "SAVE — save to disk synchronously (blocks the server)"),
    ("SELECT", "SELECT index — switch the database"),
    ("SHUTDOWN", "SHUTDOWN [NOSAVE|SAVE] — stop the server"),
    ("SLOWLOG", "SLOWLOG GET|LEN|RESET [n] — inspect the slow log"),
    ("TIME", "TIME — current server time"),
    ("WAIT", "WAIT numreplicas timeout — wait for replication"),
    # Bitmaps
    ("BITCOUNT", "BITCOUNT key [start end] — set bits in a string"),
    ("BITOP", "BITOP AND|OR|XOR|NOT dest source [...] — bitwise operation"),
    ("GETBIT", "GETBIT key offset — the bit at offset"),
    ("SETBIT", "SETBIT key offset value — set the bit at offset"),
)


class CommonCommandsProvider:
    """Static completion provider: common Redis commands, prefix-matched.

    The backend's completion seam (``src/command_runner/completion.py``)
    deliberately ships no provider — implementations are a shell concern —
    and the Tk console never wired one in either. This is the Flet console's
    wiring: a case-insensitive prefix table over :data:`COMMON_COMMANDS`.

    Contract-compliant (completion.py): never raises, dedupes by text,
    best match first, at most ``limit`` candidates, in-memory and fast.
    """

    def __init__(
        self, commands: tuple[tuple[str, str], ...] = COMMON_COMMANDS
    ) -> None:
        self._commands = tuple(commands)

    def candidates(
        self,
        prefix: str,
        *,
        limit: int = DEFAULT_COMPLETION_LIMIT,
    ) -> tuple[CompletionCandidate, ...]:
        """Common commands whose token starts with ``prefix``."""
        if limit <= 0:
            return ()
        needle = (prefix or "").strip().lower()
        out: list[CompletionCandidate] = []
        seen: set[str] = set()
        for command, info in self._commands:
            low = command.lower()
            if low.startswith(needle) and low not in seen:
                seen.add(low)
                out.append(CompletionCandidate(command, info=info, kind="command"))
        # Best match first: exact-case prefix hits, then alphabetical.
        out.sort(key=lambda c: (c.text.lower() != needle, c.text))
        return tuple(out[:limit])


def _normalize_key(raw: str | None) -> str:
    """Canonicalise a Flutter ``keyLabel`` for comparison.

    The runtime forwards ``LogicalKeyboardKey.keyLabel`` (e.g. ``"arrowUp"``,
    ``"Tab"``); lowercasing and stripping separators makes the comparison
    robust to label-format drift across Flet/Flutter versions.
    """
    return (raw or "").lower().replace(" ", "").replace("-", "").replace("_", "")


def _trailing_token_span(line: str) -> tuple[int, int]:
    """Span of the token under an end-of-line cursor (quote-unaware).

    Mirrors the backend's ``_token_span(line, len(line))`` for the only
    cursor position the Flet pane drives (the user types at the end of the
    line); the backend re-parses with shlex at submit time regardless.
    """
    start = len(line)
    while start > 0 and not line[start - 1].isspace():
        start -= 1
    return start, len(line)


class CommandRunnerPane:
    """Flet equivalent of the Tkinter command console (MANIFEST §5 M4).

    Same construction discipline as the other Flet panes: the pane is
    constructible and :meth:`build`-able headless (no page, no disk, no
    network); :meth:`attach` binds it to the live page (loads profiles,
    builds the console + history store lazily, registers the keyboard
    handler) and :meth:`detach` unbinds it when the section is left.

    Injection points for tests/automation: ``setup`` (a prebuilt
    :class:`~src.command_runner.integration.ConsoleSetup`, e.g. with a
    temp-file history store), ``history_path``, ``completion_provider``
    (``None`` disables completion entirely) and ``connect`` (a
    ``profile -> client`` factory replacing the default topology connect).
    """

    def __init__(
        self,
        connection_manager: ConnectionManager | None = None,
        *,
        connect: Callable[[ConnectionProfile], Any] | None = None,
        setup: ConsoleSetup | None = None,
        history_path: str | Path | None = None,
        completion_provider: Any = _UNSET,
        transcript_limit: int | None = None,
    ) -> None:
        self._connection_manager = connection_manager
        self._connect = connect or self._connect_profile
        self._setup = setup
        self._history_path = history_path
        self._completion_provider = completion_provider
        self._transcript_limit = transcript_limit

        # Live session state.
        self._page: ft.Page | None = None
        self._profiles: list[ConnectionProfile] = []
        self._topology_manager: Any | None = None
        self._client: Any | None = None  # injected ``connect`` factory result
        self._profile_label: str | None = None
        self._busy = False  # a command is executing (input locked)
        self._input_focused = False  # focus gate for the global key handler
        # The bound handler stored once: bound methods are fresh objects on
        # every attribute access, so ``is``-comparing them (as detach()
        # must, to avoid clobbering another handler) needs a stable ref.
        self._key_handler = self._on_key_down

        # Transcript painting bookkeeping (incremental: only new chunks
        # become new controls; existing ones are never rebuilt).
        self._rendered = 0
        self._output_controls: list[ft.Control] = []

        # Controls (built in build(); None until then).
        self._root: ft.Column | None = None
        self._profile_dropdown: ft.Dropdown | None = None
        self._connect_button: ft.Control | None = None
        self._disconnect_button: ft.Control | None = None
        self._conn_status: ft.Text | None = None
        self._input: ft.TextField | None = None
        self._send_button: ft.Control | None = None
        self._output_list: ft.ListView | None = None
        self._suggestion_host: ft.Column | None = None
        self._status_text: ft.Text | None = None

    # ------------------------------------------------------------------
    # Backend wiring
    # ------------------------------------------------------------------

    def _ensure_setup(self) -> ConsoleSetup:
        """Build the console on first use (lazy: keeps build() disk-free)."""
        if self._setup is None:
            provider = self._completion_provider
            if provider is _UNSET:
                provider = CommonCommandsProvider()  # type: ignore[assignment]
            kwargs: dict[str, Any] = {}
            if self._transcript_limit is not None:
                kwargs["transcript_limit"] = self._transcript_limit
            self._setup = build_command_console(
                self._get_client,
                history_path=self._history_path,
                completion_provider=provider,
                **kwargs,
            )
        return self._setup

    def _get_client(self) -> Any | None:
        """``() -> redis-like | None`` provider for the executor.

        Consulted per command (integration.py contract), so a reconnect via
        the topology manager is picked up without re-wiring; ``None`` keeps
        the console working and reports "not connected" per command.
        """
        manager = self._topology_manager
        if manager is not None:
            try:
                return manager.client()
            except Exception:  # noqa: BLE001 — provider contract: None = disconnected
                logger.debug("command runner: topology client unavailable", exc_info=True)
                return None
        return self._client

    def close(self) -> None:
        """Flush the history store and release the console (shutdown hook).

        The store autosaves with a ~0.5 s debounce, so an abrupt window
        close can only lose commands typed within the last debounce window;
        this exists for a future app-shutdown hook (Flet 1.x has no reliable
        window-close event — ``page.on_close`` is session expiry).
        """
        if self._setup is not None:
            self._setup.close()

    # ------------------------------------------------------------------
    # Connection management (mirrors the key browser pane)
    # ------------------------------------------------------------------

    def refresh_profiles(self) -> None:
        """Reload the profile list and repaint the header controls."""
        manager = self._connection_manager
        if manager is None:
            self._profiles = []
        else:
            try:
                self._profiles = manager.profiles()
            except ProfileStoreError as exc:
                logger.error("could not load profiles: %s", exc)
                self._profiles = []
        if self._profile_dropdown is not None:
            names = [p.name for p in self._profiles]
            self._profile_dropdown.options = [ft.dropdown.Option(n) for n in names]
            if names and self._profile_dropdown.value not in names:
                self._profile_dropdown.value = names[0]
            elif not names:
                self._profile_dropdown.value = None

    def _selected_profile(self) -> ConnectionProfile | None:
        name = self._profile_dropdown.value if self._profile_dropdown is not None else None
        for profile in self._profiles:
            if profile.name == name:
                return profile
        return None

    def _connect_profile(self, profile: ConnectionProfile) -> Any:
        """Default connect: build a topology manager, verify with PING."""
        from src.connection.ui.manager import TopologyConnectionManager

        manager = TopologyConnectionManager(profile)
        try:
            client = manager.client()
            client.ping()
        except Exception:
            manager.invalidate()
            raise
        self._topology_manager = manager
        self._client = None
        # ``redact`` is str-only (TypeError on a profile object); ``str()``
        # hits the masked ``__repr__`` (t_c01a2621), redact adds the
        # password=/token= layer on top.
        self._profile_label = f"{profile.name} ({redact(str(profile))})"
        return client

    async def _on_connect_click(self, e: Any = None) -> None:
        profile = self._selected_profile()
        if profile is None:
            self._set_status("Select a profile first.", kind="error")
            self._update()
            return
        self._set_status(f"Connecting to {profile.name}…", kind="info")
        self._update()
        try:
            client = await self._run_deferred(self._connect, profile)
        except Exception as exc:  # noqa: BLE001 — surfaced in the status line
            self._set_status(f"Connection failed: {redact(str(exc))}", kind="error")
            self._update()
            return
        # Store the factory result (init contract: ``_client`` holds the
        # injected ``connect`` factory result — same discipline as the key
        # browser pane, which attaches the returned browser). The default
        # ``_connect_profile`` already wired ``_topology_manager`` and
        # ``_profile_label`` itself and leaves ``_client`` None, so only
        # fill in what is still unset.
        if self._client is None and self._topology_manager is None:
            self._client = client
        if self._profile_label is None:
            self._profile_label = f"{profile.name} ({redact(str(profile))})"
        self._set_status(f"Connected — {self._profile_label}", kind="ok")
        self._update()

    def _on_disconnect_click(self, e: Any = None) -> None:
        manager, self._topology_manager = self._topology_manager, None
        self._client = None
        self._profile_label = None
        if manager is not None:
            try:
                manager.invalidate()
            except Exception:  # noqa: BLE001 — best-effort teardown
                logger.debug("command runner: manager invalidate failed", exc_info=True)
        self._set_status("Disconnected.", kind="info")
        self._update()

    # ------------------------------------------------------------------
    # Page lifecycle
    # ------------------------------------------------------------------

    def attach(self, page: ft.Page) -> None:
        """Bind to a live page: load profiles, paint, register keys."""
        self._page = page
        self._ensure_setup()  # history store opens here (lazy from build())
        self.refresh_profiles()
        self._paint_new_chunks()
        # Global keyboard hook (see module docstring for why page-level and
        # why the focus gate below matters). Only the console pane uses it;
        # detach() unregisters it so other sections keep the keys.
        page.on_keyboard_event = self._key_handler
        self._update()

    def detach(self) -> None:
        """Unbind from the page (called when the section is left).

        Clears the focus gate and removes the pane's global keyboard handler
        if it is still the registered one, so keystrokes in other sections
        never drive the console.
        """
        self._input_focused = False
        page = self._page
        if page is not None:
            try:
                if getattr(page, "on_keyboard_event", None) is self._key_handler:
                    page.on_keyboard_event = None
            except Exception:  # noqa: BLE001 — page may be gone
                pass
        self._page = None

    def build(self) -> ft.Control:
        """The pane's control tree (headless-safe, like the other panes)."""
        title = ft.Text(
            "Command Runner",
            size=20,
            weight=ft.FontWeight.BOLD,
        )
        self._conn_status = ft.Text(
            "Not connected",
            size=12,
            color=_STATUS_COLORS["info"],
            italic=True,
        )
        self._profile_dropdown = ft.Dropdown(
            label="Profile",
            width=220,
            options=[],
            text_size=13,
        )
        self._connect_button = ft.FilledButton(
            "Connect",
            on_click=self._on_connect_click,
        )
        self._disconnect_button = ft.OutlinedButton(
            "Disconnect",
            on_click=self._on_disconnect_click,
        )
        header = ft.Row(
            [
                title,
                ft.Container(expand=True),
                self._conn_status,
                self._profile_dropdown,
                self._connect_button,
                self._disconnect_button,
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        )

        self._output_list = ft.ListView(
            expand=True,
            spacing=0,
            auto_scroll=True,
            auto_scroll_animation=0,
            padding=8,
        )
        self._output_list.controls = [self._empty_hint()]
        output_container = ft.Container(
            expand=True,
            content=self._output_list,
            border_radius=6,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
        )

        self._suggestion_host = ft.Column(spacing=2, visible=False)

        prompt = ft.Text(
            "redis>",
            size=_TEXT_SIZE,
            font_family=_MONO,
            weight=ft.FontWeight.BOLD,
            color=_KIND_STYLES[KIND_ECHO]["color"],
        )
        self._input = ft.TextField(
            label="Command",
            hint_text="Redis command — Enter runs, Tab completes, ↑/↓ recalls history",
            expand=True,
            on_submit=self._on_submit,
            on_change=self._on_input_change,
            on_focus=self._on_input_focus,
            on_blur=self._on_input_blur,
            text_style=ft.TextStyle(font_family=_MONO, size=_TEXT_SIZE),
            border_color=ft.Colors.OUTLINE,
        )
        self._send_button = ft.FilledButton("Run", on_click=self._on_send_click)
        clear_button = ft.OutlinedButton("Clear", on_click=self._on_clear_click)
        input_row = ft.Row(
            [prompt, self._input, self._send_button, clear_button],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
        )

        self._status_text = ft.Text("", size=12, color=_STATUS_COLORS["info"])
        hint = ft.Text(
            "Tab completes · ↑/↓ recalls history · Enter runs · Clear wipes the transcript, not the history",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        footer_row = ft.Row([self._status_text, ft.Container(expand=True), hint])

        self._root = ft.Column(
            [
                header,
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                output_container,
                self._suggestion_host,
                input_row,
                footer_row,
            ],
            expand=True,
            spacing=8,
        )
        return self._root

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def _on_input_change(self, e: Any = None) -> None:
        # Typing dismisses the suggestion strip (Tk popup parity); the
        # strip is only repainted by Tab.
        if self._suggestion_host is not None and self._suggestion_host.visible:
            self._dismiss_suggestions()
            self._update()

    def _on_input_focus(self, e: Any = None) -> None:
        self._input_focused = True

    def _on_input_blur(self, e: Any = None) -> None:
        self._input_focused = False

    async def _on_key_down(self, e: Any) -> None:
        """Global keydown handler (see module docstring for dispatch).

        Gated on the input field's focus; Enter is deliberately ignored
        here — ``TextField.on_submit`` owns submission and handling it in
        both places would run the command twice.
        """
        if not self._input_focused or self._page is None:
            return
        key = _normalize_key(getattr(e, "key", None))
        if self._busy and key not in _ESCAPE:
            return  # one command at a time; Escape still closes the strip
        if key in _ARROW_UP:
            self._recall_previous()
        elif key in _ARROW_DOWN:
            self._recall_next()
        elif key == "tab":
            await self._apply_completion()
        elif key in _ESCAPE:
            self._dismiss_suggestions()
        elif self._suggestion_host is not None and self._suggestion_host.visible:
            self._dismiss_suggestions()

    def _recall_previous(self) -> None:
        setup = self._ensure_setup()
        recalled = setup.console.history_previous(self._input.value if self._input else "")
        if recalled is not None and self._input is not None:
            self._input.value = recalled
            self._dismiss_suggestions()
            self._update()

    def _recall_next(self) -> None:
        setup = self._ensure_setup()
        recalled = setup.console.history_next(self._input.value if self._input else "")
        if recalled is not None and self._input is not None:
            self._input.value = recalled
            self._dismiss_suggestions()
            self._update()

    async def _apply_completion(self) -> None:
        setup = self._ensure_setup()
        line = self._input.value if self._input else ""
        outcome = setup.console.complete(line, len(line))
        if outcome.text != line and self._input is not None:
            self._input.value = outcome.text
        if outcome.candidates:
            self._show_suggestions(outcome.candidates, outcome.selected)
        else:
            self._dismiss_suggestions()
        self._update()
        await self._focus_input()

    def _show_suggestions(
        self,
        candidates: tuple[CompletionCandidate, ...],
        selected: CompletionCandidate | None,
    ) -> None:
        # ``ConsoleSession.complete`` marks the inserted candidate (a
        # ``CompletionCandidate``, not an index) — resolve it to a row so
        # the strip highlights what was inserted (Tk popup parity).
        selected_index = -1
        if selected is not None:
            selected_index = next(
                (
                    i
                    for i, cand in enumerate(candidates)
                    if cand is selected or cand.text == selected.text
                ),
                -1,
            )
        rows: list[ft.Control] = []
        for index, cand in enumerate(candidates):
            label = cand.display if cand.display is not None else cand.text
            rows.append(
                ft.Container(
                    on_click=lambda e, c=cand: self._insert_candidate(c),
                    ink=True,
                    border_radius=4,
                    padding=ft.Padding(left=8, top=2, right=8, bottom=2),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if index == selected_index else None,
                    content=ft.Row(
                        [
                            ft.Text(
                                label,
                                size=12,
                                font_family=_MONO,
                                weight=ft.FontWeight.BOLD if index == selected_index else ft.FontWeight.NORMAL,
                            ),
                            ft.Text(
                                cand.info or "",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                italic=True,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                    ),
                )
            )
        assert self._suggestion_host is not None
        self._suggestion_host.controls = rows
        self._suggestion_host.visible = True

    def _dismiss_suggestions(self) -> None:
        if self._suggestion_host is not None and self._suggestion_host.visible:
            self._suggestion_host.controls = []
            self._suggestion_host.visible = False

    async def _insert_candidate(self, cand: CompletionCandidate) -> None:
        """Click-to-insert (Tk popup parity): replace the trailing token."""
        if self._input is None:
            return
        line = self._input.value or ""
        start, end = _trailing_token_span(line)
        self._input.value = line[:start] + cand.text + line[end:]
        self._dismiss_suggestions()
        self._update()
        await self._focus_input()

    async def _focus_input(self) -> None:
        if self._input is not None:
            try:
                await self._input.focus()
            except Exception:  # noqa: BLE001 — headless/no-session: no-op
                pass

    async def _on_submit(self, e: Any = None) -> None:
        await self._submit_line(self._input.value if self._input else "")

    async def _on_send_click(self, e: Any = None) -> None:
        await self._submit_line(self._input.value if self._input else "")

    async def _submit_line(self, line: str) -> None:
        if self._busy:
            return
        setup = self._ensure_setup()
        if self._input is not None:
            self._input.value = ""
        self._dismiss_suggestions()
        self._busy = True
        if self._send_button is not None:
            self._send_button.disabled = True
        self._update()
        try:
            # submit() never raises for expected failures (executor
            # contract); the to_thread hop keeps slow commands off the UI
            # thread, and the deferred-repaint discipline from the key
            # browser pane keeps intermediate repaints out of the way.
            await self._run_deferred(setup.console.submit, line)
        finally:
            self._busy = False
            if self._send_button is not None:
                self._send_button.disabled = False
        self._paint_new_chunks()
        self._update()

    def _on_clear_click(self, e: Any = None) -> None:
        setup = self._ensure_setup()
        setup.console.clear_output()
        self._output_controls = []
        self._rendered = 0
        if self._output_list is not None:
            self._output_list.controls = [self._empty_hint()]
        self._set_status("Transcript cleared (history kept).", kind="info")
        self._update()

    # ------------------------------------------------------------------
    # Transcript painting
    # ------------------------------------------------------------------

    def _empty_hint(self) -> ft.Control:
        return ft.Text(
            "No output yet — type a command and press Enter.",
            size=_TEXT_SIZE,
            color=ft.Colors.ON_SURFACE_VARIANT,
            italic=True,
        )

    def _chunk_control(self, chunk: Any) -> ft.Control:
        style = _KIND_STYLES.get(chunk.kind, _DEFAULT_KIND_STYLE)
        return ft.Text(
            chunk.text,
            size=style.get("size", _TEXT_SIZE),
            color=style.get("color", _DEFAULT_KIND_STYLE["color"]),
            weight=style.get("weight"),
            italic=style.get("italic", False),
            font_family=_MONO,
            selectable=True,
        )

    def _paint_new_chunks(self) -> None:
        """Append only chunks not yet painted (incremental transcript)."""
        setup = self._ensure_setup()
        transcript = setup.console.transcript
        new = transcript[self._rendered :]
        self._rendered = len(transcript)
        if not new:
            return
        for chunk in new:
            self._output_controls.append(self._chunk_control(chunk))
        if self._output_list is not None:
            self._output_list.controls = list(self._output_controls)

    # ------------------------------------------------------------------
    # Shared helpers (same discipline as the key browser pane)
    # ------------------------------------------------------------------

    async def _run_deferred(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run a blocking call off the UI thread; repaints stay deferred."""
        return await asyncio.to_thread(fn, *args)

    def _update(self) -> None:
        page = self._page
        if page is not None:
            page.update()

    def _set_status(self, text: str, kind: str = "info") -> None:
        if self._status_text is not None:
            self._status_text.value = text
            self._status_text.color = _STATUS_COLORS.get(kind, _STATUS_COLORS["info"])