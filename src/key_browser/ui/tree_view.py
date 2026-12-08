"""Tk key-browser tree view (MANIFEST §5 M3 — card t_6f9e116a).

The visible M3 surface: a :class:`ttk.Treeview` of Redis keys nested by
``:``, plus search/filter controls (query entry, substring/glob mode, Apply,
Clear, Refresh) and a *Delete Selected* action. All behaviour lives in the
headless :class:`~src.key_browser.ui.session.KeyBrowserSession` — this module
only paints state and forwards user intents, so the same semantics are unit
tested without a display (see ``src/tests/test_key_browser_ui.py``).

Wiring::

    session = KeyBrowserSession()
    view = KeyBrowserTreeView(parent_frame, session)
    session.attach(KeyBrowser.connect(host, port))   # repaint happens via observer

Guarantees:

* **Observer-driven repaint** — the view subscribes on ``attach()`` and
  rebuilds on *every* session notification (filter applied, delete landed,
  reconnect), so "UI updates after deletion/filtering" cannot be forgotten.
* **Folder/leaf selection is safe** — selecting a folder clears the key
  selection; Delete then reports "Select a key to delete first." instead of
  nuking a prefix by accident.
* **No ``mainloop()`` here, ever** — constructing and rendering works
  offscreen; only an application shell may call ``mainloop()``.

Only defined when ``tkinter`` imports (``TK_AVAILABLE``); importing this
module on a Tk-less interpreter is still safe.
"""

from __future__ import annotations

import logging

try:  # optional GUI binding (absent on headless/CI interpreters)
    import tkinter as tk
    from tkinter import messagebox, ttk

    TK_AVAILABLE = True
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    TK_AVAILABLE = False

from .session import KeyBrowserSession

logger = logging.getLogger(__name__)

__all__ = ["STATUS_READY", "TK_AVAILABLE"]

#: Status shown before a session has notified us anything.
STATUS_READY = "Waiting for a key-browser session…"

#: Treeview item id for the "(no keys)" filler (never a real key path).
_PLACEHOLDER = "__empty_placeholder__"


