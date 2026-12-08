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

import json
import logging
import os
import re

import pytest

from src.connection.profiles import (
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
from src.connection.ui import editor as editor_module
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


# ---------------------------------------------------------------------------
# L3 form — CV-FORM-01 … 09 (ConnectionEditorController, headless)
# ---------------------------------------------------------------------------


def _named(controller: ConnectionEditorController, name: str = "cache") -> None:
    """Fill the only mandatory field of an otherwise-valid add-mode form."""
    controller.set_field("name", name)


class TestFormNameRules:
    def test_cv_form_01_blank_name_exact_message(self):
        controller = ConnectionEditorController()
        assert controller.validate()["name"] == "Profile name is required."
        whitespace = ConnectionEditorController()
        _named(whitespace, "   ")
        assert whitespace.validate()["name"] == "Profile name is required."

    def test_cv_form_01_name_is_trimmed_into_profile(self):
        controller = ConnectionEditorController()
        _named(controller, "  cache  ")
        assert controller.build_profile().name == "cache"

    def test_cv_form_02_duplicate_hook_iterable_casefolded(self):
        controller = ConnectionEditorController(is_name_taken=["Prod", "dev"])
        _named(controller, "prod")
        assert controller.validate()["name"] == "Profile name 'prod' is already used."

    def test_cv_form_02_duplicate_hook_callable(self):
        seen: list[str] = []

        def hook(name: str) -> bool:
            seen.append(name)
            return name == "dup"

        controller = ConnectionEditorController(is_name_taken=hook)
        _named(controller, "dup")
        assert "name" in controller.validate()
        assert seen == ["dup"]

    def test_cv_form_02_edit_mode_own_name_is_exempt(self):
        profile = ConnectionConfig.from_dict({"name": "Prod", "host": "h"})
        controller = ConnectionEditorController(profile, is_name_taken=["Prod"])
        assert controller.validate() == {}  # saving without renaming is never a duplicate

    def test_cv_form_02_broken_hook_fails_open(self):
        def broken(name: str) -> bool:
            raise RuntimeError("store offline")

        controller = ConnectionEditorController(is_name_taken=broken)
        _named(controller, "anything")
        assert controller.validate() == {}  # hook failure must not crash the form


class TestFormHostAndNumbers:
    def test_cv_form_03_host_required_unless_sentinel(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("host", "")
        assert controller.validate()["host"] == "Host is required."

    def test_cv_form_03_host_rejects_spaces(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("host", "red is")
        assert controller.validate()["host"] == "Host cannot contain spaces."

    def test_cv_form_03_sentinel_may_leave_host_blank(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.topology = TopologyKind.SENTINEL
        controller.set_field("host", "")
        controller.set_field("sentinel_endpoints", "s1:26379")
        controller.set_field("sentinel_service_name", "mymaster")
        errors = controller.validate()
        assert "host" not in errors
        # Persistence contract: blank host still stores as localhost.
        assert controller.profile_dict()["host"] == "localhost"

    @pytest.mark.parametrize(
        "bad_port", ["", "0", "-1", "65536", "abc", "63.79", True],
        ids=["blank", "zero", "negative", "above-range", "text", "float", "bool"],
    )
    def test_cv_form_04_port_message_exact(self, bad_port):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("port", bad_port)
        assert (
            controller.validate()["port"] == "Port must be a whole number between 1 and 65535."
        )

    @pytest.mark.parametrize("good_port", ["1", "6379", "65535"])
    def test_cv_form_04_port_boundaries_pass(self, good_port):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("port", good_port)
        assert controller.validate() == {}

    @pytest.mark.parametrize(
        "bad_db", ["-1", "1.5", "x", True], ids=["negative", "float", "text", "bool"]
    )
    def test_cv_form_04_db_message_exact(self, bad_db):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("db", bad_db)
        assert controller.validate()["db"] == "Database must be a whole number >= 0."

    @pytest.mark.parametrize("good_db", ["", "0", "15"], ids=["blank-defaults-0", "zero", "fifteen"])
    def test_cv_form_04_db_valid_passes(self, good_db):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("db", good_db)
        assert controller.validate() == {}

    @pytest.mark.parametrize(
        "field,bad_value",
        [
            ("socket_timeout", "0"),
            ("socket_timeout", "-1"),
            ("socket_timeout", "abc"),
            ("socket_connect_timeout", "0"),
            ("socket_connect_timeout", "-2.5"),
            ("socket_connect_timeout", "x"),
        ],
    )
    def test_cv_form_04_timeout_messages_exact(self, field, bad_value):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field(field, bad_value)
        label = "Socket timeout" if field == "socket_timeout" else "Connect timeout"
        assert (
            controller.validate()[field]
            == f"{label} must be a positive number of seconds, or blank."
        )

    def test_cv_form_04_floating_point_timeouts_pass(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("socket_timeout", "1.5")
        controller.set_field("socket_connect_timeout", "0.25")
        assert controller.validate() == {}


class TestFormTlsRules:
    def test_cv_form_05_cert_key_pairing_both_directions(self, tls_files):
        cert_only = ConnectionEditorController()
        _named(cert_only)
        cert_only.set_field("tls_enabled", True)
        cert_only.set_field("tls_certfile", tls_files["cert"])
        assert (
            cert_only.validate()["tls_certfile"]
            == "TLS certificate and key files must be set together."
        )

        key_only = ConnectionEditorController()
        _named(key_only)
        key_only.set_field("tls_enabled", True)
        key_only.set_field("tls_keyfile", tls_files["key"])
        assert (
            key_only.validate()["tls_certfile"]
            == "TLS certificate and key files must be set together."
        )

    def test_cv_form_05_missing_file_named_per_field(self, tmp_path):
        missing = tmp_path / "absent.pem"
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("tls_enabled", True)
        controller.set_field("tls_ca_certs", str(missing))
        assert controller.validate()["tls_ca_certs"] == f"TLS CA file not found: {missing}"

    def test_cv_form_05_verify_disabled_passes_foreign_paths(self, tmp_path):
        controller = ConnectionEditorController(verify_tls_paths=False)
        _named(controller)
        controller.set_field("tls_enabled", True)
        controller.set_field("tls_ca_certs", "/server/holds/this.pem")
        assert controller.validate() == {}
        profile = controller.build_profile()
        assert profile.tls.ca_certs == "/server/holds/this.pem"

    def test_cv_form_05_tls_off_drops_paths_from_dict(self, tls_files):
        controller = ConnectionEditorController()
        _named(controller)
        controller.set_field("tls_certfile", tls_files["cert"])
        controller.set_field("tls_keyfile", tls_files["key"])
        assembled = controller.profile_dict()
        assert assembled["tls"] is False
        assert "tls_certfile" not in assembled and "tls_keyfile" not in assembled


class TestFormTopologySections:
    def test_cv_form_06_sentinel_requireds(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.topology = TopologyKind.SENTINEL
        errors = controller.validate()
        assert (
            errors["sentinel_endpoints"]
            == "Sentinel endpoints are required (host:port, comma-separated)."
        )
        assert (
            errors["sentinel_service_name"]
            == "Sentinel service name is required (e.g. 'mymaster')."
        )

    def test_cv_form_06_sentinel_bad_endpoint_message(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.topology = TopologyKind.SENTINEL
        controller.set_field("sentinel_endpoints", "good:26379, h:x")
        controller.set_field("sentinel_service_name", "mymaster")
        assert (
            controller.validate()["sentinel_endpoints"]
            == "Invalid sentinel endpoint 'h:x' — use host or host:port (comma-separated)."
        )

    def test_cv_form_06_cluster_seed_and_retry_messages(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.topology = TopologyKind.CLUSTER
        controller.set_field("cluster_seeds", "bad:x")
        controller.set_field("cluster_retry_attempts", "-1")
        errors = controller.validate()
        assert (
            errors["cluster_seeds"]
            == "Invalid seed node 'bad:x' — use host or host:port (comma-separated)."
        )
        assert (
            errors["cluster_retry_attempts"]
            == "Cluster retry attempts must be a whole number >= 0."
        )

    def test_cv_form_06_valid_cluster_builds_with_seeds(self):
        controller = ConnectionEditorController()
        _named(controller)
        controller.topology = TopologyKind.CLUSTER
        controller.set_field("cluster_seeds", "10.0.0.1:6379, 10.0.0.2")
        profile = controller.build_profile()
        assert profile.topology is TopologyKind.CLUSTER
        assert [ep.as_tuple() for ep in profile.cluster.seeds] == [
            ("10.0.0.1", 6379),
            ("10.0.0.2", 6379),
        ]


class TestFormAggregation:
    def test_cv_form_07_all_errors_returned_together(self):
        controller = ConnectionEditorController()
        controller.set_field("name", "")
        controller.set_field("port", "0")
        controller.set_field("db", "-1")
        controller.set_field("socket_timeout", "abc")
        errors = controller.validate()
        assert set(errors) == {
            "name",
            "port",
            "db",
            "socket_timeout",
        }

    def test_cv_form_07_build_profile_raises_aggregate_error(self):
        controller = ConnectionEditorController()
        controller.set_field("name", "")
        with pytest.raises(ConnectionEditorError) as excinfo:
            controller.build_profile()
        assert excinfo.value.errors == {"name": "Profile name is required."}
        assert str(excinfo.value) == "Profile name is required."
        assert isinstance(excinfo.value, ValueError)

    def test_cv_form_08_model_backstop_surfaces_under_underscore_model(
        self, monkeypatch
    ):
        boom = "boom pass" + "word=" + secret + " " + "x" * 300

        class _StubProfile:
            @staticmethod
            def from_dict(_data: dict):
                raise ValueError(boom)

        monkeypatch.setattr(editor_module, "ConnectionProfile", _StubProfile)
        controller = ConnectionEditorController()
        _named(controller)
        errors = controller.validate()
        assert list(errors) == ["_model"]
        model_error = errors["_model"]
        assert secret not in model_error          # redacted before surfacing
        assert "pass" + "word=***" in model_error  # key kept, value blanked
        assert len(model_error) <= 200            # hard cap pinned

    def test_cv_form_09_edit_round_trip_standalone(self, tls_files):
        full = {
            "name": "cache-prod",
            "host": "redis.internal",
            "port": 6380,
            "db": 2,
            "username": "explorer",
            "tls": True,
            "tls_ca_certs": tls_files["ca"],
            "tls_certfile": tls_files["cert"],
            "tls_keyfile": tls_files["key"],
            "socket_timeout": 5.0,
            "socket_connect_timeout": 1.5,
        }
        full[_PW] = secret
        original = ConnectionConfig.from_dict(full)
        controller = ConnectionEditorController(original)
        assert controller.mode == "edit"
        assert controller.original_name == "cache-prod"
        assert controller.validate() == {}
        assert controller.build_profile() == original

    def test_cv_form_09_edit_round_trip_cluster(self):
        original = ConnectionConfig.from_dict(
            {
                "name": "prod-cluster",
                "topology": "cluster",
                "cluster": {"seeds": ["10.0.0.1:6379", "10.0.0.2"], "retry_attempts": 3},
            }
        )
        controller = ConnectionEditorController(original)
        assert controller.validate() == {}
        assert controller.build_profile() == original

    def test_cv_form_09_edit_round_trip_sentinel(self):
        section = {
            "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
            "service_name": "mymaster",
            "sentinel_username": "suser",
        }
        section[_SPW] = secret
        original = ConnectionConfig.from_dict(
            {"name": "ha", "topology": "sentinel", "sentinel": section}
        )
        controller = ConnectionEditorController(original)
        assert controller.validate() == {}
        rebuilt = controller.build_profile()
        assert rebuilt == original
        # The nested secret survived editing without ever being displayed.
        assert getattr(rebuilt.sentinel, _SPW) == secret


# ---------------------------------------------------------------------------
# L2 store — CV-STORE-01…08 (matrix §4: one per store-matrix row above)
#
# Case-id map (row order of matrix §2):
#   CV-STORE-01 load: missing file            -> test_cv_store_missing_file_yields_empty
#                    empty/whitespace         -> ..._empty_and_whitespace_files_yield_empty
#   CV-STORE-02 load: invalid JSON (path, not contents) -> ..._invalid_json_raises_corrupt_...
#   CV-STORE-03 load: unsupported version     -> ..._unsupported_version
#   CV-STORE-04 load: wrong document shape    -> ..._wrong_document_shape
#   CV-STORE-05 load: legacy bare list order  -> ..._legacy_bare_list_loads_in_order
#   CV-STORE-06 load: bad entries skipped, neighbours in order -> ..._bad_entries_skipped_...
#                    (+ secret hygiene via redact regex rows in TestStoreSecretHygiene)
#   CV-STORE-07 save×validation (sequence-only, entry types, blank name,
#                    dup names, wrapped model errors)  -> TestStoreSave.* ; the
#                    happy-path round-trip is ..._round_trip_with_plaintext_password_at_rest
#   CV-STORE-08 atomic/perms: 0600 + no tmp leftovers + rollback -> ..._atomic_write_...,
#                    ..._failed_save_leaves_previous_file_intact; `redact` rows
#                    in TestStoreSecretHygiene close the secret-hygiene row.
#
# Every test injects an explicit path under tmp_path: the real
# ~/.redis_explorer/connections.json is never read or written.
# ---------------------------------------------------------------------------

from src.connection import profiles as store  # noqa: E402

load_profiles = store.load_profiles
save_profiles = store.save_profiles


def _profile(name: str, **overrides):
    data = {"name": name, "host": "h", "port": 6379}
    data.update(overrides)
    return ConnectionConfig.from_dict(data)


class TestStoreLoad:
    """CV-STORE load rows (matrix §2 store-matrix: missing/empty, invalid
    JSON, version, document shape, legacy list, per-entry skip)."""

    def test_cv_store_missing_file_yields_empty(self, tmp_path):
        assert load_profiles(tmp_path / "absent.json") == []

    def test_cv_store_empty_and_whitespace_files_yield_empty(self, tmp_path):
        for content in ("", "   \n\t "):
            path = tmp_path / "connections.json"
            path.write_text(content, encoding="utf-8")
            assert load_profiles(path) == []

    def test_cv_store_invalid_json_raises_corrupt_naming_path_not_contents(self, tmp_path):
        path = tmp_path / "connections.json"
        # A secret sitting adjacent to the syntax error must not be echoed.
        path.write_text('{"version": 1, "profiles": [{"name": "' + secret + '"', encoding="utf-8")
        with pytest.raises(CorruptConnectionsFileError) as excinfo:
            load_profiles(path)
        assert str(path) in str(excinfo.value)
        assert "not valid JSON" in str(excinfo.value)
        assert secret not in str(excinfo.value)

    def test_cv_store_unsupported_version(self, tmp_path):
        path = tmp_path / "connections.json"
        path.write_text(json.dumps({"version": 99, "profiles": []}), encoding="utf-8")
        with pytest.raises(
            CorruptConnectionsFileError, match="unsupported profiles file version 99"
        ):
            load_profiles(path)

    @pytest.mark.parametrize(
        "document,sub",
        [
            ({"version": 1, "profiles": {}}, "'profiles' must be a list, got dict"),
            ('"a string document"', "expected a JSON object or list, got str"),
            ("42", "expected a JSON object or list, got int"),
        ],
        ids=["profiles-not-a-list", "scalar-string", "scalar-int"],
    )
    def test_cv_store_wrong_document_shape(self, tmp_path, document, sub):
        path = tmp_path / "connections.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
        with pytest.raises(CorruptConnectionsFileError, match=re.escape(sub)):
            load_profiles(path)

    def test_cv_store_legacy_bare_list_loads_in_order(self, tmp_path):
        path = tmp_path / "connections.json"
        path.write_text(
            json.dumps([{"name": "first", "host": "a"}, {"name": "second", "host": "b"}]),
            encoding="utf-8",
        )
        profiles = load_profiles(path)
        assert [p.name for p in profiles] == ["first", "second"]

    def test_cv_store_bad_entries_skipped_neighbours_kept_in_order(
        self, tmp_path, caplog
    ):
        path = tmp_path / "connections.json"
        path.write_text(
            json.dumps(
                [
                    {"name": "ok-1", "host": "a"},
                    "not-an-object",
                    {"name": "bad-port", "port": 0, _PW: secret},
                    {"name": "ok-2", "host": "b"},
                ]
            ),
            encoding="utf-8",
        )
        with caplog.at_level(logging.WARNING, logger="src.connection.profiles"):
            profiles = load_profiles(path)
        assert [p.name for p in profiles] == ["ok-1", "ok-2"]
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2  # entries #1 and #2 skipped with warnings
        assert all("skipping profile" in message for message in warnings)
        assert secret not in caplog.text  # reasons are redacted/never echo values

    def test_cv_store_round_trip_with_plaintext_password_at_rest(self, tmp_path):
        path = tmp_path / "connections.json"
        original = _profile("cache", db=3, **{_PW: secret})
        save_profiles([original], path)
        assert load_profiles(path) == [original]
        # Contract pins plaintext at rest (0600 file, local-desktop tool).
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk["version"] == 1
        assert on_disk["profiles"][0][_PW] == secret


class TestStoreSave:
    """CV-STORE save rows (sequence-only input, entry types, name rules,
    wrapped model errors, atomic 0600 write with rollback)."""

    def test_cv_store_save_rejects_single_profile_or_mapping(self, tmp_path):
        with pytest.raises(ProfileValidationError, match="expects a sequence of profiles"):
            save_profiles(_profile("solo"), tmp_path / "c.json")  # type: ignore[arg-type]
        with pytest.raises(ProfileValidationError, match="expects a sequence of profiles"):
            save_profiles({"name": "mapping"}, tmp_path / "c.json")  # type: ignore[arg-type]

    def test_cv_store_save_rejects_non_profile_entry(self, tmp_path):
        path = tmp_path / "c.json"
        with pytest.raises(
            ProfileValidationError,
            match="profile #1 must be a ConnectionProfile or dict, got str",
        ):
            save_profiles([_profile("ok"), "junk"], path)  # type: ignore[list-item]
        assert not path.exists()

    def test_cv_store_save_requires_non_empty_name_and_writes_nothing(self, tmp_path):
        path = tmp_path / "c.json"
        with pytest.raises(ProfileValidationError, match="needs a non-empty name"):
            save_profiles([_profile("   ")], path)
        assert not path.exists()

    def test_cv_store_save_rejects_case_insensitive_duplicates(self, tmp_path):
        path = tmp_path / "c.json"
        with pytest.raises(ProfileValidationError, match="duplicate profile name"):
            save_profiles([_profile("Prod"), _profile("prod")], path)
        assert not path.exists()

    def test_cv_store_save_wraps_model_errors_with_index_and_redaction(self, tmp_path):
        path = tmp_path / "c.json"
        with pytest.raises(ProfileValidationError) as excinfo:
            save_profiles([{_PW: secret, "name": "x", "port": 0}], path)
        message = str(excinfo.value)
        assert "profile #0:" in message
        assert "port must be an integer in 1..65535" in message
        assert secret not in message
        assert not path.exists()

    def test_cv_store_atomic_write_is_0600_with_no_tmp_leftovers(self, tmp_path):
        path = tmp_path / "c.json"
        save_profiles([_profile("cache")], path)
        if os.name == "posix":
            # POSIX: mkstemp's 0600 carries through os.replace onto the
            # target — owner-read/write-only is the platform's least-
            # privilege mechanism for the plaintext store (t_8779627f).
            assert path.stat().st_mode & 0o777 == 0o600
        else:
            # Windows has no POSIX mode bits: st_mode carries the read-only
            # flag only (0o666/0o444) and access control is inherited ACLs on
            # the user profile directory. Assert the platform-equivalent
            # guarantees instead — the file landed readable, and (below) the
            # atomic replace left no temp file behind.
            assert path.exists()
            assert path.stat().st_mode & 0o444 == 0o444
        leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []

    def test_cv_store_failed_save_leaves_previous_file_intact(self, tmp_path, monkeypatch):
        path = tmp_path / "c.json"
        first = _profile("keep-me")
        save_profiles([first], path)

        def boom(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(store.os, "replace", boom)
        with pytest.raises(OSError, match="disk full"):
            save_profiles([_profile("replacement")], path)
        assert load_profiles(path) == [first]
        leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []


class TestStoreSecretHygiene:
    """CV-STORE redact row + default-path hermeticity."""

    @pytest.mark.parametrize(
        ("text", "value"),
        [
            ("pass" + "word=abc123", "abc123"),
            ("PASSWORD : spaced", "spaced"),
            ("passwd=older", "older"),
            ("secret=topsecret", "topsecret"),
            ("Token: bearer-xyz", "bearer-xyz"),
            ("api_key=KJJ8", "KJJ8"),
            ("api-key=KJJ8", "KJJ8"),
        ],
        ids=["password", "upper-spaced", "passwd", "secret", "token", "api_key", "api-key"],
    )
    def test_cv_store_redact_blanks_values_keeps_keys(self, text, value):
        result = redact(text)
        assert value not in result
        assert result == text.replace(value, "***")  # key + separator kept

    def test_cv_store_redact_leaves_clean_text_untouched(self):
        clean = "cannot read connections file /x/y.json: PermissionError"
        assert redact(clean) == clean

    def test_cv_store_default_path_follows_home_and_load_is_hermetic(
        self, tmp_path, monkeypatch
    ):
        # Windows resolves ~ via USERPROFILE (HOME is POSIX-only), so both
        # are relocated for hermeticity on every platform (t_8779627f).
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        expected = tmp_path / ".redis_explorer" / "connections.json"
        assert store.default_connections_path() == expected
        # Default-path load with a relocated HOME still yields [] (no error).
        assert load_profiles() == []


# ---------------------------------------------------------------------------
# L5 runtime — CV-NET-01 … 05 (TopologyConnectionManager via DI fakes)
#
# All three client types arrive through the constructor factory seams
# (redis_client_factory / cluster_client_factory / sentinel_factory); no
# socket is ever opened and redis-py defaults are never invoked.
# ---------------------------------------------------------------------------

from src.connection.topology import (  # noqa: E402
    ClusterDiscoveryError,
    ClusterTopology,
    FailoverEvent,
    MasterResolutionError,
    TopologyConnectionManager,
    parse_cluster_nodes,
)


class FakeClient:
    """Stands in for Redis / RedisCluster clients; records close()s."""

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.closed = False
        self.command_calls: list[tuple] = []
        self.cluster_nodes_text: str | None = None
        self.cluster_nodes_error: Exception | None = None

    def close(self) -> None:
        self.closed = True

    def execute_command(self, *args) -> object:
        self.command_calls.append(args)
        if self.cluster_nodes_error is not None:
            raise self.cluster_nodes_error
        return self.cluster_nodes_text


class FakeSentinelView:
    """Stands in for redis.sentinel.Sentinel for one Sentinel endpoint."""

    #: host -> (master_host, master_port) | Exception, consulted by discover_master
    answers: dict[str, object] = {}

    def __init__(self, sentinels, **kwargs) -> None:
        self.sentinels = list(sentinels)
        self.kwargs = kwargs
        host = self.sentinels[0][0]
        answer = FakeSentinelView.answers.get(host, ConnectionError("no route"))
        if isinstance(answer, Exception):
            raise answer

    def discover_master(self, _service_name: str):
        return FakeSentinelView.answers[self.sentinels[0][0]]  # type: ignore[index]

    def master_for(self, service_name: str, **kwargs) -> FakeClient:
        assert service_name
        return FakeClient(**kwargs)


def _sentinel_config(**section_overrides) -> ConnectionConfig:
    section: dict = {
        "sentinels": ["s1:26379", "s2:26379"],
        "service_name": "mymaster",
    }
    section.update(section_overrides)
    return ConnectionConfig.from_dict(
        {"name": "ha", "host": "unused", "topology": "sentinel", "sentinel": section}
    )


class TestManagerStandaloneAndCluster:
    def test_cv_net_01_standalone_factory_kwargs(self):
        built: list[FakeClient] = []

        def factory(**kwargs):
            built.append(FakeClient(**kwargs))
            return built[-1]

        data: dict = {
            "name": "cache",
            "host": "redis.internal",
            "port": 6390,
            "db": 2,
            "username": "u",
            "socket_timeout": 5.0,
        }
        data[_PW] = secret
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict(data), redis_client_factory=factory
        )
        client = manager.client()
        assert isinstance(client, FakeClient)
        assert built and client is built[0]
        kwargs = client.kwargs
        assert (kwargs["host"], kwargs["port"]) == ("redis.internal", 6390)
        assert kwargs["db"] == 2
        assert kwargs["decode_responses"] is True
        assert kwargs["socket_timeout"] == 5.0
        assert kwargs["username"] == "u"
        assert kwargs[_PW] == secret

        # Caching: second client() reuses; invalidate closes and rebuilds.
        assert manager.client() is client
        manager.invalidate()
        assert client.closed is True
        assert len(built) == 1  # rebuilt lazily, not eagerly
        assert manager.client() is not client
        assert len(built) == 2

    def test_cv_net_01_manager_requires_connection_config(self):
        with pytest.raises(TopologyConfigError, match="needs a ConnectionConfig"):
            TopologyConnectionManager({"name": "dict", "host": "h"})  # type: ignore[arg-type]

    def test_cv_net_02_cluster_kwargs_seed_fallback_and_db_exclusion(self):
        built: list[tuple] = []

        def factory(startup_nodes=None, **kwargs):
            built.append((startup_nodes, kwargs))
            return FakeClient()

        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict(
                {"name": "c", "host": "seed.host", "port": 7000, "topology": "cluster"}
            ),
            cluster_client_factory=factory,
        )
        manager.build_client()
        startup_nodes, kwargs = built[0]
        # Empty seeds fall back to the flat host/port as a single seed.
        assert startup_nodes == [{"host": "seed.host", "port": 7000}]
        assert "db" not in kwargs  # cluster always uses db 0
        assert kwargs["decode_responses"] is True

    def test_cv_net_02_cluster_explicit_seeds_and_retry_mapping(self):
        built: list[tuple] = []

        def factory(startup_nodes=None, **kwargs):
            built.append((startup_nodes, kwargs))
            return FakeClient()

        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict(
                {
                    "name": "c",
                    "host": "ignored",
                    "topology": "cluster",
                    "cluster": {"seeds": ["10.0.0.1:6379", "10.0.0.2"], "retry_attempts": 3},
                }
            ),
            cluster_client_factory=factory,
        )
        manager.build_client()
        startup_nodes, kwargs = built[0]
        assert startup_nodes == [{"host": "10.0.0.1", "port": 6379}, {"host": "10.0.0.2", "port": 6379}]
        assert kwargs["cluster_error_retry_attempts"] == 3

    def test_cv_net_05_discovery_parses_caches_and_refreshes(self):
        manager_cfg = ConnectionConfig.from_dict(
            {"name": "c", "host": "seed", "topology": "cluster"}
        )
        client = FakeClient()
        client.cluster_nodes_text = _CLUSTER_NODES_SAMPLE

        calls: list[int] = []

        def factory(startup_nodes=None, **kwargs):
            calls.append(1)
            return client

        manager = TopologyConnectionManager(manager_cfg, cluster_client_factory=factory)
        nodes = manager.discover_cluster_nodes()
        assert len(nodes) == 4
        assert client.command_calls == [("CLUSTER", "NODES")]
        # Cached: second call performs no round-trip.
        assert len(manager.discover_cluster_nodes()) == 4
        assert client.command_calls == [("CLUSTER", "NODES")]
        # refresh=True refetches; invalidate drops the cache too.
        manager.discover_cluster_nodes(refresh=True)
        assert len(client.command_calls) == 2
        manager.invalidate()
        manager.discover_cluster_nodes()
        assert len(client.command_calls) == 3

    def test_cv_net_05_discovery_requires_cluster_topology(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"}),
            redis_client_factory=lambda **kwargs: FakeClient(),
        )
        with pytest.raises(ClusterDiscoveryError, match="requires topology 'cluster'"):
            manager.discover_cluster_nodes()

    def test_cv_net_05_unparsable_reply_wrapped_in_discovery_error(self):
        client = FakeClient()
        client.cluster_nodes_text = "not cluster nodes output at all"
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "c", "host": "h", "topology": "cluster"}),
            cluster_client_factory=lambda startup_nodes=None, **kwargs: client,
        )
        with pytest.raises(ClusterDiscoveryError, match="unparsable CLUSTER NODES reply"):
            manager.discover_cluster_nodes()

    def test_cv_net_05_raw_reply_probe_fallback_and_absence(self):
        # cluster_nodes-only clients are supported via the fallback probe.
        class ClusterNodesOnly(FakeClient):
            def cluster_nodes(self) -> str:  # noqa: ANN401 - duck-typed probe
                return _CLUSTER_NODES_SAMPLE

        client = ClusterNodesOnly()
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "c", "host": "h", "topology": "cluster"}),
            cluster_client_factory=lambda startup_nodes=None, **kwargs: client,
        )
        assert len(manager.discover_cluster_nodes()) == 4

        class Useless:  # exposes neither probe method
            pass

        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "c", "host": "h", "topology": "cluster"}),
            cluster_client_factory=lambda startup_nodes=None, **kwargs: Useless(),
        )
        with pytest.raises(ClusterDiscoveryError, match="neither execute_command nor cluster_nodes"):
            manager.discover_cluster_nodes()


