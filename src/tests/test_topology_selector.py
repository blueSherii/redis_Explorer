"""Tests for the connection topology selector UI (card ``t_6f1160b5``).

Two layers, mirroring ``src/ui/topology_selector.py``:

* :class:`TopologySelectorController` — pure Python; runs everywhere, no
  display needed (topology switching, profile assembly, validation against
  the topology module, manager wiring with injected fake factories).
* :class:`TopologySelectorFrame` — real Tk widgets on the shared offscreen
  ``tk_root`` root (from ``src.tests.test_theme``, registered as a plugin in
  the root ``conftest.py``), driven programmatically without ``mainloop()``:
  the topology radio group is verified to be *visible before connecting*,
  panel switching, inline validation errors, and the Connect action.

No test is skipped or deselected to reach green; Tk view tests skip only
where the platform genuinely has no display (same convention as the M7
dashboard and M9 theme suites).
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.connection.topology import (  # noqa: E402
    ConnectionConfig,
    TopologyConfigError,
    TopologyConnectionManager,
    TopologyKind,
)
from src.ui import topology_selector as ts  # noqa: E402


# ---------------------------------------------------------------------------
# Test doubles for the connection-manager factories
# ---------------------------------------------------------------------------


class FakeStandalone:
    last_kwargs: dict = {}

    def __init__(self, **kwargs):
        FakeStandalone.last_kwargs = kwargs
        self.kwargs = kwargs

    def close(self):  # pragma: no cover - exercised via manager teardown
        pass


class FakeCluster:
    def __init__(self, startup_nodes=None, **kwargs):
        self.startup_nodes = startup_nodes or []
        self.kwargs = kwargs


class FakeSentinelView:
    """Mimics redis.sentinel.Sentinel for one endpoint tuple."""

    master = ("10.9.9.9", 6379)

    def __init__(self, sentinels, **kwargs):
        self.sentinels = sentinels
        self.kwargs = kwargs

    def discover_master(self, service_name):
        assert service_name == "mymaster"
        return self.master

    def master_for(self, service_name, **kwargs):
        return FakeStandalone(**kwargs)


@pytest.fixture(autouse=True)
def _reset_fakes():
    FakeStandalone.last_kwargs = {}
    yield


# ---------------------------------------------------------------------------
# parse_endpoint_list
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a:1, b:2", ["a:1", "b:2"]),
        ("a:1\nb:2\nc:3", ["a:1", "b:2", "c:3"]),
        ("  a:1 ;b:2  , c ", ["a:1", "b:2", "c"]),
        ("single:1234", ["single:1234"]),
        ("", []),
        (None, []),
        (["a:1", " b:2 ", ""], ["a:1", "b:2"]),
    ],
)
def test_parse_endpoint_list(text, expected):
    assert ts.parse_endpoint_list(text) == expected


# ---------------------------------------------------------------------------
# Controller: topology selection
# ---------------------------------------------------------------------------


def test_default_is_standalone_and_builds_valid_config():
    controller = ts.TopologySelectorController()
    assert controller.topology is TopologyKind.STANDALONE
    assert controller.topology_name == "standalone"
    config = controller.build_config()
    assert isinstance(config, ConnectionConfig)
    assert (config.host, config.port, config.db) == ("localhost", 6379, 0)


@pytest.mark.parametrize("value", ["cluster", "CLUSTER ", TopologyKind.CLUSTER])
def test_set_topology_accepts_strings_and_enum(value):
    controller = ts.TopologySelectorController()
    controller.set_topology(value)
    assert controller.topology is TopologyKind.CLUSTER


def test_set_topology_rejects_unknown_kind():
    controller = ts.TopologySelectorController()
    with pytest.raises(TopologyConfigError, match="unknown topology"):
        controller.set_topology("mesh")


def test_topology_change_callback_fires_only_on_changes():
    seen: list[TopologyKind] = []
    controller = ts.TopologySelectorController(on_topology_change=seen.append)
    assert seen == [], "construction must not emit a change event"
    controller.set_topology("sentinel")
    controller.topology = TopologyKind.SENTINEL  # same kind: no event
    controller.set_topology("standalone")
    assert seen == [TopologyKind.SENTINEL, TopologyKind.STANDALONE]


def test_unknown_field_names_are_rejected():
    controller = ts.TopologySelectorController()
    with pytest.raises(KeyError):
        controller.set_field("nope", 1)
    with pytest.raises(KeyError):
        controller.get_field("nope")


# ---------------------------------------------------------------------------
# Controller: profile assembly + validation
# ---------------------------------------------------------------------------


def test_blank_credentials_and_tls_files_collapse_to_none():
    profile = ts.TopologySelectorController().profile()
    assert profile["username"] is None and profile["password"] is None
    assert "tls_ca_certs" not in profile
    controller = ts.TopologySelectorController()
    controller.set_field("tls_ca_certs", "/ca.pem")  # TLS off -> dropped
    assert "tls_ca_certs" not in controller.profile()


def test_standalone_profile_round_trips_through_config_model():
    controller = ts.TopologySelectorController()
    controller.set_field("name", "dev")
    controller.set_field("host", "db.internal")
    controller.set_field("port", "6380")
    controller.set_field("db", "3")
    controller.set_field("username", " acl ")
    controller.set_field("password", "pw")
    config = controller.build_config()
    assert (config.name, config.host, config.port, config.db) == ("dev", "db.internal", 6380, 3)
    assert (config.username, config.password) == ("acl", "pw")
    # serialise + reload keeps the topology explicit
    reloaded = ConnectionConfig.from_dict(config.to_dict())
    assert reloaded.topology is TopologyKind.STANDALONE


def test_tls_enabled_carries_ca_file_into_redis_kwargs():
    controller = ts.TopologySelectorController()
    controller.set_field("tls_enabled", True)
    controller.set_field("tls_ca_certs", "/ca.pem")
    kwargs = controller.build_config().tls.to_redis_kwargs()
    assert kwargs == {"ssl": True, "ssl_check_hostname": True, "ssl_ca_certs": "/ca.pem"}


def test_cluster_profile_with_seeds_tls_and_acl():
    controller = ts.TopologySelectorController("cluster")
    controller.set_field("cluster_seeds", "10.0.0.1:6379, 10.0.0.2\n10.0.0.3:6380")
    controller.set_field("cluster_retry_attempts", "5")
    controller.set_field("username", "explorer")
    controller.set_field("password", "s3cret")
    controller.set_field("tls_enabled", True)
    config = controller.build_config()
    assert [str(ep) for ep in config.cluster.seeds] == [
        "10.0.0.1:6379",
        "10.0.0.2:6379",
        "10.0.0.3:6380",
    ]
    assert config.cluster.retry_attempts == 5
    assert config.tls.enabled and config.auth.to_redis_kwargs() == {
        "username": "explorer",
        "password": "s3cret",
    }


def test_cluster_without_seeds_falls_back_to_host_port():
    controller = ts.TopologySelectorController("cluster")
    controller.set_field("host", "seed.example")
    controller.set_field("port", "7000")
    nodes = controller.build_config().cluster.startup_nodes("seed.example", 7000)
    assert nodes == [{"host": "seed.example", "port": 7000}]


def test_sentinel_requires_service_name_and_endpoints():
    controller = ts.TopologySelectorController("sentinel")
    errors = controller.validate()
    assert errors and "service_name" in errors[0]
    controller.set_field("sentinel_service_name", "mymaster")
    errors = controller.validate()
    assert errors and "sentinels" in errors[0]
    controller.set_field("sentinel_endpoints", "s1:26379 s2:26379")
    config = controller.build_config()
    assert config.sentinel.service_name == "mymaster"
    assert [str(ep) for ep in config.sentinel.sentinels] == ["s1:26379", "s2:26379"]


def test_topology_sections_do_not_leak_across_selections():
    controller = ts.TopologySelectorController("sentinel")
    controller.set_field("sentinel_endpoints", "s1:26379")
    controller.set_field("sentinel_service_name", "mymaster")
    controller.set_topology("standalone")
    profile = controller.profile()
    assert "sentinel" not in profile and "cluster" not in profile
    # the model itself rejects stale sections: build_config stays clean
    assert controller.build_config().topology is TopologyKind.STANDALONE


@pytest.mark.parametrize(
    ("field", "value"),
    [("port", "notaport"), ("port", "99999"), ("db", "abc"), ("cluster_seeds", "bad-endpoint:x")],
)
def test_invalid_inputs_surface_ui_safe_errors(field, value):
    controller = ts.TopologySelectorController("cluster" if field == "cluster_seeds" else "standalone")
    controller.set_field(field, value)
    errors = controller.validate()
    assert len(errors) == 1
    with pytest.raises(TopologyConfigError):
        controller.build_config()


# ---------------------------------------------------------------------------
# Controller -> TopologyConnectionManager wiring
# ---------------------------------------------------------------------------


def test_create_manager_standalone_builds_client_with_form_values():
    controller = ts.TopologySelectorController()
    controller.set_field("host", "redis.example")
    controller.set_field("port", "6380")
    manager = controller.create_manager(redis_client_factory=lambda **kw: FakeStandalone(**kw))
    assert isinstance(manager, TopologyConnectionManager)
    manager.client()
    assert FakeStandalone.last_kwargs["host"] == "redis.example"
    assert FakeStandalone.last_kwargs["port"] == 6380


def test_create_manager_cluster_seeds_and_tls_reach_factory():
    controller = ts.TopologySelectorController("cluster")
    controller.set_field("cluster_seeds", "10.0.0.1:6379,10.0.0.2:6379")
    controller.set_field("tls_enabled", True)
    built: list[FakeCluster] = []
    manager = controller.create_manager(
        cluster_client_factory=lambda startup_nodes=None, **kw: built.append(
            FakeCluster(startup_nodes, **kw)
        ) or built[-1]
    )
    client = manager.client()
    assert [node["host"] for node in client.startup_nodes] == ["10.0.0.1", "10.0.0.2"]
    assert client.kwargs["ssl"] is True


def test_create_manager_sentinel_resolves_master_via_quorum():
    controller = ts.TopologySelectorController("sentinel")
    controller.set_field("sentinel_endpoints", "s1:26379,s2:26379")
    controller.set_field("sentinel_service_name", "mymaster")
    manager = controller.create_manager(sentinel_factory=FakeSentinelView)
    master = manager.resolve_master()
    assert (master.host, master.port) == ("10.9.9.9", 6379)
    client = manager.client()  # master_for(...) rides the resolved view
    assert isinstance(client, FakeStandalone)


def test_manager_carries_exactly_the_selected_config():
    controller = ts.TopologySelectorController("cluster")
    manager = controller.create_manager(cluster_client_factory=lambda **kw: FakeCluster(**kw))
    assert manager.config is not controller.build_config()
    assert manager.config.to_dict() == controller.build_config().to_dict()
    assert manager.topology_kind is TopologyKind.CLUSTER


# ---------------------------------------------------------------------------
# Tk view (offscreen; skipped only where no display exists at all)
# ---------------------------------------------------------------------------

tk = pytest.importorskip("tkinter")


@pytest.fixture()
def selector_view(tk_root):
    if tk_root is None:  # pragma: no cover - headless CI
        pytest.skip("no display available for Tk widgets")
    views: list[ts.TopologySelectorFrame] = []

    def make(**kwargs) -> ts.TopologySelectorFrame:
        frame = ts.TopologySelectorFrame(tk_root, **kwargs)
        views.append(frame)
        return frame

    yield make


def _visible(frame, kind):
    panel = frame._panels[kind.value]
    return panel.winfo_manager() == "grid"


def test_topology_selector_is_visible_before_connecting(selector_view):
    frame = selector_view()
    # All three radio buttons exist and are packed in the header above the
    # fields — the topology choice is explicit before any connect action.
    # (``winfo_ismapped`` stays 0 under the withdrawn shared root, so
    # visibility is asserted via geometry-manager membership.)
    assert set(frame.topology_buttons) == {"standalone", "cluster", "sentinel"}
    for button in frame.topology_buttons.values():
        assert button.winfo_manager() == "pack"
    # and the group sits above the Connect button (lower grid row)
    header_row = int(frame.topology_buttons["standalone"].master.grid_info()["row"])
    connect_row = int(frame.connect_button.master.grid_info()["row"])
    assert header_row < connect_row


def test_default_panel_shown_matches_initial_topology(selector_view):
    frame = selector_view()
    assert _visible(frame, TopologyKind.STANDALONE)
    assert not _visible(frame, TopologyKind.CLUSTER)
    assert not _visible(frame, TopologyKind.SENTINEL)


def test_radio_switch_updates_controller_and_swaps_panel(selector_view):
    frame = selector_view()
    frame.topology_buttons["cluster"].invoke()
    assert frame.controller.topology is TopologyKind.CLUSTER
    assert _visible(frame, TopologyKind.CLUSTER) and not _visible(frame, TopologyKind.STANDALONE)
    frame.topology_buttons["sentinel"].invoke()
    assert frame.controller.topology is TopologyKind.SENTINEL
    assert _visible(frame, TopologyKind.SENTINEL) and not _visible(frame, TopologyKind.CLUSTER)


def test_common_fields_persist_across_topology_switch(selector_view):
    frame = selector_view()
    frame._vars["name"].set("prod-shared")
    frame._vars["password"].set("hunter2")
    for kind in (TopologyKind.CLUSTER, TopologyKind.SENTINEL, TopologyKind.STANDALONE):
        frame.topology_buttons[kind.value].invoke()
        assert frame.controller.get_field("name") == "prod-shared"
        assert frame.controller.get_field("password") == "hunter2"


def test_connect_emits_config_on_valid_form(selector_view):
    connected: list[ConnectionConfig] = []
    frame = selector_view(on_connect=connected.append)
    frame._vars["host"].set("redis.example")
    frame.connect_button.invoke()
    assert len(connected) == 1
    config = connected[0]
    assert config.topology is TopologyKind.STANDALONE
    assert config.host == "redis.example" and config.port == 6379


def test_invalid_form_shows_inline_error_and_does_not_connect(selector_view):
    connected: list[ConnectionConfig] = []
    frame = selector_view(on_connect=connected.append)
    frame.topology_buttons["sentinel"].invoke()
    frame.connect_button.invoke()  # missing sentinels + service name
    assert connected == []
    assert "service_name" in frame._last_error_var.get()
    assert frame.status_label.winfo_manager() == "pack"
    # fixing the fields makes the very same Connect button succeed
    frame._vars["sentinel_endpoints"].set("1.2.3.4:26379")
    frame._vars["sentinel_service_name"].set("mymaster")
    frame.connect_button.invoke()
    assert len(connected) == 1
    assert connected[0].sentinel.service_name == "mymaster"
    assert frame._last_error_var.get() == ""


def test_tls_checkbox_gates_ca_file_entry(selector_view):
    frame = selector_view()
    assert str(frame._ca_entry.cget("state")) == "disabled"
    frame._tls_var.set(True)
    assert str(frame._ca_entry.cget("state")) == "normal"
    frame._tls_var.set(False)
    assert str(frame._ca_entry.cget("state")) == "disabled"


def test_view_syncs_from_populated_controller(selector_view):
    controller = ts.TopologySelectorController("sentinel")
    controller.set_field("name", "prod")
    controller.set_field("sentinel_endpoints", "s1:26379,s2:26379")
    controller.set_field("sentinel_service_name", "mymaster")
    frame = selector_view(controller=controller)
    assert frame.topology_var.get() == "sentinel"
    assert _visible(frame, TopologyKind.SENTINEL)
    assert frame._vars["name"].get() == "prod"
    config = frame.current_config()
    assert config.sentinel.service_name == "mymaster"


def test_password_field_is_masked(selector_view):
    frame = selector_view()
    assert frame._password_entry.cget("show") == "*"
