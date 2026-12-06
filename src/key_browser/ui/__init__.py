"""Key browser UI package (MANIFEST §5 M3 — card t_6f9e116a).

Built exclusively on the backend API of :mod:`src.key_browser` (never touches
``redis-py`` directly), in the project's established two-layer shape:

* :mod:`src.key_browser.ui.tree_model` — pure key-hierarchy building and
  flattening (no Tkinter, no I/O).
* :mod:`src.key_browser.ui.session` — :class:`KeyBrowserSession`, the
  observable listing/search/filter/delete controller that the Tk view and
  headless tests both drive.
* :mod:`src.key_browser.ui.tree_view` — :class:`KeyBrowserTreeView`, the Tk
  widget (tree + search/mode controls + delete action + status bar), defined
  only when ``tkinter`` imports; never calls ``mainloop()``.

Importing this package is headless-safe: no display, no connection.
"""

from .session import KeyBrowserSession
from .tree_model import DEFAULT_DELIMITER, FlatRow, TreeNode, build_tree, flatten

__all__ = [
    "DEFAULT_DELIMITER",
    "FlatRow",
    "KeyBrowserSession",
    "TreeNode",
    "build_tree",
    "flatten",
]

try:  # optional GUI layer — absent on Tk-less interpreters
    from .tree_view import TK_AVAILABLE, KeyBrowserTreeView

    __all__ += ["TK_AVAILABLE", "KeyBrowserTreeView"]
except ImportError:  # pragma: no cover - only on Tk-less interpreters
    TK_AVAILABLE = False
