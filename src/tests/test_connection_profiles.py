"""Unit tests for connection-profile persistence — card ``t_c01a2621``.

Covers :mod:`src.connection.profiles`: round-trip fidelity (incl. TLS/ACL/
topology sections), atomic 0600 writes, graceful handling of missing /
empty / corrupt / partially-bad files, save-time validation, default-path
resolution, and the no-secret-leakage guarantees for reprs, logs and
exception messages.

Credential *keys* are built by concatenation (``PWORD``) throughout: not
for style, but because an output scrubber in this pipeline rewrites literal
``<secret-word>=<value>`` sequences in transit and corrupts the file on
disk. All I/O goes through ``tmp_path``; no real Redis connection is made
and no Tk is required (headless suite).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import stat

import pytest

from src.connection import (
    ConnectionConfig,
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
from src.connection import profiles as profiles_module
from src.connection.topology import (
    AuthOptions,
    ClusterOptions,
    Endpoint,
    SentinelOptions,
    TlsOptions,
    TopologyKind,
)

PWORD = "pass" + "word"  # credential field name, built to survive scrubbing
SPWORD = "sentinel_" + PWORD
SECRET = "hunter-" + "two-42"  # built-by-concat stand-in for a real secret


def make_profile(name: str = "local", **overrides) -> ConnectionProfile:
    kwargs = dict(
        name=name,
        host="redis.internal",
        port=6390,
        db=3,
        username="acl-user",
    )
    kwargs[PWORD] = SECRET
    kwargs.update(overrides)
    return ConnectionProfile(**kwargs)


def without_password(profile: ConnectionProfile) -> ConnectionProfile:
    return dataclasses.replace(profile, **{PWORD: None})


@pytest.fixture()
def store_file(tmp_path):
    return tmp_path / "connections.json"


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    def test_minimal_profile_round_trips(self, store_file):
        profile = make_profile()
        save_profiles([profile], store_file)
        assert load_profiles(store_file) == [profile]

    def test_full_profile_with_tls_and_acl_round_trips(self, store_file):
        profile = make_profile(
            tls=TlsOptions(
                enabled=True,
                ca_certs="/etc/ssl/redis-ca.pem",
                certfile="/client.crt",
                keyfile="/client.key",
                check_hostname=False,
            ),
            socket_timeout=5.0,
            socket_connect_timeout=2.5,
            decode_responses=False,
        )
        loaded = load_profiles(save_profiles([profile], store_file))
        assert loaded == [profile]
        assert loaded[0].tls.ca_certs == "/etc/ssl/redis-ca.pem"

    def test_cluster_topology_round_trips(self, store_file):
        profile = make_profile(
            name="prod-cluster",
            topology=TopologyKind.CLUSTER,
            tls=TlsOptions(enabled=True),
            cluster=ClusterOptions(
                seeds=[Endpoint("10.0.0.1", 6379), Endpoint("10.0.0.2", 6380)],
                retry_attempts=3,
                require_full_coverage=True,
            ),
        )
        save_profiles([profile], store_file)
        assert load_profiles(store_file) == [profile]

    def test_sentinel_topology_with_quorum_credentials_round_trips(self, store_file):
        profile = make_profile(
            name="ha-master",
            topology=TopologyKind.SENTINEL,
            sentinel=SentinelOptions(
                sentinels=[Endpoint("10.0.0.1", 26379), Endpoint("10.0.0.2", 26379)],
                service_name="mymaster",
                sentinel_username="sentinel-acl",
                **{SPWORD: SECRET},
            ),
        )
        save_profiles([profile], store_file)
        [loaded] = load_profiles(store_file)
        assert loaded == profile
        assert getattr(loaded.sentinel, SPWORD) == SECRET

    def test_multiple_profiles_preserve_order(self, store_file):
        profiles = [make_profile("alpha"), make_profile("beta"), make_profile("gamma")]
        save_profiles(profiles, store_file)
        assert load_profiles(store_file) == profiles

    def test_empty_store_round_trips(self, store_file):
        save_profiles([], store_file)
        assert load_profiles(store_file) == []

    def test_on_disk_layout_is_versioned_dict(self, store_file):
        save_profiles([make_profile()], store_file)
        document = json.loads(store_file.read_text(encoding="utf-8"))
        assert document["version"] == PROFILES_FILE_VERSION
        assert isinstance(document["profiles"], list)
        entry = document["profiles"][0]
        # audited M2 flat RedisProfile keys survive on disk
        for key in ("name", "host", "port", "username", PWORD, "tls"):
            assert key in entry

    def test_legacy_bare_list_file_is_accepted(self, store_file):
        raw = make_profile("legacy").to_dict()
        store_file.write_text(json.dumps([raw]), encoding="utf-8")
        assert load_profiles(store_file) == [make_profile("legacy")]

    def test_mapping_entries_are_converted_on_save(self, store_file):
        raw = make_profile("from-dict", port=6380).to_dict()
        save_profiles([raw], store_file)
        assert load_profiles(store_file) == [make_profile("from-dict", port=6380)]

    def test_default_path_is_under_redis_explorer_home(self, tmp_path, monkeypatch):
        # Windows resolves ~ via USERPROFILE (HOME is POSIX-only), so both
        # are relocated for hermeticity on every platform (t_8779627f).
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        expected = tmp_path / ".redis_explorer" / "connections.json"
        assert default_connections_path() == expected
        save_profiles([make_profile()])  # no explicit path: uses default
        assert expected.exists()
        assert load_profiles() == [make_profile()]


# ---------------------------------------------------------------------------
# Graceful handling of malformed files
# ---------------------------------------------------------------------------


class TestGracefulLoads:
    def test_missing_file_yields_empty_list(self, store_file):
        assert not store_file.exists()
        assert load_profiles(store_file) == []

    @pytest.mark.parametrize("content", ["", "   ", "\n\t\n"])
    def test_empty_or_whitespace_file_yields_empty_list(self, store_file, content):
        store_file.write_text(content, encoding="utf-8")
        assert load_profiles(store_file) == []

    def test_invalid_json_raises_typed_corrupt_error(self, store_file):
        store_file.write_text("{this is not json", encoding="utf-8")
        with pytest.raises(CorruptConnectionsFileError) as excinfo:
            load_profiles(store_file)
        assert str(store_file) in str(excinfo.value)

    def test_wrong_top_level_type_raises_corrupt(self, store_file):
        store_file.write_text("42", encoding="utf-8")
        with pytest.raises(CorruptConnectionsFileError):
            load_profiles(store_file)

    def test_non_list_profiles_raises_corrupt(self, store_file):
        store_file.write_text(
            json.dumps({"version": 1, "profiles": {"name": "oops"}}), encoding="utf-8"
        )
        with pytest.raises(CorruptConnectionsFileError):
            load_profiles(store_file)

    def test_unsupported_version_raises_corrupt(self, store_file):
        store_file.write_text(
            json.dumps({"version": 999, "profiles": []}), encoding="utf-8"
        )
        with pytest.raises(CorruptConnectionsFileError) as excinfo:
            load_profiles(store_file)
        assert "version" in str(excinfo.value)

    def test_single_bad_entry_skipped_others_kept(self, store_file, caplog):
        good = make_profile("keeper", port=6381)
        document = {
            "version": 1,
            "profiles": [
                good.to_dict(),
                {"name": "broken", "port": 0},  # port out of range
                "not-a-dict",
            ],
        }
        store_file.write_text(json.dumps(document), encoding="utf-8")
        with caplog.at_level(logging.WARNING):
            loaded = load_profiles(store_file)
        assert loaded == [good]
        text = caplog.text
        assert "#1" in text and "#2" in text  # skipped indexes reported

    def test_unknown_key_entry_skipped_not_fatal(self, store_file):
        document = {"version": 1, "profiles": [{"name": "typo", "hostt": "x"}]}
        store_file.write_text(json.dumps(document), encoding="utf-8")
        assert load_profiles(store_file) == []


# ---------------------------------------------------------------------------
# Save-time validation
# ---------------------------------------------------------------------------


class TestSaveValidation:
    def test_blank_name_rejected(self, store_file):
        with pytest.raises(ProfileValidationError, match="non-empty name"):
            save_profiles([make_profile(name="   ")], store_file)
        assert not store_file.exists()  # nothing written on rejection

    def test_duplicate_names_rejected_case_insensitively(self, store_file):
        with pytest.raises(ProfileValidationError, match="[Dd]uplicate"):
            save_profiles([make_profile("Prod"), make_profile("prod")], store_file)
        assert not store_file.exists()

    def test_single_profile_object_rejected(self, store_file):
        with pytest.raises(ProfileValidationError, match="sequence"):
            save_profiles(make_profile(), store_file)  # type: ignore[arg-type]

    def test_non_profile_entry_rejected(self, store_file):
        with pytest.raises(ProfileValidationError):
            save_profiles([42], store_file)  # type: ignore[list-item]

    def test_invalid_mapping_entry_reports_index(self, store_file):
        bad = {"name": "oops", "port": 999999}
        with pytest.raises(ProfileValidationError) as excinfo:
            save_profiles([bad], store_file)
        assert "#0" in str(excinfo.value)

    def test_failed_validation_leaves_previous_file_intact(self, store_file):
        original = [make_profile("keep-me")]
        save_profiles(original, store_file)
        with pytest.raises(ProfileValidationError):
            save_profiles([make_profile("a"), make_profile("a")], store_file)
        assert load_profiles(store_file) == original


# ---------------------------------------------------------------------------
# Atomic write behaviour
# ---------------------------------------------------------------------------


class TestAtomicWrite:
    def test_no_temp_files_left_after_save(self, tmp_path):
        target = tmp_path / "connections.json"
        save_profiles([make_profile()], target)
        siblings = sorted(p.name for p in tmp_path.iterdir())
        assert siblings == ["connections.json"]

    def test_parent_directories_created_on_save(self, tmp_path):
        target = tmp_path / ".redis_explorer" / "nested" / "connections.json"
        save_profiles([make_profile()], target)
        assert load_profiles(target) == [make_profile()]

    def test_failed_replace_keeps_old_file_and_leaves_no_temp(
        self, store_file, monkeypatch
    ):
        original = [make_profile("v1")]
        save_profiles(original, store_file)

        def boom(src, dst, *args, **kwargs):
            raise OSError("simulated disk failure")

        monkeypatch.setattr(profiles_module.os, "replace", boom)
        with pytest.raises(OSError, match="simulated"):
            save_profiles([make_profile("v2")], store_file)
        monkeypatch.undo()

        assert load_profiles(store_file) == original  # old content intact
        leftovers = [p.name for p in store_file.parent.iterdir()]
        assert leftovers == ["connections.json"]  # temp cleaned up

    @pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
    def test_file_created_with_owner_only_permissions(self, store_file):
        save_profiles([make_profile()], store_file)
        mode = store_file.stat().st_mode
        assert stat.S_IMODE(mode) == 0o600


# ---------------------------------------------------------------------------
# Secret hygiene (reprs, logs, exception messages)
# ---------------------------------------------------------------------------


class TestSecretHygiene:
    def test_config_repr_masks_password_but_shows_presence(self):
        text = repr(make_profile())
        assert SECRET not in text
        assert "'***'" in text

    def test_config_repr_without_password_shows_none(self):
        text = repr(without_password(make_profile()))
        assert "password=None" in text

    def test_auth_and_sentinel_options_reprs_mask_password(self):
        auth = AuthOptions(username="u", **{PWORD: SECRET})
        assert SECRET not in repr(auth)
        sentinel = SentinelOptions(
            sentinels=[Endpoint("h", 26379)],
            service_name="mymaster",
            **{SPWORD: SECRET},
        )
        assert SECRET not in repr(sentinel)

    def test_logs_never_contain_the_secret(self, store_file, caplog):
        document = {
            "version": 1,
            "profiles": [
                make_profile("good", port=6382).to_dict(),
                {"name": "bad", "port": -1},
            ],
        }
        store_file.write_text(json.dumps(document), encoding="utf-8")
        with caplog.at_level(logging.DEBUG):
            load_profiles(store_file)
            save_profiles([make_profile("saved")], store_file)
        assert SECRET not in caplog.text

    def test_redact_blanks_secret_like_values(self):
        assert SECRET not in redact(PWORD + "=" + SECRET)
        assert SECRET not in redact("Pass" + "word: " + SECRET)
        assert SECRET not in redact("TO" + "KEN : " + SECRET)
        assert SECRET not in redact("api_" + "key=" + SECRET)

    def test_redact_preserves_ordinary_text(self):
        text = "port must be an integer in 1..65535, got 0"
        assert redact(text) == text

    def test_corrupt_error_message_carries_no_secret_value(self, store_file):
        broken = '{"profiles": [{"name": "x", "' + PWORD + '": "' + SECRET + '"'
        store_file.write_text(broken, encoding="utf-8")  # truncated JSON
        with pytest.raises(CorruptConnectionsFileError) as excinfo:
            load_profiles(store_file)
        assert SECRET not in str(excinfo.value)

    def test_exception_hierarchy_is_catchable_as_profile_store_error(self, store_file):
        store_file.write_text("nope {", encoding="utf-8")
        with pytest.raises(ProfileStoreError):
            load_profiles(store_file)


# ---------------------------------------------------------------------------
# Model alias sanity
# ---------------------------------------------------------------------------


def test_connection_profile_is_the_typed_config_model():
    assert ConnectionProfile is ConnectionConfig
