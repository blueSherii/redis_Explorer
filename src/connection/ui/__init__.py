"""Tkinter UI for managing Redis connection profiles (MANIFEST M2).

Public surface:

* :class:`ConnectionEditorController` — headless form-state + validation
  (no display needed; import-safe everywhere).
* :class:`ConnectionEditorDialog` — modal Add/Edit dialog returning a
  validated :class:`~src.connection.profiles.ConnectionProfile` or ``None``
  on cancel (only defined when Tk bindings are importable).
* :class:`ConnectionManager` — the wiring seam (card t_08af60df): dialog +
  persistence (:mod:`src.connection.profiles`) + live Redis testing
  (:mod:`src.connection.client`). Headless-safe and injectable; the app
  shell calls :meth:`ConnectionManager.open_dialog`.

Persistence and live-Redis testing are *not* features of the dialog
itself — :class:`ConnectionManager` owns that wiring.
"""

from src.connection.ui.editor import (
    ConnectionEditorController,
    ConnectionEditorError,
    parse_endpoint_list,
)
from src.connection.ui.manager import ConnectionManager

__all__ = [
    "ConnectionEditorController",
    "ConnectionEditorError",
    "ConnectionEditorDialog",
    "ConnectionManager",
    "TK_AVAILABLE",
    "parse_endpoint_list",
]

try:  # the dialog only exists where Tk bindings load
    from src.connection.ui.dialog import ConnectionEditorDialog, TK_AVAILABLE
except ImportError:  # pragma: no cover - Tk-less interpreters
    ConnectionEditorDialog = None  # type: ignore[assignment]
    TK_AVAILABLE = False
