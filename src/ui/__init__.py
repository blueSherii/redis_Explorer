"""User interface package for Redis Explorer (MANIFEST §1–§4).

Holds the Tk-facing widgets that drive the core layers; every module here
keeps its logic in a GUI-agnostic controller so imports and tests stay
headless-safe. Currently:

* :mod:`src.ui.topology_selector` — Standalone / Cluster / Sentinel topology
  selector wired to :mod:`src.connection.topology`.
"""

from __future__ import annotations

from src.ui.topology_selector import (
    TK_AVAILABLE,
    TOPOLOGY_CHOICES,
    ConnectionConfig,
    TopologySelectorController,
    parse_endpoint_list,
)

__all__ = [
    "TK_AVAILABLE",
    "TOPOLOGY_CHOICES",
    "ConnectionConfig",
    "TopologySelectorController",
    "parse_endpoint_list",
]
