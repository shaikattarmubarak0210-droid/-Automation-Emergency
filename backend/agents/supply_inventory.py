from __future__ import annotations

from dataclasses import dataclass

from backend.models import SupplierStock
from backend.world import WorldState


@dataclass
class InventoryPlan:
    sku: str
    requested_qty: int
    allocations: list[tuple[SupplierStock, int]]
    total_available: int
    is_split: bool
    shortfall: int
    requires_cold_chain: bool


class SupplyInventoryAgent:
    """Matches relief SKUs to regional supplier stock, supports split fulfillment, and reserves idempotently."""

    name = "SupplyInventoryAgent"

    def find_allocations(
        self,
        world: WorldState,
        sku: str,
        quantity: int,
        requires_cold_chain: bool = False,
    ) -> InventoryPlan:
        candidates = [
            s for s in world.suppliers if s.sku == sku and s.quantity > 0
        ]
        total_available = sum(s.quantity for s in candidates)
        effective_cold = requires_cold_chain or any(
            s.requires_cold_chain for s in candidates
        )

        if total_available == 0:
            return InventoryPlan(
                sku=sku,
                requested_qty=quantity,
                allocations=[],
                total_available=0,
                is_split=False,
                shortfall=quantity,
                requires_cold_chain=effective_cold,
            )

        # Prefer a single supplier that can fulfill the entire quantity
        single_matches = [s for s in candidates if s.quantity >= quantity]
        if single_matches:
            single_matches.sort(key=lambda s: (s.prep_time_min, -s.quantity, s.supplier_id))
            chosen = single_matches[0]
            return InventoryPlan(
                sku=sku,
                requested_qty=quantity,
                allocations=[(chosen, quantity)],
                total_available=total_available,
                is_split=False,
                shortfall=0,
                requires_cold_chain=effective_cold or chosen.requires_cold_chain,
            )

        # Split across multiple suppliers (largest available first)
        ordered = sorted(candidates, key=lambda s: (-s.quantity, s.prep_time_min, s.supplier_id))
        allocations: list[tuple[SupplierStock, int]] = []
        remaining = quantity
        for sup in ordered:
            if remaining <= 0:
                break
            take = min(sup.quantity, remaining)
            if take > 0:
                allocations.append((sup, take))
                remaining -= take

        return InventoryPlan(
            sku=sku,
            requested_qty=quantity,
            allocations=allocations,
            total_available=total_available,
            is_split=len(allocations) > 1,
            shortfall=max(0, remaining),
            requires_cold_chain=effective_cold,
        )

    def reserve_idempotent(
        self,
        world: WorldState,
        order_id: str,
        allocations: list[tuple[SupplierStock, int]],
    ) -> bool:
        """Reserve inventory idempotently for order_id; never double-deducts."""
        if order_id in world.reservations:
            return True

        # Verify stock before committing
        for sup, qty in allocations:
            current = world.find_supplier(sup.supplier_id, sup.sku)
            if current is None or current.quantity < qty:
                return False

        ledger: list[tuple[str, str, int]] = []
        for sup, qty in allocations:
            current = world.find_supplier(sup.supplier_id, sup.sku)
            assert current is not None
            current.quantity -= qty
            ledger.append((current.supplier_id, current.sku, qty))

        world.reservations[order_id] = ledger
        desc = ", ".join(f"{qty}x {sku} @ {sid}" for sid, sku, qty in ledger)
        world.log_event(
            agent=self.name,
            action="inventory_reserved",
            summary=f"Reserved {desc} for {order_id}.",
            severity="info",
            order_id=order_id,
        )
        return True
