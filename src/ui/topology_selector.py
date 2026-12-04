"""Topology selector for the Redis Explorer connection UI (MANIFEST §1–§4).

Lets the user choose **Standalone**, **Redis Cluster** or **Sentinel** and
configure the fields relevant to each topology — host/port, seed nodes,
Sentinel service name, TLS, ACL username and password — then produces a
:class:`~src.connection.topology.ConnectionConfig` and builds the matching
:class:`~src.connection.topology.TopologyConnectionManager`.

Layering (same pattern as ``src/visualization/dashboard.py``):

* :class:`TopologySelectorController` — pure-Python form-state model. It owns
  the raw field values, assembles the flat profile dict
  ``ConnectionConfig.from_dict`` consumes, validates through the topology
  module itself (single source of truth for what is legal), and can create a
  manager with injectable client factories. Runs everywhere, no display.
* :class:`TopologySelectorFrame` — thin Tk view. The topology radio group is
  built first and is always visible above the fields and the Connect action,
  so the chosen topology is explicit *before* connecting. Switching radios
  swaps only the topology-specific field panel; common fields (name, TLS,
  credentials) persist across switches.
* :class:`ConnectionDialog` — modal wrapper returning the produced config.

Headless safety: ``tkinter`` import is guarded (``TK_AVAILABLE``); importing
this module, using the controller and running the test suite need no display
and start no Tk mainloop.

Run standalone with::

    uv run python -m src.ui.topology_selector
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from src.connection.topology import (
    ConnectionConfig,
    TopologyConfigError,
    TopologyConnectionManager,
    TopologyKind,
)

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk
    from tkinter import ttk

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    TK_AVAILABLE = False

__all__ = [
    "TOPOLOGY_CHOICES",
    "TopologySelectorController",
    "TopologySelectorFrame",
    "ConnectionDialog",
    "TK_AVAILABLE",
    "parse_endpoint_list",
    "main",
]

#: Display order of the topology radio buttons.
TOPOLOGY_CHOICES: tuple[tuple[str, TopologyKind], ...] = (
    ("Standalone", TopologyKind.STANDALONE),
    ("Cluster", TopologyKind.CLUSTER),
    ("Sentinel", TopologyKind.SENTINEL),
)

#: Separators accepted between ``host:port`` endpoints in one text field.
_ENDPOINT_SEP_RE = re.compile(r"[,\s;]+")

DEFAULT_HOST = "localhost"
DEFAULT_PORT = "6379"
DEFAULT_DB = "0"


def parse_endpoint_list(text: str | list | tuple | None) -> list[str]:
    """Split a UI text field into endpoint strings.

    Accepts ``"a:1, b:2"``, newline/semicolon-separated lists, or an already
    split sequence. Each item is still validated by ``Endpoint.parse`` when
    the config is built, so this stays intentionally dumb.
    """
    if text is None:
        return []
    if isinstance(text, (list, tuple)):
        return [str(item).strip() for item in text if str(item).strip()]
    return [piece for piece in _ENDPOINT_SEP_RE.split(str(text).strip()) if piece]


def _clean(value: Any) -> str | None:
    """Trim a UI value; empty string/None collapse to ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_int(value: Any) -> Any:
    """Coerce digit-only UI strings to ``int``; anything else passes through
    untouched so ``ConnectionConfig`` reports it with its own clear message."""
    if isinstance(value, bool) or isinstance(value, int):
        return value
    text = str(value).strip() if value is not None else ""
    return int(text) if text.lstrip("+-").isdigit() else value


