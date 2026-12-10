from __future__ import annotations

from backend.agents.safe_routing import SafeRoutingAgent
from backend.models import Vehicle
from backend.world import WorldState


class FleetTelemetryAgent:
    """Advances vehicles per tick, tracks range/stalls, and filters eligible fleet units."""

    name = "FleetTelemetryAgent"

    def filter_eligible_vehicles(
        self,
        world: WorldState,
        required_weight_kg: float,
        required_volume_m3: float,
        requires_cold_chain: bool,
        min_range_km: float = 0.0,
        include_busy: bool = False,
    ) -> list[Vehicle]:
        eligible: list[Vehicle] = []
        for v in world.vehicles.values():
            if v.status == "offline":
                continue
            if not include_busy and v.status != "idle":
                continue
            if v.capacity_kg < required_weight_kg:
                continue
            if v.volume_m3 < required_volume_m3:
                continue
            if v.range_km < min_range_km:
                continue
            if requires_cold_chain and not v.has_cold_chain:
                continue
            eligible.append(v)
        return eligible

    def step_tick(self, world: WorldState, router: SafeRoutingAgent) -> dict[str, list[str]]:
        delivered_orders: list[str] = []
        stalled_orders: list[str] = []
        arrived_loading: list[str] = []

        for v in world.vehicles.values():
            if v.status in ("idle", "offline", "delayed"):
                continue

            if v.range_km <= 0.0:
                v.status = "offline"
                if v.assigned_order_id:
                    stalled_orders.append(v.assigned_order_id)
                world.log_event(
                    agent=self.name,
                    action="vehicle_out_of_range",
                    summary=f"{v.vehicle_id} ran out of range and went offline.",
                    severity="critical",
                    order_id=v.assigned_order_id,
                    vehicle_id=v.vehicle_id,
                )
                continue

            if v.status == "loading":
                v.loading_remaining_min = max(0.0, v.loading_remaining_min - world.tick_minutes)
                if v.loading_remaining_min <= 0.0:
                    self._begin_delivery_leg(world, v, router, stalled_orders)
                continue

            if v.status in ("en_route_pickup", "en_route_delivery"):
                self._advance_along_route(world, v, router, delivered_orders, stalled_orders, arrived_loading)

        return {
            "delivered_orders": delivered_orders,
            "stalled_orders": stalled_orders,
            "arrived_loading": arrived_loading,
        }

    def _begin_delivery_leg(
        self,
        world: WorldState,
        v: Vehicle,
        router: SafeRoutingAgent,
        stalled_orders: list[str],
    ) -> None:
        order = world.orders.get(v.assigned_order_id or "")
        if not order or not v.delivery_node:
            v.status = "idle"
            return

        max_h = (
            v.max_hazard_override
            if v.max_hazard_override is not None
            else (order.max_hazard_override if order.max_hazard_override is not None else 0.75)
        )
        route = router.find_route(
            world,
            start_node=v.current_node,
            end_node=v.delivery_node,
            vehicle_class=v.vehicle_class,
            max_hazard=max_h,
        )
        if route is None or route.total_distance_km > v.range_km:
            v.status = "delayed"
            stalled_orders.append(order.order_id)
            world.log_event(
                agent=self.name,
                action="delivery_leg_blocked",
                summary=f"{v.vehicle_id} finished loading at {v.current_node} but delivery route to {v.delivery_node} is blocked/unsafe.",
                severity="warning",
                order_id=order.order_id,
                vehicle_id=v.vehicle_id,
            )
            return

        v.current_route = list(route.edges)
        v.progress_on_edge = 0.0
        v.status = "en_route_delivery"
        order.status = "in_transit"
        world.log_event(
            agent=self.name,
            action="departed_for_delivery",
            summary=(
                f"{v.vehicle_id} loaded {order.quantity}x {order.sku} at {v.current_node}, "
                f"departing for {v.delivery_node} via [{', '.join(v.current_route) or 'direct'}]."
            ),
            severity="info",
            order_id=order.order_id,
            vehicle_id=v.vehicle_id,
        )
        if not v.current_route:
            self._complete_delivery(world, v, [order.order_id])

    def _advance_along_route(
        self,
        world: WorldState,
        v: Vehicle,
        router: SafeRoutingAgent,
        delivered_orders: list[str],
        stalled_orders: list[str],
        arrived_loading: list[str],
    ) -> None:
        if not v.current_route:
            if v.status == "en_route_pickup":
                self._arrive_at_pickup(world, v, router, arrived_loading, stalled_orders)
            elif v.status == "en_route_delivery":
                self._complete_delivery(world, v, delivered_orders)
            return

        remaining_time = world.tick_minutes
        while remaining_time > 0.0 and v.current_route:
            eid = v.current_route[0]
            edge = world.edges.get(eid)
            if edge is None or edge.blocked:
                v.status = "delayed"
                if v.assigned_order_id:
                    stalled_orders.append(v.assigned_order_id)
                world.log_event(
                    agent=self.name,
                    action="edge_blocked_mid_transit",
                    summary=f"{v.vehicle_id} encountered blocked corridor {eid}; awaiting reroute.",
                    severity="warning",
                    order_id=v.assigned_order_id,
                    vehicle_id=v.vehicle_id,
                )
                return

            if edge.src == v.current_node:
                from_node_id, to_node_id = edge.src, edge.dst
                v.active_edge_direction = "forward"
            elif edge.dst == v.current_node:
                from_node_id, to_node_id = edge.dst, edge.src
                v.active_edge_direction = "reverse"
            else:
                v.status = "delayed"
                if v.assigned_order_id:
                    stalled_orders.append(v.assigned_order_id)
                return

            eff_time = max(0.5, edge.base_time_min * (1.0 + 0.8 * edge.hazard_score))
            needed_progress = 1.0 - v.progress_on_edge
            time_to_finish = needed_progress * eff_time

            if remaining_time >= time_to_finish:
                delta_prog = needed_progress
                remaining_time -= time_to_finish
                v.range_km = max(0.0, round(v.range_km - edge.distance_km * delta_prog, 3))
                v.current_route.pop(0)
                v.current_node = to_node_id
                to_node = world.nodes[to_node_id]
                v.lat = to_node.lat
                v.lon = to_node.lon
                v.progress_on_edge = 0.0
            else:
                delta_prog = remaining_time / eff_time
                v.progress_on_edge = round(min(0.999, v.progress_on_edge + delta_prog), 4)
                v.range_km = max(0.0, round(v.range_km - edge.distance_km * delta_prog, 3))
                from_node = world.nodes[from_node_id]
                to_node = world.nodes[to_node_id]
                v.lat = round(from_node.lat + (to_node.lat - from_node.lat) * v.progress_on_edge, 6)
                v.lon = round(from_node.lon + (to_node.lon - from_node.lon) * v.progress_on_edge, 6)
                remaining_time = 0.0

        if not v.current_route:
            if v.status == "en_route_pickup":
                self._arrive_at_pickup(world, v, router, arrived_loading, stalled_orders)
            elif v.status == "en_route_delivery":
                self._complete_delivery(world, v, delivered_orders)

    def _arrive_at_pickup(
        self,
        world: WorldState,
        v: Vehicle,
        router: SafeRoutingAgent,
        arrived_loading: list[str],
        stalled_orders: list[str],
    ) -> None:
        order = world.orders.get(v.assigned_order_id or "")
        prep_min = 4.0
        if order and v.pickup_supplier_id:
            sup = world.find_supplier(v.pickup_supplier_id, order.sku)
            if sup:
                prep_min = sup.prep_time_min
        v.status = "loading"
        v.loading_remaining_min = prep_min
        if order:
            arrived_loading.append(order.order_id)
            world.log_event(
                agent=self.name,
                action="arrived_at_supplier",
                summary=f"{v.vehicle_id} arrived at {v.current_node} for {order.order_id} loading ({prep_min:.0f}m prep).",
                severity="info",
                order_id=order.order_id,
                vehicle_id=v.vehicle_id,
            )
        if prep_min <= 0.0:
            self._begin_delivery_leg(world, v, router, stalled_orders)

    def _complete_delivery(
        self,
        world: WorldState,
        v: Vehicle,
        delivered_orders: list[str],
    ) -> None:
        oid = v.assigned_order_id
        order = world.orders.get(oid or "")
        if order:
            order.status = "delivered"
            delivered_orders.append(order.order_id)
            world.log_event(
                agent=self.name,
                action="delivery_completed",
                summary=(
                    f"{v.vehicle_id} delivered {order.quantity}x {order.sku} "
                    f"to {order.destination_node} ({order.order_id})."
                ),
                severity="success",
                order_id=order.order_id,
                vehicle_id=v.vehicle_id,
            )
            # Check if parent order has all split children delivered
            if order.parent_order_id and order.parent_order_id in world.orders:
                parent = world.orders[order.parent_order_id]
                children = [
                    o for o in world.orders.values() if o.parent_order_id == parent.order_id
                ]
                if children and all(c.status == "delivered" for c in children):
                    parent.status = "delivered"
                    world.log_event(
                        agent=self.name,
                        action="split_order_completed",
                        summary=f"All split deliveries for {parent.order_id} completed.",
                        severity="success",
                        order_id=parent.order_id,
                    )

        v.status = "idle"
        v.assigned_order_id = None
        v.pickup_node = None
        v.delivery_node = None
        v.pickup_supplier_id = None
        v.cargo_quantity = 0
        v.current_route = []
        v.progress_on_edge = 0.0
        v.max_hazard_override = None
        # Refuel/recharge slightly at shelter staging or keep remaining range realistic
        v.range_km = max(v.range_km, 80.0)