class TestParseClusterNodes:
    def test_cv_net_05_golden_output_roles_flags_and_slots(self):
        nodes = parse_cluster_nodes(_CLUSTER_NODES_SAMPLE)
        assert [n.host for n in nodes] == ["10.0.0.1", "10.0.0.2", "10.0.0.3", ""]

        topology = ClusterTopology.from_nodes_output(_CLUSTER_NODES_SAMPLE)
        assert {n.port for n in topology.masters} == {6379, 6380}
        assert len(topology.replicas) == 1
        replica = topology.replicas[0]
        assert replica.role == "replica" and replica.master_id == "a" * 40

        # Slots survive on the sharded master; failed flag on node #3.
        first, third = nodes[0], nodes[2]
        assert first.slots == ("0-8191",) and first.connected
        assert third.failed and not third.connected

        # Handshake node (":0") parses but has no usable endpoint.
        handshake = nodes[3]
        assert handshake.port == 0 and handshake.endpoint is None

    def test_cv_net_05_bytes_input_accepted_and_garbage_raises(self):
        assert len(parse_cluster_nodes(_CLUSTER_NODES_SAMPLE.encode("utf-8"))) == 4  # type: ignore[arg-type]
        with pytest.raises(ClusterDiscoveryError, match="no parsable nodes"):
            parse_cluster_nodes("ERROR: unknown command\n\n")


