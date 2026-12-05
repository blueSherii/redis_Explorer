"""Command-runner surface for redis_explorer (MANIFEST §4, owned by core-development).

This package exposes user-facing actions as *named commands* so every entry
point — a GUI menu bar, keyboard shortcuts, or headless automation — reaches
the same implementations:

* :func:`install_export_import_commands` wires the M8 export/import flows
  (see :mod:`src.command_runner.ui.export_import_ui`) into the registry.
* :func:`attach_menus` adds registered commands to a Tk menu that follows the
  established ``add_command(label=..., command=...)`` convention.
* :func:`dispatch` runs a command by id and returns its ``FlowResult``.

The registry is intentionally tiny and import-light: importing this package
never requires Tkinter (the UI module guards its own import); dialog classes
resolve lazily, so headless installs can pass an explicit ``DialogHost``.

Beyond the registry, the package re-exports the **M4 command-runner UI
contract** — the stable interfaces backend and widget workers build against
(definitions live in the modules named below; interface-only, no logic):

* :mod:`src.command_runner.results` — :class:`CommandResult` /
  :class:`CommandStatus`: the structured outcome of one console command.
* :mod:`src.command_runner.executor` — :class:`CommandExecutor`: how the
  console reaches Redis (implemented over the connection abstraction).
* :mod:`src.command_runner.history` — :class:`HistoryStore`: ordered,
  deduplicated, capped command history with persistence hooks.
* :mod:`src.command_runner.completion` — :class:`CompletionProvider` /
  :class:`CompletionCandidate`: ranked Tab-completion candidates.
* :mod:`src.command_runner.widget` — :class:`CommandRunnerUI`: the console
  surface the app shell wires collaborators into and drives headlessly.

And its **integration entry point**: :func:`build_command_console`
(:mod:`src.command_runner.integration`) returns a fully wired console —
startup-restored JSON history shared between executor and widget, Pygments
palette resolution with built-in fallback, non-raising shutdown flush.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .completion import DEFAULT_COMPLETION_LIMIT, CompletionCandidate, CompletionProvider
from .executor import CommandExecutor, CommandRunner, format_reply
from .history import (
    DEFAULT_HISTORY_LIMIT,
    HistoryStore,
    JsonFileHistoryStore,
    default_history_path,
)
from .integration import ConsoleSetup, build_command_console, resolve_tag_styles
from .results import CommandResult, CommandStatus
from .ui.export_import_ui import (
    COMMAND_EXPORT,
    COMMAND_IMPORT,
    CommandSpec,
    DialogHost,
    ExportImportFlows,
    FlowResult,
    SnapshotService,
    build_commands,
)
from .widget import CommandRunnerUI

__all__ = [
    "COMMAND_EXPORT",
    "COMMAND_IMPORT",
    "DEFAULT_COMPLETION_LIMIT",
    "DEFAULT_HISTORY_LIMIT",
    "CommandExecutor",
    "CommandResult",
    "CommandRunner",
    "CommandRunnerUI",
    "CommandSpec",
    "CommandStatus",
    "CompletionCandidate",
    "CompletionProvider",
    "ConsoleSetup",
    "HistoryStore",
    "JsonFileHistoryStore",
    "attach_menus",
    "build_command_console",
    "default_history_path",
    "dispatch",
    "format_reply",
    "get_command",
    "install_export_import_commands",
    "list_commands",
    "register_command",
    "reset_registry",
    "resolve_tag_styles",
]

_registry: dict[str, CommandSpec] = {}


def register_command(spec: CommandSpec, *, force: bool = False) -> None:
    """Add *spec* to the registry.

    Raises :class:`ValueError` if the id is taken unless ``force=True``
    (guards against two modules silently fighting over one command id).
    """
    if spec.id in _registry and not force:
        raise ValueError(
            f"Command {spec.id!r} already registered ({_registry[spec.id].title!r}); "
            "pass force=True to replace it."
        )
    _registry[spec.id] = spec


def get_command(command_id: str) -> CommandSpec | None:
    """Return the command registered under *command_id*, or ``None``."""
    return _registry.get(command_id)


def list_commands() -> tuple[CommandSpec, ...]:
    """All registered commands, sorted by id (stable for menu building)."""
    return tuple(_registry[cid] for cid in sorted(_registry))


def dispatch(command_id: str) -> FlowResult:
    """Run the command *command_id* and return its ``FlowResult``.

    Raises :class:`KeyError` with an actionable message for unknown ids so
    wiring mistakes fail loudly instead of no-opping on a menu click.
    """
    spec = _registry.get(command_id)
    if spec is None:
        known = ", ".join(sorted(_registry)) or "<none registered>"
        raise KeyError(f"Unknown command {command_id!r}. Registered commands: {known}")
    return spec.callback()


def reset_registry() -> None:
    """Drop all registrations. Intended for tests and reconfiguration."""
    _registry.clear()


def install_export_import_commands(
    get_redis_client: Callable[[], Any] | None = None,
    *,
    host: DialogHost | None = None,
    root: Any = None,
    force: bool = False,
) -> Mapping[str, CommandSpec]:
    """Register the export/import commands and return them by id.

    ``get_redis_client`` is an ``() -> redis.Redis | None`` provider owned by
    the connection layer (returns ``None`` while disconnected); the service
    consults it on *every* call, so (re)connections are picked up without
    reinstalling. Omit it in headless tests until that layer exists — flows
    then surface a clear "connect first" error via the host instead of
    crashing.

    Dialog backend, exactly one of:

    * ``host`` — any :class:`DialogHost` implementation (tests, automation);
    * ``root`` — the application's Tk root window; a :class:`TkDialogHost`
      bound to it is built for GUI use.
    """
    service = _service_for_provider(get_redis_client)
    flows = ExportImportFlows(
        host if host is not None else _build_default_host(root), service
    )
    commands = build_commands(flows)
    for spec in commands.values():
        register_command(spec, force=force)
    return dict(commands)


def attach_menus(
    menu: Any, *, command_ids: tuple[str, ...] | None = None
) -> list[tuple[str, str]]:
    """Add registered commands to *menu* (duck-typed ``add_command``).

    Returns ``(id, label)`` pairs added. Menu callbacks dispatch lazily, so a
    later ``install_(..., force=True)`` replaces behaviour without rebuilding
    menus. Raises :class:`KeyError` for ids that are not registered yet — call
    :func:`install_export_import_commands` first.
    """
    ids = tuple(command_ids) if command_ids else (COMMAND_EXPORT, COMMAND_IMPORT)
    added: list[tuple[str, str]] = []
    for command_id in ids:
        spec = _registry.get(command_id)
        if spec is None:
            raise KeyError(
                f"Command {command_id!r} is not registered; call "
                "install_export_import_commands() before attaching menus."
            )
        menu.add_command(label=spec.title, command=_menu_safe(command_id))
        added.append((command_id, spec.title))
    return added


def _menu_safe(command_id: str) -> Callable[[], None]:
    """Menu callback wrapper: never let exceptions reach Tk's mainloop."""

    def _run() -> None:
        result = dispatch(command_id)
        if not result.ok and not result.cancelled:
            # Flows already showed the error dialog; echo keeps non-dialog
            # consumers (logs, headless runs) informed without a second popup.
            print(f"[{command_id}] {result.status}: {result.message}")

    return _run


