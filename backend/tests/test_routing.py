from __future__ import annotations

import pytest

from backend.agents.safe_routing import SafeRoutingAgent
from backend.seed import build_initial_world


def test_edge_cost_formula_exact() -> None:
    world = build_initial_world(auto_seed_orders=False)
    edge = world.edges["E-03"]
    edge.hazard_score = 0.4
    expected = edge.base_time_min * (1.0 + 1.5 * 0.4) + 25.0 * (0.4 ** 2) * edge.distance_km
    assert SafeRoutingAgent.edge_cost(edge) == pytest.approx(expected)


def test_routing_avoids_flooded_and_blocked_edges() -> None:
    world = build_initial_world(auto_seed_orders=False)
    router = SafeRoutingAgent()

    # Baseline: Riverbank -> Eastside uses fast low river corridor E-03 -> E-04
    base_route = router.find_route(world, "N-SUP-RIVER", "N-SHL-EAST", "box_truck")
    assert base_route is not None
    assert base_route.edges == ["E-03", "E-04"]

    # Flood E-03 above default max_hazard=0.75
    world.edges["E-03"].hazard_score = 0.85
    safe_route = router.find_route(world, "N-SUP-RIVER", "N-SHL-EAST", "box_truck")
    assert safe_route is not None
    assert "E-03" not in safe_route.edges
    # Box truck must use high-ground bypass E-12 -> E-09 -> E-11
    assert safe_route.edges == ["E-12", "E-09", "E-11"]

    # Blocked edge is strictly excluded even with max_hazard=1.0
    world.edges["E-03"].hazard_score = 0.2
    world.edges["E-03"].blocked = True
    blocked_check = router.find_route(
        world, "N-SUP-RIVER", "N-SHL-EAST", "box_truck", max_hazard=1.0
    )
    assert blocked_check is not None
    assert "E-03" not in blocked_check.edges


def test_routing_respects_vehicle_classes() -> None:
    world = build_initial_world(auto_seed_orders=False)
    router = SafeRoutingAgent()

    # Ridgeview Mountain Shelter (N-SHL-RIDGE) is only reachable via E-10 (high_clearance_4x4 only)
    box_route = router.find_route(world, "N-SUP-NORTH", "N-SHL-RIDGE", "box_truck")
    assert box_route is None

    van_route = router.find_route(world, "N-SUP-NORTH", "N-SHL-RIDGE", "refrigerated_van")
    assert van_route is None

    suv_route = router.find_route(world, "N-SUP-HIGH", "N-SHL-RIDGE", "high_clearance_4x4")
    assert suv_route is not None
    assert suv_route.edges == ["E-09", "E-10"]

    # If paved bypass E-09 is blocked, 4x4 still reaches via rugged switchback E-07 -> E-08 -> E-10
    world.edges["E-09"].blocked = True
    switchback = router.find_route(world, "N-SUP-HIGH", "N-SHL-RIDGE", "high_clearance_4x4")
    assert switchback is not None
    assert switchback.edges == ["E-07", "E-08", "E-10"]
