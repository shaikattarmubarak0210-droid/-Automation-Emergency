from __future__ import annotations

from fastapi.testclient import TestClient

from backend.main import app, service


def test_api_state_orders_hazards_and_scenarios() -> None:
    service.reset_world(auto_seed_orders=True)
    client = TestClient(app)

    # GET /api/state
    res = client.get("/api/state")
    assert res.status_code == 200
    data = res.json()
    assert len(data["nodes"]) == 12
    assert len(data["edges"]) == 16
    assert len(data["vehicles"]) == 6

    # POST /api/orders
    res_ord = client.post(
        "/api/orders",
        json={
            "destination_node": "N-SHL-EAST",
            "sku": "MRE-PACK",
            "quantity": 20,
            "priority": 1,
            "requires_cold_chain": False,
        },
    )
    assert res_ord.status_code == 200
    assert res_ord.json()["order"]["status"] in ("assigned", "in_transit", "pending")

    # POST /api/scenarios/flash_flood
    res_flood = client.post("/api/scenarios/flash_flood")
    assert res_flood.status_code == 200
    assert any(h["type"] == "flood" for h in res_flood.json()["state"]["hazards"])

    # POST /api/scenarios/bridge_collapse -> triggers escalation
    res_bridge = client.post("/api/scenarios/bridge_collapse")
    assert res_bridge.status_code == 200
    escalated = [
        o for o in res_bridge.json()["state"]["orders"] if o["status"] == "escalated"
    ]
    assert len(escalated) >= 1

    # POST /api/escalations/{order_id}/resolve
    esc_id = escalated[0]["order_id"]
    res_resolve = client.post(
        f"/api/escalations/{esc_id}/resolve",
        json={"action": "cancel", "notes": "Test cancel"},
    )
    assert res_resolve.status_code == 200
    assert res_resolve.json()["order"]["status"] == "cancelled"

    # POST /api/scenarios/reset
    res_reset = client.post("/api/scenarios/reset")
    assert res_reset.status_code == 200
    assert res_reset.json()["state"]["metrics"]["blocked_edges"] == 0
