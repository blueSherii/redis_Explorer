"""Tkinter UI for managing Redis connection profiles (MANIFEST M2).

Public surface:

* :class:`ConnectionEditorController` — headless form-state + validation
  (no display needed; import-safe everywhere).
* :class:`ConnectionEditorDialog` — modal Add/Edit dialog returning a
  validated :class:`~src.connection.profiles.ConnectionProfile` or ``None``
  on cancel (only defined when Tk bindings are importable).

Persistence and live-Redis testing are caller concerns: wire the
``is_name_taken`` and ``on_test`` hooks and save through
:func:`src.connection.profiles.save_profiles` yourself.
"""

from src.connection.ui.editor import (
    ConnectionEditorController,
    ConnectionEditorError,
    parse_endpoint_list,
)

__all__ = [
    "ConnectionEditorController",
    "ConnectionEditorError",
    "ConnectionEditorDialog",
    "TK_AVAILABLE",
    "parse_endpoint_list",
]

try:  # the dialog only exists where Tk bindings load
    from src.connection.ui.dialog import ConnectionEditorDialog, TK_AVAILABLE
except ImportError:  # pragma: no cover - Tk-less interpreters
    ConnectionEditorDialog = None  # type: ignore[assignment]
    TK_AVAILABLE = False
