"""Key browser layer for Redis Explorer (owned by core-development).

This is the **non-UI data layer** behind the M3 key browser (card
``t_9e68c32a``): connect, list, search/filter, describe and delete keys. The
tree-view UI lives in ``src/key_browser/ui/`` (card ``t_6f9e116a``) and must
be built exclusively on this API; integration tests (card ``t_058c0781``)
assert the same contract end-to-end.

Public API (see :mod:`src.key_browser.browser` for full semantics):

- ``KeyBrowser(client=...)`` / ``KeyBrowser.connect(host, port, ...)`` —
  dependency-injected client or fail-fast real connection. Context manager.
- ``list_keys(pattern="*") -> list[str]`` — SCAN-based, de-duplicated, sorted.
- ``search_keys(query, mode="substring"|"glob", limit=None) -> list[str]`` —
  case-insensitive substring or Redis glob; sorted, deterministic top-N.
- ``describe_key(key) -> KeyInfo(name, key_type, ttl)`` — ``ttl`` is ``None``
  for persistent keys; missing key raises ``InvalidKeyOperationError``.
- ``get_value(key) -> KeyValue(name, key_type, ttl, value)`` — decoded value
  payload per type (string/hash/list/set/zset/stream) for the value inspector.
- ``delete_key(key) -> bool`` — literal key only (never a glob); ``True`` if
  removed, ``False`` if it did not exist.
- ``set_ttl(key, seconds) -> bool`` / ``clear_ttl(key) -> bool`` — edit a
  key's expiry (``EXPIRE`` / ``PERSIST``); ``set_ttl`` requires ``>= 1``.
- Errors: ``KeyBrowserError`` base, ``KeyBrowserConnectionError`` (also a
  ``ConnectionError``), ``InvalidKeyOperationError`` (also a ``ValueError``).

Import-safe and headless: no connection or Tk at import time; ``redis`` is
imported lazily inside ``KeyBrowser.connect``.
"""

from src.key_browser.browser import (
    InvalidKeyOperationError,
    KeyBrowser,
    KeyBrowserConnectionError,
    KeyBrowserError,
    KeyInfo,
    KeyValue,
    SearchMode,
)

__all__ = [
    "KeyBrowser",
    "KeyInfo",
    "KeyValue",
    "SearchMode",
    "KeyBrowserError",
    "KeyBrowserConnectionError",
    "InvalidKeyOperationError",
]
