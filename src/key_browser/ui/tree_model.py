"""Pure tree model for the key browser (MANIFEST §5 M3 — card t_6f9e116a).

Turns the flat, sorted key list that :class:`src.key_browser.KeyBrowser`
returns into a navigable hierarchy by splitting keys on a delimiter
(``user:1:name`` → ``user`` → ``1`` → ``name``). No Tkinter, no Redis, no I/O
— just deterministic tree building, pruning and flattening that the session
controller (:mod:`src.key_browser.ui.session`) and the Tk view
(:mod:`src.key_browser.ui.tree_view`) share, and that unit tests exercise
directly.

Guarantees consumers rely on:

* **Deterministic order** — children are sorted by label with plain ``str``
  comparison, matching the backend's ``sorted()`` key order.
* **Keys that are also prefixes** — if both ``user:1`` and ``user:1:name``
  exist, the ``user:1`` node is a real key (``is_key=True``) *and* has
  children; it never disappears behind its folder.
* **Exact paths** — ``node.path`` always equals the original Redis key
  (split/join round-trips, including empty segments like ``a::b``).
* **Pruning is filtering** — the view filters by rebuilding the tree from a
  filtered key list (the backend's search), never by hiding nodes in place.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

__all__ = [
    "DEFAULT_DELIMITER",
    "FlatRow",
    "TreeNode",
    "build_tree",
    "flatten",
]

#: Redis namespace convention (redis-cli docs, Redis UX guidelines).
DEFAULT_DELIMITER = ":"

#: Internal map key for the virtual tree root — never a real key path,
#: because the backend rejects empty keys.
_ROOT = ""


@dataclass(slots=True)
class TreeNode:
    """One node in the key hierarchy.

    ``label`` is the segment shown in the tree, ``path`` the full key joined
    by *delimiter* (the exact Redis key when ``is_key``), and ``key_count``
    the number of real keys in this subtree including the node itself — used
    for status lines like "3 of 12 keys". Children stay sorted by label.
    """

    label: str
    path: str
    is_key: bool = False
    children: list["TreeNode"] = field(default_factory=list)
    key_count: int = 0

    def find(self, path: str) -> "TreeNode | None":
        """Depth-first lookup of the node whose ``path`` equals *path*."""
        stack: list[TreeNode] = [self]
        while stack:
            node = stack.pop()
            if node.path == path:
                return node
            stack.extend(node.children)
        return None

    def iter_keys(self) -> Iterator["TreeNode"]:
        """Yield every node in this subtree that is a real Redis key."""
        stack: list[TreeNode] = [self]
        while stack:
            node = stack.pop()
            if node.is_key:
                yield node
            stack.extend(node.children)


@dataclass(frozen=True, slots=True)
class FlatRow:
    """One visible row for list-style rendering (``depth`` = 0 at roots)."""

    node: TreeNode
    depth: int
    expanded: bool


def build_tree(
    keys: Iterable[str],
    *,
    delimiter: str = DEFAULT_DELIMITER,
) -> "tuple[TreeNode, ...]":
    """Build the sorted hierarchy for *keys* (already deduplicated upstream).

    Raises :class:`ValueError` on a non-string or empty key, an empty
    delimiter, or duplicate keys — the tree is a view over backend data and
    silently absorbing bad input would hide contract violations.
    """
    if not isinstance(delimiter, str) or not delimiter:
        raise ValueError(f"delimiter must be a non-empty string, got {delimiter!r}")

    # Phase 1: create nodes. ``child_maps[parent_path]`` holds the working
    # label→node map while building; the public ``children`` lists are only
    # ever assigned sorted lists in phase 2.
    child_maps: dict[str, dict[str, TreeNode]] = {_ROOT: {}}
    seen: set[str] = set()

    for key in keys:
        if not isinstance(key, str) or not key:
            raise ValueError(f"key must be a non-empty string, got {key!r}")
        if key in seen:
            raise ValueError(f"duplicate key in tree input: {key!r}")
        seen.add(key)

        segments = key.split(delimiter)
        parent_map = child_maps[_ROOT]
        for depth, segment in enumerate(segments):
            path = delimiter.join(segments[: depth + 1])
            node = parent_map.get(segment)
            if node is None:
                node = TreeNode(label=segment, path=path)
                parent_map[segment] = node
                child_maps[path] = {}
            if depth == len(segments) - 1:
                node.is_key = True
            parent_map = child_maps[path]

    # Phase 2: finalise bottom-up (children complete before their parent
    # reads key_count), attaching sorted children lists. Recursion depth is
    # the key-segment count — orders of magnitude below Python's limit.
    finalised: set[str] = set()

    def finalise(node: TreeNode) -> None:
        if node.path in finalised:
            return
        kids = sorted(child_maps[node.path].values(), key=lambda n: n.label)
        for kid in kids:
            finalise(kid)
        node.children = list(kids)
        node.key_count = (1 if node.is_key else 0) + sum(kid.key_count for kid in kids)
        finalised.add(node.path)

    roots = sorted(child_maps[_ROOT].values(), key=lambda n: n.label)
    for root in roots:
        finalise(root)
    return tuple(roots)


def flatten(
    nodes: "tuple[TreeNode, ...] | list[TreeNode]",
    *,
    collapsed: "Iterable[str] | None" = None,
) -> "list[FlatRow]":
    """Depth-first visible rows honouring *collapsed* node paths.

    With ``collapsed=None`` everything is expanded. A folder listed in
    *collapsed* renders as a row whose subtree is not emitted (the row itself
    stays visible). Ordering matches :func:`build_tree` — siblings by label,
    depth-first.
    """
    folded = set(collapsed) if collapsed is not None else None
    rows: list[FlatRow] = []

    def walk(children: "list[TreeNode] | tuple[TreeNode, ...]", depth: int) -> None:
        for node in children:
            expanded = folded is None or node.path not in folded
            rows.append(FlatRow(node=node, depth=depth, expanded=expanded))
            if expanded:
                walk(node.children, depth + 1)

    walk(list(nodes), 0)
    return rows
