"""Connection layer for Redis Explorer (owned by core-development).

``topology`` provides the typed config model and the topology-aware client
manager for Standalone / Cluster / Sentinel (MANIFEST M2 + M6), including TLS
and ACL support, cluster node discovery, Sentinel master resolution and
failover handling. See :mod:`src.connection.topology` for the full contract.
"""

from src.connection.topology import (
    AuthOptions,
    ClusterDiscoveryError,
    ClusterNode,
    ClusterOptions,
    ClusterTopology,
    ConnectionConfig,
    Endpoint,
    FailoverEvent,
    MasterResolutionError,
    SentinelOptions,
    TlsOptions,
    TopologyConfigError,
    TopologyConnectionManager,
    TopologyError,
    TopologyKind,
    failover_error_types,
    parse_cluster_nodes,
)

__all__ = [
    "AuthOptions",
    "ClusterDiscoveryError",
    "ClusterNode",
    "ClusterOptions",
    "ClusterTopology",
    "ConnectionConfig",
    "Endpoint",
    "FailoverEvent",
    "MasterResolutionError",
    "SentinelOptions",
    "TlsOptions",
    "TopologyConfigError",
    "TopologyConnectionManager",
    "TopologyError",
    "TopologyKind",
    "failover_error_types",
    "parse_cluster_nodes",
]
