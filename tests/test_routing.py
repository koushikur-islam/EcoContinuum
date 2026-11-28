from __future__ import annotations

import json

import pytest

from ecocontinuum.routing import (
    TOTAL_WEIGHT, Backend, EnvoyFileRouter, NullRouter, integer_weights,
)


def _router(tmp_path):
    return EnvoyFileRouter(
        backends=[
            Backend("node-2", "as-measured", "10.0.0.1", 30080),
            Backend("node-4", "as-measured", "10.0.1.1", 30080),
        ],
        config_dir=tmp_path,
    )


def test_weights_sum_exactly_to_the_declared_total():
    """Envoy rejects a weighted route whose weights miss the total."""
    shares = {("a", "c"): 1 / 3, ("b", "c"): 1 / 3, ("d", "c"): 1 / 3}
    weights = integer_weights(shares)
    assert sum(weights.values()) == TOTAL_WEIGHT


@pytest.mark.parametrize("shares", [
    {("a", "c"): 0.7, ("b", "c"): 0.3},
    {("a", "c"): 0.3333, ("b", "c"): 0.3333, ("d", "c"): 0.3334},
    {("a", "c"): 1.0},
    {("a", "c"): 0.9999, ("b", "c"): 0.0001},
])
def test_weights_always_sum_to_the_total(shares):
    assert sum(integer_weights(shares).values()) == TOTAL_WEIGHT


def test_weights_track_the_requested_proportions():
    weights = integer_weights({("a", "c"): 0.75, ("b", "c"): 0.25})
    assert weights[("a", "c")] == 7500
    assert weights[("b", "c")] == 2500


def test_shares_that_sum_to_zero_are_an_error_not_an_even_split():
    with pytest.raises(ValueError, match="sum to zero"):
        integer_weights({("a", "c"): 0.0})


def test_the_listener_carries_a_valid_weighted_route(tmp_path):
    router = _router(tmp_path)
    router.write_clusters()
    router.set_weights("svc", {("node-2", "as-measured"): 0.8,
                               ("node-4", "as-measured"): 0.2})
    listener = json.loads(router.lds_path.read_text())
    route = (listener["resources"][0]["filter_chains"][0]["filters"][0]
             ["typed_config"]["route_config"]["virtual_hosts"][0]["routes"][0])
    weighted = route["route"]["weighted_clusters"]
    assert weighted["total_weight"] == TOTAL_WEIGHT
    assert sum(c["weight"] for c in weighted["clusters"]) == TOTAL_WEIGHT
    assert {c["name"] for c in weighted["clusters"]} == {
        "node-2--as-measured", "node-4--as-measured"}


def test_the_version_increments_so_envoy_applies_the_change(tmp_path):
    """Envoy ignores a config whose version it already holds."""
    router = _router(tmp_path)
    router.write_clusters()
    router.set_weights("svc", {("node-2", "as-measured"): 1.0})
    first = json.loads(router.lds_path.read_text())["version_info"]
    router.set_weights("svc", {("node-4", "as-measured"): 1.0})
    second = json.loads(router.lds_path.read_text())["version_info"]
    assert int(second) > int(first)


def test_a_backend_with_zero_share_is_dropped_not_given_zero_weight(tmp_path):
    """Envoy treats a zero-weight cluster as a config error."""
    router = _router(tmp_path)
    router.write_clusters()
    router.set_weights("svc", {("node-2", "as-measured"): 1.0,
                               ("node-4", "as-measured"): 0.0})
    listener = json.loads(router.lds_path.read_text())
    clusters = (listener["resources"][0]["filter_chains"][0]["filters"][0]
                ["typed_config"]["route_config"]["virtual_hosts"][0]
                ["routes"][0]["route"]["weighted_clusters"]["clusters"])
    assert [c["name"] for c in clusters] == ["node-2--as-measured"]


def test_routing_to_an_undeclared_backend_is_refused(tmp_path):
    router = _router(tmp_path)
    with pytest.raises(KeyError, match="no Envoy backend"):
        router.set_weights("svc", {("ghost", "as-measured"): 1.0})


def test_no_partial_config_is_ever_left_on_disk(tmp_path):
    """The write is a rename, so Envoy cannot read a half-written file."""
    router = _router(tmp_path)
    router.write_clusters()
    router.set_weights("svc", {("node-2", "as-measured"): 1.0})
    assert not list(tmp_path.glob("*.tmp"))
    json.loads(router.cds_path.read_text())
    json.loads(router.lds_path.read_text())


def test_the_bootstrap_points_envoy_at_the_files_the_router_writes(tmp_path):
    router = _router(tmp_path)
    boot = router.bootstrap_config()
    assert boot["dynamic_resources"]["cds_config"]["path_config_source"]["path"] \
        == str(router.cds_path)
    assert boot["dynamic_resources"]["lds_config"]["path_config_source"]["path"] \
        == str(router.lds_path)


def test_the_null_router_records_the_same_split(tmp_path):
    router = NullRouter()
    router.set_weights("svc", {("a", "c"): 0.5, ("b", "c"): 0.5})
    assert sum(router.history[0].values()) == TOTAL_WEIGHT
