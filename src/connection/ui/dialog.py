"""Modal add/edit dialog for Redis connection profiles (MANIFEST M2).

A thin Tk shell around :class:`~src.connection.ui.editor.ConnectionEditorController`:

* **Fields** — profile name, topology (Standalone/Cluster/Sentinel),
  host/port/database, ACL username + masked password (with a show/hide
  toggle), TLS enablement with CA/cert/key file pickers and hostname-
  verification checkbox, socket timeouts, and per-topology controls
  (cluster seeds/retry, Sentinel endpoints/service/ACL).
* **Validation** — pressing *Save* builds the profile through the
  controller; errors appear as a red inline list (``"Field: message"``
  lines) and the dialog stays open. On success ``dialog.result`` holds the
  validated :class:`~src.connection.profiles.ConnectionProfile` and the
  window closes. **Cancel** (or Escape / the window close box) leaves
  ``result`` as ``None`` — never a partially-built profile.
* **Hooks, not features** — the dialog itself never touches disk and never
  connects to Redis; wire the real backends through the callbacks (the
  ready-made wiring lives in :mod:`src.connection.ui.manager`):

  - ``is_name_taken``  — read-side persistence hook for duplicate-name
    validation (callable or iterable of existing names).
  - ``on_test``        — receives a validated ``ConnectionProfile`` when
    *Test Connection* is pressed; return truthy for success, raise/return
    falsy to show an error. A returned object with ``.ok``/``.message``
    (e.g. :class:`~src.connection.client.ConnectionTestResult`) carries its
    message through to the status label. The button is disabled when no
    hook is given.
  - ``async_test``     — run ``on_test`` in a worker thread so a slow or
    unreachable server never freezes the UI: the button disables, the
    status shows "Testing connection…", and ``after()`` polling reports
    the outcome on the main thread. Default ``False`` keeps the original
    synchronous behaviour.

* **Headless safety** — importing this module never requires Tk
  (``TK_AVAILABLE``); the class only exists when the bindings load, and no
  mainloop/grab is mandatory: tests drive the widgets programmatically on
  the shared offscreen root.

Run standalone with::

    uv run python -m src.connection.ui.dialog
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterable
from typing import Any

from src.connection.profiles import ConnectionProfile, redact
from src.connection.topology import TopologyKind
from src.connection.ui.editor import ConnectionEditorController, ConnectionEditorError

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk
    from tkinter import ttk

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "ConnectionEditorDialog",
    "TK_AVAILABLE",
    "main",
]

#: Combobox labels → topology kinds (display order fixed here).
TOPOLOGY_LABELS: dict[str, TopologyKind] = {
    "Standalone": TopologyKind.STANDALONE,
    "Cluster": TopologyKind.CLUSTER,
    "Sentinel": TopologyKind.SENTINEL,
}

#: Fixed entry width; keeps the dialog comfortable on 1024px-wide screens.
ENTRY_WIDTH = 38

#: Poll interval (ms) while an async connection test runs in its worker.
TEST_POLL_MS = 50

#: Status-label colours per outcome kind.
STATUS_COLORS = {"error": "#b00020", "ok": "#1a7f37", "info": "#555555"}


if TK_AVAILABLE:

    class ConnectionEditorDialog(tk.Toplevel):
        """Add/Edit connection profile dialog returning a validated profile.

        ``result`` is the produced :class:`ConnectionProfile`, or ``None``
        when the user cancelled (Cancel button, Escape, or window close).
        The dialog never touches disk and never connects to Redis — see the
        ``on_test`` / ``is_name_taken`` hooks and the caller-owned save.
        """

        def __init__(
            self,
            master=None,
            *,
            profile: ConnectionProfile | None = None,
            is_name_taken: Callable[[str], bool] | Iterable[str] | None = None,
            on_test: Callable[[ConnectionProfile], Any] | None = None,
            verify_tls_paths: bool = True,
            async_test: bool = False,
        ) -> None:
            if master is None:  # pragma: no cover - manual path uses show()
                master = tk.Tk()
                master.withdraw()
            super().__init__(master)
            self.controller = ConnectionEditorController(
                profile, is_name_taken=is_name_taken, verify_tls_paths=verify_tls_paths
            )
            self._on_test = on_test
            self._async_test = bool(async_test)
            self._test_thread: threading.Thread | None = None
            self._test_poll_id: str | None = None
            self.result: ConnectionProfile | None = None

            editing = self.controller.mode == "edit"
            base = "Edit Redis Connection" if editing else "Add Redis Connection"
            title = (
                f"{base} — {self.controller.original_name}"
                if editing and self.controller.original_name
                else base
            )
            self.title(title)
            self.minsize(440, 320)

            self.entries: dict[str, ttk.Entry] = {}
            self.checks: dict[str, ttk.Checkbutton] = {}
            self._password_visible = False
            self._status_kind = "ok"  # "ok" | "error"

            body = ttk.Frame(self, padding=(12, 8))
            body.pack(fill=tk.BOTH, expand=True)
            body.columnconfigure(0, weight=1)
            self._build_general(body)
            self._build_topology_panels(body)
            self._build_credentials(body)
            self._build_tls(body)
            self._build_advanced(body)
            self._build_actions(body)
            self._sync_from_controller()

            self.protocol("WM_DELETE_WINDOW", self.cancel)
            self.bind("<Escape>", lambda _event: self.cancel())
            self._apply_topology(self.controller.topology)
            self._apply_tls_enabled()
            try:  # modal when the parent can host a grab; never fatal without one
                self.transient(master)
                self.grab_set()
            except tk.TclError:  # pragma: no cover - offscreen/withdrawn parents
                pass

    # -- construction helpers (assigned as methods; kept out of __init__ for
    #    readability, they only run once at dialog build time) ----------------

        def _row(self, parent, row: int, label: str, field: str, *, show: str = "") -> ttk.Entry:
            ttk.Label(parent, text=label).grid(
                row=row, column=0, sticky="w", padx=(0, 8), pady=2
            )
            entry = ttk.Entry(parent, width=ENTRY_WIDTH, show=show)
            entry.grid(row=row, column=1, sticky="we", pady=2)
            self.entries[field] = entry
            return entry

        def _build_general(self, parent) -> None:
            frame = ttk.LabelFrame(parent, text="Connection")
            frame.grid(row=0, column=0, sticky="we", pady=(0, 6))
            frame.columnconfigure(1, weight=1)
            self._row(frame, 0, "Profile name", "name")
            ttk.Label(frame, text="Topology").grid(
                row=1, column=0, sticky="w", padx=(0, 8), pady=2
            )
            self.topology_box = ttk.Combobox(
                frame, state="readonly", values=list(TOPOLOGY_LABELS)
            )
            self.topology_box.grid(row=1, column=1, sticky="w", pady=2)
            self.topology_box.bind("<<ComboboxSelected>>", self._topology_selected)

        def _build_topology_panels(self, parent) -> None:
            holder = ttk.Frame(parent)
            holder.grid(row=1, column=0, sticky="we")
            holder.columnconfigure(0, weight=1)
            self._topology_holder = holder
            self._panels: dict[TopologyKind, ttk.LabelFrame] = {}

            standalone = ttk.LabelFrame(holder, text="Standalone server")
            standalone.columnconfigure(1, weight=1)
            self._row(standalone, 0, "Host", "host")
            self._row(standalone, 1, "Port", "port")
            self._row(standalone, 2, "Database (db)", "db")

            cluster = ttk.LabelFrame(holder, text="Cluster")
            cluster.columnconfigure(1, weight=1)
            self._row(cluster, 0, "Seed nodes (host:port, comma-separated)", "cluster_seeds")
            self._row(cluster, 1, "Retry attempts", "cluster_retry_attempts")

            sentinel = ttk.LabelFrame(holder, text="Sentinel")
            sentinel.columnconfigure(1, weight=1)
            self._row(sentinel, 0, "Sentinels (host:port, comma-separated)", "sentinel_endpoints")
            self._row(sentinel, 1, "Service name", "sentinel_service_name")
            self._row(sentinel, 2, "Sentinel username", "sentinel_username")
            self._row(
                sentinel, 3, "Sentinel password", "sentinel_password", show="*"
            )

            for kind, panel in (
                (TopologyKind.STANDALONE, standalone),
                (TopologyKind.CLUSTER, cluster),
                (TopologyKind.SENTINEL, sentinel),
            ):
                self._panels[kind] = panel
            self._panel_by_field = {
                field: kind
                for kind, fields in (
                    (TopologyKind.STANDALONE, ("host", "port", "db")),
                    (TopologyKind.CLUSTER, ("cluster_seeds", "cluster_retry_attempts")),
                    (
                        TopologyKind.SENTINEL,
                        ("sentinel_endpoints", "sentinel_service_name",
                         "sentinel_username", "sentinel_password"),
                    ),
                )
                for field in fields
            }

        def _build_credentials(self, parent) -> None:
            frame = ttk.LabelFrame(parent, text="ACL credentials")
            frame.grid(row=2, column=0, sticky="we", pady=6)
            frame.columnconfigure(1, weight=1)
            self._row(frame, 0, "Username", "username")
            password = self._row(frame, 1, "Password", "password", show="*")
            self.password_entry = password
            self.show_check = ttk.Checkbutton(
                frame, text="show", command=self.toggle_password_visible
            )
            self.show_check.grid(row=1, column=2, sticky="w", padx=(4, 0))

        def _build_tls(self, parent) -> None:
            frame = ttk.LabelFrame(parent, text="TLS")
            frame.grid(row=3, column=0, sticky="we", pady=6)
            frame.columnconfigure(1, weight=1)
            self._check(frame, 0, "Use TLS", "tls_enabled", command=self._apply_tls_enabled)
            self._check(frame, 1, "Verify server hostname", field="tls_check_hostname")
            self._tls_path_rows: dict[str, ttk.Entry] = {}
            for row, (field, label) in enumerate(
                (("tls_ca_certs", "CA certificate"),
                 ("tls_certfile", "Client certificate"),
                 ("tls_keyfile", "Client key")), start=2
            ):
                entry = self._row(frame, row, label, field)
                browse = ttk.Button(
                    frame, text="Browse…", width=9,
                    command=lambda f=field: self._browse(f),
                )
                browse.grid(row=row, column=2, sticky="w", padx=(4, 0))
                self._tls_path_rows[field] = entry

        def _check(self, parent, row: int, label: str, field: str = "", *, command=None) -> ttk.Checkbutton:
            check = ttk.Checkbutton(parent, text=label, command=command)
            check.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
            if field:
                self.checks[field] = check
            return check

        def _build_advanced(self, parent) -> None:
            frame = ttk.LabelFrame(parent, text="Timeouts (seconds, blank = default)")
            frame.grid(row=4, column=0, sticky="we", pady=6)
            frame.columnconfigure(1, weight=1)
            self._row(frame, 0, "Socket timeout", "socket_timeout")
            self._row(frame, 1, "Connect timeout", "socket_connect_timeout")

        def _build_actions(self, parent) -> None:
            self.status_label = ttk.Label(
                parent, text="", foreground="#b00020", justify=tk.LEFT, wraplength=520
            )
            self.status_label.grid(row=5, column=0, sticky="w", pady=(2, 4))
            actions = ttk.Frame(parent)
            actions.grid(row=6, column=0, sticky="we")
            self.test_button = ttk.Button(
                actions, text="Test Connection", command=self.test_connection
            )
            self.test_button.pack(side=tk.LEFT)
            if self._on_test is None:  # no live-test hook wired (out of scope here)
                self.test_button.configure(state=tk.DISABLED)
            ttk.Button(actions, text="Cancel", command=self.cancel).pack(
                side=tk.RIGHT
            )
            self.save_button = ttk.Button(actions, text="Save", command=self.save)
            self.save_button.pack(side=tk.RIGHT, padx=(0, 8))

        # -- state sync ----------------------------------------------------------

        def _sync_from_controller(self) -> None:
            for field, entry in self.entries.items():
                value = self.controller.get_field(field)
                entry.configure(state=tk.NORMAL)
                entry.delete(0, tk.END)
                if value is not None:
                    entry.insert(0, str(value))
            for field, check in self.checks.items():
                value = bool(self.controller.get_field(field))
                check.state(["selected"] if value else ["!selected"])
            labels = [
                label for label, kind in TOPOLOGY_LABELS.items()
                if kind is self.controller.topology
            ]
            self.topology_box.set(labels[0] if labels else "")

        def _pull_to_controller(self) -> None:
            for field, entry in self.entries.items():
                self.controller.set_field(field, entry.get())
            for field, check in self.checks.items():
                self.controller.set_field(field, check.instate(["selected"]))

    # -- behaviour -----------------------------------------------------------------

        def _topology_selected(self, _event=None) -> None:
            label = self.topology_box.get()
            kind = TOPOLOGY_LABELS.get(label)
            if kind is not None:
                self.controller.set_topology(kind)
                self._apply_topology(kind)
                self._set_status("")

        def _apply_topology(self, kind: TopologyKind) -> None:
            for panel in self._panels.values():
                panel.grid_forget()
            self._panels[kind].grid(row=0, column=0, sticky="we")

        def toggle_password_visible(self) -> None:
            """Flip the password field between masked and readable text."""
            self._password_visible = not self._password_visible
            self.password_entry.configure(show="" if self._password_visible else "*")

        def _apply_tls_enabled(self) -> None:
            enabled = self.checks["tls_enabled"].instate(["selected"])
            state = tk.NORMAL if enabled else tk.DISABLED
            for entry in self._tls_path_rows.values():
                entry.configure(state=state)
            self.checks["tls_check_hostname"].configure(
                state=tk.NORMAL if enabled else tk.DISABLED
            )

        def _browse(self, field: str) -> None:  # pragma: no cover - interactive path
            from tkinter import filedialog

            path = filedialog.askopenfilename(parent=self, title="Select file")
            if path:
                entry = self.entries[field]
                entry.configure(state=tk.NORMAL)
                entry.delete(0, tk.END)
                entry.insert(0, path)

        def _set_status(self, message: str, *, error: bool = True) -> None:
            self._set_status_kind("error" if error else "ok", message)

        def _set_status_kind(self, kind: str, message: str) -> None:
            self._status_kind = kind
            self.status_label.configure(
                text=message, foreground=STATUS_COLORS.get(kind, STATUS_COLORS["error"])
            )

        def _format_errors(self, errors: dict[str, str]) -> str:
            names = {
                "name": "Name", "host": "Host", "port": "Port", "db": "Database",
                "username": "Username", "password": "Password",
                "tls_ca_certs": "CA certificate", "tls_certfile": "Certificate",
                "tls_keyfile": "Key", "socket_timeout": "Socket timeout",
                "socket_connect_timeout": "Connect timeout",
                "cluster_seeds": "Seed nodes", "cluster_retry_attempts": "Retry attempts",
                "sentinel_endpoints": "Sentinels",
                "sentinel_service_name": "Service name",
                "_model": "Profile",
            }
            lines = [
                f"{names.get(field, field.title())}: {message}"
                for field, message in errors.items()
            ]
            return "\n".join(lines)

        # -- actions --------------------------------------------------------------

        def save(self) -> ConnectionProfile | None:
            """Validate the form; on success set ``result`` and close.

            Returns the profile (or ``None`` when the form is invalid — the
            dialog then stays open with the errors shown inline).
            """
            self._pull_to_controller()
            try:
                self.result = self.controller.build_profile()
            except ConnectionEditorError as exc:
                self._set_status(self._format_errors(exc.errors))
                return None
            self.destroy()
            return self.result

        def test_connection(self) -> Any:
            """Validate, then run the injected ``on_test`` hook.

            Synchronous by default: the hook runs on the main thread and
            the outcome is reported immediately. With ``async_test=True``
            the hook runs in a worker thread — the button disables, the
            status shows "Testing connection…", and ``after()`` polling
            reports the outcome on the main thread, so a slow or
            unreachable server never freezes the UI.

            Live Redis testing is *not* implemented here; the hook owner
            decides what "test" means (and its errors are shown redacted —
            authentication failures can carry credentials).
            """
            if self._on_test is None:  # pragma: no cover - button disabled
                return None
            self._pull_to_controller()
            try:
                profile = self.controller.build_profile()
            except ConnectionEditorError as exc:
                self._set_status(self._format_errors(exc.errors))
                return None
            if self._async_test:
                self._start_async_test(profile)
                return None
            try:
                outcome = self._on_test(profile)
            except Exception as exc:  # surface hook failures, redacted
                self._set_status(f"Test failed: {redact(str(exc))[:200]}")
                return None
            return self._report_test_outcome(outcome)

        def _report_test_outcome(self, outcome: Any) -> Any:
            """Render a hook outcome: ``False``/``.ok is False`` fails, else succeeds.

            Objects carrying ``.message`` (e.g.
            :class:`~src.connection.client.ConnectionTestResult`) put their
            message on the status label; plain hooks keep the original
            fixed wording. Returns the outcome on success, ``None`` on failure.
            """
            ok = getattr(outcome, "ok", outcome)
            detail = getattr(outcome, "message", None)
            if ok is False:
                self._set_status(
                    f"Test failed: {detail}" if detail else "Test failed."
                )
                return None
            self._set_status(detail or "Connection test succeeded.", error=False)
            return outcome

        def _start_async_test(self, profile: ConnectionProfile) -> None:
            """Run ``on_test`` off the main thread; report via ``after()`` polling.

            The worker thread only fills local boxes — it never touches Tk
            widgets (tkinter-suite-hygiene: no cross-thread Tcl access).
            """
            self.test_button.configure(state=tk.DISABLED)
            self._set_status_kind("info", "Testing connection…")
            boxes: dict[str, list] = {"outcome": [], "error": []}

            def worker() -> None:
                try:
                    boxes["outcome"].append(self._on_test(profile))
                except BaseException as exc:  # noqa: BLE001 - reported on main thread
                    boxes["error"].append(exc)

            self._test_thread = threading.Thread(
                target=worker, daemon=True, name="connection-test"
            )
            self._test_thread.start()
            self._poll_async_test(boxes)

        def _poll_async_test(self, boxes: dict[str, list]) -> None:
            """Main-thread poller: re-arm while the worker runs, else report."""
            thread = self._test_thread
            if thread is not None and thread.is_alive():
                try:
                    self._test_poll_id = self.after(
                        TEST_POLL_MS, lambda: self._poll_async_test(boxes)
                    )
                except tk.TclError:  # dialog destroyed mid-test
                    self._test_poll_id = None
                return
            self._test_poll_id = None
            try:
                if not self.winfo_exists():
                    return  # user closed the dialog while the test ran
                self.test_button.configure(state=tk.NORMAL)
            except tk.TclError:
                return
            if boxes["error"]:
                self._set_status(
                    f"Test failed: {redact(str(boxes['error'][0]))[:200]}"
                )
                return
            self._report_test_outcome(boxes["outcome"][0] if boxes["outcome"] else None)

        def cancel(self) -> None:
            """Abort: ``result`` stays ``None``; the window closes."""
            self.result = None
            self.destroy()

        @classmethod
        def show(
            cls,
            master=None,
            *,
            profile: ConnectionProfile | None = None,
            is_name_taken: Callable[[str], bool] | Iterable[str] | None = None,
            on_test: Callable[[ConnectionProfile], Any] | None = None,
            verify_tls_paths: bool = True,
            async_test: bool = False,
        ) -> ConnectionProfile | None:
            """Run the dialog modally and return the profile, or ``None``.

            With no ``master`` a private hidden root is created for the
            duration — host applications should pass their own root instead.
            """
            owns_root = master is None
            if owns_root:  # pragma: no cover - manual/desktop path
                master = tk.Tk()
                master.withdraw()
            try:
                dialog = cls(
                    master,
                    profile=profile,
                    is_name_taken=is_name_taken,
                    on_test=on_test,
                    verify_tls_paths=verify_tls_paths,
                    async_test=async_test,
                )
                dialog.deiconify()  # the window only maps here; __init__ stays headless-safe
                master.wait_window(dialog)
                return dialog.result
            finally:
                if owns_root:  # pragma: no cover - manual/desktop path
                    with contextlib.suppress(tk.TclError):
                        master.destroy()


def main() -> int:  # pragma: no cover - manual/desktop entry point
    if not TK_AVAILABLE:
        print("tkinter is not available on this interpreter; cannot open the dialog.")
        return 1
    result = ConnectionEditorDialog.show()
    if result is None:
        print("Cancelled.")
        return 130
    print(f"Profile saved (not persisted): {result!r}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