class TopologySelectorController:
    """GUI-agnostic state for the connection topology form.

    Field values are kept as raw strings (exactly what Tk vars hold); all
    typing and validation happens in :meth:`build_config`, which delegates to
    :class:`ConnectionConfig` so the UI never grows a second rulebook.
    """

    #: Every field name the view may read/write.
    FIELDS = (
        "name",
        "host",
        "port",
        "db",
        "username",
        "password",
        "tls_enabled",
        "tls_ca_certs",
        "cluster_seeds",
        "cluster_retry_attempts",
        "sentinel_endpoints",
        "sentinel_service_name",
    )

    def __init__(
        self,
        topology: str | TopologyKind = TopologyKind.STANDALONE,
        *,
        on_topology_change: Callable[[TopologyKind], None] | None = None,
    ) -> None:
        self._values: dict[str, Any] = {
            "name": "",
            "host": DEFAULT_HOST,
            "port": DEFAULT_PORT,
            "db": DEFAULT_DB,
            "username": "",
            "password": "",
            "tls_enabled": False,
            "tls_ca_certs": "",
            "cluster_seeds": "",
            "cluster_retry_attempts": "",
            "sentinel_endpoints": "",
            "sentinel_service_name": "",
        }
        self._on_topology_change = on_topology_change
        # Initial kind is set without emitting a change event.
        self._topology = TopologyKind.parse(topology)

    # -- topology selection --------------------------------------------------

    @property
    def topology(self) -> TopologyKind:
        return self._topology

    @topology.setter
    def topology(self, value: str | TopologyKind) -> None:
        kind = TopologyKind.parse(value)  # raises TopologyConfigError
        changed = getattr(self, "_topology", None) != kind
        self._topology = kind
        if changed and self._on_topology_change is not None:
            self._on_topology_change(kind)

    @property
    def topology_name(self) -> str:
        return self._topology.value

    def set_topology(self, value: str | TopologyKind) -> None:
        """Named setter (equivalent to ``controller.topology = value``)."""
        self.topology = value

    # -- field access ----------------------------------------------------------

    def set_field(self, name: str, value: Any) -> None:
        if name not in self.FIELDS:
            raise KeyError(f"unknown selector field {name!r}")
        self._values[name] = value

    def get_field(self, name: str) -> Any:
        if name not in self.FIELDS:
            raise KeyError(f"unknown selector field {name!r}")
        return self._values[name]

    # -- profile assembly ------------------------------------------------------

    def profile(self) -> dict:
        """Assemble the flat profile dict consumed by ``ConnectionConfig.from_dict``.

        Empty optional fields are omitted/None so redis-py kwargs stay minimal;
        TLS file paths are dropped when TLS is off (mirrors the audited M2
        contract). Topology-specific sections appear only for their topology.
        """
        v = self._values
        profile: dict = {
            "name": str(v.get("name") or "").strip(),
            "topology": self.topology.value,
            "host": str(v.get("host") or DEFAULT_HOST).strip(),
            "port": _as_int(v.get("port")),
            "db": _as_int(v.get("db")) if _clean(v.get("db")) is not None else 0,
            "username": _clean(v.get("username")),
            "password": _clean(v.get("password")),
            "tls": bool(v.get("tls_enabled")),
        }
        if profile["tls"]:
            ca = _clean(v.get("tls_ca_certs"))
            if ca is not None:
                profile["tls_ca_certs"] = ca

        if self.topology is TopologyKind.CLUSTER:
            cluster: dict = {"seeds": parse_endpoint_list(v.get("cluster_seeds"))}
            retry = _clean(v.get("cluster_retry_attempts"))
            if retry is not None:
                cluster["retry_attempts"] = _as_int(retry)
            profile["cluster"] = cluster
        elif self.topology is TopologyKind.SENTINEL:
            profile["sentinel"] = {
                "sentinels": parse_endpoint_list(v.get("sentinel_endpoints")),
                "service_name": str(v.get("sentinel_service_name") or "").strip(),
            }
        return profile

    # -- validation / wiring ----------------------------------------------------

    def validate(self) -> list[str]:
        """Return human-readable problems (``[]`` when the form is connectable)."""
        try:
            self.build_config()
        except (TopologyConfigError, ValueError, TypeError) as exc:
            return [str(exc)]
        return []

    def build_config(self) -> ConnectionConfig:
        """Type-check the form into a :class:`ConnectionConfig`.

        Raises ``TopologyConfigError`` (a ``ValueError``) with a UI-safe
        message; the view surfaces it inline instead of connecting.
        """
        return ConnectionConfig.from_dict(self.profile())

    def create_manager(
        self,
        *,
        redis_client_factory: Callable[..., object] | None = None,
        cluster_client_factory: Callable[..., object] | None = None,
        sentinel_factory: Callable[..., object] | None = None,
        on_event: Callable[..., None] | None = None,
    ) -> TopologyConnectionManager:
        """Build the wired :class:`TopologyConnectionManager` for the form."""
        return TopologyConnectionManager(
            self.build_config(),
            redis_client_factory=redis_client_factory,
            cluster_client_factory=cluster_client_factory,
            sentinel_factory=sentinel_factory,
            on_event=on_event,
        )


