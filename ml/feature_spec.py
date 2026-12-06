"""Canonical feature and label vocabulary shared by extraction, training and the
JavaScript scorer.

Every feature below is something the *client* can see while the bot is running,
and something the offline logs also recorded.  Nothing here may come from the
world seed, a chunk cache, hidden map data or a future frame:

* ``health`` / ``food``      -- the log prints them on every POSITION line.
* ``position``               -- the 250 ms route.jsonl stream and POSITION lines.
* ``inventory``              -- INITIAL{} plus every ``inventory_at_least`` server
                                receipt observed so far (a monotone lower bound).
* ``recent actions``         -- DISPATCH lines / the agent's own dispatch history.
* ``speed / stall / cells``   -- derived from the recorded position stream.
* ``target``                 -- the route the agent itself announced (route.jsonl)
                                or the coordinates of the action it dispatched.
* ``blocked``                -- GRAPH lines / the agent's own action results.

The order of ``STATE_FEATURES`` is frozen: the JS scorer reads the exported
``feature-spec.json`` and refuses to run when the order or length differs.
"""

from __future__ import annotations

import json
import math
from typing import Dict, List

FEATURE_SPEC_VERSION = 1

# ---------------------------------------------------------------------------
# State features (computed once per decision, shared by all candidates)
# ---------------------------------------------------------------------------

# name, normaliser description, provenance
STATE_FEATURES: List[Dict[str, str]] = [
    {"name": "health", "norm": "clip(hp/20)", "source": "log POSITION health / bot.health"},
    {"name": "food", "norm": "clip(food/20)", "source": "INITIAL food / bot.food"},
    {"name": "y_rel", "norm": "clip((y-64)/64)", "source": "own position"},
    {"name": "depth_below_start", "norm": "clip((start_y-y)/24)", "source": "own position vs run start"},
    {"name": "obs_log", "norm": "min(obs,8)/8", "source": "server inventory_at_least receipts"},
    {"name": "obs_planks", "norm": "min(obs,8)/8", "source": "server inventory_at_least receipts"},
    {"name": "obs_stick", "norm": "min(obs,8)/8", "source": "server inventory_at_least receipts"},
    {"name": "obs_cobble", "norm": "min(obs,16)/16", "source": "server inventory_at_least receipts"},
    {"name": "obs_wooden_pickaxe", "norm": "0/1", "source": "server inventory_at_least receipts"},
    {"name": "obs_stone_pickaxe", "norm": "0/1", "source": "server inventory_at_least receipts"},
    {"name": "obs_iron_pickaxe", "norm": "0/1", "source": "server inventory_at_least receipts"},
    {"name": "obs_raw_iron", "norm": "min(obs,4)/4", "source": "server inventory_at_least receipts"},
    {"name": "obs_iron_ingot", "norm": "min(obs,4)/4", "source": "server inventory_at_least receipts"},
    {"name": "obs_furnace", "norm": "0/1", "source": "server inventory_at_least receipts"},
    {"name": "speed_mean", "norm": "clip(v/4)", "source": "past 30 s position stream"},
    {"name": "speed_std", "norm": "clip(sd/2)", "source": "past 30 s position stream"},
    {"name": "stall_ratio", "norm": "0..1", "source": "past 30 s position stream"},
    {"name": "distinct_cells_30s", "norm": "min(n,16)/16", "source": "past 30 s position stream"},
    {"name": "time_norm", "norm": "clip(t/600)", "source": "run clock"},
    {"name": "has_target", "norm": "0/1", "source": "own announced route / dispatched action"},
    {"name": "target_dx", "norm": "-1..1", "source": "own announced route / dispatched action"},
    {"name": "target_dz", "norm": "-1..1", "source": "own announced route / dispatched action"},
    {"name": "target_dy", "norm": "-1..1", "source": "own announced route / dispatched action"},
    {"name": "health_tier", "norm": "0..1 (tier/4)", "source": "survival-policy healthTier"},
    {"name": "below_sea_level", "norm": "0/1", "source": "own position (y<62 proxy for underground)"},
    {"name": "recent_blocked_ratio", "norm": "0..1", "source": "GRAPH blocked lines / agent action results"},
]

