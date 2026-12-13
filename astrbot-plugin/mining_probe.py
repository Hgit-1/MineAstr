"""Mining probe management for bounded exploration and resource discovery.

Tracks cumulative probe steps per site to avoid infinite loops and exhaustion
of bounded search budgets. Supports natural passage detection for walkable
terrain and tool tier validation to prevent mining iron with wooden picks.
"""

from __future__ import annotations

from typing import Any, Optional


class ProbeTracker:
    """Track cumulative probe steps across surface and subsurface per site."""

    def __init__(self):
        """Initialize an empty probe tracker."""
        self.sites: dict[str, dict[str, Any]] = {}

    def record_site(self, site_id: str, **initial_state) -> None:
        """Record a new probe site with initial state.

        Args:
            site_id: Unique identifier for the site (e.g., surface coordinates)
            initial_state: Optional fields: surface_steps, subsurface_steps, passages
        """
        if site_id not in self.sites:
            self.sites[site_id] = {
                "surface_steps": initial_state.get("surface_steps", 0),
                "subsurface_steps": initial_state.get("subsurface_steps", 0),
                "passages": initial_state.get("passages", []),
                "exhausted": False,
                "last_reason": None,
            }

    def add_probe_step(self, site_id: str, is_subsurface: bool = False) -> None:
        """Record one probe step at a site.

        Args:
            site_id: Site identifier
            is_subsurface: True for underground probes, False for surface
        """
        self.record_site(site_id)  # Ensure site exists
        if is_subsurface:
            self.sites[site_id]["subsurface_steps"] += 1
        else:
            self.sites[site_id]["surface_steps"] += 1

    def total_probe_steps(self, site_id: str) -> int:
        """Return cumulative surface + subsurface probe steps for a site."""
        if site_id not in self.sites:
            return 0
        site = self.sites[site_id]
        return site["surface_steps"] + site["subsurface_steps"]

    def mark_exhausted(self, site_id: str, reason: str = "") -> None:
        """Mark a site as exhausted after probe limit reached."""
        self.record_site(site_id)
        self.sites[site_id]["exhausted"] = True
        self.sites[site_id]["last_reason"] = reason or "probe_exhausted"

    def add_natural_passage(self, site_id: str, passage_data: dict[str, Any]) -> None:
        """Record a naturally walkable passage discovered at this site.

        Args:
            site_id: Site identifier
            passage_data: Dict with keys like position, type, reachable
        """
        self.record_site(site_id)
        self.sites[site_id]["passages"].append(passage_data)

    def is_exhausted(self, site_id: str) -> bool:
        """Check if a site has been marked as exhausted."""
        return self.sites.get(site_id, {}).get("exhausted", False)

    def has_natural_passages(self, site_id: str) -> bool:
        """Check if natural walkable passages were found at this site."""
        return bool(self.sites.get(site_id, {}).get("passages", []))

    def get_passages(self, site_id: str) -> list[dict[str, Any]]:
        """Return list of natural passages discovered at a site."""
        return self.sites.get(site_id, {}).get("passages", [])

    def clear_site(self, site_id: str) -> None:
        """Reset tracking for a site (after relocation or verified progress)."""
        if site_id in self.sites:
            self.sites[site_id] = {
                "surface_steps": 0,
                "subsurface_steps": 0,
                "passages": [],
                "exhausted": False,
                "last_reason": None,
            }


def check_probe_exhausted(probe_steps: int, limit: int) -> bool:
    """True when probe steps have reached the bounded limit."""
    return probe_steps >= limit


def stop_reason_from_receipt(receipt: dict[str, Any]) -> Optional[str]:
    """Extract stop_reason from a mine_descent or probe receipt.

    Returns one of: 'probe_exhausted', 'natural_passage', 'depth_limit', etc.,
    or None if no stopping condition is present.
    """
    if not isinstance(receipt, dict):
        return None
    # Direct stop_reason from JS side
    if "stop_reason" in receipt:
        return receipt["stop_reason"]
    # Infer from mine_stop code
    if receipt.get("mine_stop") == "probe_exhausted":
        return "probe_exhausted"
    if receipt.get("mine_stop") == "natural_passage":
        return "natural_passage"
    # Infer from presence indicators
    if receipt.get("mine_gallery") is True:
        return "natural_passage"
    if receipt.get("cave_entered") is True:
        return "natural_passage"
    return None


def should_abandon_probe(probe_steps: int, limits) -> bool:
    """True when probe count exceeds the bounded limit for one site.

    Args:
        probe_steps: Cumulative surface + subsurface steps taken
        limits: SurvivalLimits instance with MAX_IRON_PROBES setting

    Returns:
        True if probe budget exhausted, False to continue exploring
    """
    return probe_steps >= limits.MAX_IRON_PROBES


def validate_mining_tool(inventory: dict[str, int], target_ore: str) -> Optional[str]:
    """Check if backpack holds the correct tool tier for mining an ore.

    Args:
        inventory: Unprefixed inventory counts, e.g. {"wooden_pickaxe": 1}
        target_ore: Ore name, e.g. "raw_iron" or "cobblestone"

    Returns:
        Tool name if present and sufficient, None if missing/incorrect tier.
    """
    # Cobblestone mining
    if target_ore in {"cobblestone", "stone"}:
        # Wooden pick is enough for stone
        if inventory.get("wooden_pickaxe"):
            return "wooden_pickaxe"
        if inventory.get("stone_pickaxe"):
            return "stone_pickaxe"
        if inventory.get("iron_pickaxe"):
            return "iron_pickaxe"
        if inventory.get("diamond_pickaxe"):
            return "diamond_pickaxe"
        return None

    # Raw iron mining (requires stone pick or better)
    if target_ore in {"raw_iron", "iron_ore", "deepslate_iron_ore"}:
        if inventory.get("stone_pickaxe"):
            return "stone_pickaxe"
        if inventory.get("iron_pickaxe"):
            return "iron_pickaxe"
        if inventory.get("diamond_pickaxe"):
            return "diamond_pickaxe"
        # Wooden pick CANNOT mine iron
        return None

    # Coal (needs stone pick or better)
    if target_ore in {"coal", "coal_ore", "deepslate_coal_ore"}:
        if inventory.get("wooden_pickaxe"):
            return "wooden_pickaxe"
        if inventory.get("stone_pickaxe"):
            return "stone_pickaxe"
        if inventory.get("iron_pickaxe"):
            return "iron_pickaxe"
        if inventory.get("diamond_pickaxe"):
            return "diamond_pickaxe"
        return None

    # Diamond (requires iron pick or better)
    if target_ore in {"diamond", "diamond_ore", "deepslate_diamond_ore"}:
        if inventory.get("iron_pickaxe"):
            return "iron_pickaxe"
        if inventory.get("diamond_pickaxe"):
            return "diamond_pickaxe"
        return None

    return None
