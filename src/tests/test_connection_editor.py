"""Tests for the add/edit connection dialog (card ``t_a1d1a6f4``).

Two layers, mirroring ``src/connection/ui/``:

* :class:`ConnectionEditorController` — pure Python; runs everywhere with no
  display: defaults, per-field validation messages, name-uniqueness hook,
  TLS sanity, topology sections, and exact edit round-trips.
* :class:`ConnectionEditorDialog` — real Tk widgets on the shared offscreen
  ``tk_root`` root (from ``src.tests.test_theme``, registered as a plugin in
  the root ``conftest.py``), driven programmatically without ``mainloop()``:
  rendering, password masking + toggle, TLS/topology state changes, and the
  save/cancel/test outcomes.

No test is skipped or deselected to reach green; Tk view tests skip only
where the platform genuinely has no display (same convention as the M7
dashboard, M9 theme, and key-browser UI suites).
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.connection.profiles import ConnectionProfile  # noqa: E402
from src.connection.topology import (  # noqa: E402
    ClusterOptions,
    Endpoint,
    SentinelOptions,
    TlsOptions,
    TopologyKind,
)
from src.connection.ui.editor import (  # noqa: E402
    ConnectionEditorController,
    ConnectionEditorError,
    parse_endpoint_list,
)

try:  # pragma: no cover - trivial guard
    import tkinter as tk  # noqa: F401

    TK_IMPORTABLE = True
except Exception:  # noqa: BLE001 - any Tk import failure means no widgets
    TK_IMPORTABLE = False


def make_profile(**overrides) -> ConnectionProfile:
    base = {
        "name": "cache-prod",
        "host": "redis.internal",
        "port": 6380,
        "db": 2,
        "username": "explorer",
        "password": "s3cr3t",
    }
    base.update(overrides)
    return ConnectionProfile.from_dict(base)


# ---------------------------------------------------------------------------
# 1. Controller — add mode defaults & basics
# ---------------------------------------------------------------------------


class TestControllerAddMode:
    def test_empty_name_is_rejected_with_clear_message(self):
        c = ConnectionEditorController()
        assert c.mode == "add"
        errors = c.validate()
        assert errors == {"name": "Profile name is required."}
        with pytest.raises(ConnectionEditorError) as excinfo:
            c.build_profile()
        assert excinfo.value.errors["name"]
        assert isinstance(excinfo.value, ValueError)

    def test_blank_name_still_rejected(self):
        c = ConnectionEditorController()
        c.set_field("name", "   ")
        assert "name" in c.validate()

    def test_minimal_valid_profile_builds_standalone_defaults(self):
        c = ConnectionEditorController()
        c.set_field("name", "Local")
        profile = c.build_profile()
        assert isinstance(profile, ConnectionProfile)
        assert profile.name == "Local"
        assert profile.topology is TopologyKind.STANDALONE
        assert (profile.host, profile.port, profile.db) == ("localhost", 6379, 0)
        assert profile.username is None and profile.password is None
        assert profile.tls.enabled is False
        assert profile.cluster is None and profile.sentinel is None

    def test_text_values_are_trimmed_and_empty_collapses_to_none(self):
        c = ConnectionEditorController()
        c.set_field("name", "  Trimmed  ")
        c.set_field("host", " example.org ")
        c.set_field("username", "   ")
        profile = c.build_profile()
        assert profile.name == "Trimmed" and profile.host == "example.org"
        assert profile.username is None

    def test_unknown_field_names_are_programming_errors(self):
        c = ConnectionEditorController()
        with pytest.raises(KeyError):
            c.set_field("nope", "x")
        with pytest.raises(KeyError):
            c.get_field("nope")

    def test_non_profile_argument_is_rejected(self):
        with pytest.raises(TypeError):
            ConnectionEditorController({"name": "dict-not-allowed"})


# ---------------------------------------------------------------------------
# 2. Controller — per-field validation messages
# ---------------------------------------------------------------------------


class TestFieldValidation:
    def _controller(self, **fields) -> ConnectionEditorController:
        c = ConnectionEditorController()
        c.set_field("name", "test")
        for key, value in fields.items():
            c.set_field(key, value)
        return c

    @pytest.mark.parametrize("bad", ["abc", "0", "-1", "65536", "63.79", ""])
    def test_bad_port_message(self, bad):
        errors = self._controller(port=bad).validate()
        assert errors.get("port") == "Port must be a whole number between 1 and 65535."

    @pytest.mark.parametrize("raw,expected", [("6380", 6380), ("1", 1), ("65535", 65535)])
    def test_good_ports(self, raw, expected):
        assert self._controller(port=raw).build_profile().port == expected

    @pytest.mark.parametrize("bad", ["-1", "x", "1.5"])
    def test_bad_db_message(self, bad):
        errors = self._controller(db=bad).validate()
        assert errors.get("db") == "Database must be a whole number >= 0."

    def test_blank_db_defaults_to_zero_and_numeric_db_parsed(self):
        assert self._controller(db="").build_profile().db == 0
        assert self._controller(db="7").build_profile().db == 7

    def test_host_required_without_spaces_for_standalone(self):
        errors = self._controller(host="").validate()
        assert errors.get("host") == "Host is required."
        errors = self._controller(host="two hosts").validate()
        assert errors.get("host") == "Host cannot contain spaces."

    @pytest.mark.parametrize("bad", ["0", "-3", "abc"])
    def test_timeout_messages(self, bad):
        errors = self._controller(socket_timeout=bad).validate()
        assert "Socket timeout" in errors["socket_timeout"]

    def test_timeouts_parsed_as_floats_or_none(self):
        c = self._controller(socket_timeout="5", socket_connect_timeout="1.25")
        profile = c.build_profile()
        assert profile.socket_timeout == 5.0
        assert profile.socket_connect_timeout == 1.25

    def test_all_errors_reported_at_once_not_one_by_one(self):
        errors = self._controller(host="", port="99999", db="-2").validate()
        assert {"host", "port", "db"} <= set(errors)


# ---------------------------------------------------------------------------
# 3. Controller — password, TLS options, name-uniqueness hook
# ---------------------------------------------------------------------------


class TestCredentialsAndTls:
    def test_password_is_carried_but_never_named_in_errors(self):
        c = ConnectionEditorController()
        c.set_field("name", "x")
        c.set_field("password", "hunter2!")
        assert c.build_profile().password == "hunter2!"
        # A failing build must not echo the password anywhere.
        c.set_field("port", "oops")
        errors = c.validate()
        assert all("hunter2" not in message for message in errors.values())

    def test_tls_disabled_drops_certificate_paths(self):
        c = ConnectionEditorController()
        c.set_field("name", "x")
        c.set_field("tls_certfile", "/tmp/whatever.pem")
        profile = c.build_profile()
        assert profile.tls.enabled is False
        assert profile.tls.certfile is None and profile.tls.ca_certs is None

    def test_cert_without_key_is_pairing_error(self, tmp_path):
        cert = tmp_path / "client.crt"
        cert.write_text("cert")
        c = ConnectionEditorController(verify_tls_paths=True)
        c.set_field("name", "x")
        c.set_field("tls_enabled", True)
        c.set_field("tls_certfile", str(cert))
        errors = c.validate()
        assert errors["tls_certfile"] == (
            "TLS certificate and key files must be set together."
        )

    def test_missing_tls_files_are_reported(self, tmp_path):
        c = ConnectionEditorController(verify_tls_paths=True)
        c.set_field("name", "x")
        c.set_field("tls_enabled", True)
        c.set_field("tls_ca_certs", str(tmp_path / "absent-ca.pem"))
        errors = c.validate()
        assert errors["tls_ca_certs"].startswith("TLS CA file not found:")

    def test_existing_tls_files_build_full_tls_profile(self, tmp_path):
        cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
        cert.write_text("c")
        key.write_text("k")
        c = ConnectionEditorController(verify_tls_paths=True)
        c.set_field("name", "x")
        c.set_field("tls_enabled", True)
        c.set_field("tls_ca_certs", str(cert))
        c.set_field("tls_certfile", str(cert))
        c.set_field("tls_keyfile", str(key))
        c.set_field("tls_check_hostname", False)
        profile = c.build_profile()
        assert profile.tls == TlsOptions(
            enabled=True, ca_certs=str(cert), certfile=str(cert),
            keyfile=str(key), check_hostname=False,
        )

    def test_path_verification_can_be_disabled_for_remote_material(self, tmp_path):
        c = ConnectionEditorController(verify_tls_paths=False)
        c.set_field("name", "x")
        c.set_field("tls_enabled", True)
        c.set_field("tls_ca_certs", "/nope/absent.pem")
        profile = c.build_profile()
        assert profile.tls.ca_certs == "/nope/absent.pem"

    def test_name_taken_hook_accepts_iterable_case_insensitively(self):
        c = ConnectionEditorController(is_name_taken=["Prod", "Staging"])
        c.set_field("name", "prod")
        assert "already used" in c.validate()["name"]
        c.set_field("name", "Dev")
        assert c.validate() == {}

    def test_name_taken_hook_accepts_callable(self):
        seen: list[str] = []

        def taken(name: str) -> bool:
            seen.append(name)
            return name.startswith("dup")

        c = ConnectionEditorController(is_name_taken=taken)
        c.set_field("name", "duplicate")
        assert "already used" in c.validate()["name"]
        assert seen == ["duplicate"]

    def test_broken_name_hook_fails_open_not_crash(self):
        def broken(_name: str) -> bool:
            raise RuntimeError("store offline")

        c = ConnectionEditorController(is_name_taken=broken)
        c.set_field("name", "anything")
        assert c.validate() == {}


# ---------------------------------------------------------------------------
# 4. Controller — topologies, round-trips, model backstop
# ---------------------------------------------------------------------------


class TestTopologiesAndRoundTrip:
    def test_sentinel_requires_endpoints_and_service_name(self):
        c = ConnectionEditorController()
        c.set_field("name", "s")
        c.set_topology("sentinel")
        errors = c.validate()
        assert "Sentinel endpoints are required" in errors["sentinel_endpoints"]
        assert "service name is required" in errors["sentinel_service_name"]

    def test_sentinel_valid_build_carries_acl_options(self):
        c = ConnectionEditorController()
        c.set_field("name", "s")
        c.set_topology("sentinel")
        c.set_field("sentinel_endpoints", "sent-a:26379, sent-b:26380")
        c.set_field("sentinel_service_name", "mymaster")
        c.set_field("sentinel_username", "acl-user")
        c.set_field("sentinel_password", "acl-pass")
        profile = c.build_profile()
        assert profile.sentinel is not None
        assert [str(ep) for ep in profile.sentinel.sentinels] == [
            "sent-a:26379", "sent-b:26380",
        ]
        assert profile.sentinel.service_name == "mymaster"
        assert profile.sentinel.sentinel_username == "acl-user"
        assert profile.sentinel.sentinel_password == "acl-pass"

    def test_invalid_sentinel_endpoint_named_in_error(self):
        c = ConnectionEditorController()
        c.set_field("name", "s")
        c.set_topology("sentinel")
        c.set_field("sentinel_endpoints", "ok:26379 bad:endpoint")
        c.set_field("sentinel_service_name", "mymaster")
        assert "bad:endpoint" in c.validate()["sentinel_endpoints"]

    def test_cluster_seeds_and_retry(self):
        c = ConnectionEditorController()
        c.set_field("name", "c")
        c.set_topology("cluster")
        c.set_field("cluster_seeds", "10.0.0.1:6379; 10.0.0.2:6380")
        c.set_field("cluster_retry_attempts", "3")
        profile = c.build_profile()
        assert profile.cluster is not None
        assert [str(ep) for ep in profile.cluster.seeds] == [
            "10.0.0.1:6379", "10.0.0.2:6380",
        ]
        assert profile.cluster.retry_attempts == 3

    def test_cluster_retry_validation(self):
        c = ConnectionEditorController()
        c.set_field("name", "c")
        c.set_topology("cluster")
        c.set_field("cluster_retry_attempts", "-2")
        assert "retry attempts" in c.validate()["cluster_retry_attempts"].lower()

    def test_parse_endpoint_list_forms(self):
        assert parse_endpoint_list("a:1,b:2") == ["a:1", "b:2"]
        assert parse_endpoint_list("a:1\n b:2 ;c:3") == ["a:1", "b:2", "c:3"]
        assert parse_endpoint_list(None) == []
        assert parse_endpoint_list(["a:1", " ", ("b", 2)]) == ["a:1", "('b', 2)"]

    def test_standalone_edit_round_trip_is_lossless(self):
        original = make_profile()
        rebuilt = ConnectionEditorController(original).build_profile()
        assert rebuilt == original

    def test_tls_edit_round_trip_is_lossless(self, tmp_path):
        cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
        cert.write_text("c")
        key.write_text("k")
        original = make_profile(
            tls=True, tls_certfile=str(cert), tls_keyfile=str(key),
            tls_ca_certs=str(cert), tls_check_hostname=False,
        )
        rebuilt = ConnectionEditorController(original).build_profile()
        assert rebuilt == original

    def test_cluster_edit_round_trip_is_lossless(self):
        original = ConnectionProfile.from_dict({
            "name": "cluster-prod",
            "topology": "cluster",
            "host": "seed-0",
            "port": 6379,
            "cluster": {
                "seeds": ["10.0.0.1:6379", "10.0.0.2:6379"],
                "retry_attempts": 5,
                "require_full_coverage": True,
            },
        })
        rebuilt = ConnectionEditorController(original).build_profile()
        assert rebuilt == original
        assert rebuilt.cluster == ClusterOptions(
            seeds=(Endpoint("10.0.0.1", 6379), Endpoint("10.0.0.2", 6379)),
            retry_attempts=5,
            require_full_coverage=True,
        )

    def test_sentinel_edit_round_trip_is_lossless(self):
        original = ConnectionProfile.from_dict({
            "name": "sent-prod",
            "topology": "sentinel",
            "host": "ignored-until-master-resolved",
            "sentinel": {
                "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
                "service_name": "mymaster",
                "socket_timeout": 2.5,
                "sentinel_username": "su",
                "sentinel_password": "sp",
            },
        })
        rebuilt = ConnectionEditorController(original).build_profile()
        assert rebuilt == original
        assert rebuilt.sentinel == SentinelOptions(
            sentinels=(Endpoint("10.0.0.1", 26379), Endpoint("10.0.0.2", 26379)),
            service_name="mymaster", socket_timeout=2.5,
            sentinel_username="su", sentinel_password="sp",
        )

    def test_editing_keeps_own_name_available_but_blocks_others(self):
        c = ConnectionEditorController(
            make_profile(), is_name_taken=["cache-prod", "other-db"]
        )
        assert c.mode == "edit"
        assert c.original_name == "cache-prod"
        assert c.validate() == {}  # keeping its own name is fine
        c.set_field("name", "Other-DB")
        assert "already used" in c.validate()["name"]

    def test_topology_switch_to_sentinel_revalidated_immediately(self):
        c = ConnectionEditorController(make_profile())
        c.build_profile()  # valid standalone
        c.set_topology("sentinel")
        assert "sentinel_endpoints" in c.validate()
        c.set_field("sentinel_endpoints", "host:26379")
        c.set_field("sentinel_service_name", "mymaster")
        assert c.build_profile().topology is TopologyKind.SENTINEL

    def test_model_backstop_errors_land_under_model_key(self, monkeypatch):
        # Force profile_dict past the per-field rules into an invalid shape;
        # from_dict must report it under "_model" (single source of truth).
        c = ConnectionEditorController()
        c.set_field("name", "x")
        monkeypatch.setattr(
            c,
            "profile_dict",
            lambda: {
                "name": "x",
                "host": "h",
                "port": 6379,
                "db": 0,
                "tls": False,
                "password": "t0ps3cret",
                "cluster": "not-a-dict",
            },
        )
        errors = c.validate()
        assert "_model" in errors


# ---------------------------------------------------------------------------
# 5. Tk view (shared offscreen root; skipped only where Tk cannot run)
# ---------------------------------------------------------------------------


def _dialog_classes():
    from src.connection.ui.dialog import ConnectionEditorDialog  # noqa: PLC0415

    return ConnectionEditorDialog


@pytest.fixture
def dialog_factory(tk_root):
    """Build dialogs on the shared offscreen root; always destroy after."""
    if not TK_IMPORTABLE or tk_root is None:  # pragma: no cover - Tk-less CI
        pytest.skip("Tkinter/display unavailable for widget tests")
    ConnectionEditorDialog = _dialog_classes()
    made: list = []

    def factory(**kwargs):
        dialog = ConnectionEditorDialog(tk_root, **kwargs)
        made.append(dialog)
        return dialog

    yield factory

    for dialog in made:  # tkinter-suite-hygiene: no leaked widget trees
        try:
            if dialog.winfo_exists():
                dialog.destroy()
        except tk.TclError:  # already gone via save/cancel
            pass


def _exists(widget) -> bool:
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


class TestDialogRendering:
    def test_add_dialog_renders_all_fields_with_defaults(self, dialog_factory):
        dialog = dialog_factory()
        for field in ("name", "host", "port", "db", "username", "password"):
            assert field in dialog.entries
        assert dialog.entries["host"].get() == "localhost"
        assert dialog.entries["port"].get() == "6379"
        assert dialog.entries["db"].get() == "0"
        assert dialog.topology_box.get() == "Standalone"

    def test_password_field_masked_with_show_toggle(self, dialog_factory):
        dialog = dialog_factory()
        entry = dialog.password_entry
        assert entry.cget("show") == "*"
        dialog.entries["password"].insert(0, "secret")
        dialog.show_check.invoke()  # reveal
        assert entry.cget("show") == ""
        dialog.show_check.invoke()  # mask again
        assert entry.cget("show") == "*"
        assert entry.get() == "secret"

    def test_edit_dialog_prefills_from_profile(self, dialog_factory):
        dialog = dialog_factory(profile=make_profile())
        assert dialog.entries["name"].get() == "cache-prod"
        assert dialog.entries["host"].get() == "redis.internal"
        assert dialog.entries["port"].get() == "6380"
        assert dialog.entries["db"].get() == "2"
        assert dialog.entries["username"].get() == "explorer"
        assert dialog.entries["password"].get() == "s3cr3t"

    def test_tls_paths_disabled_until_tls_enabled(self, dialog_factory):
        dialog = dialog_factory()
        ca = dialog.entries["tls_ca_certs"]
        assert "disabled" in ca.state()
        dialog.checks["tls_enabled"].invoke()
        assert "disabled" not in ca.state()
        dialog.checks["tls_enabled"].invoke()
        assert "disabled" in ca.state()

    def test_topology_switch_swaps_visible_panel(self, dialog_factory):
        dialog = dialog_factory()
        standalone = dialog._panels[TopologyKind.STANDALONE]
        sentinel = dialog._panels[TopologyKind.SENTINEL]
        assert standalone.grid_info() != {}
        dialog.topology_box.set("Sentinel")
        dialog._topology_selected()
        assert sentinel.grid_info() != {}
        assert standalone.grid_info() == {}


class TestDialogOutcomes:
    def test_save_returns_validated_profile_and_closes(self, dialog_factory):
        dialog = dialog_factory()
        dialog.entries["name"].insert(0, "local-redis")
        profile = dialog.save()
        assert isinstance(profile, ConnectionProfile)
        assert profile.name == "local-redis"
        assert dialog.result is profile
        assert not _exists(dialog)

    def test_invalid_save_stays_open_with_inline_field_errors(self, dialog_factory):
        dialog = dialog_factory()
        dialog.entries["port"].delete(0, tk.END)
        dialog.entries["port"].insert(0, "99999")
        assert dialog.save() is None
        assert _exists(dialog)
        assert dialog.result is None
        status = dialog.status_label.cget("text")
        assert "Name: Profile name is required." in status
        assert "Port: Port must be a whole number" in status

    def test_duplicate_name_error_shown_inline(self, dialog_factory):
        dialog = dialog_factory(is_name_taken=["taken-name"])
        dialog.entries["name"].insert(0, "Taken-Name")
        assert dialog.save() is None
        assert _exists(dialog)
        assert "already used" in dialog.status_label.cget("text")

    def test_cancel_yields_none_and_closes(self, dialog_factory):
        dialog = dialog_factory()
        dialog.entries["name"].insert(0, "will-not-save")
        dialog.cancel()
        assert dialog.result is None
        assert not _exists(dialog)

    def test_escape_is_bound_to_cancel(self, dialog_factory):
        dialog = dialog_factory()
        # Tk normalises the sequence (e.g. to "<Key-Escape>"); what matters is
        # that a cancel handler is bound on the Escape key.
        assert any("escape" in seq.casefold() for seq in dialog.bind())

    def test_save_pulls_widget_state_into_controller(self, dialog_factory):
        dialog = dialog_factory()
        dialog.entries["name"].insert(0, "typed-in-widget")
        dialog.entries["db"].delete(0, tk.END)
        dialog.entries["db"].insert(0, "4")
        profile = dialog.save()
        assert profile.name == "typed-in-widget"
        assert profile.db == 4

    def test_tls_toggle_flows_into_saved_profile(self, dialog_factory, tmp_path):
        ca = tmp_path / "ca.pem"
        ca.write_text("ca")
        dialog = dialog_factory()
        dialog.entries["name"].insert(0, "secure")
        dialog.checks["tls_enabled"].invoke()
        dialog.entries["tls_ca_certs"].insert(0, str(ca))
        profile = dialog.save()
        assert profile.tls.enabled is True
        assert profile.tls.ca_certs == str(ca)

    def test_sentinel_topology_round_trips_through_save(self, dialog_factory):
        dialog = dialog_factory()
        dialog.entries["name"].insert(0, "via-sentinel")
        dialog.topology_box.set("Sentinel")
        dialog._topology_selected()
        dialog.entries["sentinel_endpoints"].insert(0, "s1:26379")
        dialog.entries["sentinel_service_name"].insert(0, "mymaster")
        profile = dialog.save()
        assert profile.topology is TopologyKind.SENTINEL
        assert str(profile.sentinel.sentinels[0]) == "s1:26379"


class TestTestConnectionHook:
    def test_button_disabled_without_hook(self, dialog_factory):
        dialog = dialog_factory()
        assert "disabled" in dialog.test_button.state()

    def test_hook_receives_validated_profile_on_success(self, dialog_factory):
        received: list[ConnectionProfile] = []
        dialog = dialog_factory(on_test=received.append)
        assert "disabled" not in dialog.test_button.state()
        dialog.entries["name"].insert(0, "testable")
        dialog.test_button.invoke()
        assert len(received) == 1
        assert received[0].name == "testable"
        assert "succeeded" in dialog.status_label.cget("text")

    def test_hook_errors_are_shown_redacted(self, dialog_factory):
        def failing(profile: ConnectionProfile) -> bool:
            raise ConnectionError("auth refused for password=super-secret")

        dialog = dialog_factory(on_test=failing)
        dialog.entries["name"].insert(0, "testable")
        dialog.test_button.invoke()
        status = dialog.status_label.cget("text")
        assert status.startswith("Test failed:")
        assert "super-secret" not in status  # credentials never echoed

    def test_test_on_invalid_form_validates_instead_of_calling_hook(self, dialog_factory):
        calls: list[ConnectionProfile] = []
        dialog = dialog_factory(on_test=calls.append)
        dialog.test_button.invoke()  # name still missing
        assert calls == []
        assert "Name: Profile name is required." in dialog.status_label.cget("text")
