from __future__ import annotations

from backend.agents.coordinator import OrderDispatchCoordinator
from backend.models import EscalationResolveRequest, HazardZone, ReliefOrder
from backend.seed import build_initial_world


def test_dynamic_rerouting_when_flood_blocks_active_route() -> None:
    world = build_initial_world(auto_seed_orders=False)
    coord = OrderDispatchCoordinator()

    # Dispatch water order from Riverbank -> Eastside via box truck
    order = ReliefOrder(
        order_id=world.new_order_id(),
        destination_node="N-SHL-EAST",
        sku="WATER-CASE",
        quantity=40,
        priority=1,
        requires_cold_chain=False,
        status="pending",
    )
    world.orders[order.order_id] = order
    coord.dispatch_pending_orders(world)

    assert order.status == "assigned"
    assert order.assigned_vehicle_id is not None
    vehicle = world.vehicles[order.assigned_vehicle_id]

    # Advance a few ticks until vehicle reaches loading/en_route_delivery across E-03
    for _ in range(12):
        coord.step_simulation(world)
        if vehicle.status == "en_route_delivery":
            break

    assert vehicle.status == "en_route_delivery"
    assert "E-03" in vehicle.current_route or "E-04" in vehicle.current_route

    # Inject flash flood on E-03 & E-04
    hazard = HazardZone(
        hazard_id=world.new_hazard_id(),
        type="flood",
        severity=0.88,
        affected_edges=["E-03", "E-04"],
        active=True,
    )
    impacted = coord.weather.ingest_hazard(world, hazard)
    assert order.order_id in impacted
    coord.handle_hazard_impact(world, impacted)

    # Order remains active and rerouted cleanly onto high-ground bypass
    assert order.status in ("assigned", "in_transit")
    assert "E-03" not in vehicle.current_route
    assert "E-04" not in vehicle.current_route
    assert len(vehicle.current_route) > 0
    assert any(e.action == "dynamic_reroute" for e in world.events)


def test_unreachable_destination_escalates_cleanly_and_can_resolve() -> None:
    world = build_initial_world(auto_seed_orders=False)
    coord = OrderDispatchCoordinator()

    # Collapse all corridors into Delta Camp (N-SHL-DELTA)
    collapse = HazardZone(
        hazard_id=world.new_hazard_id(),
        type="bridge_damage",
        severity=1.0,
        affected_edges=["E-05", "E-15", "E-16"],
        active=True,
    )
    coord.weather.ingest_hazard(world, collapse, force_blocked=True)

    order = ReliefOrder(
        order_id=world.new_order_id(),
        destination_node="N-SHL-DELTA",
        sku="TRAUMA-KIT",
        quantity=10,
        priority=1,
        requires_cold_chain=False,
        status="pending",
    )
    world.orders[order.order_id] = order
    coord.dispatch_pending_orders(world)

    assert order.status == "escalated"
    assert order.escalation_reason is not None
    assert "unreachable" in order.escalation_reason.lower()

    # Operator cancels escalated order
    resolved = coord.resolve_escalation(
        world, order.order_id, EscalationResolveRequest(action="cancel", notes="Air drop scheduled")
    )
    assert resolved is not None
    assert resolved.status == "cancelled"


def test_high_hazard_escalation_and_operator_override() -> None:
    world = build_initial_world(auto_seed_orders=False)
    coord = OrderDispatchCoordinator()

    # Block E-05 and E-16, flood E-15 at 0.85 (passable only with high-hazard override)
    coord.weather.ingest_hazard(
        world,
        HazardZone(
            hazard_id=world.new_hazard_id(),
            type="bridge_damage",
            severity=1.0,
            affected_edges=["E-05", "E-16"],
            active=True,
        ),
        force_blocked=True,
    )
    coord.weather.ingest_hazard(
        world,
        HazardZone(
            hazard_id=world.new_hazard_id(),
            type="flood",
            severity=0.85,
            affected_edges=["E-15"],
            active=True,
        ),
        force_blocked=False,
    )

    order = ReliefOrder(
        order_id=world.new_order_id(),
        destination_node="N-SHL-DELTA",
        sku="WATER-CASE",
        quantity=25,
        priority=1,
        requires_cold_chain=False,
        status="pending",
    )
    world.orders[order.order_id] = order
    coord.dispatch_pending_orders(world)

    assert order.status == "escalated"
    assert "override" in (order.escalation_reason or "").lower()

    # Operator approves high-hazard transit up to 0.95
    coord.resolve_escalation(
        world,
        order.order_id,
        EscalationResolveRequest(action="approve_high_hazard", max_hazard_override=0.95),
    )
    assert order.status == "assigned"
    assert order.assigned_vehicle_id is not None


def test_split_fulfillment_and_idempotent_reservation() -> None:
    world = build_initial_world(auto_seed_orders=False)
    coord = OrderDispatchCoordinator()

    # No single supplier has 150 WATER-CASE (120 + 60 + 50 = 230 across 3 suppliers)
    plan = coord.supply.find_allocations(world, sku="WATER-CASE", quantity=150)
    assert plan.is_split is True
    assert plan.shortfall == 0
    assert sum(qty for _, qty in plan.allocations) == 150

    # Idempotency check
    before_river = world.find_supplier("SUP-RIVER", "WATER-CASE").quantity
    assert coord.supply.reserve_idempotent(world, "ORD-TEST-1", plan.allocations) is True
    after_first = world.find_supplier("SUP-RIVER", "WATER-CASE").quantity
    assert after_first < before_river

    # Calling reserve_idempotent again for the same order_id must NOT deduct again
    assert coord.supply.reserve_idempotent(world, "ORD-TEST-1", plan.allocations) is True
    assert world.find_supplier("SUP-RIVER", "WATER-CASE").quantity == after_first