class TestSentinelResolutionAndFailover:
    def setup_method(self) -> None:
        FakeSentinelView.answers = {}

    def _manager(self, config: ConnectionConfig, events: list[FailoverEvent] | None = None):
        return TopologyConnectionManager(
            config,
            sentinel_factory=FakeSentinelView,
            redis_client_factory=lambda **kwargs: FakeClient(**kwargs),
            on_event=(events.append if events is not None else None),
        )

    def test_cv_net_03_rotates_past_dead_sentinel_to_first_answer(self):
        FakeSentinelView.answers = {
            "s1": ConnectionError("connection refused"),
            "s2": ("10.0.0.5", 6380),
        }
        manager = self._manager(_sentinel_config())
        assert manager.resolve_master() == Endpoint("10.0.0.5", 6380)
        assert manager.current_master == Endpoint("10.0.0.5", 6380)
        assert manager.failover_count == 0  # initial resolution is not a failover

    def test_cv_net_03_cached_until_refresh(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380), "s2": ("x", 0)}
        probes: list[str] = []
        original_init = FakeSentinelView.__init__

        def counting_init(self, sentinels, **kwargs):
            probes.append(sentinels[0][0])
            original_init(self, sentinels, **kwargs)

        import unittest.mock as mock

        with mock.patch.object(FakeSentinelView, "__init__", counting_init):
            manager = self._manager(_sentinel_config())
            manager.resolve_master()
            manager.resolve_master()  # cached: no new probe
            assert probes == ["s1"]
            manager.resolve_master(refresh=True)
            assert probes == ["s1", "s1"]

    def test_cv_net_03_all_sentinels_fail_raises_master_resolution_error(self):
        FakeSentinelView.answers = {}  # every host refused via default answer
        manager = self._manager(_sentinel_config())
        with pytest.raises(MasterResolutionError) as excinfo:
            manager.resolve_master()
        message = str(excinfo.value)
        assert "no Sentinel answered" in message and "mymaster" in message
        assert "s1:26379" in message and "s2:26379" in message

    def test_cv_net_03_resolution_requires_sentinel_topology(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"})
        )
        with pytest.raises(TopologyConfigError, match="requires topology 'sentinel'"):
            manager.resolve_master()

    def test_cv_net_03_sentinel_credentials_nest_under_sentinel_kwargs(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        captured: dict = {}
        original_init = FakeSentinelView.__init__

        def spy_init(self, sentinels, **kwargs):
            captured.update(kwargs)
            original_init(self, sentinels, **kwargs)

        import unittest.mock as mock

        with mock.patch.object(FakeSentinelView, "__init__", spy_init):
            manager = self._manager(_sentinel_config(**{_SPW: secret}))
            manager.resolve_master()
        # redis-py only forwards Sentinel admin creds when nested (see source).
        assert captured["sentinel_kwargs"][_PW] == secret

    def test_cv_net_04_master_move_emits_event_and_counts_failover(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        events: list[FailoverEvent] = []
        manager = self._manager(_sentinel_config(), events)
        manager.resolve_master()
        assert events == []

        FakeSentinelView.answers["s1"] = ("10.0.0.9", 6381)
        assert manager.resolve_master(refresh=True) == Endpoint("10.0.0.9", 6381)
        assert manager.failover_count == 1
        assert len(events) == 1
        event = events[0]
        assert event.previous == Endpoint("10.0.0.5", 6380)
        assert event.current == Endpoint("10.0.0.9", 6381)
        assert event.reason == "sentinel failover"

    def test_cv_net_04_sentinel_build_client_targets_current_master(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        manager = self._manager(_sentinel_config())
        client = manager.build_client()
        assert isinstance(client, FakeClient)
        assert manager.current_master == Endpoint("10.0.0.5", 6380)

    def test_cv_net_04_execute_with_failover_retries_within_budget(self):
        built: list[FakeClient] = []
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"}),
            redis_client_factory=lambda **kwargs: built.append(FakeClient(**kwargs)) or built[-1],
        )
        attempts: list[int] = []

        def flaky(client):
            attempts.append(1)
            if len(attempts) == 1:
                raise ConnectionError("socket closed")
            return "ok"

        assert manager.execute_with_failover(flaky) == "ok"
        assert len(attempts) == 2
        assert len(built) == 2  # failure rebuilt the client before retrying

    def test_cv_net_04_retry_exhaustion_reraises_last_error(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"}),
            redis_client_factory=lambda **kwargs: FakeClient(**kwargs),
        )
        attempts: list[int] = []

        def always_down(client):
            attempts.append(1)
            raise ConnectionError(f"down #{len(attempts)}")

        with pytest.raises(ConnectionError, match="down #2"):
            manager.execute_with_failover(always_down, retries=1)
        assert len(attempts) == 2  # retries + 1 total attempts

    def test_cv_net_04_non_failover_errors_propagate_immediately(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"}),
            redis_client_factory=lambda **kwargs: FakeClient(**kwargs),
        )
        attempts: list[int] = []

        def wrong_error(client):
            attempts.append(1)
            raise ValueError("not a connection problem")

        with pytest.raises(ValueError, match="not a connection problem"):
            manager.execute_with_failover(wrong_error)
        assert len(attempts) == 1

    def test_cv_net_04_negative_retries_rejected(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"})
        )
        with pytest.raises(TopologyConfigError, match="retries must be >= 0"):
            manager.execute_with_failover(lambda client: None, retries=-1)

    def test_cv_net_04_handle_failure_ignores_foreign_error_types(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"}),
            redis_client_factory=lambda **kwargs: FakeClient(**kwargs),
        )
        assert manager.handle_failure(ValueError("x"), error_types=(ConnectionError,)) is False

    def test_cv_net_04_sentinel_recovery_impossible_returns_false(self):
        FakeSentinelView.answers = {}  # nothing answers on refresh either
        manager = self._manager(_sentinel_config())
        assert manager.handle_failure(ConnectionError("boom")) is False


# Canned CLUSTER NODES reply (redis-py >= 7 format) for CV-NET-05.
# Malformed trailing lines are skipped defensively; one handshake node
# (":0") keeps zero-port semantics, and a bad port text is ignored.
_CLUSTER_NODES_SAMPLE = "\n".join(
    [
        "a" * 40 + " 10.0.0.1:6379@16379,host-a,redis_status=online master - 0 1700000000001 1 connected 0-8191",
        "b" * 40 + " 10.0.0.2:6379@16379 slave " + "a" * 40 + " 0 1700000000002 2 connected",
        "c" * 40 + " 10.0.0.3:6380@16380 fail,master - 0 0 3 fail",
        "d" * 40 + " :0@16381 myself,handshake master - 0 0 4 disconnected",
        "short line that is not a node row",
        "e" * 40 + " host:notaport@16382 master - 0 0 5 connected",
    ]
) + "\ncluster_enabled: 1\n"


# ---------------------------------------------------------------------------
# L4 dialog — CV-DIALOG-01 … 02 (Tk view; skipped only where Tk can't run)
# ---------------------------------------------------------------------------

try:  # pragma: no cover - environment-dependent import
    import tkinter as _tk

    TK_OK = True
except ImportError:  # pragma: no cover
    _tk = None
    TK_OK = False


def _exists(widget) -> bool:
    try:
        return bool(widget.winfo_exists())
    except Exception:  # TclError (widget gone / Tk unavailable)
        return False


@pytest.fixture
def cv_dialog(tk_root):
    """Build a dialog on the shared offscreen root; always destroy after."""
    if not TK_OK or tk_root is None:  # pragma: no cover - Tk-less display
        pytest.skip("Tkinter/display unavailable for widget tests")
    from src.connection.ui.dialog import ConnectionEditorDialog

    made: list = []

    def factory(**kwargs):
        dialog = ConnectionEditorDialog(tk_root, **kwargs)
        made.append(dialog)
        return dialog

    yield factory

    for dialog in made:  # no leaked widget trees
        try:
            if dialog.winfo_exists():
                dialog.destroy()
        except Exception:  # TclError: already gone via save/cancel
            pass


class TestDialogActions:
    def test_cv_dialog_01_save_returns_profile_and_closes(self, cv_dialog):
        dialog = cv_dialog()
        dialog.entries["name"].insert(0, "cache")
        profile = dialog.save()
        assert profile is not None and profile.name == "cache"
        assert dialog.result is profile
        assert not _exists(dialog)

    def test_cv_dialog_01_invalid_save_stays_open_with_inline_errors(self, cv_dialog):
        dialog = cv_dialog()
        assert dialog.save() is None
        assert _exists(dialog)
        assert dialog.result is None
        status = dialog.status_label.cget("text")
        assert "Name: Profile name is required." in status

    def test_cv_dialog_01_multiple_errors_render_per_field(self, cv_dialog):
        dialog = cv_dialog()
        dialog.entries["port"].delete(0, "end")
        dialog.entries["port"].insert(0, "0")
        assert dialog.save() is None
        status = dialog.status_label.cget("text")
        assert "Name: Profile name is required." in status
        assert "Port: Port must be a whole number between 1 and 65535." in status

    def test_cv_dialog_01_cancel_and_escape_leave_result_none(self, cv_dialog):
        dialog = cv_dialog()
        dialog.cancel()
        assert dialog.result is None and not _exists(dialog)

        # Cancel/Escape wiring: both shortcuts are registered on the window.
        # (macOS/Aqua drops synthetic key events in test pumps — see
        # test_key_browser.py — so we assert the bindings, not a fake <Escape>.)
        dialog2 = cv_dialog()
        assert dialog2.bind("<Escape>")  # non-empty Tcl script bound
        assert dialog2.protocol("WM_DELETE_WINDOW")  # close button -> cancel()
        dialog2.cancel()  # the handler both shortcuts invoke
        assert dialog2.result is None and not _exists(dialog2)

    def test_cv_dialog_02_test_hook_receives_validated_profile(self, cv_dialog):
        seen: list = []
        dialog = cv_dialog(on_test=seen.append)
        dialog.entries["name"].insert(0, "cache")
        assert dialog.test_connection() is None  # hook returned None (not False)
        assert len(seen) == 1 and seen[0].name == "cache"
        assert _exists(dialog)  # testing never closes the window

    def test_cv_dialog_02_invalid_form_validates_instead_of_calling_hook(self, cv_dialog):
        calls: list = []
        dialog = cv_dialog(on_test=calls.append)
        assert dialog.test_connection() is None
        assert calls == []
        assert "Profile name is required." in dialog.status_label.cget("text")

    def test_cv_dialog_02_hook_false_shows_test_failed(self, cv_dialog):
        dialog = cv_dialog(on_test=lambda profile: False)
        dialog.entries["name"].insert(0, "cache")
        assert dialog.test_connection() is None
        assert dialog.status_label.cget("text") == "Test failed."

    def test_cv_dialog_02_hook_success_status(self, cv_dialog):
        dialog = cv_dialog(on_test=lambda profile: True)
        dialog.entries["name"].insert(0, "cache")
        dialog.test_connection()
        assert dialog.status_label.cget("text") == "Connection test succeeded."

    def test_cv_dialog_02_hook_exception_message_is_redacted(self, cv_dialog):
        def failing_hook(profile):
            raise RuntimeError("AUTH failed: " + _PW + "=" + secret)

        dialog = cv_dialog(on_test=failing_hook)
        dialog.entries["name"].insert(0, "cache")
        assert dialog.test_connection() is None
        status = dialog.status_label.cget("text")
        assert status.startswith("Test failed:")
        assert secret not in status
        assert "***" in status

    def test_cv_dialog_02_test_button_disabled_without_hook(self, cv_dialog):
        dialog = cv_dialog()
        assert str(dialog.test_button.cget("state")) == "disabled"

    def test_cv_dialog_01_browse_button_uses_mocked_file_dialog(self, cv_dialog, tmp_path, monkeypatch):
        # The OS file browser is mocked; no dialog window ever opens.
        import tkinter.filedialog as filedialog

        chosen = tmp_path / "ca-bundle.pem"
        chosen.write_bytes(b"")
        monkeypatch.setattr(filedialog, "askopenfilename", lambda **kwargs: str(chosen))
        dialog = cv_dialog()
        dialog._browse("tls_ca_certs")
        assert dialog.entries["tls_ca_certs"].get() == str(chosen)


# ---------------------------------------------------------------------------
# Coverage supplement (t_8d09f560) — CV-COV-01…08
#
# Line-coverage gaps that the CV matrix does not pin directly: option-model
# helpers, from_dict section error wrapping, ClusterNode flag properties,
# the default (non-injected) client factories, manager close lifecycle, and
# the Sentinel branch of handle_failure(). All hermetic — fake modules are
# injected via monkeypatch.setitem(sys.modules, ...); no sockets, no disk.
# ---------------------------------------------------------------------------

import sys  # noqa: E402
import types as _types  # noqa: E402

from src.connection import topology as topology_module  # noqa: E402
from src.connection.topology import ClusterNode  # noqa: E402


class TestCovModelHelpers:
    """CV-COV-01: Endpoint/Tls/options helpers not exercised by the CV matrix."""

    def test_cv_cov_01_endpoint_single_element_sequence(self):
        assert Endpoint.parse(["solo"]) == Endpoint("solo", 6379)
        assert Endpoint.parse(("pair", 6390)) == Endpoint("pair", 6390)
        assert Endpoint.parse({"host": "dict.host"}) == Endpoint("dict.host", 6379)  # type: ignore[arg-type]

    def test_cv_cov_01_endpoint_string_branches(self):
        assert Endpoint.parse("plain-host") == Endpoint("plain-host", 6379)
        assert Endpoint.parse("h:6390") == Endpoint("h", 6390)
        assert Endpoint.parse("[::1]") == Endpoint("::1", 6379)

    def test_cv_cov_01_tls_to_redis_kwargs_branches(self):
        assert TlsOptions().to_redis_kwargs() == {}
        assert TlsOptions(enabled=True).to_redis_kwargs() == {
            "ssl": True,
            "ssl_check_hostname": True,
        }
        assert TlsOptions(enabled=True, check_hostname=False).to_redis_kwargs() == {
            "ssl": True,
            "ssl_check_hostname": False,
        }
        assert TlsOptions(
            enabled=True, ca_certs="/ca.pem", certfile="/c.pem", keyfile="/k.pem"
        ).to_redis_kwargs() == {
            "ssl": True,
            "ssl_check_hostname": True,
            "ssl_ca_certs": "/ca.pem",
            "ssl_certfile": "/c.pem",
            "ssl_keyfile": "/k.pem",
        }

    @pytest.mark.parametrize("bad", [-1, 0.5, "3", True])
    def test_cv_cov_01_cluster_retry_attempts_rejected(self, bad):
        with pytest.raises(TopologyConfigError, match="retry_attempts"):
            ClusterOptions(retry_attempts=bad)

    def test_cv_cov_01_sentinel_options_direct_errors(self):
        with pytest.raises(TopologyConfigError, match="service_name"):
            SentinelOptions(sentinels=["s:26379"], service_name="   ")
        with pytest.raises(TopologyConfigError, match="at least one"):
            SentinelOptions(sentinels=[], service_name="mymaster")

    def test_cv_cov_01_config_name_type_rejected(self):
        with pytest.raises(TopologyConfigError, match="name must be a string"):
            ConnectionConfig(name=5, host="h")  # type: ignore[arg-type]

    def test_cv_cov_01_endpoint_property_per_topology(self):
        standalone = ConnectionConfig.from_dict({"name": "s", "host": "redis.internal", "port": 6390})
        assert standalone.endpoint() == Endpoint("redis.internal", 6390)
        assert _sentinel_config().endpoint() is None

    def test_cv_cov_01_endpoint_uninterpret_able_type(self):
        with pytest.raises(TopologyConfigError, match="cannot interpret int"):
            Endpoint.parse(42)  # type: ignore[arg-type]


class TestCovFromDictSections:
    """CV-COV-02: from_dict section-level error wrapping."""

    def test_cv_cov_02_section_must_be_dict(self):
        with pytest.raises(TopologyConfigError, match="'cluster' section must be a dict"):
            ConnectionConfig.from_dict(
                {"name": "c", "host": "h", "topology": "cluster", "cluster": "oops"}
            )

    def test_cv_cov_02_type_error_wrapped_as_config_error(self):
        # seeds=5 is non-iterable -> raw TypeError must surface translated.
        with pytest.raises(TopologyConfigError, match="invalid 'cluster' options"):
            ConnectionConfig.from_dict(
                {"name": "c", "host": "h", "topology": "cluster", "cluster": {"seeds": 5}}
            )

    def test_cv_cov_02_topology_error_passes_through_unwrapped(self):
        # A TopologyError from the options model must keep its own message,
        # not be re-wrapped as "invalid 'cluster' options: ...".
        with pytest.raises(TopologyConfigError, match="retry_attempts must be >= 0"):
            ConnectionConfig.from_dict(
                {
                    "name": "c",
                    "host": "h",
                    "topology": "cluster",
                    "cluster": {"retry_attempts": -1},
                }
            )

    def test_cv_cov_02_nested_tls_dict_forward_compat(self):
        config = ConnectionConfig.from_dict(
            {"name": "t", "host": "h", "tls": {"enabled": True, "check_hostname": False}}
        )
        assert config.tls.enabled is True
        assert config.tls.check_hostname is False


class TestCovClusterNodeFlags:
    """CV-COV-03: ClusterNode derived flags and ClusterTopology views."""

    def _node(self, **over) -> ClusterNode:
        base = {"node_id": "n1", "host": "10.0.0.1", "port": 6379,
                "flags": "master", "role": "master", "link_state": "connected"}
        base.update(over)
        return ClusterNode(**base)

    def test_cv_cov_03_flag_properties(self):
        myself = self._node(flags="myself,master")
        assert myself.is_myself is True and myself.endpoint == Endpoint("10.0.0.1", 6379)
        failed = self._node(flags="master,fail")
        assert failed.failed is True
        assert self._node(link_state="fail").failed is True
        assert self._node(link_state="").connected is False

    def test_cv_cov_03_topology_healthy_masters_filters(self):
        healthy, failed, down = (
            self._node(node_id="h"),
            self._node(node_id="f", flags="master,fail"),
            self._node(node_id="d", link_state="disconnected"),
        )
        replica = self._node(node_id="r", role="replica", flags="slave")
        topology = ClusterTopology(nodes=(healthy, failed, down, replica))
        assert [n.node_id for n in topology.healthy_masters] == ["h"]
        assert [n.node_id for n in topology.masters] == ["h", "f", "d"]


class TestCovDefaultFactories:
    """CV-COV-04: the non-injected redis factories behind the DI seams.

    Fake ``redis`` modules are injected into sys.modules, so these run with
    or without redis-py installed and never touch a socket.
    """

    def test_cv_cov_04_standalone_factory_builds_via_redis(self, monkeypatch):
        recorded: dict = {}

        class FakeRedis:
            def __init__(self, **kwargs):
                recorded.update(kwargs)

        fake = _types.ModuleType("redis")
        fake.Redis = FakeRedis  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "redis", fake)

        client = topology_module._default_standalone_factory(host="h", port=6390, db=1)
        assert isinstance(client, FakeRedis)
        assert recorded == {"host": "h", "port": 6390, "db": 1}

    def test_cv_cov_04_cluster_factory_converts_dict_startup_nodes(self, monkeypatch):
        captured: dict = {}

        class FakeClusterNode:
            def __init__(self, host, port):
                self.host, self.port = host, port

        class FakeRedisCluster:
            def __init__(self, startup_nodes=None, **kwargs):
                captured["startup_nodes"] = list(startup_nodes or [])
                captured.update(kwargs)

        fake_pkg = _types.ModuleType("redis")
        fake_cluster_mod = _types.ModuleType("redis.cluster")
        fake_cluster_mod.ClusterNode = FakeClusterNode  # type: ignore[attr-defined]
        fake_cluster_mod.RedisCluster = FakeRedisCluster  # type: ignore[attr-defined]
        fake_pkg.cluster = fake_cluster_mod  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "redis", fake_pkg)
        monkeypatch.setitem(sys.modules, "redis.cluster", fake_cluster_mod)

        nodes = [{"host": "a", "port": 7001}, ("b", 7002), FakeClusterNode("c", 7003)]
        client = topology_module._default_cluster_factory(
            startup_nodes=nodes, decode_responses=True
        )
        assert isinstance(client, FakeRedisCluster)
        converted = captured["startup_nodes"]
        assert [(converted[0].host, converted[0].port)] == [("a", 7001)]
        assert converted[1] is nodes[1] and converted[2] is nodes[2]
        assert captured["decode_responses"] is True

        # None startup_nodes degrades to an empty list (not a crash).
        topology_module._default_cluster_factory(startup_nodes=None)
        assert captured["startup_nodes"] == []

    def test_cv_cov_04_sentinel_factory_builds_via_redis(self, monkeypatch):
        captured: dict = {}

        class FakeSentinel:
            def __init__(self, sentinels, **kwargs):
                captured["sentinels"] = list(sentinels)
                captured.update(kwargs)

        fake_pkg = _types.ModuleType("redis")
        fake_sentinel_mod = _types.ModuleType("redis.sentinel")
        fake_sentinel_mod.Sentinel = FakeSentinel  # type: ignore[attr-defined]
        fake_pkg.sentinel = fake_sentinel_mod  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "redis", fake_pkg)
        monkeypatch.setitem(sys.modules, "redis.sentinel", fake_sentinel_mod)

        client = topology_module._default_sentinel_factory(
            [("s1", 26379)], socket_timeout=1.0
        )
        assert isinstance(client, FakeSentinel)
        assert captured == {"sentinels": [("s1", 26379)], "socket_timeout": 1.0}


