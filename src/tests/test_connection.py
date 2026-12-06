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
