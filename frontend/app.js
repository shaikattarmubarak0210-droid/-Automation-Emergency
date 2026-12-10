const API_BASE = window.AEGIS_API_BASE || "http://127.0.0.1:8000";
const WS_BASE = API_BASE.replace(/^http/, "ws");

let latestState = null;
let activeTab = "orders";
let ws = null;
let pollTimer = null;

// Coordinate projection bounds matching 12-node regional map
const BOUNDS = {
  minLon: -118.50,
  maxLon: -118.00,
  minLat: 34.01,
  maxLat: 34.34,
  width: 920,
  height: 520,
  padX: 65,
  padY: 48,
};

function project(lat, lon) {
  const x =
    BOUNDS.padX +
    ((lon - BOUNDS.minLon) / (BOUNDS.maxLon - BOUNDS.minLon)) *
      (BOUNDS.width - 2 * BOUNDS.padX);
  const y =
    BOUNDS.height -
    BOUNDS.padY -
    ((lat - BOUNDS.minLat) / (BOUNDS.maxLat - BOUNDS.minLat)) *
      (BOUNDS.height - 2 * BOUNDS.padY);
  return { x, y };
}

async function apiPost(path, body = null) {
  const opts = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  };
  if (body !== null) {
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`${API_BASE}${path}`, opts);
  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`HTTP ${res.status}: ${errText}`);
  }
  const data = await res.json();
  if (data && data.state) {
    renderState(data.state);
  } else if (data && typeof data.tick === "number") {
    renderState(data);
  }
  return data;
}

async function fetchInitialState() {
  try {
    const res = await fetch(`${API_BASE}/api/state`);
    if (res.ok) {
      const state = await res.json();
      renderState(state);
    }
  } catch (err) {
    setConnBadge("OFFLINE", "err");
  }
}

function setConnBadge(text, cls) {
  const el = document.getElementById("conn-badge");
  el.textContent = text;
  el.className = `conn-badge ${cls || ""}`;
}

function connectWebSocket() {
  try {
    ws = new WebSocket(`${WS_BASE}/ws/state`);
    ws.onopen = () => {
      setConnBadge("WS LIVE", "live");
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    };
    ws.onmessage = (evt) => {
      try {
        const state = JSON.parse(evt.data);
        renderState(state);
      } catch (e) {
        console.error("WS parse error", e);
      }
    };
    ws.onclose = () => {
      setConnBadge("POLLING", "");
      startPolling();
      setTimeout(connectWebSocket, 3000);
    };
    ws.onerror = () => {
      setConnBadge("POLLING", "");
      startPolling();
    };
  } catch {
    startPolling();
  }
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(fetchInitialState, 1200);
}

function renderState(state) {
  latestState = state;
  renderKpis(state);
  renderMap(state);
  renderEscalations(state);
  renderFeed(state);
  renderActiveTab(state);
}

function renderKpis(state) {
  const m = state.metrics || {};
  document.getElementById("kpi-tick").textContent = `${state.tick} (${(
    state.tick * (state.tick_minutes || 2)
  ).toFixed(0)}m)`;
  document.getElementById("kpi-active").textContent = m.active_orders ?? 0;
  document.getElementById("kpi-delivered").textContent = m.delivered_orders ?? 0;
  document.getElementById("kpi-escalated").textContent = m.escalated_orders ?? 0;
  document.getElementById("kpi-blocked").textContent = m.blocked_edges ?? 0;

  const playBtn = document.getElementById("btn-play-pause");
  playBtn.textContent = state.sim_running ? "Pause" : "Resume";
}

