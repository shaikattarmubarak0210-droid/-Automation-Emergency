from __future__ import annotations

from backend.models import HazardZone, RoadEdge
from backend.world import WorldState


class WeatherHazardAgent:
    """Ingests hazard events, updates edge hazard/blocked state, and flags impacted orders."""

    name = "WeatherHazardAgent"

    def ingest_hazard(
        self,
        world: WorldState,
        hazard: HazardZone,
        force_blocked: bool | None = None,
    ) -> list[str]:
        world.hazards[hazard.hazard_id] = hazard

        affected_set = set(hazard.affected_edges)
        updated_edges: list[str] = []

        for eid in affected_set:
            edge = world.edges.get(eid)
            if edge is None:
                continue
            if hazard.active:
                edge.hazard_score = round(max(edge.hazard_score, hazard.severity), 3)
                if force_blocked is not None:
                    edge.blocked = force_blocked
                elif hazard.type == "bridge_damage" and hazard.severity >= 0.65:
                    edge.blocked = True
                elif hazard.type == "landslide" and hazard.severity >= 0.75:
                    edge.blocked = True
                elif (
                    hazard.type == "flood"
                    and hazard.severity >= 0.90
                    and edge.elevation_m <= 15.0
                ):
                    edge.blocked = True
            updated_edges.append(eid)

        impacted_orders: list[str] = []
        for order in world.orders.values():
            if order.status not in ("assigned", "in_transit"):
                continue
            vid = order.assigned_vehicle_id
            if not vid or vid not in world.vehicles:
                continue
            vehicle = world.vehicles[vid]
            threshold = (
                vehicle.max_hazard_override
                if vehicle.max_hazard_override is not None
                else (order.max_hazard_override if order.max_hazard_override is not None else 0.75)
            )
            if vehicle.status == "loading":
                impacted_orders.append(order.order_id)
                continue
            for eid in vehicle.current_route:
                edge = world.edges.get(eid)
                if edge is None:
                    continue
                if eid in affected_set or edge.blocked or edge.hazard_score > threshold:
                    impacted_orders.append(order.order_id)
                    break

        world.log_event(
            agent=self.name,
            action="hazard_ingested",
            summary=(
                f"Processed {hazard.type} ({hazard.hazard_id}, severity={hazard.severity:.2f}) "
                f"across {len(updated_edges)} edge(s) [{', '.join(updated_edges)}]. "
                f"Impacted active orders: {len(impacted_orders)}."
            ),
            severity="critical" if any(world.edges[e].blocked for e in updated_edges if e in world.edges) or hazard.severity > 0.75 else "warning",
        )
        return impacted_orders

    def is_edge_safe(self, edge: RoadEdge, max_hazard: float = 0.75) -> bool:
        return (not edge.blocked) and (edge.hazard_score <= max_hazard)
