"""Connection layer for Redis Explorer (owned by core-development).

``topology`` provides the typed config model and the topology-aware client
manager for Standalone / Cluster / Sentinel (MANIFEST M2 + M6), including TLS
and ACL support, cluster node discovery, Sentinel master resolution and
failover handling. See :mod:`src.connection.topology` for the full contract.

``profiles`` provides the persistence layer for saved connection profiles:
atomic load/save of ``~/.redis_explorer/connections.json`` (schema v1) with
validation, graceful malformed-file handling and secret-safe logs/reprs
(card t_c01a2621). See :mod:`src.connection.profiles`.

``client`` provides live connection testing: a bounded, secret-safe
``PING`` probe through the topology layer for any profile (card t_08af60df).
See :mod:`src.connection.client`; the dialog wiring lives in
:mod:`src.connection.ui.manager`.
"""

from src.connection.client import (
    DEFAULT_TEST_TIMEOUT,
    ConnectionTestError,
    ConnectionTestResult,
    describe_target,
    test_connection_profile,
)
from src.connection.profiles import (
    ConnectionProfile,
    CorruptConnectionsFileError,
    PROFILES_FILE_VERSION,
    ProfileStoreError,
    ProfileValidationError,
    default_connections_path,
    load_profiles,
    redact,
    save_profiles,
)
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
    "DEFAULT_TEST_TIMEOUT",
    "AuthOptions",
    "ClusterDiscoveryError",
    "ClusterNode",
    "ClusterOptions",
    "ClusterTopology",
    "ConnectionConfig",
    "ConnectionProfile",
    "ConnectionTestError",
    "ConnectionTestResult",
    "CorruptConnectionsFileError",
    "Endpoint",
    "FailoverEvent",
    "MasterResolutionError",
    "PROFILES_FILE_VERSION",
    "ProfileStoreError",
    "ProfileValidationError",
    "SentinelOptions",
    "TlsOptions",
    "TopologyConfigError",
    "TopologyConnectionManager",
    "TopologyError",
    "TopologyKind",
    "default_connections_path",
    "describe_target",
    "failover_error_types",
    "load_profiles",
    "parse_cluster_nodes",
    "redact",
    "save_profiles",
    "test_connection_profile",
]