if TK_AVAILABLE:  # pragma: no cover - class needs a Tk-capable interpreter

    class KeyBrowserTreeView(ttk.Frame):
        """Tree view + search/filter controls + delete action for Redis keys.

        Parameters
        ----------
        master:
            Any Tk parent (window/frame).
        session:
            Optional :class:`KeyBrowserSession`; can also be swapped in later
            with :meth:`attach`. The view paints whatever the session holds.
        confirm_deletion:
            When ``True`` (default) a modal *Are you sure?* dialog gates the
            delete button — pass ``False`` for tests/automation.
        dark:
            Baseline dark palette for the tree/status widgets (M9 owns full
            theme coordination).
        """

        def __init__(
            self,
            master,
            session: KeyBrowserSession | None = None,
            *,
            confirm_deletion: bool = True,
            dark: bool = False,
            **kwargs,
        ) -> None:
            super().__init__(master, **kwargs)
            self._session: KeyBrowserSession | None = None
            self._confirm_deletion = confirm_deletion
            #: Folders the user collapsed; everything else renders open.
            self._collapsed: set[str] = set()
            self._dark = dark

            fg = "#e2e8f0" if dark else "#1e293b"

            # -- toolbar: search query + mode + actions ------------------------
            # NOTE: no tkinter Variable objects anywhere — ttk widgets expose
            # get()/set() natively, and dangling named Tcl variables whose
            # Python wrappers outlive the widget produce GC-time __del__ Tcl
            # calls from arbitrary threads (crash noise in long test runs;
            # src/command_runner/ui/console.py follows the same convention).
            bar = ttk.Frame(self)
            bar.pack(side="top", fill="x", padx=4, pady=(4, 0))

            ttk.Label(bar, text="Search:").pack(side="left")
            self.search_entry = ttk.Entry(bar, width=28)
            self.search_entry.pack(side="left", padx=(4, 8))
            self.search_entry.bind("<Return>", lambda _e: (self.apply_search(), "break")[1])

            self.mode_combo = ttk.Combobox(
                bar,
                values=("substring", "glob"),
                state="readonly",
                width=10,
            )
            self.mode_combo.set("substring")
            self.mode_combo.pack(side="left", padx=(0, 8))

            ttk.Button(bar, text="Apply", command=self.apply_search, width=8).pack(side="left")
            ttk.Button(
                bar, text="Clear", command=self.clear_search, width=7
            ).pack(side="left", padx=(4, 0))
            ttk.Button(
                bar, text="Refresh", command=self.refresh, width=9
            ).pack(side="left", padx=(4, 0))
            self.delete_button = ttk.Button(
                bar, text="Delete Selected", command=self.delete_selected, width=15
            )
            self.delete_button.pack(side="right")

            # -- tree + scrollbars ----------------------------------------------
            body = ttk.Frame(self)
            body.pack(side="top", fill="both", expand=True, padx=4, pady=4)

            self.tree = ttk.Treeview(body, columns=("info",), selectmode="browse")
            self.tree.heading("#1", text="Keys")
            self.tree.heading("info", text="Type / TTL")
            self.tree.column("#1", width=320, minwidth=140, stretch=True)
            self.tree.column("info", width=140, minwidth=90, stretch=False)

            vbar = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
            hbar = ttk.Scrollbar(body, orient="horizontal", command=self.tree.xview)
            self.tree.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
            self.tree.grid(row=0, column=0, sticky="nsew")
            vbar.grid(row=0, column=1, sticky="ns")
            hbar.grid(row=1, column=0, sticky="ew")
            body.rowconfigure(0, weight=1)
            body.columnconfigure(0, weight=1)

            # Colouring goes through tags only — ttk widgets style via themes,
            # and raw -background/-foreground are not portable options here
            # (full theming coordination is M9's job; ``dark`` just flips the
            # tag palette baseline).
            self.tree.tag_configure(
                "folder", foreground="#64748b" if not dark else "#94a3b8"
            )
            self.tree.tag_configure("key", foreground=fg)
            self.tree.insert("", "end", iid=_PLACEHOLDER, text="(no keys)", tags=("folder",))

            self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
            self.tree.bind("<<TreeviewOpen>>", self._on_open_toggle)
            self.tree.bind("<<TreeviewClose>>", self._on_open_toggle)

            # -- status bar --------------------------------------------------------
            self.status_label = ttk.Label(self, anchor="w")
            self.status_label.pack(side="bottom", fill="x")
            self._set_status(STATUS_READY)

            if session is not None:
                self.attach(session)

        def configure_tags(self, dark: bool) -> None:
            """Re-apply tag palette for dark/light theme switch (t_2b465bf0).

            Updates the tree's tag colours without rebuilding the widget,
            allowing the main application to repaint the key browser when
            the user toggles theme via the View menu.
            """
            self._dark = dark
            fg = "#e2e8f0" if dark else "#1e293b"
            folder_fg = "#94a3b8" if dark else "#64748b"
            self.tree.tag_configure("folder", foreground=folder_fg)
            self.tree.tag_configure("key", foreground=fg)

        # -- session wiring ---------------------------------------------------
        @property
        def session(self) -> KeyBrowserSession | None:
            """The session this view paints (``None`` until attached)."""
            return self._session

        def attach(self, session: KeyBrowserSession | None) -> None:
            """Paint *session* from now on; unsubscribes from the old one."""
            if self._session is not None:
                self._session.remove_observer(self._on_session_update)
            self._session = session
            self._collapsed.clear()
            if session is not None:
                session.add_observer(self._on_session_update)
                self.mode_combo.set(session.filter_mode.value)
                self.render()

        def destroy(self):  # noqa: D102 - also unhooks the session observer
            if self._session is not None:
                self._session.remove_observer(self._on_session_update)
            super().destroy()

        # -- user intents (button-safe: callable with or without events) ------
        def get_query(self) -> str:
            """Current text of the search entry."""
            return self.search_entry.get()

        def set_query(self, text: "str | None") -> None:
            """Replace the search entry text (no filter applied until Apply)."""
            self.search_entry.delete(0, "end")
            if text:
                self.search_entry.insert(0, text)

        @property
        def status_text(self) -> str:
            """Current status-bar line."""
            return str(self.status_label.cget("text"))

        def _set_status(self, text: str) -> None:
            self.status_label.configure(text=text)

        def apply_search(self) -> None:
            """Push the entry text + mode into the session as the filter."""
            if self._session is None:
                return
            self._session.search(self.search_entry.get(), self.mode_combo.get())

        def clear_search(self) -> None:
            """Empty the entry and drop any active filter."""
            self.set_query(None)
            if self._session is not None:
                self._session.clear_filter()

        def refresh(self) -> None:
            """Re-fetch the current view from Redis."""
            if self._session is not None:
                self._session.refresh()

        def delete_selected(self) -> None:
            """Delete the selected key (modal confirm unless disabled)."""
            if self._session is None:
                return
            key = self._session.selected_key
            if key is None:
                self._session.delete_selected()  # records the hint in status
                return
            if self._confirm_deletion:
                answer = messagebox.askyesno(
                    "Delete key",
                    f"Permanently delete key {key!r} from Redis?",
                    parent=self,
                )
                if not answer:
                    return
            self._session.delete_key(key)

        # -- painting -----------------------------------------------------------
        def render(self) -> None:
            """Rebuild the Treeview (and status bar) from session state.

            Item ids are the exact key paths; folders default to expanded and
            keep whatever state the user set (tracked in :attr:`_collapsed`),
            so a delete/filter repaint never collapses the whole browser.
            """
            if self._session is None:
                return
            tree = self.tree
            tree.delete(*tree.get_children())

            if not self._session.tree:
                tree.insert("", "end", iid=_PLACEHOLDER, text="(no keys)", tags=("folder",))
            else:
                self._insert_nodes(self._session.tree, parent="")

            for path, info in self._session.key_info.items():
                if tree.exists(path):
                    ttl = "persistent" if info.ttl is None else f"{info.ttl}s"
                    tree.set(path, "info", f"{info.key_type} · {ttl}")

            self._set_status(self._session.status)

        def _insert_nodes(self, nodes, parent: str) -> None:
            for node in nodes:
                label = node.label
                if not node.is_key:
                    label = f"{node.label}/ ({node.key_count})"
                tags = ("folder",) if not node.is_key else ("key",)
                self.tree.insert(
                    parent,
                    "end",
                    iid=node.path,
                    text=label,
                    open=node.path not in self._collapsed,
                    tags=tags,
                )
                if node.children:
                    self._insert_nodes(node.children, parent=node.path)

        # -- event handlers --------------------------------------------------------
        def _on_session_update(self, _session: KeyBrowserSession) -> None:
            try:
                self.render()
            except tk.TclError:  # pragma: no cover - widget destroyed mid-flight
                logger.debug("key browser view destroyed during render")

        def _on_tree_select(self, _event=None) -> None:
            if self._session is None:
                return
            selection = self.tree.selection()
            if not selection or selection[0] == _PLACEHOLDER:
                self._session.select(None)
                return
            path = selection[0]
            # Folders select as "nothing"; only real keys become delete targets.
            self._session.select(path if path in self._session.visible_keys else None)

        def _on_open_toggle(self, _event=None) -> None:
            """Keep user open/closed state across re-renders."""
            focus = self.tree.focus()
            if not focus or focus == _PLACEHOLDER:
                return
            if bool(self.tree.item(focus, "open")):
                self._collapsed.discard(focus)
            else:
                self._collapsed.add(focus)


if TK_AVAILABLE:  # pragma: no cover - export only when the class exists
    __all__ += ["KeyBrowserTreeView"]
