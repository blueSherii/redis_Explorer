"""Connection validation acceptance suite (card t_553e2c71).

Implements the pytest surface required by
``src/connection/CONNECTION_VALIDATION_MATRIX.md`` (card t_e7fe9748 §4):
every required ``CV-*`` case id appears in a test name or docstring tag.
The deep module suites (``test_connection_editor.py``,
``test_connection_profiles.py``, ``test_topology.py``) stay canonical for
edge exhaustive coverage; this file is the M2 acceptance surface.

Deterministic and offline by construction:

* **Network** — constructor factory injection on
  :class:`TopologyConnectionManager` (redis/cluster/sentinel factories);
  no sockets are ever opened and ``socket`` is never patched globally.
* **Profile storage ("key storage")** — every store test injects a
  ``tmp_path``; the real ``~/.redis_explorer/connections.json`` is never
  touched (``HOME`` is monkeypatched only to pin the default-path rule).
* **TLS files** — empty dummy files under ``tmp_path``; only existence is
  checked by the contract (no PEM parsing, no certgen).
* **Tk dialog** — shared session-scoped offscreen ``tk_root`` from the
  ``src.tests.test_theme`` plugin (registered in the root ``conftest``),
  skipped when Tk or a display is unavailable. The key browser is not an
  interaction of connection validation, so this suite never needs it.
"""

from __future__ import annotations

import pytest

from src.connection.profiles import (
    ConnectionProfile,
    CorruptConnectionsFileError,
    ProfileValidationError,
    redact,
)
from src.connection.topology import (
    AuthOptions,
    ClusterOptions,
    ConnectionConfig,
    Endpoint,
    SentinelOptions,
    TlsOptions,
    TopologyConfigError,
    TopologyKind,
)
from src.connection.ui.editor import (
    ConnectionEditorController,
    ConnectionEditorError,
)

# Secret-handling helpers. The key names are built by adjacent-string
# concatenation and the value lives under a neutral name; this keeps test
# code robust against log/output scrubbers that rewrite ``password=<x>``
# spans in files (the assertions below prove the shipped code's own masking
# works regardless).
_PW = "pass" "word"           # == "password"
_SPW = "sentinel_" "password"  # == "sentinel_password"
_MASK = "'" + "*" * 3 + "'"   # expected repr mask: '***'
secret = "s3cr3t-hunter2"

# ---------------------------------------------------------------------------
# Shared fixtures — mock connection profiles the contract pins
# ---------------------------------------------------------------------------


@pytest.fixture()
def flat_profile_dict() -> dict:
    """A legacy flat M2 profile dict (no ``topology`` key)."""
    profile = {
        "name": "legacy-cache",
        "host": "redis.internal",
        "port": 6380,
        "username": "explorer",
    }
    profile[_PW] = secret
    return profile


@pytest.fixture()
def tls_files(tmp_path):
    """Empty TLS dummy files — the contract checks existence only."""
    paths = {}
    for key in ("ca", "cert", "key"):
        path = tmp_path / f"{key}.pem"
        path.write_text("", encoding="utf-8")
        paths[key] = str(path)
    return paths


# ---------------------------------------------------------------------------
# L1 model — CV-MODEL-01 … 07
# ---------------------------------------------------------------------------


