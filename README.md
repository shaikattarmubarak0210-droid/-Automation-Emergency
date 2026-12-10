# AEGIS-MESH — AI Emergency Relief & Supply Chain Coordination Platform

A full-stack discrete-time simulation and event-driven multi-agent coordination MVP for disaster relief logistics.

## Architecture
- **`backend/`**: FastAPI + WebSocket simulation engine (`1 tick/sec`, `2.0 sim min/tick`) with 5 specialized agents sharing `WorldState`:
  - `WeatherHazardAgent`: Ingests floods, landslides, storm cells, and bridge collapses; updates corridor hazard scores/blocks and identifies impacted active missions.
  - `FleetTelemetryAgent`: Advances vehicles per tick, interpolates coordinates, tracks fuel/range, detects stalls/breakdowns, and filters fleet eligibility by weight, volume, range, and cold-chain.
  - `SupplyInventoryAgent`: Matches relief SKUs against 4 regional suppliers, supports automatic split fulfillment across suppliers, and reserves stock idempotently.
  - `SafeRoutingAgent`: Computes risk-aware shortest safe paths via Dijkstra (`cost = base_time_min * (1 + 1.5 * hazard_score) + 25.0 * (hazard_score ** 2) * distance_km`), excluding blocked edges, `hazard_score > max_hazard`, and disallowed vehicle classes.
  - `OrderDispatchCoordinator`: Coordinates end-to-end dispatch, dynamic mid-transit rerouting, and human-in-the-loop escalations.
- **`frontend/`**: Zero-dependency dark-mode Operator Command Center SPA (`index.html`, `styles.css`, `app.js`) with an interactive 12-node SVG corridor map, animated vehicles, live agent feed, and escalation controls.

## Quick Start

### 1. Backend
```powershell
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### 2. Frontend
```powershell
python -m http.server 5173 -d frontend
```
Open `http://127.0.0.1:5173` in your browser.

### 3. Tests
```powershell
python -m pytest -v
```
