from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from backend.agents.coordinator import OrderDispatchCoordinator
from backend.models import (
    EscalationResolveRequest,
    HazardCreateRequest,
    HazardZone,
    OrderCreateRequest,
    ReliefOrder,
)
from backend.seed import build_initial_world
from backend.world import WorldState


class SimulationService:
    def __init__(self) -> None:
        self.world: WorldState = build_initial_world()
        self.coordinator = OrderDispatchCoordinator()
        self.lock = threading.RLock()
        self.ws_clients: set[WebSocket] = set()
        self.coordinator.dispatch_pending_orders(self.world)

    async def broadcast_state(self) -> None:
        if not self.ws_clients:
            return
        snapshot = self.world.to_snapshot()
        dead: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_json(snapshot)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    def reset_world(self, auto_seed_orders: bool = True) -> None:
        self.world = build_initial_world(auto_seed_orders=auto_seed_orders)
        self.coordinator.dispatch_pending_orders(self.world)


service = SimulationService()


async def _simulation_loop() -> None:
    while True:
        await asyncio.sleep(1.0)
        changed = False
        with service.lock:
            if service.world.sim_running:
                service.coordinator.step_simulation(service.world)
                changed = True
        if changed:
            await service.broadcast_state()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_simulation_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="AI Emergency Relief & Supply Chain Coordination Platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "tick": service.world.tick}


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    with service.lock:
        return service.world.to_snapshot()


@app.post("/api/orders")
async def create_order(req: OrderCreateRequest) -> dict[str, Any]:
    with service.lock:
        if req.destination_node not in service.world.nodes:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown destination_node '{req.destination_node}'",
            )
        order = ReliefOrder(
            order_id=service.world.new_order_id(),
            destination_node=req.destination_node,
            sku=req.sku,
            quantity=req.quantity,
            priority=req.priority,
            requires_cold_chain=req.requires_cold_chain,
            status="pending",
            created_tick=service.world.tick,
        )
        service.world.orders[order.order_id] = order
        service.world.log_event(
            agent="Operator",
            action="order_created",
            summary=(
                f"Created priority-{order.priority} relief order {order.order_id}: "
                f"{order.quantity}x {order.sku} -> {order.destination_node}."
            ),
            severity="info",
            order_id=order.order_id,
        )
        service.coordinator.dispatch_pending_orders(service.world)
        snapshot = service.world.to_snapshot()
        order_out = service.world.orders[order.order_id].model_dump()
    await service.broadcast_state()
    return {"order": order_out, "state": snapshot}


@app.post("/api/hazards")
async def inject_hazard(req: HazardCreateRequest) -> dict[str, Any]:
    with service.lock:
        unknown = [e for e in req.affected_edges if e not in service.world.edges]
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown edge_id(s): {', '.join(unknown)}",
            )
        hazard = HazardZone(
            hazard_id=service.world.new_hazard_id(),
            type=req.type,
            severity=req.severity,
            affected_edges=req.affected_edges,
            active=True,
            description=req.description or f"{req.type.replace('_', ' ').title()} event",
        )
        impacted = service.coordinator.weather.ingest_hazard(
            service.world, hazard, force_blocked=req.blocked
        )
        if impacted:
            service.coordinator.handle_hazard_impact(service.world, impacted)
        service.coordinator.dispatch_pending_orders(service.world)
        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return {
        "hazard": hazard.model_dump(),
        "impacted_orders": impacted,
        "state": snapshot,
    }


