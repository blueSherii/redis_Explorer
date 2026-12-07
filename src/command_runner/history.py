"""Command-history storage contract (MANIFEST §5 M4).

Backend task t_852ca43f provides a persistent implementation (JSON file on
disk); the console widget consumes only this protocol for ↑/↓ recall. The
store is *not* thread-safe by contract: callers on the UI thread serialize
access, and persistence implementations do their I/O however they like as
long as :meth:`append` stays cheap (see constraints below).

Ordering is part of the contract: :meth:`commands` returns chronological
order, oldest first. The widget walks backwards for ↑ recall — implement a
different order in a custom store and the console history inverts.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)

#: Default cap on retained entries (oldest evicted first). Implementations
#: accept an override; consumers must not assume a larger cap is honoured.
DEFAULT_HISTORY_LIMIT = 200


@runtime_checkable
class HistoryStore(Protocol):
    """Ordered command history with dedup, cap, and persistence hooks.

    Implementations MUST apply these semantics inside :meth:`append`:

    * strip surrounding whitespace; ignore blank lines entirely;
    * drop a command identical to the current newest entry (consecutive
      repeats are never stored twice);
    * evict oldest entries once the cap is exceeded;
    * stay cheap — no blocking I/O on the calling (UI) thread. Persistence
      may be deferred (:meth:`save` flushes explicitly; an implementation
      may also autosave in the background).

    Loading happens at startup and must tolerate a missing/corrupt backing
    file by starting empty rather than raising into the GUI.
    """

    def commands(self) -> tuple[str, ...]:
        """All retained commands, oldest first (snapshot, safe to iterate)."""
        ...

    def append(self, command: str) -> None:
        """Record an attempted command (success or failure both count).

        Applies trim/blank-filter/dedup/cap semantics; idempotent for the
        same consecutive input.
        """
        ...

    def save(self) -> None:
        """Persist current state now. Safe to call repeatedly, including
        when nothing changed; raise only on unrecoverable I/O errors."""
        ...

    def clear(self) -> None:
        """Forget all entries (and persist the clearing if already saved)."""
        ...


# ---------------------------------------------------------------------------
# Persistent implementation (M4 backend, task t_852ca43f)
# ---------------------------------------------------------------------------

#: On-disk payload schema version; bump when the layout changes.
HISTORY_FILE_VERSION = 1


def default_history_path() -> Path:
    """History file used when the app shell does not configure one."""
    return Path.home() / ".redis_explorer" / "command_history.json"


class JsonFileHistoryStore:
    """A :class:`HistoryStore` persisted as a JSON file across sessions.

    * Loads at construction (startup). A missing, unreadable, or corrupt
      backing file starts the store empty — nothing is ever raised into the
      GUI from the load path.
    * :meth:`append` performs no I/O: with ``autosave=True`` (the default)
      it merely (re)schedules a debounced background write, so typing stays
      fluid and the UI thread never waits on disk. ``save()``/``close()``
      flush synchronously for callers that need durability *now*.
    * Writes are atomic (temp file + :func:`os.replace`): a crash mid-save
      loses at most the newest debounced batch, never a half-written file.

    File layout: ``{"version": 1, "commands": ["PING", ...]}`` — oldest
    first, matching :meth:`HistoryStore.commands`.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        limit: int = DEFAULT_HISTORY_LIMIT,
        autosave: bool = True,
        autosave_delay_s: float = 0.5,
    ) -> None:
        self._path = Path(path).expanduser()
        self._limit = max(1, int(limit))
        self._autosave = bool(autosave)
        self._autosave_delay_s = max(0.0, float(autosave_delay_s))
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._dirty = False
        self._commands: list[str] = []
        # Last autosave failure message (dedup: a broken disk must not log
        # one warning per debounce cycle); cleared on the next success.
        self._last_save_error: str | None = None
        self._load()

    # -- introspection ------------------------------------------------------
    @property
    def path(self) -> Path:
        """Backing file this store loads from and saves to."""
        return self._path

    @property
    def limit(self) -> int:
        return self._limit

    def __len__(self) -> int:
        with self._lock:
            return len(self._commands)

    # -- HistoryStore protocol ----------------------------------------------
    def commands(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._commands)

    def append(self, command: str) -> None:
        """Record an attempted command; blank and consecutive-duplicate
        inputs are ignored, the cap evicts oldest first.

        No disk I/O happens here — persistence is debounced to a daemon
        timer (when autosave is on) or deferred to :meth:`save`.
        """
        if not isinstance(command, str):
            return
        command = command.strip()
        if not command:
            return
        with self._lock:
            if self._commands and self._commands[-1] == command:
                return  # consecutive repeat: never stored twice
            self._commands.append(command)
            if len(self._commands) > self._limit:
                del self._commands[: len(self._commands) - self._limit]
            self._dirty = True
            if self._autosave:
                self._schedule_save_locked()

    def save(self) -> None:
        """Atomically write current history to disk. Raises ``OSError``
        only on unrecoverable I/O failure (per the protocol contract)."""
        payload = {
            "version": HISTORY_FILE_VERSION,
            "commands": list(self.commands()),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self._path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # best effort; the original error propagates
            raise
        with self._lock:
            self._dirty = False
            self._last_save_error = None  # a success ends any failure episode

    def clear(self) -> None:
        """Forget all entries; the clearing is persisted through the same
        autosave/save path as appends."""
        with self._lock:
            self._commands.clear()
            self._dirty = True
            if self._autosave:
                self._schedule_save_locked()

    # -- lifecycle ----------------------------------------------------------
    def close(self) -> None:
        """Stop the autosave timer and synchronously flush any pending
        change. Intended for application shutdown; may raise ``OSError``."""
        with self._lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
        if self._dirty:
            self.save()

    # -- internals ----------------------------------------------------------
    def _schedule_save_locked(self) -> None:
        """(Re)arm the debounced background save; caller holds ``_lock``."""
        if self._timer is not None:
            self._timer.cancel()
        timer = threading.Timer(self._autosave_delay_s, self._autosave_now)
        timer.daemon = True  # never keep a closing process alive
        self._timer = timer
        timer.start()

    def _autosave_now(self) -> None:
        with self._lock:
            self._timer = None
        try:
            self.save()
        except OSError as exc:
            # A background write must never crash the app; state stays
            # dirty so the next append/save/close retries the flush. Log
            # once per distinct failure — a broken disk retries every
            # debounce cycle and must not spam the log.
            message = str(exc)
            if message != self._last_save_error:
                logger.warning(
                    "command history autosave to %s failed: %s", self._path, exc
                )
                self._last_save_error = message

    def _load(self) -> None:
        """Best-effort startup load; any problem yields empty history."""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return  # first run: no history file yet is the normal state
        except (OSError, UnicodeDecodeError) as exc:
            # Unreadable/corrupt file: the user loses recall, never the
            # session — but losing persisted history is worth a log line.
            logger.warning(
                "command history file %s could not be read (%s); "
                "starting with empty history",
                self._path,
                exc,
            )
            return
        try:
            payload = json.loads(raw)
            entries = payload["commands"] if isinstance(payload, dict) else payload
            if not isinstance(entries, list):
                raise ValueError("payload has no 'commands' list")
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning(
                "command history file %s is corrupt (%s); "
                "starting with empty history",
                self._path,
                exc,
            )
            return
        restored: list[str] = []
        for item in entries:
            if not isinstance(item, str):
                continue  # skip foreign entries from hand-edited/older files
            command = item.strip()
            if command and (not restored or restored[-1] != command):
                restored.append(command)
        self._commands = restored[-self._limit :]


__all__ = [
    "DEFAULT_HISTORY_LIMIT",
    "HISTORY_FILE_VERSION",
    "HistoryStore",
    "JsonFileHistoryStore",
    "default_history_path",
]