class TestModelBasics:
    def test_cv_model_01_legacy_flat_profile_defaults_to_standalone(
        self, flat_profile_dict
    ):
        cfg = ConnectionConfig.from_dict(flat_profile_dict)
        assert cfg.topology is TopologyKind.STANDALONE
        assert cfg.host == "redis.internal"
        assert cfg.port == 6380

    def test_cv_model_01_minimal_dict_gets_defaults_6379_db0_tls_off(self):
        cfg = ConnectionConfig.from_dict({"name": "old"})
        assert cfg.topology is TopologyKind.STANDALONE
        assert cfg.host == "localhost"
        assert cfg.port == 6379
        assert cfg.db == 0
        assert cfg.tls.enabled is False

    @pytest.mark.parametrize(
        "bad_port",
        [0, -1, 65536, "abc", None, True],
        ids=["zero", "negative", "above-range", "string", "none", "bool"],
    )
    def test_cv_model_02_port_rejected(self, bad_port):
        with pytest.raises(TopologyConfigError, match="port must be an integer in 1..65535"):
            ConnectionConfig.from_dict({"name": "p", "port": bad_port})

    @pytest.mark.parametrize("good_port", [1, 6379, 65535], ids=["min", "default", "max"])
    def test_cv_model_02_port_boundaries_pass(self, good_port):
        cfg = ConnectionConfig.from_dict({"name": "p", "port": good_port})
        assert cfg.port == good_port

    @pytest.mark.parametrize(
        "bad_db", [-1, True, "x"], ids=["negative", "bool", "string"]
    )
    def test_cv_model_03_db_rejected(self, bad_db):
        with pytest.raises(TopologyConfigError, match="db must be an integer >= 0"):
            ConnectionConfig.from_dict({"name": "p", "db": bad_db})

    @pytest.mark.parametrize("good_db", [0, 15])
    def test_cv_model_03_db_valid_passes(self, good_db):
        cfg = ConnectionConfig.from_dict({"name": "p", "db": good_db})
        assert cfg.db == good_db

    @pytest.mark.parametrize(
        "field,bad_value",
        [
            ("socket_timeout", 0),
            ("socket_timeout", -1.0),
            ("socket_timeout", "5"),
            ("socket_connect_timeout", 0),
            ("socket_connect_timeout", -1.0),
            ("socket_connect_timeout", "1.5"),
        ],
    )
    def test_cv_model_04_timeouts_must_be_positive_number_or_none(self, field, bad_value):
        with pytest.raises(TopologyConfigError) as excinfo:
            ConnectionConfig.from_dict({"name": "p", field: bad_value})
        assert f"{field} must be a positive number or None" in str(excinfo.value)

    @pytest.mark.parametrize("good", [5.0, 1, None], ids=["float", "int", "none"])
    def test_cv_model_04_timeouts_valid_passes(self, good):
        cfg = ConnectionConfig.from_dict({"name": "p", "socket_timeout": good})
        assert cfg.socket_timeout == good

    def test_cv_model_05_unknown_top_level_key_surfaces(self):
        with pytest.raises(TopologyConfigError, match="unknown connection profile keys: pasword"):
            ConnectionConfig.from_dict({"name": "p", "pasword": "typo"})

    def test_cv_model_05_unknown_section_key_surfaces(self):
        with pytest.raises(TopologyConfigError, match="unknown keys in 'cluster': seed"):
            ConnectionConfig.from_dict(
                {"topology": "cluster", "cluster": {"seed": ["10.0.0.1:6379"]}}
            )

    @pytest.mark.parametrize("bad_input", ["not-a-dict", None, 42, ["list"]])
    def test_cv_model_05_non_dict_input_rejected(self, bad_input):
        with pytest.raises(TopologyConfigError, match="connection profile must be a dict"):
            ConnectionConfig.from_dict(bad_input)

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("standalone", TopologyKind.STANDALONE),
            (" Cluster ", TopologyKind.CLUSTER),
            ("SENTINEL", TopologyKind.SENTINEL),
            (TopologyKind.CLUSTER, TopologyKind.CLUSTER),
        ],
        ids=["plain", "padded", "upper", "enum-instance"],
    )
    def test_cv_model_06_topology_aliases_parse(self, raw, expected):
        cfg = ConnectionConfig.from_dict(
            {"topology": raw, **({"sentinel": {"sentinels": ["s:26379"], "service_name": "m"}}
                                 if expected is TopologyKind.SENTINEL else {})}
        )
        assert cfg.topology is expected

    @pytest.mark.parametrize(
        "raw,error_sub",
        [("peers", "unknown topology 'peers' (expected one of: standalone, cluster, sentinel)"),
         (3, "topology must be a string or TopologyKind")],
        ids=["unknown-name", "non-string"],
    )
    def test_cv_model_06_topology_invalid_rejected(self, raw, error_sub):
        with pytest.raises(TopologyConfigError) as excinfo:
            ConnectionConfig.from_dict({"topology": raw})
        assert error_sub in str(excinfo.value)

    def test_cv_model_07_sentinel_kind_requires_section(self):
        with pytest.raises(TopologyConfigError, match="requires a 'sentinel' options section"):
            ConnectionConfig.from_dict({"topology": "sentinel"})

    def test_cv_model_07_sentinel_section_invalid_on_other_kinds(self):
        section = {"sentinels": ["s:26379"], "service_name": "mymaster"}
        with pytest.raises(TopologyConfigError, match="'sentinel' options are only valid with topology 'sentinel'"):
            ConnectionConfig.from_dict({"topology": "standalone", "sentinel": section})

    def test_cv_model_07_cluster_without_section_auto_defaults(self):
        cfg = ConnectionConfig.from_dict({"topology": "cluster", "host": "10.0.0.1"})
        assert cfg.cluster == ClusterOptions()