# Recent-action block: counts over the last ACTION_HISTORY dispatches.
ACTION_HISTORY = 6
ACTION_VOCAB: List[str] = [
    "dig_block", "collect_items", "craft", "place_block",
    "soil_staircase", "mine_descent", "stair_exit", "survey_terrain",
    "cave_enter", "cave_inspect", "cave_exit", "explore",
]

STATE_DIM = len(STATE_FEATURES) + 2 * len(ACTION_VOCAB)  # counts + last-op one-hot

# ---------------------------------------------------------------------------
# Candidate features (computed per legal candidate proposed by the rule)
# ---------------------------------------------------------------------------

CANDIDATE_FEATURES: List[Dict[str, str]] = [
    {"name": "dx", "norm": "unit x", "source": "candidate - position"},
    {"name": "dz", "norm": "unit z", "source": "candidate - position"},
    {"name": "dy", "norm": "clip(dy/4)", "source": "candidate - position"},
    {"name": "dist", "norm": "clip(dist/16)", "source": "candidate - position"},
    {"name": "visited", "norm": "0/1", "source": "own visited-cell memory"},
    {"name": "visit_count", "norm": "min(n,8)/8", "source": "own visited-cell memory"},
    {"name": "target_align", "norm": "-1..1", "source": "candidate dir vs own target bearing"},
    {"name": "height_known", "norm": "0/1", "source": "1 when the candidate cell height was observed"},
]

CANDIDATE_DIM = len(CANDIDATE_FEATURES)

# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

# 8 horizontal directions plus STAY. Index 8 is the "do not move" option.
DIRECTIONS: List[str] = ["N", "NE", "E", "SE", "S", "SW", "W", "NW", "STAY"]
DIRECTION_DIM = len(DIRECTIONS)

TACTICS: List[str] = [
    "travel",        # walk/survey towards a new area
    "descend",       # soil staircase / dry mine descent
    "mine",          # break a specific block (ore/stone/wood)
    "collect",       # pick up drops
    "craft",         # craft / smelt at a station
    "place",         # place a station block
    "enter_cave",    # commit into a natural cave mouth
    "exit_route",    # walk back out along a recorded route
]
TACTIC_DIM = len(TACTICS)

# Canonical mapping from a dispatched op to a tactic label.
OP_TO_TACTIC: Dict[str, str] = {
    "dig_block": "mine",
    "collect_items": "collect",
    "craft": "craft",
    "furnace_process": "craft",
    "place_block": "place",
    "soil_staircase": "descend",
    "mine_descent": "descend",
    "stair_exit": "exit_route",
    "cave_exit": "exit_route",
    "cave_enter": "enter_cave",
    "cave_inspect": "travel",
    "survey_terrain": "travel",
    "explore": "travel",
    "hunt": "mine",
    "goto": "travel",
    "follow_eye": "travel",
}

TACTIC_TO_INDEX = {name: i for i, name in enumerate(TACTICS)}


def direction_index(dx: float, dz: float) -> int:
    """Bucket a horizontal vector into DIRECTIONS.

    Minecraft's x grows east and z grows south.  The eight sectors are centred
    on the compass points so a diagonal step lands on its own bucket.
    """
    if dx == 0 and dz == 0:
        return 8
    # atan2(-dz, dx) gives 0 = east, +90 = north (because -z is north).
    angle = math.degrees(math.atan2(-dz, dx)) % 360.0
    sector = int((angle + 22.5) // 45.0) % 8
    return [2, 1, 0, 7, 6, 5, 4, 3][sector]  # E,NE,N,NW,W,SW,S,SE -> index


def spec_payload() -> dict:
    """Everything the JS side needs to reject a mismatched model."""
    return {
        "version": FEATURE_SPEC_VERSION,
        "state_features": STATE_FEATURES,
        "state_dim": STATE_DIM,
        "candidate_features": CANDIDATE_FEATURES,
        "candidate_dim": CANDIDATE_DIM,
        "action_history": ACTION_HISTORY,
        "action_vocab": ACTION_VOCAB,
        "directions": DIRECTIONS,
        "direction_dim": DIRECTION_DIM,
        "tactics": TACTICS,
        "tactic_dim": TACTIC_DIM,
    }


def write_spec(path) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(spec_payload(), handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
