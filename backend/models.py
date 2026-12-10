from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, Field

VehicleClass = Literal[
    "box_truck",
    "high_clearance_4x4",
    "refrigerated_van",
    "utility_boat",
]

HazardType = Literal[
    "flood",
    "storm_cell",
    "landslide",
    "bridge_damage",
]

SupplyCategory = Literal[
    "water",
    "medical",
    "food",
    "shelter",
    "energy",
]

VehicleStatus = Literal[
    "idle",
    "en_route_pickup",
    "loading",
    "en_route_delivery",
    "delayed",
    "offline",
]

OrderStatus = Literal[
    "pending",
    "assigned",
    "in_transit",
    "delivered",
    "escalated",
    "cancelled",
]

NodeType = Literal[
    "depot",
    "supplier",
    "shelter",
    "junction",
]


class MapNode(BaseModel):
    node_id: str
    name: str
    node_type: NodeType
    lat: float
    lon: float
    elevation_m: float = 20.0


class RoadEdge(BaseModel):
    edge_id: str
    src: str
    dst: str
    distance_km: float = Field(gt=0.0)
    base_time_min: float = Field(gt=0.0)
    allowed_classes: list[VehicleClass]
    elevation_m: float
    hazard_score: float = Field(default=0.0, ge=0.0, le=1.0)
    blocked: bool = False
    label: str = ""


class HazardZone(BaseModel):
    hazard_id: str
    type: HazardType
    severity: float = Field(ge=0.0, le=1.0)
    affected_edges: list[str]
    active: bool = True
    description: str = ""


class SupplierStock(BaseModel):
    supplier_id: str
    name: str
    node_id: str
    sku: str
    category: SupplyCategory
    quantity: int = Field(ge=0)
    unit_weight_kg: float = Field(gt=0.0)
    unit_volume_m3: float = Field(gt=0.0)
    requires_cold_chain: bool = False
    prep_time_min: float = Field(default=4.0, ge=0.0)


class Vehicle(BaseModel):
    vehicle_id: str
    vehicle_class: VehicleClass
    current_node: str
    lat: float
    lon: float
    capacity_kg: float = Field(gt=0.0)
    volume_m3: float = Field(gt=0.0)
    range_km: float = Field(ge=0.0)
    has_cold_chain: bool = False
    status: VehicleStatus = "idle"
    assigned_order_id: str | None = None
    current_route: list[str] = Field(default_factory=list)
    progress_on_edge: float = Field(default=0.0, ge=0.0, le=1.0)
    # Operational metadata
    name: str = ""
    max_range_km: float = 300.0
    pickup_node: str | None = None
    delivery_node: str | None = None
    pickup_supplier_id: str | None = None
    cargo_quantity: int = 0
    loading_remaining_min: float = 0.0
    max_hazard_override: float | None = None
    active_edge_direction: Literal["forward", "reverse"] = "forward"


class ReliefOrder(BaseModel):
    order_id: str
    destination_node: str
    sku: str
    quantity: int = Field(gt=0)
    priority: int = Field(default=3, ge=1, le=5)
    requires_cold_chain: bool = False
    status: OrderStatus = "pending"
    escalation_reason: str | None = None
    # Operational metadata
    created_tick: int = 0
    assigned_vehicle_id: str | None = None
    allocated_supplier_id: str | None = None
    parent_order_id: str | None = None
    max_hazard_override: float | None = None
    notes: str = ""


class AgentEvent(BaseModel):
    event_id: str
    tick: int
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    agent: str
    action: str
    summary: str
    severity: Literal["info", "warning", "critical", "success"] = "info"
    order_id: str | None = None
    vehicle_id: str | None = None


class OrderCreateRequest(BaseModel):
    destination_node: str
    sku: str
    quantity: int = Field(gt=0)
    priority: int = Field(default=2, ge=1, le=5)
    requires_cold_chain: bool = False


class HazardCreateRequest(BaseModel):
    type: HazardType
    severity: float = Field(ge=0.0, le=1.0)
    affected_edges: list[str] = Field(min_length=1)
    description: str = ""
    blocked: bool | None = None


class EscalationResolveRequest(BaseModel):
    action: Literal["approve_high_hazard", "split_order", "cancel"]
    max_hazard_override: float = Field(default=0.95, ge=0.0, le=1.0)
    notes: str = ""