# ---------------------------------------------------------------------------
# Tk view (only defined when the Tcl/Tk bindings import cleanly)
# ---------------------------------------------------------------------------

if TK_AVAILABLE:

    class TopologySelectorFrame(ttk.LabelFrame):
        """Topology radio group + per-topology fields + Connect action.

        The radio group is gridded in row 0, above every field and above the
        Connect button: the selected topology is always visible before a
        connection is attempted. ``on_connect(config)`` is invoked only for a
        valid form; otherwise the validation message appears in the inline
        status label.
        """

        def __init__(
            self,
            master,
            *,
            controller: TopologySelectorController | None = None,
            on_connect: Callable[[ConnectionConfig], None] | None = None,
        ) -> None:
            super().__init__(master, text="Connect to Redis")
            self.controller = controller or TopologySelectorController()
            self._on_connect = on_connect
            self._vars: dict[str, Any] = {}
            self._last_error_var = tk.StringVar(value="")

            self._build_topology_radios()
            self._build_common_fields()
            self._build_topology_panels()
            self._build_connect_action()

            self._sync_from_controller()
            self._show_panel(self.controller.topology)

        # -- construction ----------------------------------------------------

        def _build_topology_radios(self) -> None:
            header = ttk.Frame(self)
            header.grid(row=0, column=0, sticky="w", padx=8, pady=(6, 2))
            ttk.Label(header, text="Topology:").pack(side=tk.LEFT)
            self.topology_var = tk.StringVar(value=self.controller.topology.value)
            self.topology_buttons: dict[str, ttk.Radiobutton] = {}
            for label, kind in TOPOLOGY_CHOICES:
                button = ttk.Radiobutton(
                    header,
                    text=label,
                    value=kind.value,
                    variable=self.topology_var,
                    command=lambda k=kind: self._topology_chosen(k),
                )
                button.pack(side=tk.LEFT, padx=(8, 0))
                self.topology_buttons[kind.value] = button

        def _entry(self, parent, row: int, label: str, field: str, *, show: str = "") -> ttk.Entry:
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
            var = tk.StringVar(value=str(self.controller.get_field(field)))
            entry = ttk.Entry(parent, textvariable=var, show=show, width=36)
            entry.grid(row=row, column=1, sticky="we", pady=2)
            var.trace_add("write", lambda *_: self.controller.set_field(field, var.get()))
            self._vars[field] = var
            return entry

        def _build_common_fields(self) -> None:
            common = ttk.LabelFrame(self, text="Connection")
            common.grid(row=1, column=0, sticky="we", padx=8, pady=4)
            common.columnconfigure(1, weight=1)
            self._entry(common, 0, "Name", "name")
            self._username_entry = self._entry(common, 1, "ACL username", "username")
            self._password_entry = self._entry(common, 2, "Password", "password", show="*")
            tls_frame = ttk.Frame(common)
            tls_frame.grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))
            self._tls_var = tk.BooleanVar(value=bool(self.controller.get_field("tls_enabled")))
            self._tls_var.trace_add(
                "write", lambda *_: (self.controller.set_field("tls_enabled", bool(self._tls_var.get())), self._tls_toggled())
            )
            ttk.Checkbutton(tls_frame, text="Use TLS", variable=self._tls_var).pack(side=tk.LEFT)
            self._ca_entry = self._entry(common, 4, "TLS CA file", "tls_ca_certs")
            self.common_fields = (self._username_entry, self._password_entry, tls_frame, self._ca_entry)

        def _build_topology_panels(self) -> None:
            row = 2
            self._panels: dict[str, ttk.LabelFrame] = {}

            standalone = ttk.LabelFrame(self, text="Standalone")
            standalone.grid(row=row, column=0, sticky="we", padx=8, pady=4)
            standalone.columnconfigure(1, weight=1)
            self._entry(standalone, 0, "Host", "host")
            self._entry(standalone, 1, "Port", "port")
            self._entry(standalone, 2, "DB", "db")
            self._panels[TopologyKind.STANDALONE.value] = standalone

            cluster = ttk.LabelFrame(self, text="Cluster")
            cluster.grid(row=row, column=0, sticky="we", padx=8, pady=4)
            cluster.columnconfigure(1, weight=1)
            self._entry(cluster, 0, "Seed nodes (host:port, comma-separated)", "cluster_seeds")
            self._entry(cluster, 1, "Retry attempts", "cluster_retry_attempts")
            self._panels[TopologyKind.CLUSTER.value] = cluster

            sentinel = ttk.LabelFrame(self, text="Sentinel")
            sentinel.grid(row=row, column=0, sticky="we", padx=8, pady=4)
            sentinel.columnconfigure(1, weight=1)
            self._entry(sentinel, 0, "Sentinels (host:port, comma-separated)", "sentinel_endpoints")
            self._service_entry = self._entry(sentinel, 1, "Service name", "sentinel_service_name")
            self._panels[TopologyKind.SENTINEL.value] = sentinel

        def _build_connect_action(self) -> None:
            actions = ttk.Frame(self)
            actions.grid(row=99, column=0, sticky="we", padx=8, pady=(6, 8))
            self.connect_button = ttk.Button(actions, text="Connect", command=self.connect)
            self.connect_button.pack(side=tk.LEFT)
            self.status_label = ttk.Label(actions, textvariable=self._last_error_var, foreground="#b00020")
            self.status_label.pack(side=tk.LEFT, padx=(12, 0))

        # -- behaviour ----------------------------------------------------------

        def _topology_chosen(self, kind: TopologyKind) -> None:
            self.controller.topology = kind  # validated; raises on nonsense
            self._show_panel(kind)
            self._last_error_var.set("")

        def _tls_toggled(self) -> None:
            state = tk.NORMAL if bool(self._tls_var.get()) else tk.DISABLED
            self._ca_entry.configure(state=state)

        def _show_panel(self, kind: TopologyKind) -> None:
            for panel in self._panels.values():
                panel.grid_forget()
            # Re-gridding puts the chosen panel on top of the shared grid cell.
            self._panels[kind.value].grid(row=2, column=0, sticky="we", padx=8, pady=4)

        def _sync_from_controller(self) -> None:
            for field, var in self._vars.items():
                value = self.controller.get_field(field)
                var.set("" if value is None else str(value))
            self._tls_var.set(bool(self.controller.get_field("tls_enabled")))
            self.topology_var.set(self.controller.topology.value)
            self._tls_toggled()

        def current_config(self) -> ConnectionConfig:
            """Config from the current form state (raises ``TopologyConfigError``)."""
            return self.controller.build_config()

        def connect(self) -> ConnectionConfig | None:
            """Validate; on success invoke ``on_connect`` and return the config."""
            try:
                config = self.controller.build_config()
            except (TopologyConfigError, ValueError, TypeError) as exc:
                self._last_error_var.set(str(exc))
                return None
            self._last_error_var.set("")
            if self._on_connect is not None:
                self._on_connect(config)
            return config

    class ConnectionDialog(tk.Toplevel):
        """Modal dialog around :class:`TopologySelectorFrame`.

        ``self.result`` is the produced :class:`ConnectionConfig` (``None`` on
        cancel). No mainloop is started by this module; host applications own
        the event loop.
        """

        def __init__(self, master=None, *, controller: TopologySelectorController | None = None) -> None:
            embedded = master is not None
            super().__init__(master if embedded else tk.Tk())
            self.title("New Redis Connection")
            self.result: ConnectionConfig | None = None
            self.selector = TopologySelectorFrame(
                self,
                controller=controller,
                on_connect=self._accept,
            )
            self.selector.pack(fill=tk.BOTH, expand=True)
            ttk.Button(self, text="Cancel", command=self.destroy).pack(anchor="e", padx=8, pady=(0, 8))
            if not embedded:  # pragma: no cover - manual/desktop path
                self.protocol("WM_DELETE_WINDOW", self.destroy)

        def _accept(self, config: ConnectionConfig) -> None:
            self.result = config
            self.destroy()


def main() -> int:  # pragma: no cover - manual/desktop entry point
    if not TK_AVAILABLE:
        print("tkinter is not available on this interpreter; cannot open the dialog.")
        return 1
    root = tk.Tk()
    root.withdraw()
    dialog = ConnectionDialog(root)
    root.wait_window(dialog)
    if dialog.result is not None:
        print(f"Selected topology: {dialog.result.topology.value} -> {dialog.result.to_dict()}")
        return 0
    print("Cancelled.")
    return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