def _service_for_provider(
    get_redis_client: Callable[[], Any] | None,
) -> SnapshotService:
    """Bridge the connection-layer provider to :class:`SnapshotService` hooks.

    The client must be created with ``decode_responses=True`` (values are
    plain ``str``/``bytes`` JSON scalars; complex types round-trip through the
    backend's canonical JSON encoding).
    """
    if get_redis_client is None:
        return SnapshotService()  # no source wired -> flows report "connect first"

    def _client_or_error(operation: str) -> Any:
        client = get_redis_client()
        if client is None:
            raise ValueError(
                f"Not connected to Redis. Connect first, then retry {operation}."
            )
        return client

    def list_keys() -> list[str]:
        return [str(k) for k in _client_or_error("export").scan_iter("*")]

    def get_value(key: str) -> object:
        return _client_or_error("export").get(key)

    def apply_values(values: dict) -> None:
        client = _client_or_error("import")
        pipe = client.pipeline()
        for key, value in values.items():
            pipe.set(key, value)
        pipe.execute()

    return SnapshotService(
        list_keys=list_keys, get_value=get_value, apply_values=apply_values
    )


def _build_default_host(root: Any) -> DialogHost:
    """Build the Tkinter dialog host for the application's root window."""
    from .ui import export_import_ui as ui

    if not getattr(ui, "TK_AVAILABLE", False) or not hasattr(ui, "TkDialogHost"):
        raise RuntimeError(
            "This build has no GUI toolkit (tkinter is unavailable), so "
            "dialog-based commands cannot run. Pass an explicit DialogHost."
        )
    if root is None:
        raise ValueError(
            "No dialog backend: pass host=<DialogHost> or root=<Tk root window>."
        )
    return ui.TkDialogHost(root)
