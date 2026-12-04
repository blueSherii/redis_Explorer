"""Export/import UI dialogs and command wiring (MANIFEST §1 Export/Import, §5 M8).

Layering (keeps the Tk surface thin and the flows testable headless):

* :class:`SnapshotService` — adapter between the UI and the backend module
  ``src.command_runner.export_import`` (the file contract lives there).  Redis
  access is injected as small callbacks (``list_keys`` / ``get_value`` /
  ``apply_values``) so this layer never imports a Redis client and can run
  against fakes in tests.
* :class:`DialogHost` — the port the flows talk to: choose paths, select keys,
  show messages, confirm.  :class:`TkDialogHost` implements it with Tkinter;
  tests implement it with fakes.
* :class:`ExportImportFlows` — orchestration for the two user journeys:

  ``export``:  pick keys -> pick output path -> backend export -> report.
  ``import``:  pick snapshot -> validate + preview -> confirm -> apply -> report.

  Flows never raise: every backend/validation failure is surfaced through
  :meth:`DialogHost.show_error` and returned as a :class:`FlowResult`.  Any
  chooser cancellation aborts cleanly with a ``cancelled`` result and no side
  effects.  Flows are synchronous but free of Tk dependencies, so hosts may
  invoke them off the main loop (e.g. ``root.after(...)``, or a worker thread
  marshalling host calls back to the UI thread) when key sets are large.

* Command wiring — :func:`build_commands` returns the two commands keyed by id
  (``export_keys`` / ``import_snapshot``) for registration in the command
  runner / menu system: each :class:`CommandSpec` carries a title and a
  zero-argument callback, which is what both a menu entry and a console
  command line need.

Tkinter is optional at import time (``TK_AVAILABLE``): CI containers and
headless servers may lack the Tcl/Tk bindings entirely, while the flows,
service adapter, selection model, and command wiring must stay importable and
testable there.  When Tk is missing, :class:`KeySelectionDialog` and
:class:`TkDialogHost` are simply not defined (``TK_AVAILABLE is False``); all
user journeys remain usable through alternative :class:`DialogHost`
implementations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional, Sequence

from src.command_runner import export_import

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk
    from tkinter import filedialog, messagebox

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "COMMAND_EXPORT",
    "COMMAND_IMPORT",
    "CommandSpec",
    "DialogHost",
    "ExportImportFlows",
    "FlowResult",
    "ImportPreview",
    "KeySelectionModel",
    "SnapshotService",
    "TK_AVAILABLE",
    "build_commands",
    "default_export_name",
    "run_command",
]

#: Command ids used by the command runner / menu system.
COMMAND_EXPORT = "export_keys"
COMMAND_IMPORT = "import_snapshot"

STATUS_EXPORTED = "exported"
STATUS_IMPORTED = "imported"
STATUS_CANCELLED = "cancelled"
STATUS_ERROR = "error"


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FlowResult:
    """Outcome of one export/import journey (flows never raise)."""

    status: str
    command: str
    path: Optional[str] = None
    key_count: int = 0
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status in (STATUS_EXPORTED, STATUS_IMPORTED)

    @property
    def cancelled(self) -> bool:
        return self.status == STATUS_CANCELLED


@dataclass(frozen=True)
class ImportPreview:
    """Summary of a validated snapshot file, shown before applying it."""

    path: str
    key_count: int
    exported_at: str

    def summary_text(self) -> str:
        return (
            f"Snapshot: {self.path}\n"
            f"Exported at: {self.exported_at}\n"
            f"Keys: {self.key_count}\n\n"
            "Keys that already exist will be overwritten. Import this snapshot?"
        )


def default_export_name(now: Optional[datetime] = None) -> str:
    """Return a timestamped default snapshot filename (UTC, no spaces)."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"redis-snapshot-{stamp}.json"


# ---------------------------------------------------------------------------
# Service adapter (backend contract: src.command_runner.export_import)
# ---------------------------------------------------------------------------