@app.post("/api/scenarios/{scenario_name}")
async def trigger_scenario(scenario_name: str) -> dict[str, Any]:
    with service.lock:
        name = scenario_name.lower()
        if name == "reset":
            service.reset_world(auto_seed_orders=True)
            service.world.log_event(
                agent="System",
                action="scenario_reset",
                summary="Simulation reset to baseline 12-node regional state.",
                severity="info",
            )
        elif name == "flash_flood":
            hazard = HazardZone(
                hazard_id=service.world.new_hazard_id(),
                type="flood",
                severity=0.86,
                affected_edges=["E-02", "E-03", "E-04", "E-05"],
                active=True,
                description="Flash Flood on Low River Corridor",
            )
            impacted = service.coordinator.weather.ingest_hazard(
                service.world, hazard, force_blocked=False
            )
            # Ensure an active river-corridor mission exists to showcase dynamic reroute if none active
            if not impacted:
                order = ReliefOrder(
                    order_id=service.world.new_order_id(),
                    destination_node="N-SHL-EAST",
                    sku="MRE-PACK",
                    quantity=30,
                    priority=1,
                    requires_cold_chain=False,
                    status="pending",
                    created_tick=service.world.tick,
                )
                service.world.orders[order.order_id] = order
                service.coordinator.dispatch_pending_orders(service.world)
            else:
                service.coordinator.handle_hazard_impact(service.world, impacted)
        elif name == "bridge_collapse":
            hazard = HazardZone(
                hazard_id=service.world.new_hazard_id(),
                type="bridge_damage",
                severity=1.0,
                affected_edges=["E-05", "E-15", "E-16"],
                active=True,
                description="Bridge & Levee Collapse isolating Delta Camp",
            )
            impacted = service.coordinator.weather.ingest_hazard(
                service.world, hazard, force_blocked=True
            )
            if impacted:
                service.coordinator.handle_hazard_impact(service.world, impacted)
            # Also ensure an urgent delta order exists if none currently escalated
            if not any(
                o.destination_node == "N-SHL-DELTA" and o.status in ("assigned", "in_transit", "escalated")
                for o in service.world.orders.values()
            ):
                order = ReliefOrder(
                    order_id=service.world.new_order_id(),
                    destination_node="N-SHL-DELTA",
                    sku="TRAUMA-KIT",
                    quantity=15,
                    priority=1,
                    requires_cold_chain=False,
                    status="pending",
                    created_tick=service.world.tick,
                )
                service.world.orders[order.order_id] = order
                service.coordinator.dispatch_pending_orders(service.world)
        elif name == "supplier_stockout":
            for s in service.world.suppliers:
                if s.sku == "WATER-CASE" and s.supplier_id in ("SUP-RIVER", "SUP-NORTH"):
                    s.quantity = 0
            service.world.log_event(
                agent="SupplyInventoryAgent",
                action="supplier_stockout_detected",
                summary="Riverbank & North Valley WATER-CASE inventory depleted (0 remaining). Only Harbor holds 50 units.",
                severity="warning",
            )
            order = ReliefOrder(
                order_id=service.world.new_order_id(),
                destination_node="N-SHL-EAST",
                sku="WATER-CASE",
                quantity=90,
                priority=1,
                requires_cold_chain=False,
                status="pending",
                created_tick=service.world.tick,
            )
            service.world.orders[order.order_id] = order
            service.coordinator.dispatch_pending_orders(service.world)
        elif name == "vehicle_breakdown":
            van = service.world.vehicles.get("VEH-VAN-1")
            if van:
                affected_oid = van.assigned_order_id
                van.status = "offline"
                van.current_route = []
                service.world.log_event(
                    agent="FleetTelemetryAgent",
                    action="vehicle_breakdown",
                    summary=f"{van.vehicle_id} (refrigerated_van) suffered mechanical failure and went offline.",
                    severity="critical",
                    order_id=affected_oid,
                    vehicle_id=van.vehicle_id,
                )
                if affected_oid:
                    service.coordinator.handle_hazard_impact(service.world, [affected_oid])
            order = ReliefOrder(
                order_id=service.world.new_order_id(),
                destination_node="N-SHL-EAST",
                sku="INSULIN-COLD",
                quantity=10,
                priority=1,
                requires_cold_chain=True,
                status="pending",
                created_tick=service.world.tick,
            )
            service.world.orders[order.order_id] = order
            service.coordinator.dispatch_pending_orders(service.world)
        else:
            raise HTTPException(status_code=404, detail=f"Unknown scenario '{scenario_name}'")

        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return {"scenario": scenario_name, "state": snapshot}


@app.post("/api/escalations/{order_id}/resolve")
async def resolve_escalation(
    order_id: str, req: EscalationResolveRequest
) -> dict[str, Any]:
    with service.lock:
        if order_id not in service.world.orders:
            raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found")
        updated = service.coordinator.resolve_escalation(service.world, order_id, req)
        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return {"order": updated.model_dump() if updated else None, "state": snapshot}


@app.post("/api/sim/pause")
async def sim_pause() -> dict[str, Any]:
    with service.lock:
        service.world.sim_running = False
        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return snapshot


@app.post("/api/sim/resume")
async def sim_resume() -> dict[str, Any]:
    with service.lock:
        service.world.sim_running = True
        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return snapshot


@app.post("/api/sim/step")
async def sim_step() -> dict[str, Any]:
    with service.lock:
        prev = service.world.sim_running
        service.world.sim_running = True
        service.coordinator.step_simulation(service.world)
        service.world.sim_running = prev
        snapshot = service.world.to_snapshot()
    await service.broadcast_state()
    return snapshot


@app.websocket("/ws/state")
async def websocket_state(ws: WebSocket) -> None:
    await ws.accept()
    service.ws_clients.add(ws)
    try:
        with service.lock:
            await ws.send_json(service.world.to_snapshot())
        while True:
            # Keep connection open; ignore client ping frames/messages
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        service.ws_clients.discard(ws)
