from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
import uuid

from backend.models import (
    AgentEvent,
    HazardZone,
    MapNode,
    ReliefOrder,
    RoadEdge,
    SupplierStock,
    Vehicle,
)


@dataclass
class WorldState:
    """Shared discrete-time simulation state accessed by all coordination agents."""

    nodes: dict[str, MapNode] = field(default_factory=dict)
    edges: dict[str, RoadEdge] = field(default_factory=dict)
    hazards: dict[str, HazardZone] = field(default_factory=dict)
    suppliers: list[SupplierStock] = field(default_factory=list)
    vehicles: dict[str, Vehicle] = field(default_factory=dict)
    orders: dict[str, ReliefOrder] = field(default_factory=dict)
    events: list[AgentEvent] = field(default_factory=list)

    # Idempotent reservation ledger: order_id -> list of (supplier_id, sku, qty)
    reservations: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict)

    tick: int = 0
    tick_minutes: float = 2.0
    sim_running: bool = True
    max_events: int = 200
    next_order_seq: int = 1
    next_hazard_seq: int = 1
    next_event_seq: int = 1

    def log_event(
        self,
        agent: str,
        action: str,
        summary: str,
        severity: Literal["info", "warning", "critical", "success"] = "info",
        order_id: str | None = None,
        vehicle_id: str | None = None,
    ) -> AgentEvent:
        event_id = f"EVT-{self.next_event_seq:04d}"
        self.next_event_seq += 1
        evt = AgentEvent(
            event_id=event_id,
            tick=self.tick,
            agent=agent,
            action=action,
            summary=summary,
            severity=severity,
            order_id=order_id,
            vehicle_id=vehicle_id,
        )
        self.events.insert(0, evt)
        if len(self.events) > self.max_events:
            self.events = self.events[: self.max_events]
        return evt

    def new_order_id(self) -> str:
        oid = f"ORD-{self.next_order_seq:03d}"
        self.next_order_seq += 1
        return oid

    def new_hazard_id(self) -> str:
        hid = f"HAZ-{self.next_hazard_seq:03d}"
        self.next_hazard_seq += 1
        return hid

    def find_supplier(self, supplier_id: str, sku: str) -> SupplierStock | None:
        for s in self.suppliers:
            if s.supplier_id == supplier_id and s.sku == sku:
                return s
        return None

    def release_order_reservations(self, order_id: str) -> None:
        """Return any reserved stock for an order back to suppliers."""
        allocs = self.reservations.pop(order_id, None)
        if not allocs:
            return
        for supplier_id, sku, qty in allocs:
            stock = self.find_supplier(supplier_id, sku)
            if stock is not None:
                stock.quantity += qty

    def to_snapshot(self) -> dict:
        return {
            "tick": self.tick,
            "tick_minutes": self.tick_minutes,
            "sim_running": self.sim_running,
            "nodes": [n.model_dump() for n in self.nodes.values()],
            "edges": [e.model_dump() for e in self.edges.values()],
            "hazards": [h.model_dump() for h in self.hazards.values()],
            "suppliers": [s.model_dump() for s in self.suppliers],
            "vehicles": [v.model_dump() for v in self.vehicles.values()],
            "orders": [o.model_dump() for o in self.orders.values()],
            "events": [e.model_dump() for e in self.events[:80]],
            "metrics": {
                "total_orders": len(self.orders),
                "delivered_orders": sum(
                    1 for o in self.orders.values() if o.status == "delivered"
                ),
                "active_orders": sum(
                    1
                    for o in self.orders.values()
                    if o.status in ("assigned", "in_transit", "pending")
                ),
                "escalated_orders": sum(
                    1 for o in self.orders.values() if o.status == "escalated"
                ),
                "active_hazards": sum(
                    1 for h in self.hazards.values() if h.active
                ),
                "blocked_edges": sum(
                    1 for e in self.edges.values() if e.blocked
                ),
                "idle_vehicles": sum(
                    1 for v in self.vehicles.values() if v.status == "idle"
                ),
                "active_vehicles": sum(
                    1
                    for v in self.vehicles.values()
                    if v.status in ("en_route_pickup", "loading", "en_route_delivery")
                ),
            },
        }