class SnapshotService:
    """Adapter between the dialogs/flows and the export/import backend.

    The Redis side is injected so this layer stays decoupled from whichever
    connection manager owns the live client:

    * ``list_keys() -> list[str]``            — key names to offer for export
    * ``get_value(key) -> JSON-able value``   — one key's value (backend getter)
    * ``apply_values(dict[str, value])``      — write imported values back
    """

    def __init__(
        self,
        *,
        list_keys: Optional[Callable[[], Sequence[str]]] = None,
        get_value: Optional[Callable[[str], object]] = None,
        apply_values: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self._list_keys = list_keys
        self._get_value = get_value
        self._apply_values = apply_values

    # -- export side ---------------------------------------------------------

    def available_keys(self) -> list[str]:
        if self._list_keys is None:
            raise ValueError(
                "No key source is connected. Connect to a Redis instance first."
            )
        keys = list(self._list_keys())
        if not keys:
            raise ValueError("The connected database contains no keys to export.")
        return keys

    def export(self, keys: list[str], path: str) -> None:
        """Write *keys* to *path* via the backend. Raises ``ValueError`` on failure."""
        if self._get_value is None:
            raise ValueError(
                "No value reader is connected. Connect to a Redis instance first."
            )
        try:
            export_import.export_selected_keys(keys, path, get_value_callable=self._get_value)
        except ValueError:
            raise
        except OSError as exc:
            raise ValueError(f"Could not write snapshot file {path!r}: {exc}") from exc

    # -- import side -----------------------------------------------------------

    def preview(self, path: str) -> ImportPreview:
        """Load *path*, validate it, and summarise it without applying anything.

        Raises ``ValueError`` (from the backend's ``validate_snapshot``) when
        the file is missing, malformed, or fails its integrity check.
        """
        data = export_import.import_snapshot(path)
        exported_at = ""
        meta = self._read_metadata(path)
        if meta:
            exported_at = str(meta.get("exported_at", ""))
        return ImportPreview(path=path, key_count=len(data), exported_at=exported_at)

    def apply(self, path: str) -> int:
        """Validate *path* and write its data through ``apply_values``.

        Returns the number of keys applied.  Raises ``ValueError`` when no
        writer is connected or the backend rejects the snapshot.
        """
        if self._apply_values is None:
            raise ValueError(
                "No key writer is connected. Connect to a Redis instance first."
            )
        data = export_import.import_snapshot(path)
        try:
            self._apply_values(dict(data))
        except ValueError:
            raise
        except Exception as exc:  # surface backend/client errors as UI errors
            raise ValueError(f"Failed while writing imported keys: {exc}") from exc
        return len(data)

    @staticmethod
    def _read_metadata(path: str) -> dict:
        try:
            with open(path, "r", encoding="utf-8") as fp:
                return json.load(fp).get("metadata", {}) or {}
        except (OSError, ValueError):  # pragma: no cover - preview detail only
            return {}


# ---------------------------------------------------------------------------
# Key-selection dialog (pure model + thin Tk view)
# ---------------------------------------------------------------------------


@dataclass
class KeySelectionModel:
    """Selection state for the export key picker (display-independent)."""

    available: list[str]
    query: str = ""
    selected: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.available = sorted(self.available)
        self.selected &= set(self.available)

    @property
    def matched(self) -> list[str]:
        """Available keys filtered by a case-insensitive substring query."""
        q = self.query.strip().lower()
        if not q:
            return list(self.available)
        return [k for k in self.available if q in k.lower()]

    def toggle(self, key: str) -> None:
        if key in self.selected:
            self.selected.discard(key)
        else:
            self.selected.add(key)

    def set_all_matching(self, value: bool) -> None:
        """Select/deselect every key currently passing the filter."""
        for key in self.matched:
            if value:
                self.selected.add(key)
            else:
                self.selected.discard(key)

    @property
    def selected_sorted(self) -> list[str]:
        return sorted(self.selected)


# ---------------------------------------------------------------------------
# Dialog host port (display-independent contract)
# ---------------------------------------------------------------------------


class DialogHost:
    """UI services the flows need.  Subclass to fake it in tests."""

    def select_keys(self, available: Sequence[str]) -> Optional[list[str]]:
        raise NotImplementedError

    def choose_export_path(self, suggested_name: str) -> Optional[str]:
        raise NotImplementedError

    def choose_import_path(self) -> Optional[str]:
        raise NotImplementedError

    def show_info(self, title: str, message: str) -> None:
        raise NotImplementedError

    def show_error(self, title: str, message: str) -> None:
        raise NotImplementedError

    def confirm(self, title: str, message: str) -> bool:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Flows
# ---------------------------------------------------------------------------


class ExportImportFlows:
    """The two user journeys, expressed against the :class:`DialogHost` port."""

    def __init__(self, host: DialogHost, service: SnapshotService) -> None:
        self.host = host
        self.service = service

    # -- export ---------------------------------------------------------------

    def run_export(self) -> FlowResult:
        """Select keys, pick a path, write the snapshot, report the outcome."""
        try:
            available = self.service.available_keys()
        except ValueError as exc:
            self.host.show_error("Export failed", str(exc))
            return FlowResult(STATUS_ERROR, COMMAND_EXPORT, message=str(exc))

        keys = self.host.select_keys(available)
        if keys is None:  # chooser cancelled — clean abort, no dialogs.
            return FlowResult(STATUS_CANCELLED, COMMAND_EXPORT)
        if not keys:
            note = "No keys were selected; nothing was exported."
            self.host.show_info("Nothing to export", note)
            return FlowResult(STATUS_CANCELLED, COMMAND_EXPORT, message=note)

        path = self.host.choose_export_path(default_export_name())
        if path is None:
            return FlowResult(STATUS_CANCELLED, COMMAND_EXPORT)

        try:
            self.service.export(keys, path)
        except ValueError as exc:
            self.host.show_error("Export failed", str(exc))
            return FlowResult(STATUS_ERROR, COMMAND_EXPORT, path=path, message=str(exc))
        except Exception as exc:  # never crash the UI loop on surprises
            message = f"Unexpected export error: {exc}"
            self.host.show_error("Export failed", message)
            return FlowResult(STATUS_ERROR, COMMAND_EXPORT, path=path, message=message)

        done = f"Exported {len(keys)} key(s) to:\n{path}"
        self.host.show_info("Export complete", done)
        return FlowResult(STATUS_EXPORTED, COMMAND_EXPORT, path=path, key_count=len(keys))

    # -- import -----------------------------------------------------------------

    def run_import(self) -> FlowResult:
        """Pick a snapshot, preview it, confirm, apply, report the outcome."""
        path = self.host.choose_import_path()
        if path is None:
            return FlowResult(STATUS_CANCELLED, COMMAND_IMPORT)

        try:
            preview = self.service.preview(path)
        except ValueError as exc:
            self.host.show_error("Invalid snapshot", str(exc))
            return FlowResult(STATUS_ERROR, COMMAND_IMPORT, path=path, message=str(exc))
        except Exception as exc:
            message = f"Unexpected error reading snapshot: {exc}"
            self.host.show_error("Invalid snapshot", message)
            return FlowResult(STATUS_ERROR, COMMAND_IMPORT, path=path, message=message)

        if not self.host.confirm("Confirm import", preview.summary_text()):
            note = "Import cancelled; the snapshot was not applied."
            return FlowResult(STATUS_CANCELLED, COMMAND_IMPORT, path=path, message=note)

        try:
            count = self.service.apply(path)
        except ValueError as exc:
            self.host.show_error("Import failed", str(exc))
            return FlowResult(STATUS_ERROR, COMMAND_IMPORT, path=path, message=str(exc))
        except Exception as exc:
            message = f"Unexpected import error: {exc}"
            self.host.show_error("Import failed", message)
            return FlowResult(STATUS_ERROR, COMMAND_IMPORT, path=path, message=message)

        done = f"Imported {count} key(s) from:\n{path}"
        self.host.show_info("Import complete", done)
        return FlowResult(STATUS_IMPORTED, COMMAND_IMPORT, path=path, key_count=count)


# ---------------------------------------------------------------------------
# Command-runner wiring
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandSpec:
    """A command exposed to the command runner / menu system."""

    id: str
    title: str
    callback: Callable[[], FlowResult]


def build_commands(flows: ExportImportFlows) -> dict[str, CommandSpec]:
    """Return the export/import commands keyed by command id.

    Menu systems consume ``spec.title`` + ``spec.callback``; the interactive
    runner dispatches on ``spec.id`` via :func:`run_command`.
    """
    return {
        COMMAND_EXPORT: CommandSpec(COMMAND_EXPORT, "Export Keys\u2026", flows.run_export),
        COMMAND_IMPORT: CommandSpec(COMMAND_IMPORT, "Import Snapshot\u2026", flows.run_import),
    }


def run_command(commands: dict[str, CommandSpec], command_id: str) -> FlowResult:
    """Dispatch *command_id* through the registry (raises ``KeyError`` if unknown)."""
    try:
        spec = commands[command_id]
    except KeyError:
        known = ", ".join(sorted(commands))
        raise KeyError(f"Unknown command {command_id!r}; registered commands: {known}") from None
    return spec.callback()


# ---------------------------------------------------------------------------
# Tkinter implementations (only defined when the binding imported above)
# ---------------------------------------------------------------------------

if TK_AVAILABLE:  # pragma: no cover - class definitions need a real display
    __all__ += ["KeySelectionDialog", "TkDialogHost"]

    class KeySelectionDialog(tk.Toplevel):
        """Modal picker: check the keys to export from the connected database.

        The widget wiring needs a live Tk root; every decision it makes
        (filter, toggle, select-all) lives in :class:`KeySelectionModel`,
        which *is* fully covered headless.
        ``src/tests/test_export_import_ui.py`` exercises this class
        end-to-end wherever Tk can open a window.
        """

        def __init__(self, parent: tk.Misc, available: Iterable[str]) -> None:
            super().__init__(parent)
            self.title("Select keys to export")
            self.model = KeySelectionModel(available=list(available))
            self.result: Optional[list[str]] = None

            top = tk.Frame(self)
            top.pack(fill="x", padx=8, pady=(8, 4))
            tk.Label(top, text="Filter:").pack(side="left")
            self.filter_var = tk.StringVar()
            entry = tk.Entry(top, textvariable=self.filter_var)
            entry.pack(side="left", fill="x", expand=True)
            entry.bind("<KeyRelease>", lambda _e: self.refresh())
            entry.focus_set()

            self.listbox = tk.Listbox(self, selectmode="extended", exportselection=False)
            self.listbox.pack(fill="both", expand=True, padx=8, pady=4)
            # Toggle the clicked row directly: click semantics of a checklist,
            # independent of Tk's internal selection/anchor machinery.
            self.listbox.bind("<Button-1>", self._on_click)

            buttons = tk.Frame(self)
            buttons.pack(fill="x", padx=8, pady=(0, 8))
            tk.Button(buttons, text="Select all", command=self._select_all).pack(side="left")
            tk.Button(buttons, text="Select none", command=self._select_none).pack(side="left")
            tk.Button(buttons, text="Cancel", command=self._cancel).pack(side="right")
            tk.Button(buttons, text="Export", command=self._accept).pack(side="right", padx=(0, 6))

            self.protocol("WM_DELETE_WINDOW", self._cancel)
            self.bind("<Escape>", lambda _e: self._cancel())
            self.refresh()

        # -- view refresh ----------------------------------------------------

        def refresh(self) -> None:
            """Rebuild the listbox from the model (filter may have changed)."""
            self.model.query = self.filter_var.get()
            selected = set(self.model.selected)
            self.listbox.delete(0, "end")
            for key in self.model.matched:
                mark = "\u2611 " if key in selected else "\u2610 "
                self.listbox.insert("end", mark + key)

        def _on_click(self, event):  # returns "break" to Tk's binding machinery
            row = self.listbox.nearest(event.y)
            matched = self.model.matched
            if 0 <= row < len(matched):
                self.model.toggle(matched[row])
                self.refresh()
            return "break"  # suppress Tk's own highlight/anchor handling

        def _select_all(self) -> None:
            self.model.query = self.filter_var.get()
            self.model.set_all_matching(True)
            self.refresh()

        def _select_none(self) -> None:
            self.model.query = self.filter_var.get()
            self.model.set_all_matching(False)
            self.refresh()

        def _accept(self) -> None:
            self.result = self.model.selected_sorted
            self.destroy()

        def _cancel(self) -> None:
            self.result = None
            self.destroy()

    class TkDialogHost(DialogHost):
        """:class:`DialogHost` backed by Tkinter dialogs owned by *root*."""

        def __init__(self, root: tk.Misc) -> None:
            self.root = root

        def select_keys(self, available: Sequence[str]) -> Optional[list[str]]:
            dialog = KeySelectionDialog(self.root, available)
            dialog.transient(self.root)
            dialog.grab_set()
            self.root.wait_window(dialog)
            return dialog.result

        def choose_export_path(self, suggested_name: str) -> Optional[str]:
            return filedialog.asksaveasfilename(
                parent=self.root,
                title="Export keys to JSON snapshot",
                defaultextension=".json",
                initialfile=suggested_name,
                filetypes=[("JSON snapshot", "*.json"), ("All files", "*.*")],
            ) or None

        def choose_import_path(self) -> Optional[str]:
            return filedialog.askopenfilename(
                parent=self.root,
                title="Import JSON snapshot",
                filetypes=[("JSON snapshot", "*.json"), ("All files", "*.*")],
            ) or None

        def show_info(self, title: str, message: str) -> None:
            messagebox.showinfo(title, message, parent=self.root)

        def show_error(self, title: str, message: str) -> None:
            messagebox.showerror(title, message, parent=self.root)

        def confirm(self, title: str, message: str) -> bool:
            return messagebox.askyesno(title, message, parent=self.root)
