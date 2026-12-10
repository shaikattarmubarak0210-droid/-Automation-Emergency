from __future__ import annotations

from dataclasses import dataclass
import heapq

from backend.models import RoadEdge, VehicleClass
from backend.world import WorldState


@dataclass
class RouteResult:
    edges: list[str]
    nodes: list[str]
    total_cost: float
    total_distance_km: float
    total_time_min: float
    max_hazard: float


class SafeRoutingAgent:
    """Computes risk-aware shortest safe paths using Dijkstra."""

    name = "SafeRoutingAgent"

    @staticmethod
    def edge_cost(edge: RoadEdge) -> float:
        return (
            edge.base_time_min * (1.0 + 1.5 * edge.hazard_score)
            + 25.0 * (edge.hazard_score ** 2) * edge.distance_km
        )

    def find_route(
        self,
        world: WorldState,
        start_node: str,
        end_node: str,
        vehicle_class: VehicleClass,
        max_hazard: float = 0.75,
    ) -> RouteResult | None:
        if start_node not in world.nodes or end_node not in world.nodes:
            return None

        if start_node == end_node:
            return RouteResult(
                edges=[],
                nodes=[start_node],
                total_cost=0.0,
                total_distance_km=0.0,
                total_time_min=0.0,
                max_hazard=0.0,
            )

        # Build adjacency list respecting safety and vehicle class constraints
        adj: dict[str, list[tuple[str, RoadEdge]]] = {nid: [] for nid in world.nodes}
        for edge in world.edges.values():
            if edge.blocked:
                continue
            if edge.hazard_score > max_hazard:
                continue
            if vehicle_class not in edge.allowed_classes:
                continue
            adj[edge.src].append((edge.dst, edge))
            adj[edge.dst].append((edge.src, edge))

        dist: dict[str, float] = {start_node: 0.0}
        prev: dict[str, tuple[str, RoadEdge]] = {}
        heap: list[tuple[float, str]] = [(0.0, start_node)]
        visited: set[str] = set()

        while heap:
            cur_cost, u = heapq.heappop(heap)
            if u in visited:
                continue
            visited.add(u)
            if u == end_node:
                break

            for v, edge in adj.get(u, []):
                if v in visited:
                    continue
                step_cost = self.edge_cost(edge)
                new_cost = cur_cost + step_cost
                if new_cost < dist.get(v, float("inf")):
                    dist[v] = new_cost
                    prev[v] = (u, edge)
                    heapq.heappush(heap, (new_cost, v))

        if end_node not in prev:
            return None

        # Reconstruct path
        edges_rev: list[str] = []
        nodes_rev: list[str] = [end_node]
        total_dist = 0.0
        total_time = 0.0
        peak_hazard = 0.0

        cur = end_node
        while cur != start_node:
            parent, edge = prev[cur]
            edges_rev.append(edge.edge_id)
            nodes_rev.append(parent)
            total_dist += edge.distance_km
            total_time += edge.base_time_min * (1.0 + 0.8 * edge.hazard_score)
            peak_hazard = max(peak_hazard, edge.hazard_score)
            cur = parent

        edges_rev.reverse()
        nodes_rev.reverse()

        return RouteResult(
            edges=edges_rev,
            nodes=nodes_rev,
            total_cost=round(dist[end_node], 3),
            total_distance_km=round(total_dist, 3),
            total_time_min=round(total_time, 3),
            max_hazard=round(peak_hazard, 3),
        )

    def find_high_hazard_fallback(
        self,
        world: WorldState,
        start_node: str,
        end_node: str,
        vehicle_class: VehicleClass,
    ) -> RouteResult | None:
        """Check if a non-blocked route exists when hazard threshold is relaxed to 1.0."""
        return self.find_route(
            world,
            start_node=start_node,
            end_node=end_node,
            vehicle_class=vehicle_class,
            max_hazard=1.0,
        )