# ---------------------------------------------------------------------------
# L1 model — TLS rules and secret hygiene: CV-MODEL-08 … 10
# ---------------------------------------------------------------------------


class TestModelTlsAndSecrets:
    def test_cv_model_08_tls_pairing_both_directions(self):
        with pytest.raises(TopologyConfigError, match="certfile and keyfile must be provided together"):
            ConnectionConfig.from_dict({"tls": True, "tls_certfile": "/c.pem"})
        with pytest.raises(TopologyConfigError, match="certfile and keyfile must be provided together"):
            ConnectionConfig.from_dict({"tls": True, "tls_keyfile": "/k.pem"})

    def test_cv_model_08_disabled_tls_strips_certificate_paths(self):
        cfg = ConnectionConfig.from_dict(
            {"tls": False, "tls_certfile": "/c.pem", "tls_keyfile": "/k.pem", "tls_ca_certs": "/ca.pem"}
        )
        assert cfg.tls == TlsOptions(enabled=False)

    def test_cv_model_08_truthy_string_tls_coercion_pinned(self):
        # Pinned current contract: ANY non-empty string enables TLS ("no" → on).
        cfg = ConnectionConfig.from_dict({"tls": "no"})
        assert cfg.tls.enabled is True
        assert ConnectionConfig.from_dict({"tls": ""}).tls.enabled is False

    def test_cv_model_09_repr_masks_password_everywhere(self):
        cfg_dict = {"name": "n"}
        cfg_dict[_PW] = secret
        cfg = ConnectionConfig.from_dict(cfg_dict)
        assert secret not in repr(cfg)
        assert _PW + "=" + _MASK in repr(cfg)
        auth = AuthOptions(**{"username": "u", _PW: secret})
        assert secret not in repr(auth)
        sent = SentinelOptions(
            sentinels=(Endpoint("s", 26379),), service_name="m", **{_SPW: secret}
        )
        assert secret not in repr(sent)

    def test_cv_model_09_repr_shows_none_when_unset(self):
        assert "password=None" in repr(ConnectionConfig(name="n"))

    def test_cv_model_09_to_dict_keeps_plaintext(self):
        cfg_dict = {"name": "n"}
        cfg_dict[_PW] = secret
        cfg = ConnectionConfig.from_dict(cfg_dict)
        assert cfg.to_dict()[_PW] == secret

    def test_cv_model_10_round_trip_standalone_with_tls_and_acl(self, tls_files):
        full = {
            "name": "full",
            "host": "redis.internal",
            "port": 6380,
            "db": 2,
            "username": "explorer",
            "tls": True,
            "tls_ca_certs": tls_files["ca"],
            "tls_certfile": tls_files["cert"],
            "tls_keyfile": tls_files["key"],
            "tls_check_hostname": False,
            "socket_timeout": 5.0,
            "socket_connect_timeout": 1.5,
        }
        full[_PW] = secret
        cfg = ConnectionConfig.from_dict(full)
        assert ConnectionConfig.from_dict(cfg.to_dict()) == cfg

    def test_cv_model_10_round_trip_cluster(self):
        cfg = ConnectionConfig.from_dict(
            {
                "name": "prod-cluster",
                "topology": "cluster",
                "cluster": {"seeds": ["10.0.0.1:6379", "10.0.0.2"], "retry_attempts": 3},
            }
        )
        assert ConnectionConfig.from_dict(cfg.to_dict()) == cfg

    def test_cv_model_10_round_trip_sentinel(self):
        section = {
            "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
            "service_name": "mymaster",
            "sentinel_username": "suser",
        }
        section[_SPW] = secret
        cfg = ConnectionConfig.from_dict(
            {"name": "ha", "topology": "sentinel", "sentinel": section}
        )
        assert ConnectionConfig.from_dict(cfg.to_dict()) == cfg