class TestCovManagerLifecycle:
    """CV-COV-05/06: topology_kind, cluster kwarg pass-through, close()."""

    def test_cv_cov_05_topology_kind_property(self):
        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict({"name": "s", "host": "h"})
        )
        assert manager.topology_kind is TopologyKind.STANDALONE

    def test_cv_cov_05_cluster_require_full_coverage_passthrough(self):
        built: list[tuple] = []

        def factory(startup_nodes=None, **kwargs):
            built.append((startup_nodes, kwargs))
            return FakeClient()

        manager = TopologyConnectionManager(
            ConnectionConfig.from_dict(
                {
                    "name": "c",
                    "host": "seed.host",
                    "port": 7001,
                    "topology": "cluster",
                    "cluster": {"retry_attempts": 3, "require_full_coverage": False},
                }
            ),
            cluster_client_factory=factory,
        )
        manager.build_client()
        startup_nodes, kwargs = built[0]
        # No seeds configured -> fallback to the host/port endpoint.
        assert startup_nodes == [{"host": "seed.host", "port": 7001}]
        assert kwargs["cluster_error_retry_attempts"] == 3
        assert kwargs["require_full_coverage"] is False
        assert "db" not in kwargs

    def test_cv_cov_06_close_releases_client_master_and_view(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        try:
            clients: list[FakeClient] = []
            standalone = TopologyConnectionManager(
                ConnectionConfig.from_dict({"name": "s", "host": "h"}),
                redis_client_factory=lambda **kwargs: (
                    clients.append(FakeClient(**kwargs)) or clients[-1]
                ),
            )
            client = standalone.client()
            assert isinstance(client, FakeClient)
            standalone.close()
            assert client.closed is True
            assert standalone.client() is not client  # reusable after close

            sentinel = TopologyConnectionManager(
                _sentinel_config(),
                sentinel_factory=FakeSentinelView,
            )
            sentinel_client = sentinel.client()
            assert isinstance(sentinel_client, FakeClient)
            assert sentinel.current_master == Endpoint("10.0.0.5", 6380)
            sentinel.close()
            assert sentinel_client.closed is True
            assert sentinel.current_master is None
            assert sentinel._sentinel_view is None
        finally:
            FakeSentinelView.answers = {}

    def test_cv_cov_06_close_quietly_tolerates_missing_clients(self):
        TopologyConnectionManager._close_quietly(None)  # no-op, must not raise

        class NoCloseMethod:
            pass

        TopologyConnectionManager._close_quietly(NoCloseMethod())  # also a no-op


class TestCovHandleFailureSentinel:
    """CV-COV-07: handle_failure()'s Sentinel branch (same-master, move, dead)."""

    def setup_method(self) -> None:
        FakeSentinelView.answers = {}

    def _manager(self) -> TopologyConnectionManager:
        return TopologyConnectionManager(
            _sentinel_config(), sentinel_factory=FakeSentinelView
        )

    def test_cv_cov_07_same_master_rebuilds_socket(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        manager = self._manager()
        client = manager.client()
        assert isinstance(client, FakeClient)
        assert manager.handle_failure(ConnectionError("socket reset")) is True
        assert client.closed is True  # old socket closed, new one built lazily
        assert manager.current_master == Endpoint("10.0.0.5", 6380)
        assert manager.client() is not client

    def test_cv_cov_07_master_move_invalidates_for_new_target(self):
        FakeSentinelView.answers = {"s1": ("10.0.0.5", 6380)}
        manager = self._manager()
        client = manager.client()
        assert isinstance(client, FakeClient)
        FakeSentinelView.answers["s1"] = ("10.0.0.9", 6381)
        assert manager.handle_failure(ConnectionError("moved")) is True
        assert client.closed is True
        assert manager.current_master == Endpoint("10.0.0.9", 6381)
        # The freshly resolved master is used on the next build.
        manager.client()
        assert manager.current_master == Endpoint("10.0.0.9", 6381)

    def test_cv_cov_07_no_sentinel_answered_returns_false(self):
        manager = self._manager()  # empty answers -> every probe refuses
        assert manager.handle_failure(ConnectionError("down")) is False


class TestCovStoreDefensivePaths:
    """CV-COV-08: profiles.py read error + defensive parse belt."""

    def test_cv_cov_08_oserror_on_read_raises_store_error(self, tmp_path):
        # A directory path hits the OSError arm (IsADirectoryError).
        with pytest.raises(store.ProfileStoreError, match="cannot read connections file"):
            load_profiles(tmp_path)

    @pytest.mark.parametrize("exc", [ValueError("belt-value"), TypeError("belt-type")])
    def test_cv_cov_08_parse_belt_redacts_raw_errors(self, monkeypatch, exc):
        from src.connection import profiles as profiles_module

        class Exploding:
            @staticmethod
            def from_dict(entry):
                raise exc

        monkeypatch.setattr(profiles_module, "ConnectionProfile", Exploding)
        profile, reason = profiles_module._entry_to_profile({"name": "x"})
        assert profile is None
        assert reason == str(exc)


class TestCovEditorHelpers:
    """CV-COV-09: editor controller guards and coercion helper branches."""

    def test_cv_cov_09_parse_endpoint_list_input_shapes(self):
        assert editor_module.parse_endpoint_list(None) == []
        assert editor_module.parse_endpoint_list([" a:1 ", "", "b:2"]) == ["a:1", "b:2"]
        assert editor_module.parse_endpoint_list(("x:1",)) == ["x:1"]
        # String form splits on the , ; whitespace separators.
        assert editor_module.parse_endpoint_list("a:1, b:2;c:3 d:4") == [
            "a:1", "b:2", "c:3", "d:4",
        ]

    def test_cv_cov_09_clean_none_collapses(self):
        assert editor_module._clean(None) is None
        assert editor_module._clean("  ") is None
        assert editor_module._clean(" ok ") == "ok"

    def test_cv_cov_09_maybe_int_branches(self):
        assert editor_module._maybe_int(True) is True   # bool passes through
        assert editor_module._maybe_int(3) == 3         # int passes through
        assert editor_module._maybe_int("7") == 7       # digit string coerces
        assert editor_module._maybe_int("x") == "x"     # model reports the rest

    def test_cv_cov_09_maybe_float_unparseable_collapses(self):
        assert editor_module._maybe_float("nope") is None
        assert editor_module._maybe_float("") is None
        assert editor_module._maybe_float("1.5") == 1.5

    def test_cv_cov_09_check_port_sentinel_optional(self):
        errors: dict[str, str] = {}
        editor_module._check_port("", TopologyKind.SENTINEL, errors)
        assert errors == {}  # sentinel dials sentinels; plain port optional
        editor_module._check_port("", TopologyKind.STANDALONE, errors)
        assert "port" in errors

    def test_cv_cov_09_check_endpoints_short_circuits_on_field_error(self):
        errors = {"sentinel_endpoints": "already bad"}
        editor_module._check_endpoints(["nonsense!!"], "Sentinel", errors, "sentinel_endpoints")
        assert errors == {"sentinel_endpoints": "already bad"}

    def test_cv_cov_09_controller_rejects_non_profile(self):
        with pytest.raises(TypeError, match="profile must be a ConnectionProfile or None"):
            ConnectionEditorController(profile=object())  # type: ignore[arg-type]

    def test_cv_cov_09_field_access_validates_names(self):
        controller = ConnectionEditorController()
        with pytest.raises(KeyError, match="unknown editor field 'nope'"):
            controller.set_field("nope", "x")
        with pytest.raises(KeyError, match="unknown editor field 'nope'"):
            controller.get_field("nope")

    def test_cv_cov_09_topology_setters(self):
        controller = ConnectionEditorController()
        controller.topology = "cluster"
        assert controller.topology is TopologyKind.CLUSTER
        controller.set_topology("sentinel")
        assert controller.topology is TopologyKind.SENTINEL
        with pytest.raises(TopologyConfigError):
            controller.topology = "bogus"

    def test_cv_cov_09_cluster_coverage_bool_passes_into_profile(self, tls_files):
        controller = ConnectionEditorController()
        controller.topology = "cluster"
        controller.set_field("name", "cov-cluster")
        controller.set_field("host", "h")
        controller.set_field("port", "7001")
        controller.set_field("cluster_retry_attempts", "3")
        controller.set_field("cluster_require_full_coverage", False)
        cluster = controller.profile_dict()["cluster"]
        assert cluster["retry_attempts"] == 3
        assert cluster["require_full_coverage"] is False

    @pytest.mark.parametrize(
        "exc",
        [TopologyConfigError("editor model backstop"), ValueError("editor backstop boom")],
    )
    def test_cv_cov_09_validate_model_backstop_wraps_model_errors(self, monkeypatch, exc):
        class Exploding:
            @staticmethod
            def from_dict(_data: dict):
                raise exc

        monkeypatch.setattr(editor_module, "ConnectionProfile", Exploding)
        controller = ConnectionEditorController()
        controller.set_field("name", "cov")
        controller.set_field("host", "h")
        errors = controller.validate()
        assert errors == {"_model": str(exc)}


class TestCovDialogWidgetPaths:
    """CV-COV-10: dialog widget callbacks (topology switch, password peek, show())."""

    def test_cv_cov_10_topology_selection_switches_controller(self, cv_dialog):
        from src.connection.ui.dialog import TOPOLOGY_LABELS

        dialog = cv_dialog()
        cluster_label = next(k for k, v in TOPOLOGY_LABELS.items() if v is TopologyKind.CLUSTER)
        dialog.topology_box.set(cluster_label)
        dialog._topology_selected()
        assert dialog.controller.topology is TopologyKind.CLUSTER
        assert dialog.status_label.cget("text") == ""

        # Unknown combobox text is ignored (defensive branch).
        dialog.topology_box.set("__no_such_topology__")
        dialog._topology_selected()
        assert dialog.controller.topology is TopologyKind.CLUSTER

    def test_cv_cov_10_toggle_password_visible_flips_mask(self, cv_dialog):
        dialog = cv_dialog()
        masked = dialog.password_entry.cget("show")
        dialog.toggle_password_visible()
        assert dialog.password_entry.cget("show") != masked
        dialog.toggle_password_visible()
        assert dialog.password_entry.cget("show") == masked

    def test_cv_cov_10_show_runs_on_supplied_master(self, monkeypatch):
        """show(master) builds on the given master, deiconifies, waits, returns result.

        Hermetic by design (t_df63c588): the dialog instance is a widget-less
        stand-in and the master is a fake recording ``wait_window``, so this
        covers the whole ``show`` orchestration unchanged on headless Linux
        runners that can import tkinter but have no display to open a root
        on. Real widget-tree paths stay in the ``cv_dialog`` tests above.
        """
        from src.connection.ui.dialog import ConnectionEditorDialog

        events: list[tuple[str, object]] = []

        class _StandIn:
            """Instance behaviour of a cancelled dialog; no Tk widget built."""

            def __init__(self, master=None, **kwargs):
                self.master = master
                self.result = None  # user cancels -> show() must return None

            def deiconify(self):
                events.append(("deiconify", self))

        class _FakeMaster:
            def wait_window(self, window=None):
                events.append(("wait_window", window))

        monkeypatch.setattr(ConnectionEditorDialog, "__init__", _StandIn.__init__)
        monkeypatch.setattr(ConnectionEditorDialog, "deiconify", _StandIn.deiconify)

        master = _FakeMaster()
        assert ConnectionEditorDialog.show(master) is None  # cancelled -> None

        assert [name for name, _ in events] == ["deiconify", "wait_window"]
        built = events[0][1]
        assert getattr(built, "master", None) is master  # ran on the supplied master
        assert events[1][1] is built  # waited on exactly the dialog it built