function edgeColor(edge) {
  if (edge.blocked) return "#ef4444";
  if (edge.hazard_score > 0.75) return "#f97316";
  if (edge.hazard_score > 0.3) return "#f59e0b";
  return "#334155";
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

function showTooltip(evt, html) {
  const tip = document.getElementById("map-tooltip");
  const box = document.querySelector(".map-container").getBoundingClientRect();
  tip.innerHTML = html;
  tip.classList.remove("hidden");
  const left = Math.min(box.width - 250, Math.max(8, evt.clientX - box.left + 14));
  const top = Math.min(box.height - 110, Math.max(8, evt.clientY - box.top + 14));
  tip.style.left = `${left}px`;
  tip.style.top = `${top}px`;
}

function hideTooltip() {
  document.getElementById("map-tooltip").classList.add("hidden");
}

function renderMap(state) {
  const svg = document.getElementById("regional-map");
  svg.innerHTML = "";

  const nodeMap = {};
  for (const n of state.nodes) {
    nodeMap[n.node_id] = n;
  }

  // Subtle background grid
  const gridGroup = svgEl("g", { opacity: "0.22" });
  for (let x = 60; x < 900; x += 80) {
    gridGroup.appendChild(
      svgEl("line", { x1: x, y1: 15, x2: x, y2: 505, stroke: "#1e293b", "stroke-width": 1 })
    );
  }
  for (let y = 40; y < 500; y += 75) {
    gridGroup.appendChild(
      svgEl("line", { x1: 20, y1: y, x2: 900, y2: y, stroke: "#1e293b", "stroke-width": 1 })
    );
  }
  svg.appendChild(gridGroup);

  // Determine edges currently in active vehicle routes
  const activeRouteEdges = new Set();
  for (const v of state.vehicles) {
    if (v.status !== "idle" && v.status !== "offline") {
      for (const eid of v.current_route || []) {
        activeRouteEdges.add(eid);
      }
    }
  }

  // Draw edges
  const edgesGroup = svgEl("g");
  for (const edge of state.edges) {
    const n1 = nodeMap[edge.src];
    const n2 = nodeMap[edge.dst];
    if (!n1 || !n2) continue;
    const p1 = project(n1.lat, n1.lon);
    const p2 = project(n2.lat, n2.lon);
    const mx = (p1.x + p2.x) / 2;
    const my = (p1.y + p2.y) / 2;

    const stroke = edgeColor(edge);
    const isRoute = activeRouteEdges.has(edge.edge_id);

    const line = svgEl("line", {
      x1: p1.x,
      y1: p1.y,
      x2: p2.x,
      y2: p2.y,
      stroke,
      "stroke-width": edge.blocked ? 4 : edge.hazard_score > 0.3 ? 4.5 : 3,
      "stroke-dasharray": edge.blocked ? "6 5" : "none",
      "stroke-linecap": "round",
      style: "cursor: pointer;",
    });

    const hitLine = svgEl("line", {
      x1: p1.x,
      y1: p1.y,
      x2: p2.x,
      y2: p2.y,
      stroke: "transparent",
      "stroke-width": 14,
      style: "cursor: pointer;",
    });

    const onEnter = (evt) => {
      showTooltip(
        evt,
        `<strong>${edge.edge_id}: ${edge.label || ""}</strong><br/>
         ${edge.src} &harr; ${edge.dst}<br/>
         Dist: ${edge.distance_km} km &bull; Elev: ${edge.elevation_m}m<br/>
         Hazard: <b>${edge.hazard_score.toFixed(2)}</b> &bull; Blocked: <b>${edge.blocked}</b><br/>
         Classes: ${edge.allowed_classes.join(", ")}<br/>
         <em>Click corridor to inject hazard</em>`
      );
    };
    hitLine.addEventListener("mousemove", onEnter);
    hitLine.addEventListener("mouseleave", hideTooltip);
    hitLine.addEventListener("click", () => openHazardModal(edge));

    edgesGroup.appendChild(line);

    if (isRoute && !edge.blocked) {
      const overlay = svgEl("line", {
        x1: p1.x,
        y1: p1.y,
        x2: p2.x,
        y2: p2.y,
        stroke: "#38bdf8",
        "stroke-width": 2.5,
        "stroke-dasharray": "5 5",
        style: "pointer-events: none;",
      });
      edgesGroup.appendChild(overlay);
    }

    // Midpoint label
    const lblBg = svgEl("rect", {
      x: mx - 18,
      y: my - 9,
      width: 36,
      height: 15,
      rx: 3,
      fill: edge.blocked ? "#7f1d1d" : "#0b1220",
      stroke: edge.blocked ? "#ef4444" : "#1e293b",
      "stroke-width": 1,
      style: "pointer-events: none;",
    });
    const lbl = svgEl("text", {
      x: mx,
      y: my + 2,
      "text-anchor": "middle",
      fill: edge.blocked ? "#fecaca" : "#94a3b8",
      "font-size": 9,
      "font-weight": 700,
      style: "pointer-events: none;",
    });
    lbl.textContent = edge.blocked ? `${edge.edge_id} X` : edge.edge_id;
    edgesGroup.appendChild(lblBg);
    edgesGroup.appendChild(lbl);
    edgesGroup.appendChild(hitLine);
  }
  svg.appendChild(edgesGroup);

  // Aggregate supplier stock per node
  const stockByNode = {};
  for (const s of state.suppliers) {
    stockByNode[s.node_id] = (stockByNode[s.node_id] || 0) + s.quantity;
  }

  // Draw nodes
  const nodesGroup = svgEl("g");
  for (const n of state.nodes) {
    const { x, y } = project(n.lat, n.lon);
    const g = svgEl("g", { style: "cursor: pointer;" });

    let fill = "#64748b";
    let stroke = "#cbd5e1";
    if (n.node_type === "depot") {
      fill = "#0284c7";
      stroke = "#38bdf8";
      g.appendChild(
        svgEl("rect", {
          x: x - 11,
          y: y - 11,
          width: 22,
          height: 22,
          rx: 4,
          transform: `rotate(45 ${x} ${y})`,
          fill,
          stroke,
          "stroke-width": 2,
        })
      );
    } else if (n.node_type === "supplier") {
      fill = "#059669";
      stroke = "#34d399";
      g.appendChild(
        svgEl("rect", {
          x: x - 11,
          y: y - 11,
          width: 22,
          height: 22,
          rx: 5,
          fill,
          stroke,
          "stroke-width": 2,
        })
      );
      // Stock badge
      const qty = stockByNode[n.node_id] ?? 0;
      const badge = svgEl("rect", {
        x: x + 8,
        y: y - 20,
        width: 30,
        height: 15,
        rx: 7,
        fill: qty > 0 ? "#064e3b" : "#7f1d1d",
        stroke: qty > 0 ? "#10b981" : "#ef4444",
        "stroke-width": 1,
      });
      const bTxt = svgEl("text", {
        x: x + 23,
        y: y - 9,
        "text-anchor": "middle",
        fill: "#ecfdf5",
        "font-size": 9,
        "font-weight": 700,
      });
      bTxt.textContent = qty;
      g.appendChild(badge);
      g.appendChild(bTxt);
    } else if (n.node_type === "shelter") {
      fill = "#d97706";
      stroke = "#fbbf24";
      g.appendChild(
        svgEl("polygon", {
          points: `${x},${y - 13} ${x + 13},${y + 10} ${x - 13},${y + 10}`,
          fill,
          stroke,
          "stroke-width": 2,
        })
      );
    } else {
      g.appendChild(
        svgEl("circle", {
          cx: x,
          cy: y,
          r: 8,
          fill: "#1e293b",
          stroke: "#64748b",
          "stroke-width": 2,
        })
      );
    }

    const nameTxt = svgEl("text", {
      x,
      y: y + 23,
      "text-anchor": "middle",
      fill: "#e2e8f0",
      "font-size": 10,
      "font-weight": 600,
    });
    nameTxt.textContent = n.name.replace(" Community Shelter", "").replace(" Supply Hub", "");
    g.appendChild(nameTxt);

    g.addEventListener("mousemove", (evt) => {
      const extra =
        n.node_type === "supplier"
          ? `<br/>Available Stock: <b>${stockByNode[n.node_id] ?? 0} units</b>`
          : "";
      showTooltip(
        evt,
        `<strong>${n.name}</strong> (${n.node_id})<br/>
         Type: ${n.node_type.toUpperCase()} &bull; Elev: ${n.elevation_m}m${extra}`
      );
    });
    g.addEventListener("mouseleave", hideTooltip);
    nodesGroup.appendChild(g);
  }
  svg.appendChild(nodesGroup);

  // Draw vehicles (offset slightly if sharing node)
  const vehGroup = svgEl("g");
  state.vehicles.forEach((v, idx) => {
    const { x: bx, y: by } = project(v.lat, v.lon);
    const offsetAngle = (idx % 4) * (Math.PI / 2);
    const isMoving = v.progress_on_edge > 0;
    const x = isMoving ? bx : bx + Math.cos(offsetAngle) * 14;
    const y = isMoving ? by : by + Math.sin(offsetAngle) * 14;

    let color = "#38bdf8";
    if (v.status === "offline") color = "#ef4444";
    else if (v.status === "delayed") color = "#f59e0b";
    else if (v.status === "en_route_delivery") color = "#10b981";
    else if (v.status === "loading") color = "#818cf8";
    else if (v.status === "idle") color = "#64748b";

    const vg = svgEl("g", { style: "cursor: pointer;" });
    if (v.status === "en_route_pickup" || v.status === "en_route_delivery") {
      vg.appendChild(
        svgEl("circle", {
          cx: x,
          cy: y,
          r: 12,
          fill: "none",
          stroke: color,
          "stroke-width": 1.5,
          opacity: 0.6,
        })
      );
    }

    vg.appendChild(
      svgEl("circle", {
        cx: x,
        cy: y,
        r: 7.5,
        fill: color,
        stroke: "#070b14",
        "stroke-width": 2,
      })
    );

    const shortCode = v.vehicle_class === "utility_boat"
      ? "B"
      : v.vehicle_class === "refrigerated_van"
      ? "R"
      : v.vehicle_class === "high_clearance_4x4"
      ? "4"
      : "T";

    const codeTxt = svgEl("text", {
      x,
      y: y + 3,
      "text-anchor": "middle",
      fill: "#070b14",
      "font-size": 8,
      "font-weight": 800,
    });
    codeTxt.textContent = shortCode;
    vg.appendChild(codeTxt);

    const vLbl = svgEl("text", {
      x,
      y: y - 10,
      "text-anchor": "middle",
      fill: "#f8fafc",
      "font-size": 8.5,
      "font-weight": 700,
    });
    vLbl.textContent = v.vehicle_id.replace("VEH-", "");
    vg.appendChild(vLbl);

    vg.addEventListener("mousemove", (evt) => {
      showTooltip(
        evt,
        `<strong>${v.vehicle_id}</strong> (${v.vehicle_class})<br/>
         Status: <b>${v.status}</b> &bull; Node: ${v.current_node}<br/>
         Order: ${v.assigned_order_id || "None"}<br/>
         Range: ${v.range_km.toFixed(1)} km &bull; Cold Chain: ${v.has_cold_chain ? "Yes" : "No"}<br/>
         Route: ${(v.current_route || []).join(" -> ") || "—"}`
      );
    });
    vg.addEventListener("mouseleave", hideTooltip);
    vehGroup.appendChild(vg);
  });
  svg.appendChild(vehGroup);
}

function renderEscalations(state) {
  const escalated = (state.orders || []).filter((o) => o.status === "escalated");
  const panel = document.getElementById("escalation-panel");
  const countEl = document.getElementById("esc-count");
  const listEl = document.getElementById("escalation-list");

  countEl.textContent = escalated.length;
  panel.classList.toggle("has-alerts", escalated.length > 0);

  if (escalated.length === 0) {
    listEl.innerHTML = `<div class="empty-state">No active escalations. Autonomous mesh nominal.</div>`;
    return;
  }

  listEl.innerHTML = escalated
    .map(
      (o) => `
      <div class="esc-card" data-order="${o.order_id}">
        <div class="esc-top">
          <span>${o.order_id} &bull; ${o.quantity}x ${o.sku} &rarr; ${o.destination_node}</span>
          <span class="pill pill-escalated">P${o.priority}</span>
        </div>
        <div class="esc-reason">${o.escalation_reason || "Operator intervention required"}</div>
        <div class="esc-actions">
          <button class="btn btn-sm btn-warn-soft" onclick="resolveOrder('${o.order_id}', 'approve_high_hazard')">
            Approve High-Hazard Transit
          </button>
          <button class="btn btn-sm btn-secondary" onclick="resolveOrder('${o.order_id}', 'split_order')">
            Split / Partial Fulfill
          </button>
          <button class="btn btn-sm btn-danger-soft" onclick="resolveOrder('${o.order_id}', 'cancel')">
            Cancel
          </button>
        </div>
      </div>`
    )
    .join("");
}

window.resolveOrder = async function (orderId, action) {
  try {
    await apiPost(`/api/escalations/${orderId}/resolve`, {
      action,
      max_hazard_override: 0.95,
      notes: `Operator action: ${action}`,
    });
  } catch (err) {
    alert(`Failed to resolve ${orderId}: ${err.message}`);
  }
};

function renderFeed(state) {
  const feedEl = document.getElementById("agent-feed");
  const events = state.events || [];
  if (events.length === 0) {
    feedEl.innerHTML = `<div class="empty-state">Waiting for agent telemetry...</div>`;
    return;
  }
  feedEl.innerHTML = events
    .slice(0, 40)
    .map(
      (e) => `
      <div class="feed-item sev-${e.severity}">
        <div class="feed-meta">
          <span class="agent-name">${e.agent}</span>
          <span>Tick #${e.tick} &bull; ${e.action}</span>
        </div>
        <div class="feed-summary">${e.summary}</div>
      </div>`
    )
    .join("");
}

function renderActiveTab(state) {
  if (activeTab === "orders") {
    const rows = (state.orders || [])
      .slice()
      .reverse()
      .map(
        (o) => `
        <tr>
          <td><b>${o.order_id}</b></td>
          <td>P${o.priority}</td>
          <td>${o.destination_node}</td>
          <td>${o.quantity}x ${o.sku} ${o.requires_cold_chain ? "❄️" : ""}</td>
          <td><span class="pill pill-${o.status}">${o.status}</span></td>
          <td>${o.assigned_vehicle_id || "—"}</td>
          <td>${o.allocated_supplier_id || "—"}</td>
          <td style="color:#94a3b8">${o.escalation_reason || o.notes || "—"}</td>
        </tr>`
      )
      .join("");
    document.getElementById("tab-orders").innerHTML = `
      <table>
        <thead><tr><th>Order</th><th>Prio</th><th>Destination</th><th>Cargo</th><th>Status</th><th>Vehicle</th><th>Supplier</th><th>Notes / Reason</th></tr></thead>
        <tbody>${rows || "<tr><td colspan='8'>No orders</td></tr>"}</tbody>
      </table>`;
  } else if (activeTab === "fleet") {
    const rows = (state.vehicles || [])
      .map(
        (v) => `
        <tr>
          <td><b>${v.vehicle_id}</b> (${v.name})</td>
          <td>${v.vehicle_class}</td>
          <td><span class="pill pill-${v.status}">${v.status}</span></td>
          <td>${v.current_node}</td>
          <td>${v.capacity_kg} kg / ${v.volume_m3} m³</td>
          <td>${v.range_km.toFixed(1)} km</td>
          <td>${v.has_cold_chain ? "Yes" : "No"}</td>
          <td>${v.assigned_order_id || "—"}</td>
          <td>${(v.current_route || []).join(" → ") || "—"}</td>
        </tr>`
      )
      .join("");
    document.getElementById("tab-fleet").innerHTML = `
      <table>
        <thead><tr><th>Vehicle</th><th>Class</th><th>Status</th><th>Node</th><th>Capacity</th><th>Range</th><th>Cold</th><th>Order</th><th>Route</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  } else if (activeTab === "inventory") {
    const rows = (state.suppliers || [])
      .map(
        (s) => `
        <tr>
          <td><b>${s.name}</b> (${s.supplier_id})</td>
          <td>${s.node_id}</td>
          <td>${s.sku}</td>
          <td>${s.category}</td>
          <td style="color:${s.quantity === 0 ? "#ef4444" : "#34d399"};font-weight:700">${s.quantity}</td>
          <td>${s.unit_weight_kg} kg</td>
          <td>${s.requires_cold_chain ? "Yes" : "No"}</td>
          <td>${s.prep_time_min} min</td>
        </tr>`
      )
      .join("");
    document.getElementById("tab-inventory").innerHTML = `
      <table>
        <thead><tr><th>Supplier</th><th>Node</th><th>SKU</th><th>Category</th><th>Available Qty</th><th>Unit Wt</th><th>Cold Chain</th><th>Prep Time</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  } else if (activeTab === "hazards") {
    const rows = (state.hazards || [])
      .slice()
      .reverse()
      .map(
        (h) => `
        <tr>
          <td><b>${h.hazard_id}</b></td>
          <td>${h.type}</td>
          <td>${h.severity.toFixed(2)}</td>
          <td>${(h.affected_edges || []).join(", ")}</td>
          <td>${h.active ? "Active" : "Cleared"}</td>
          <td>${h.description || "—"}</td>
        </tr>`
      )
      .join("");
    document.getElementById("tab-hazards").innerHTML = `
      <table>
        <thead><tr><th>Hazard ID</th><th>Type</th><th>Severity</th><th>Affected Edges</th><th>State</th><th>Description</th></tr></thead>
        <tbody>${rows || "<tr><td colspan='6'>No active hazard zones</td></tr>"}</tbody>
      </table>`;
  }
}

// Hazard modal helpers
function openHazardModal(edge) {
  document.getElementById("haz-edge-id").value = edge.edge_id;
  document.getElementById("haz-edge-label").textContent = `${edge.edge_id} (${edge.label})`;
  document.getElementById("hazard-modal").classList.remove("hidden");
}

function wireEvents() {
  document.getElementById("btn-play-pause").addEventListener("click", () => {
    const running = latestState ? latestState.sim_running : true;
    apiPost(running ? "/api/sim/pause" : "/api/sim/resume");
  });
  document.getElementById("btn-step").addEventListener("click", () => apiPost("/api/sim/step"));
  document.getElementById("btn-reset").addEventListener("click", () => apiPost("/api/scenarios/reset"));

  document.getElementById("btn-flash-flood").addEventListener("click", () => apiPost("/api/scenarios/flash_flood"));
  document.getElementById("btn-bridge-collapse").addEventListener("click", () => apiPost("/api/scenarios/bridge_collapse"));
  document.getElementById("btn-stockout").addEventListener("click", () => apiPost("/api/scenarios/supplier_stockout"));
  document.getElementById("btn-breakdown").addEventListener("click", () => apiPost("/api/scenarios/vehicle_breakdown"));

  document.getElementById("btn-urgent-med").addEventListener("click", () =>
    apiPost("/api/orders", {
      destination_node: "N-SHL-EAST",
      sku: "INSULIN-COLD",
      quantity: 12,
      priority: 1,
      requires_cold_chain: true,
    })
  );

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeTab = btn.dataset.tab;
      document.querySelectorAll(".tab-content").forEach((c) => c.classList.add("hidden"));
      document.getElementById(`tab-${activeTab}`).classList.remove("hidden");
      if (latestState) renderActiveTab(latestState);
    });
  });

  // Order Modal
  const orderModal = document.getElementById("order-modal");
  document.getElementById("btn-open-order-modal").addEventListener("click", () => orderModal.classList.remove("hidden"));
  document.getElementById("close-order-modal").addEventListener("click", () => orderModal.classList.add("hidden"));
  document.getElementById("cancel-order-modal").addEventListener("click", () => orderModal.classList.add("hidden"));
  document.getElementById("order-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiPost("/api/orders", {
      destination_node: document.getElementById("ord-dest").value,
      sku: document.getElementById("ord-sku").value,
      quantity: parseInt(document.getElementById("ord-qty").value, 10),
      priority: parseInt(document.getElementById("ord-prio").value, 10),
      requires_cold_chain: document.getElementById("ord-cold").checked,
    });
    orderModal.classList.add("hidden");
  });

  // Hazard Modal
  const hazardModal = document.getElementById("hazard-modal");
  const sevInput = document.getElementById("haz-sev");
  sevInput.addEventListener("input", () => {
    document.getElementById("haz-sev-val").textContent = parseFloat(sevInput.value).toFixed(2);
  });
  document.getElementById("close-hazard-modal").addEventListener("click", () => hazardModal.classList.add("hidden"));
  document.getElementById("cancel-hazard-modal").addEventListener("click", () => hazardModal.classList.add("hidden"));
  document.getElementById("hazard-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiPost("/api/hazards", {
      type: document.getElementById("haz-type").value,
      severity: parseFloat(document.getElementById("haz-sev").value),
      affected_edges: [document.getElementById("haz-edge-id").value],
      blocked: document.getElementById("haz-blocked").checked ? true : null,
      description: `Operator hazard on ${document.getElementById("haz-edge-id").value}`,
    });
    hazardModal.classList.add("hidden");
  });
}

wireEvents();
fetchInitialState();
connectWebSocket();