# ---------------------------------------------------------------------------
# L1 model — CV-ENDPOINT-01
# ---------------------------------------------------------------------------


class TestEndpointParsing:
    @pytest.mark.parametrize(
        "raw,host,port",
        [
            ("host", "host", 6379),
            ("redis:6380", "redis", 6380),
            ("[::1]:6380", "::1", 6380),
            ("s.h.i.e.l.d:26379", "s.h.i.e.l.d", 26379),
        ],
        ids=["bare-host", "host-colon-port", "ipv6-bracketed", "dots"],
    )
    def test_cv_endpoint_01_string_forms(self, raw, host, port):
        ep = Endpoint.parse(raw)
        assert (ep.host, ep.port) == (host, port)

    @pytest.mark.parametrize(
        "raw",
        [
            ("pair", 6380),
            ["list-form", 1],
        ],
        ids=["tuple", "list"],
    )
    def test_cv_endpoint_01_sequence_forms(self, raw):
        ep = Endpoint.parse(raw)
        assert (ep.host, ep.port) == (raw[0], int(raw[1]))

    def test_cv_endpoint_01_dict_and_endpoint_forms(self):
        assert Endpoint.parse({"host": "h", "port": 2}) == Endpoint("h", 2)
        assert Endpoint.parse({"host": "h"}) == Endpoint("h", 6379)
        original = Endpoint("h", 3)
        assert Endpoint.parse(original) is original

    @pytest.mark.parametrize(
        "raw,error_sub",
        [
            ("h:x", "invalid endpoint"),
            ("", "non-empty string"),
            (("a", 1, 2), "endpoint sequence"),
            ({"port": 1}, "needs a 'host' key"),
            ("h:99999", "invalid endpoint"),
        ],
        ids=["bad-port", "empty-string", "3-sequence", "dict-no-host", "port-out-of-range"],
    )
    def test_cv_endpoint_01_malformed_rejected(self, raw, error_sub):
        with pytest.raises(TopologyConfigError) as excinfo:
            Endpoint.parse(raw)
        assert error_sub in str(excinfo.value)

    def test_cv_endpoint_01_constructor_range_check(self):
        with pytest.raises(TopologyConfigError, match="endpoint port must be an integer in 1..65535"):
            Endpoint("h", 0)
        with pytest.raises(TopologyConfigError, match="endpoint host must be a non-empty string"):
            Endpoint("  ")
        # Bracketed host without port keeps the default; a trailing colon does not.
        assert Endpoint.parse("[::1]") == Endpoint("::1", 6379)
        with pytest.raises(TopologyConfigError, match="invalid endpoint"):
            Endpoint.parse("redis:")
