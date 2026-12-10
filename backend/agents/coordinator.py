from __future__ import annotations

from backend.agents.fleet_telemetry import FleetTelemetryAgent
from backend.agents.safe_routing import RouteResult, SafeRoutingAgent
from backend.agents.supply_inventory import SupplyInventoryAgent
from backend.agents.weather_hazard import WeatherHazardAgent
from backend.models import EscalationResolveRequest, ReliefOrder, SupplierStock, Vehicle
from backend.world import WorldState


class OrderDispatchCoordinator:
    """Coordinates supply, fleet, weather, and routing agents to dispatch & reroute relief orders."""

    name = "OrderDispatchCoordinator"

    def __init__(self) -> None:
        self.weather = WeatherHazardAgent()
        self.fleet = FleetTelemetryAgent()
        self.supply = SupplyInventoryAgent()
        self.router = SafeRoutingAgent()

    def dispatch_pending_orders(self, world: WorldState) -> list[str]:
        pending = [o for o in world.orders.values() if o.status == "pending"]
        pending.sort(key=lambda o: (o.priority, o.created_tick, o.order_id))

        dispatched: list[str] = []
        for order in pending:
            if self._dispatch_single_order(world, order):
                dispatched.append(order.order_id)
        return dispatched

    def _dispatch_single_order(self, world: WorldState, order: ReliefOrder) -> bool:
        if order.destination_node not in world.nodes:
            self._escalate(
                world,
                order,
                f"Unknown destination node '{order.destination_node}'.",
            )
            return False

        plan = self.supply.find_allocations(
            world,
            sku=order.sku,
            quantity=order.quantity,
            requires_cold_chain=order.requires_cold_chain,
        )

        if plan.total_available == 0:
            self._escalate(
                world,
                order,
                f"Stockout: 0 units of {order.sku} available across all regional suppliers.",
            )
            return False

        if plan.shortfall > 0:
            self._escalate(
                world,
                order,
                (
                    f"Insufficient regional stock for {order.sku}: requested {order.quantity}, "
                    f"only {plan.total_available} available across suppliers. "
                    f"Use Split/Partial Fulfill or Cancel."
                ),
            )
            return False

        # Split across multiple suppliers if no single supplier has full stock
        if plan.is_split:
            return self._execute_split_order(world, order, plan.allocations)

        supplier, qty = plan.allocations[0]
        return self._assign_vehicle_for_allocation(world, order, supplier, qty)

    def _execute_split_order(
        self,
        world: WorldState,
        parent: ReliefOrder,
        allocations: list[tuple[SupplierStock, int]],
    ) -> bool:
        world.log_event(
            agent=self.name,
            action="split_fulfillment_initiated",
            summary=(
                f"No single supplier holds {parent.quantity}x {parent.sku}; "
                f"splitting {parent.order_id} across {len(allocations)} suppliers."
            ),
            severity="info",
            order_id=parent.order_id,
        )
        parent.status = "assigned"
        parent.notes = f"Split across {len(allocations)} suppliers"

        any_dispatched = False
        for idx, (sup, qty) in enumerate(allocations, start=1):
            child_id = f"{parent.order_id}-S{idx}"
            child = ReliefOrder(
                order_id=child_id,
                destination_node=parent.destination_node,
                sku=parent.sku,
                quantity=qty,
                priority=parent.priority,
                requires_cold_chain=parent.requires_cold_chain or sup.requires_cold_chain,
                status="pending",
                created_tick=world.tick,
                parent_order_id=parent.order_id,
                max_hazard_override=parent.max_hazard_override,
            )
            world.orders[child_id] = child
            if self._assign_vehicle_for_allocation(world, child, sup, qty):
                any_dispatched = True
        return any_dispatched

    def _assign_vehicle_for_allocation(
        self,
        world: WorldState,
        order: ReliefOrder,
        supplier: SupplierStock,
        qty: int,
    ) -> bool:
        req_weight = qty * supplier.unit_weight_kg
        req_volume = qty * supplier.unit_volume_m3
        need_cold = order.requires_cold_chain or supplier.requires_cold_chain

        # Check if any non-offline vehicle in the fleet could ever carry this cargo
        capable_fleet = self.fleet.filter_eligible_vehicles(
            world,
            required_weight_kg=req_weight,
            required_volume_m3=req_volume,
            requires_cold_chain=need_cold,
            include_busy=True,
        )
        if not capable_fleet:
            reason = (
                f"No capable active vehicle for {qty}x {order.sku} "
                f"({req_weight:.1f} kg, {req_volume:.2f} m3, cold_chain={need_cold})."
            )
            self._escalate(world, order, reason)
            return False

        idle_candidates = [v for v in capable_fleet if v.status == "idle"]
        if not idle_candidates:
            # Keep pending until an eligible vehicle completes its active delivery
            return False

        max_h = order.max_hazard_override if order.max_hazard_override is not None else 0.75
        best_choice: tuple[float, Vehicle, RouteResult, RouteResult] | None = None

        for v in idle_candidates:
            leg1 = self.router.find_route(
                world,
                start_node=v.current_node,
                end_node=supplier.node_id,
                vehicle_class=v.vehicle_class,
                max_hazard=max_h,
            )
            if leg1 is None:
                continue
            leg2 = self.router.find_route(
                world,
                start_node=supplier.node_id,
                end_node=order.destination_node,
                vehicle_class=v.vehicle_class,
                max_hazard=max_h,
            )
            if leg2 is None:
                continue

            total_dist = leg1.total_distance_km + leg2.total_distance_km
            if total_dist > v.range_km:
                continue

            total_cost = leg1.total_cost + leg2.total_cost
            if best_choice is None or total_cost < best_choice[0]:
                best_choice = (total_cost, v, leg1, leg2)

        if best_choice is None:
            # Determine why routing failed for escalation clarity
            high_haz_peak: float | None = None
            for v in idle_candidates:
                l1 = self.router.find_high_hazard_fallback(
                    world, v.current_node, supplier.node_id, v.vehicle_class
                )
                l2 = self.router.find_high_hazard_fallback(
                    world, supplier.node_id, order.destination_node, v.vehicle_class
                )
                if l1 is not None and l2 is not None and (l1.total_distance_km + l2.total_distance_km) <= v.range_km:
                    peak = max(l1.max_hazard, l2.max_hazard)
                    if high_haz_peak is None or peak < high_haz_peak:
                        high_haz_peak = peak

            if high_haz_peak is not None:
                self._escalate(
                    world,
                    order,
                    (
                        f"No safe route to {order.destination_node} within max_hazard={max_h:.2f} "
                        f"(corridor hazard={high_haz_peak:.2f}). High-hazard operator override required."
                    ),
                )
            else:
                self._escalate(
                    world,
                    order,
                    (
                        f"Destination {order.destination_node} unreachable from {supplier.node_id}: "
                        f"corridors blocked or impassable for eligible vehicles."
                    ),
                )
            return False

        _, vehicle, leg1, leg2 = best_choice
        if not self.supply.reserve_idempotent(world, order.order_id, [(supplier, qty)]):
            self._escalate(world, order, f"Failed to reserve {qty}x {order.sku} at {supplier.supplier_id}.")
            return False

        vehicle.assigned_order_id = order.order_id
        vehicle.pickup_node = supplier.node_id
        vehicle.delivery_node = order.destination_node
        vehicle.pickup_supplier_id = supplier.supplier_id
        vehicle.cargo_quantity = qty
        vehicle.max_hazard_override = order.max_hazard_override
        vehicle.progress_on_edge = 0.0

        order.assigned_vehicle_id = vehicle.vehicle_id
        order.allocated_supplier_id = supplier.supplier_id
        order.escalation_reason = None

        if leg1.edges:
            vehicle.current_route = list(leg1.edges)
            vehicle.status = "en_route_pickup"
            order.status = "assigned"
            route_desc = f"pickup via [{', '.join(leg1.edges)}], delivery via [{', '.join(leg2.edges)}]"
        else:
            # Already at supplier node
            vehicle.current_route = []
            vehicle.status = "loading"
            vehicle.loading_remaining_min = supplier.prep_time_min
            order.status = "assigned"
            route_desc = f"loading at {supplier.node_id}, delivery via [{', '.join(leg2.edges)}]"

        world.log_event(
            agent=self.name,
            action="order_dispatched",
            summary=(
                f"Dispatched {vehicle.vehicle_id} ({vehicle.vehicle_class}) for {order.order_id} "
                f"({qty}x {order.sku} -> {order.destination_node}): {route_desc}."
            ),
            severity="success",
            order_id=order.order_id,
            vehicle_id=vehicle.vehicle_id,
        )
        return True

    def handle_hazard_impact(self, world: WorldState, impacted_order_ids: list[str]) -> None:
        for oid in impacted_order_ids:
            order = world.orders.get(oid)
            if not order or order.status not in ("assigned", "in_transit"):
                continue

            vid = order.assigned_vehicle_id
            vehicle = world.vehicles.get(vid or "")
            if vehicle is None:
                continue

            if vehicle.status == "offline":
                self._escalate(
                    world,
                    order,
                    f"Assigned vehicle {vehicle.vehicle_id} went offline mid-mission.",
                )
                continue

            target_node = (
                vehicle.pickup_node
                if vehicle.status == "en_route_pickup"
                else vehicle.delivery_node
            )
            if not target_node:
                continue

            max_h = (
                vehicle.max_hazard_override
                if vehicle.max_hazard_override is not None
                else (order.max_hazard_override if order.max_hazard_override is not None else 0.75)
            )

            # Determine safe reroute origin
            prefix_edge: str | None = None
            start_node = vehicle.current_node
            if vehicle.current_route and vehicle.progress_on_edge > 0.0:
                cur_eid = vehicle.current_route[0]
                cur_edge = world.edges.get(cur_eid)
                if cur_edge and not cur_edge.blocked and cur_edge.hazard_score <= max_h:
                    next_node = (
                        cur_edge.dst
                        if cur_edge.src == vehicle.current_node
                        else cur_edge.src
                    )
                    prefix_edge = cur_eid
                    start_node = next_node
                else:
                    # Pull back to last safe node if current edge became blocked/unsafe
                    node_obj = world.nodes[vehicle.current_node]
                    vehicle.progress_on_edge = 0.0
                    vehicle.lat = node_obj.lat
                    vehicle.lon = node_obj.lon

            reroute = self.router.find_route(
                world,
                start_node=start_node,
                end_node=target_node,
                vehicle_class=vehicle.vehicle_class,
                max_hazard=max_h,
            )

            if reroute is not None and reroute.total_distance_km <= vehicle.range_km:
                if vehicle.status == "loading":
                    continue
                new_edges = ([prefix_edge] + reroute.edges) if prefix_edge else list(reroute.edges)
                vehicle.current_route = new_edges
                if vehicle.status == "delayed":
                    vehicle.status = (
                        "en_route_pickup" if order.status == "assigned" else "en_route_delivery"
                    )
                world.log_event(
                    agent=self.name,
                    action="dynamic_reroute",
                    summary=(
                        f"Dynamically rerouted {vehicle.vehicle_id} for {order.order_id} "
                        f"around hazard to {target_node} via [{', '.join(new_edges)}] "
                        f"(max_hazard={reroute.max_hazard:.2f})."
                    ),
                    severity="warning",
                    order_id=order.order_id,
                    vehicle_id=vehicle.vehicle_id,
                )
            else:
                vehicle.status = "delayed"
                vehicle.current_route = []
                fallback = self.router.find_high_hazard_fallback(
                    world, start_node, target_node, vehicle.vehicle_class
                )
                if fallback is not None and fallback.total_distance_km <= vehicle.range_km:
                    reason = (
                        f"Active route for {vehicle.vehicle_id} impacted by hazard; no safe bypass "
                        f"within max_hazard={max_h:.2f} (fallback hazard={fallback.max_hazard:.2f}). "
                        f"Operator high-hazard override required."
                    )
                else:
                    reason = (
                        f"Active route for {vehicle.vehicle_id} severed by blocked/flooded corridors; "
                        f"no viable bypass to {target_node}."
                    )
                self._escalate(world, order, reason)

    def resolve_escalation(
        self,
        world: WorldState,
        order_id: str,
        req: EscalationResolveRequest,
    ) -> ReliefOrder | None:
        order = world.orders.get(order_id)
        if order is None:
            return None

        if req.action == "cancel":
            world.release_order_reservations(order.order_id)
            if order.assigned_vehicle_id and order.assigned_vehicle_id in world.vehicles:
                v = world.vehicles[order.assigned_vehicle_id]
                if v.assigned_order_id == order.order_id:
                    v.status = "idle"
                    v.assigned_order_id = None
                    v.current_route = []
                    v.progress_on_edge = 0.0
                    v.pickup_node = None
                    v.delivery_node = None
                    v.pickup_supplier_id = None
                    v.cargo_quantity = 0
                    v.max_hazard_override = None
            order.status = "cancelled"
            order.escalation_reason = None
            order.notes = req.notes or "Cancelled by operator"
            world.log_event(
                agent=self.name,
                action="escalation_cancelled",
                summary=f"Operator cancelled escalated order {order.order_id}.",
                severity="warning",
                order_id=order.order_id,
            )
            return order

        if req.action == "approve_high_hazard":
            order.max_hazard_override = req.max_hazard_override
            order.escalation_reason = None
            order.notes = req.notes or f"Operator approved max_hazard={req.max_hazard_override:.2f}"

            if order.assigned_vehicle_id and order.assigned_vehicle_id in world.vehicles:
                v = world.vehicles[order.assigned_vehicle_id]
                v.max_hazard_override = req.max_hazard_override
                target = v.delivery_node if v.cargo_quantity > 0 or v.pickup_node == v.current_node else v.pickup_node
                order.status = "in_transit" if v.delivery_node == target and v.pickup_node != target else "assigned"
                v.status = "en_route_delivery" if order.status == "in_transit" else "en_route_pickup"
                world.log_event(
                    agent=self.name,
                    action="high_hazard_override_approved",
                    summary=(
                        f"Operator approved high-hazard transit (max_hazard={req.max_hazard_override:.2f}) "
                        f"for {order.order_id} on {v.vehicle_id}."
                    ),
                    severity="warning",
                    order_id=order.order_id,
                    vehicle_id=v.vehicle_id,
                )
                self.handle_hazard_impact(world, [order.order_id])
            else:
                order.status = "pending"
                world.log_event(
                    agent=self.name,
                    action="high_hazard_override_approved",
                    summary=(
                        f"Operator approved high-hazard transit (max_hazard={req.max_hazard_override:.2f}) "
                        f"for {order.order_id}; re-dispatching."
                    ),
                    severity="warning",
                    order_id=order.order_id,
                )
                self.dispatch_pending_orders(world)
            return order

        if req.action == "split_order":
            plan = self.supply.find_allocations(
                world,
                sku=order.sku,
                quantity=order.quantity,
                requires_cold_chain=order.requires_cold_chain,
            )
            if plan.total_available <= 0:
                order.escalation_reason = f"Split failed: 0 units of {order.sku} in stock."
                return order

            if plan.total_available < order.quantity:
                order.quantity = plan.total_available
            order.escalation_reason = None
            order.status = "pending"
            order.notes = req.notes or f"Operator split/adjusted quantity to {order.quantity}"
            world.log_event(
                agent=self.name,
                action="escalation_split_approved",
                summary=f"Operator authorized split/partial fulfillment ({order.quantity}x {order.sku}) for {order.order_id}.",
                severity="info",
                order_id=order.order_id,
            )
            self.dispatch_pending_orders(world)
            return order

        return order

    def step_simulation(self, world: WorldState) -> dict:
        if not world.sim_running:
            return {"tick": world.tick, "skipped": True}

        world.tick += 1
        tick_result = self.fleet.step_tick(world, self.router)
        if tick_result["stalled_orders"]:
            self.handle_hazard_impact(world, tick_result["stalled_orders"])
        self.dispatch_pending_orders(world)
        return {"tick": world.tick, **tick_result}

    def _escalate(self, world: WorldState, order: ReliefOrder, reason: str) -> None:
        if order.status == "escalated" and order.escalation_reason == reason:
            return
        order.status = "escalated"
        order.escalation_reason = reason
        world.log_event(
            agent=self.name,
            action="order_escalated",
            summary=f"ESCALATED {order.order_id} ({order.quantity}x {order.sku} -> {order.destination_node}): {reason}",
            severity="critical",
            order_id=order.order_id,
            vehicle_id=order.assigned_vehicle_id,
        )
