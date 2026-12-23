"""Headless key-browser session controller (MANIFEST §5 M3 — card t_6f9e116a).

The behaviour core of the key browser, deliberately Tkinter-free so the whole
listing → search/filter → delete loop can be unit-tested without a display
(same layering as :class:`src.command_runner.ui.console.ConsoleSession`).
The Tk view :class:`src.key_browser.ui.tree_view.KeyBrowserTreeView` is a thin
painter over this class, and the Flet view :mod:`src.flet_key_browser` reuses
it verbatim (card t_bf19d6e6); value inspection (``inspect``) and TTL editing
(``edit_ttl``) follow the same never-raise, status-channel contract.

Contract the view (and tests) rely on:

* **Backend-agnostic** — wraps any :class:`src.key_browser.KeyBrowser` via
  :meth:`attach`; ``None`` means "disconnected": every operation degrades to
  a status message instead of raising.
* **Never raises for expected errors** — backend ``KeyBrowserError``s (and
  even unexpected exceptions) land in :attr:`status` for the UI banner; the
  last good tree stays visible so a blip does not blank the screen.
* **Every state change notifies** — after refresh/search/delete the tree is
  rebuilt from the backend result and observers fire, which is how "UI
  updates after deletion and filtering" holds without manual repaint calls.
* **Filtering is delegation** — queries go to ``KeyBrowser.search_keys``
  (substring or Redis-glob); the tree is then rebuilt from the filtered key
  list, so pruning semantics match the backend exactly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ..browser import (
    InvalidKeyOperationError,
    KeyBrowser,
    KeyBrowserError,
    KeyInfo,
    KeyValue,
    SearchMode,
)
from .tree_model import DEFAULT_DELIMITER, TreeNode, build_tree

logger = logging.getLogger(__name__)

__all__ = ["KeyBrowserSession"]

Observer = Callable[["KeyBrowserSession"], None]


class KeyBrowserSession:
    """Observable listing/filter/delete state over a :class:`KeyBrowser`.

    Typical wiring::

        session = KeyBrowserSession()
        view = KeyBrowserTreeView(parent, session)   # subscribes itself
        session.attach(KeyBrowser.connect(host, port))  # auto-refresh + repaint
        session.search("user:", "substring")         # tree shows only matches
        session.select("user:1")
        session.delete_selected()                    # gone from Redis *and* tree

    ``limit`` caps visible results per backend contract (deterministic top-N);
    ``include_metadata`` asks :meth:`KeyBrowser.describe_key` for type/TTL of
    every visible key after each update (opt-in: it costs one round-trip per
    key, the view renders :attr:`key_info` when present).
    """

    def __init__(
        self,
        browser: KeyBrowser | None = None,
        *,
        delimiter: str = DEFAULT_DELIMITER,
        limit: int | None = None,
        include_metadata: bool = False,
        on_update: Observer | None = None,
    ) -> None:
        self._browser = browser
        self._delimiter = delimiter
        self._limit = limit
        self._include_metadata = bool(include_metadata)
        self._observers: list[Observer] = [on_update] if on_update is not None else []

        self._visible_keys: tuple[str, ...] = ()
        self._tree: tuple[TreeNode, ...] = ()
        self._key_info: dict[str, KeyInfo] = {}
        self._query: str | None = None
        self._mode: SearchMode = SearchMode.SUBSTRING
        self._selected: str | None = None
        self._status = "Not connected — call attach()."

    # -- collaborators ---------------------------------------------------------

    @property
    def browser(self) -> KeyBrowser | None:
        """The attached backend, or ``None`` while disconnected."""
        return self._browser

    @property
    def connected(self) -> bool:
        return self._browser is not None

    def attach(self, browser: KeyBrowser | None) -> None:
        """Attach (or swap/clear with ``None``) the backend, then refresh.

        Swapping at runtime is the reconnect flow: filters and observers stay
        in place, only the data source changes. The session never closes the
        browser it was handed — the owner (application shell) does.
        """
        if browser is not None and not isinstance(browser, KeyBrowser):
            raise TypeError(
                "KeyBrowserSession.attach expects a src.key_browser.KeyBrowser "
                f"instance or None, got {type(browser).__name__}"
            )
        self._browser = browser
        self.refresh()

    # -- observers ---------------------------------------------------------------

    def add_observer(self, callback: Observer) -> None:
        """Subscribe to state changes (idempotent per callback)."""
        if callback not in self._observers:
            self._observers.append(callback)

    def remove_observer(self, callback: Observer) -> None:
        """Unsubscribe; silently ignores callbacks that were never added."""
        if callback in self._observers:
            self._observers.remove(callback)

    # -- state (read-only views) ---------------------------------------------------

    @property
    def visible_keys(self) -> "tuple[str, ...]":
        """Keys currently shown (filtered when a filter is active)."""
        return self._visible_keys

    @property
    def tree(self) -> "tuple[TreeNode, ...]":
        """Root nodes built from :attr:`visible_keys`."""
        return self._tree

    @property
    def key_info(self) -> "dict[str, KeyInfo]":
        """Type/TTL snapshots fetched for visible keys (may be empty)."""
        return dict(self._key_info)

    @property
    def filter_query(self) -> "str | None":
        """The active search query, or ``None`` when showing all keys."""
        return self._query

    @property
    def has_filter(self) -> bool:
        return self._query is not None

    @property
    def filter_mode(self) -> SearchMode:
        """Selected :class:`~src.key_browser.SearchMode` (always set)."""
        return self._mode

    @property
    def selected_key(self) -> "str | None":
        """The key the UI has selected, or ``None``."""
        return self._selected

    @property
    def status(self) -> str:
        """One-line human message for the status bar (data or error)."""
        return self._status

    # -- operations ----------------------------------------------------------------

    def select(self, key: "str | None") -> bool:
        """Record the selection; ``True`` if *key* is currently visible.

        Selecting an unknown key is allowed (the view may select a node a
        moment before a refresh lands) but reported and surfaced in status.
        """
        if key is None or key == "":
            self._selected = None
            return False
        self._selected = key
        visible = key in self._visible_keys
        if not visible:
            self._status = f"{key!r} is not in the current view"
        return visible

    def refresh(self) -> "tuple[str, ...]":
        """Re-fetch from the backend (honouring the active filter).

        Returns the visible keys after the refresh. Connection/IO failures
        set :attr:`status`, keep the previous tree, and never raise.
        """
        self._apply()
        return self._visible_keys

    def search(
        self,
        query: "str | None",
        mode: "str | SearchMode | None" = None,
    ) -> bool:
        """Apply *query* as the filter and refresh. ``False`` on bad input.

        An empty/whitespace *query* clears the filter (shows all keys again).
        *mode* accepts ``"substring"`` / ``"glob"`` (or :class:`SearchMode`);
        when omitted the session's current mode is kept.
        """
        parsed_mode = self._mode
        if mode is not None:
            try:
                parsed_mode = SearchMode.parse(mode)
            except InvalidKeyOperationError as exc:
                self._status = f"Invalid search mode: {exc}"
                self._notify()
                return False

        if query is None or not isinstance(query, str) or not query.strip():
            self._query = None
            self._mode = parsed_mode
            return self._apply()

        self._mode = parsed_mode
        self._query = query.strip()
        return self._apply()

    def clear_filter(self) -> bool:
        """Drop an active filter and show all keys again."""
        self._query = None
        return self._apply()

    def delete_key(self, key: str) -> bool:
        """Delete the literal *key*, then refresh so the tree reflects Redis.

        ``True`` only when Redis actually removed the key; a missing key or a
        backend error returns ``False`` with an explanatory :attr:`status`.
        Either way this is the "delete updates the UI" path: the refresh runs
        on success *and* on the idempotent-absent case, so stale rows never
        survive.
        """
        if self._browser is None:
            self._status = "Not connected — nothing to delete."
            self._notify()
            return False
        try:
            removed = self._browser.delete_key(key)
        except KeyBrowserError as exc:
            self._status = f"Delete failed: {exc}"
            self._notify()
            return False
        except Exception as exc:  # defensive: keep the app alive
            logger.exception("unexpected error deleting key %r", key)
            self._status = f"Delete failed: {type(exc).__name__}: {exc}"
            self._notify()
            return False

        if self._selected == key:
            self._selected = None
        # Refresh regardless: Redis is the source of truth for the tree, and
        # the note keeps the *action* in the status line observers repaint.
        self._apply(
            note=(f"Deleted {key!r}" if removed else f"{key!r} did not exist")
        )
        return bool(removed)

    def delete_selected(self) -> bool:
        """Delete :attr:`selected_key`; ``False`` + hint when nothing is set."""
        if not self._selected:
            self._status = "Select a key to delete first."
            self._notify()
            return False
        return self.delete_key(self._selected)

    def describe(self, key: str) -> "KeyInfo | None":
        """Type/TTL snapshot for one key (cached in :attr:`key_info`).

        Returns ``None`` + status message on missing key/backend error —
        detail-pane helper, never raises.
        """
        if self._browser is None:
            self._status = "Not connected — cannot describe keys."
            return None
        try:
            info = self._browser.describe_key(key)
        except KeyBrowserError as exc:
            self._status = f"Describe failed: {exc}"
            return None
        self._key_info[key] = info
        return info

    def inspect(self, key: str) -> "KeyValue | None":
        """Value snapshot (type + TTL + payload) for the value inspector.

        Same never-raise contract as :meth:`describe`: a missing key or a
        backend error lands in :attr:`status` and returns ``None``. On
        success the :attr:`key_info` cache is refreshed so tree rows show
        the new type/TTL without a full re-scan.
        """
        if self._browser is None:
            self._status = "Not connected — cannot inspect keys."
            return None
        try:
            snapshot = self._browser.get_value(key)
        except KeyBrowserError as exc:
            self._status = f"Inspect failed: {exc}"
            return None
        except Exception as exc:  # defensive: keep the app alive
            logger.exception("unexpected error inspecting key %r", key)
            self._status = f"Inspect failed: {type(exc).__name__}: {exc}"
            return None
        self._key_info[key] = KeyInfo(
            name=snapshot.name, key_type=snapshot.key_type, ttl=snapshot.ttl
        )
        return snapshot

    def edit_ttl(self, key: str, seconds: "int | None") -> bool:
        """Edit the expiry of *key*; ``True`` when Redis applied the change.

        ``seconds`` (integer ``>= 1``) sets a new TTL via ``EXPIRE``;
        ``None`` removes the expiry via ``PERSIST`` (make persistent).
        Validation and backend errors land in :attr:`status` and return
        ``False`` — never raises. A successful edit refreshes the cached
        :class:`~src.key_browser.KeyInfo` so the tree's type/TTL column stays
        truthful without a full re-scan (the key set itself is unchanged).
        """
        if self._browser is None:
            self._status = "Not connected — cannot edit TTLs."
            return False
        try:
            if seconds is None:
                changed = self._browser.clear_ttl(key)
                note = (
                    f"Cleared the TTL of {key!r}"
                    if changed
                    else f"{key!r} has no TTL to clear"
                )
            else:
                changed = self._browser.set_ttl(key, seconds)
                note = (
                    f"Set the TTL of {key!r} to {seconds}s"
                    if changed
                    else f"key does not exist: {key!r}"
                )
        except (KeyBrowserError, ValueError) as exc:
            # InvalidKeyOperationError is both — validation + backend errors.
            self._status = f"TTL edit failed: {exc}"
            self._notify()
            return False
        except Exception as exc:  # defensive: keep the app alive
            logger.exception("unexpected error editing TTL of %r", key)
            self._status = f"TTL edit failed: {type(exc).__name__}: {exc}"
            self._notify()
            return False

        if changed:
            info = self._key_info.get(key)
            if info is not None:
                self._key_info[key] = KeyInfo(
                    name=info.name,
                    key_type=info.key_type,
                    ttl=None if seconds is None else seconds,
                )
        self._status = note
        self._notify()
        return changed

    # -- internals -----------------------------------------------------------------

    def _apply(self, *, note: "str | None" = None) -> bool:
        """Fetch visible keys per current filter, rebuild tree, notify.

        ``note`` (optional) prefixes the success status so actions like
        deletion stay visible in the banner after the refresh lands. Returns
        ``True`` when the fetch succeeded ("disconnected" counts as a
        successful empty state).
        """
        if self._browser is None:
            self._visible_keys = ()
            self._tree = ()
            self._key_info = {}
            self._selected = None
            self._status = "Not connected — call attach()."
            self._notify()
            return True

        try:
            if self._query is None:
                keys = tuple(self._browser.list_keys())
                if self._limit is not None:
                    keys = keys[: self._limit]
            else:
                keys = tuple(
                    self._browser.search_keys(self._query, self._mode, limit=self._limit)
                )
        except KeyBrowserError as exc:
            # Keep the last good tree; surface the problem. (Stale-on-error
            # beats blanking the browser on a transient blip.)
            self._status = f"Refresh failed: {exc}"
            self._notify()
            return False
        except Exception as exc:  # defensive backstop, same policy
            logger.exception("unexpected error refreshing key view")
            self._status = f"Refresh failed: {type(exc).__name__}: {exc}"
            self._notify()
            return False

        self._visible_keys = keys
        try:
            self._tree = build_tree(keys, delimiter=self._delimiter)
        except ValueError as exc:  # backend returned something pathological
            self._status = f"Cannot build tree: {exc}"
            self._notify()
            return False

        if self._include_metadata:
            self._fetch_metadata(keys)
        else:
            self._key_info = {}

        if self._query is None:
            self._status = f"{len(keys)} keys"
        else:
            self._status = (
                f"{len(keys)} keys match {self._query!r} ({self._mode.value})"
            )
        if note:
            self._status = f"{note} · {self._status}"
        if self._selected is not None and self._selected not in keys:
            self._selected = None
        self._notify()
        return True

    def _fetch_metadata(self, keys: "tuple[str, ...]") -> None:
        info_map: dict[str, KeyInfo] = {}
        assert self._browser is not None  # caller guarantees connected
        for key in keys:
            try:
                info_map[key] = self._browser.describe_key(key)
            except KeyBrowserError:
                continue  # per-key best effort; the tree stays authoritative
        self._key_info = info_map

    def _notify(self) -> None:
        for observer in list(self._observers):
            observer(self)
