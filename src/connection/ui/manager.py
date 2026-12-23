"""Connection-manager wiring: dialog + persistence + live test (MANIFEST M2).

The editor dialog (:mod:`src.connection.ui.dialog`) deliberately stays
disk-free and network-free. This module is the seam that wires it to the
two real backends:

* **persistence** — :mod:`src.connection.profiles`: atomic
  ``~/.redis_explorer/connections.json`` load/save (schema v1).
* **live testing** — :func:`src.connection.client.test_connection_profile`:
  a real Redis ``PING`` through :class:`~src.connection.topology.TopologyConnectionManager`
  (TLS, ACL, Cluster and Sentinel options included), bounded by
  :data:`~src.connection.client.DEFAULT_TEST_TIMEOUT`.

:class:`ConnectionManager` is headless-safe and fully injectable (store
path, loader/saver, tester), so the whole save/test flow is testable
without Tk or a Redis server. :meth:`ConnectionManager.open_dialog` is
the Tk entry point used by the app shell: it opens the Add/Edit dialog
with the ``is_name_taken`` and ``on_test`` hooks wired, runs the test off
the main thread (``async_test=True``), and persists the profile when the
user saves.

Secret hygiene: the manager never logs profile contents; test verdicts
carry only redacted messages (see :mod:`src.connection.client`).
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from pathlib import Path

from src.connection.client import (
    ConnectionTestError,
    ConnectionTestResult,
    test_connection_profile,
)
from src.connection.profiles import (
    ConnectionProfile,
    ProfileStoreError,
    default_connections_path,
    load_profiles,
    save_profiles,
)

__all__ = ["ConnectionManager"]

logger = logging.getLogger(__name__)


class ConnectionManager:
    """Wires the Add/Edit dialog to the profile store and live Redis testing.

    Parameters are all injectable for tests:

    * ``path``    — connections file (``None`` →
      :func:`~src.connection.profiles.default_connections_path`, i.e.
      ``~/.redis_explorer/connections.json``).
    * ``tester``  — ``Callable[[ConnectionProfile], ConnectionTestResult]``;
      defaults to :func:`~src.connection.client.test_connection_profile`.
    * ``loader`` / ``saver`` — persistence functions with the
      :func:`~src.connection.profiles.load_profiles` /
      :func:`~src.connection.profiles.save_profiles` signatures.
    """

    def __init__(
        self,
        *,
        path: str | Path | None = None,
        tester: Callable[[ConnectionProfile], ConnectionTestResult] | None = None,
        loader: Callable[..., list[ConnectionProfile]] | None = None,
        saver: Callable[..., Path] | None = None,
    ) -> None:
        self._path = Path(path).expanduser() if path is not None else None
        self._tester = tester or test_connection_profile
        self._loader = loader or load_profiles
        self._saver = saver or save_profiles
        self._profiles: list[ConnectionProfile] | None = None

    # -- store access ---------------------------------------------------------

    @property
    def path(self) -> Path:
        """The connections file this manager reads and writes."""
        return self._path if self._path is not None else default_connections_path()

    def reload(self) -> list[ConnectionProfile]:
        """Re-read the store from disk (raises on a corrupt file)."""
        self._profiles = self._loader(self.path)
        return list(self._profiles)

    def profiles(self) -> list[ConnectionProfile]:
        """Known profiles (loaded lazily on first use)."""
        profiles = self._profiles
        if profiles is None:
            profiles = self.reload()
        return list(profiles)

    def is_name_taken(self, name: str) -> bool:
        """Case-insensitive duplicate-name check (the dialog's validation hook)."""
        key = str(name).strip().casefold()
        return any(profile.name.casefold() == key for profile in self.profiles())

    def save_profile(self, profile: ConnectionProfile) -> ConnectionProfile:
        """Merge ``profile`` into the store and persist atomically.

        A same-named entry (case-insensitive) is replaced — that is the
        edit flow; a new name is appended. Store-level validation errors
        (:class:`~src.connection.profiles.ProfileValidationError`) and I/O
        failures propagate to the caller unchanged.
        """
        existing = self.profiles()
        key = profile.name.strip().casefold()
        merged = [p for p in existing if p.name.casefold() != key]
        merged.append(profile)
        self._saver(merged, self.path)
        self._profiles = merged
        logger.debug(
            "saved connection profile %r (%d total) to %s",
            profile.name,
            len(merged),
            self.path,
        )
        return profile

    def delete_profile(self, name: str) -> bool:
        """Remove the profile called *name* (case-insensitive) and persist.

        Returns ``True`` when a profile was removed and the store rewritten,
        ``False`` when no profile carries that name (nothing is written).
        Store-level validation errors (:class:`~src.connection.profiles.
        ProfileValidationError`) and I/O failures propagate to the caller
        unchanged — the in-memory list is only updated after a successful
        save, so a failed delete leaves the store untouched.
        """
        key = str(name).strip().casefold()
        existing = self.profiles()
        remaining = [p for p in existing if p.name.casefold() != key]
        if len(remaining) == len(existing):
            return False
        self._saver(remaining, self.path)
        self._profiles = remaining
        logger.debug(
            "deleted connection profile %r (%d remaining)", name, len(remaining)
        )
        return True

    # -- live testing ----------------------------------------------------------

    def test(self, profile: ConnectionProfile) -> ConnectionTestResult:
        """Run one connection test (real Redis ``PING``; bounded, redacted)."""
        return self._tester(profile)

    # -- dialog wiring ---------------------------------------------------------

    def make_dialog(self, master, *, profile: ConnectionProfile | None = None, async_test: bool = True):
        """Build the Add/Edit dialog with persistence + test hooks wired.

        Returns the constructed :class:`~src.connection.ui.dialog.ConnectionEditorDialog`
        (not shown) — the seam tests drive programmatically. Reloads the
        store first so duplicate-name validation sees current disk state.
        Raises ``RuntimeError`` when Tk bindings are unavailable.
        """
        from src.connection.ui.dialog import ConnectionEditorDialog

        if ConnectionEditorDialog is None:  # pragma: no cover - Tk-less interpreters
            raise RuntimeError(
                "tkinter bindings are unavailable; cannot open the connection dialog"
            )
        self.reload()  # CorruptConnectionsFileError propagates to the caller

        def on_test(candidate: ConnectionProfile) -> ConnectionTestResult:
            result = self._tester(candidate)
            if not result.ok:
                # The dialog renders hook exceptions as "Test failed: <msg>".
                raise ConnectionTestError(result.message)
            return result

        return ConnectionEditorDialog(
            master,
            profile=profile,
            is_name_taken=self.is_name_taken,
            on_test=on_test,
            async_test=async_test,
        )

    def open_dialog(
        self,
        master=None,
        *,
        profile: ConnectionProfile | None = None,
        async_test: bool = True,
        on_error: Callable[[Exception], None] | None = None,
    ) -> ConnectionProfile | None:
        """Open the wired dialog modally; persist the profile when saved.

        Returns the saved :class:`ConnectionProfile`, or ``None`` when the
        user cancelled. Persistence failures (store errors, I/O) are
        reported through ``on_error`` when given, else raised — the dialog
        has already closed by then, so the caller owns presenting them.
        """
        from src.connection.ui.dialog import ConnectionEditorDialog

        if ConnectionEditorDialog is None:  # pragma: no cover - Tk-less interpreters
            raise RuntimeError(
                "tkinter bindings are unavailable; cannot open the connection dialog"
            )
        import tkinter as tk  # noqa: PLC0415 - only needed on the Tk path

        owns_root = master is None
        if owns_root:  # pragma: no cover - manual/desktop path
            master = tk.Tk()
            master.withdraw()
        try:
            try:
                dialog = self.make_dialog(master, profile=profile, async_test=async_test)
            except ProfileStoreError as exc:
                if on_error is None:
                    raise
                on_error(exc)
                return None
            dialog.deiconify()
            master.wait_window(dialog)
            result = dialog.result
        finally:
            if owns_root:  # pragma: no cover - manual/desktop path
                with contextlib.suppress(tk.TclError):
                    master.destroy()
        return self._persist_result(result, on_error)

    def _persist_result(
        self,
        result: ConnectionProfile | None,
        on_error: Callable[[Exception], None] | None,
    ) -> ConnectionProfile | None:
        """Save the dialog result; route failures to ``on_error`` or raise."""
        if result is None:
            return None
        try:
            self.save_profile(result)
        except (ProfileStoreError, OSError) as exc:
            if on_error is None:
                raise
            logger.warning("connection profile save failed: %s", exc)
            on_error(exc)
            return None
        return result