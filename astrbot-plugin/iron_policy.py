"""Optional inventory-conditioned imitation policy for the iron-pickaxe route."""
from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from pathlib import Path

from . import survival_tables as tables

WOODS = tables.STARTER_WOODS
FEATURES = ("logs", "planks", "stick", "crafting_table", "wooden_pickaxe", "cobblestone",
            "stone_pickaxe", "fuel", "raw_iron", "furnace", "iron_ingot")
CAPS = (5, 12, 4, 1, 1, 8, 1, 3, 3, 1, 3)
ACTIONS = ("mine_log", "craft_planks", "craft_crafting_table", "craft_stick", "place_crafting_table",
           "craft_wooden_pickaxe", "mine_cobblestone", "craft_stone_pickaxe", "mine_coal",
           "mine_raw_iron", "craft_furnace", "place_furnace", "smelt_iron", "craft_iron_pickaxe")


def features(inventory):
    """Encode only facts shared by a recording and current server inventory."""
    def count(item):
        return inventory.get(f"minecraft:{item}", 0)

    counts = (sum(count(f"{wood}_log") for wood in WOODS), sum(count(f"{wood}_planks") for wood in WOODS),
              count("stick"), count("crafting_table"), count("wooden_pickaxe"), count("cobblestone"),
              count("stone_pickaxe"), count("coal") + count("charcoal"), count("raw_iron"),
              count("furnace"), count("iron_ingot"))
    return tuple(min(max(value, 0), cap) / cap for value, cap in zip(counts, CAPS))


def action_label(op, item):
    item = item.removeprefix("minecraft:")
    if op == "dig_block":
        if item in {f"{wood}_log" for wood in WOODS}:
            return "mine_log"
        for material in ("cobblestone", "coal", "raw_iron"):
            if item in tables.BLOCK_SOURCES[material]:
                return f"mine_{material}"
    if op == "craft":
        if item in {f"{wood}_planks" for wood in WOODS}:
            return "craft_planks"
        return f"craft_{item}" if f"craft_{item}" in ACTIONS else None
    if op == "place_block" and item in ("crafting_table", "furnace"):
        return f"place_{item}"
    if op == "furnace_process" and item == "raw_iron":
        return "smelt_iron"
    return None


class Policy:
    def __init__(self, artifact):
        labels = artifact["labels"]
        weights = artifact["weights"]
        if (artifact["version"] != 1 or artifact["features"] != list(FEATURES)
                or artifact["caps"] != list(CAPS) or not labels or len(set(labels)) != len(labels)
                or any(label not in ACTIONS for label in labels) or len(weights) != len(labels)
                or any(len(row) != len(FEATURES) + 1 or not all(math.isfinite(v) for v in row) for row in weights)):
            raise ValueError("Invalid iron imitation policy")
        self.weights = dict(zip(labels, weights))

    def rank(self, inventory, candidates):
        """Rank known candidates only. Preserve input order on ties."""
        values = (*features(inventory), 1.0)
        return sorted((label for label in candidates if label in self.weights),
                      key=lambda label: -sum(v * w for v, w in zip(values, self.weights[label])))


@lru_cache(maxsize=4)
def _load(path, mtime_ns):
    del mtime_ns  # Invalidates the cache when an operator replaces the artifact.
    return Policy(json.loads(path.read_text(encoding="utf-8")))


def configured_policy():
    if not (value := os.environ.get("MINEASTR_IRON_POLICY")):
        return None
    try:
        path = Path(value)
        return _load(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError):
        return None