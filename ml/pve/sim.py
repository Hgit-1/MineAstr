"""Deterministic PVE combat simulator.

Why a simulator exists at all
----------------------------
The real logs never record health, food, inventory, armour or per-tick entity
lists (see ``extract_real.py``).  Training a three-way fight/retreat/idle policy
on twelve observable features is not possible, so the synthetic corpus is the
usable training source tonight.

This is **not** an attempt to model Minecraft at large.  It is a small, fully
deterministic, artificially-labelled generator with three properties that matter:

1. **Deterministic.**  Given a world seed and a sample index, the state, the
   teacher label and the damage numbers are byte-identical on every machine.
   There is no wall clock and no global RNG.
2. **Transparent.**  The damage model, the action costs and the hard floor are
   written out as data below, small enough to audit line by line.
3. **Labelled by an explicit objective, not by "what the old rule did".**  The
   teacher rolls every action forward three seconds and picks the cheapest by a
   stated cost function.  So the labels are an objective the rule does not
   implement, which is what makes the model-vs-rule comparison meaningful
   instead of circular.

Marking: every sample carries ``"source": "synthetic"``.  Metrics for synthetic
and real data are reported separately and never averaged together.

Hard floor
----------
``FLOOR`` mirrors the runtime safety floor.  When it fires, the label is forced
to ``retreat`` and the sample is flagged ``floor=True`` so evaluation can exclude
the band the model is never consulted in.
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import spec  # noqa: E402

# ---------------------------------------------------------------------------
# Mob table: hp, melee damage per hit, hit interval, move speed, reach
# ---------------------------------------------------------------------------
# ``ranged`` mobs keep their distance and land hits from up to ``range`` metres.

MOBS: Dict[str, dict] = {
    "zombie":          {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 1.10, "reach": 2.0},
    "zombie_villager": {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 1.10, "reach": 2.0},
    "husk":            {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 1.05, "reach": 2.0},
    "drowned":         {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 1.10, "reach": 2.0, "water_speed": 1.60},
    "skeleton":        {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 0.80, "reach": 2.0,
                        "ranged": True, "range": 16.0, "accuracy": 0.62},
    "stray":           {"hp": 20, "dmg": 3.0, "interval": 1.0, "speed": 0.80, "reach": 2.0,
                        "ranged": True, "range": 16.0, "accuracy": 0.60},
    "spider":          {"hp": 16, "dmg": 2.5, "interval": 1.0, "speed": 1.45, "reach": 2.0},
    "cave_spider":     {"hp": 12, "dmg": 2.0, "interval": 1.0, "speed": 1.45, "reach": 2.0},
    "creeper":         {"hp": 20, "dmg": 0.0, "interval": 99.0, "speed": 1.15, "reach": 2.5,
                        "explosive": True, "fuse": 1.5, "blast": 22.0, "blast_radius": 5.0},
    "enderman":        {"hp": 40, "dmg": 4.5, "interval": 1.0, "speed": 1.30, "reach": 2.5},
    "witch":           {"hp": 26, "dmg": 2.5, "interval": 1.6, "speed": 0.9, "reach": 2.0,
                        "ranged": True, "range": 10.0, "accuracy": 0.75},
    "pillager":        {"hp": 24, "dmg": 3.5, "interval": 1.2, "speed": 1.0, "reach": 2.0,
                        "ranged": True, "range": 12.0, "accuracy": 0.65},
    "vindicator":      {"hp": 24, "dmg": 6.5, "interval": 1.0, "speed": 1.15, "reach": 2.0},
    "piglin_brute":    {"hp": 50, "dmg": 7.0, "interval": 1.0, "speed": 1.15, "reach": 2.0},
    "ravager":         {"hp": 100, "dmg": 7.0, "interval": 1.0, "speed": 1.05, "reach": 3.0},
    "polar_bear":      {"hp": 30, "dmg": 4.0, "interval": 1.0, "speed": 1.05, "reach": 2.0},
    "wolf":            {"hp": 20, "dmg": 2.5, "interval": 1.0, "speed": 1.35, "reach": 2.0},
    "phantom":         {"hp": 20, "dmg": 3.0, "interval": 1.2, "speed": 1.6, "reach": 2.0},
    "slime":           {"hp": 16, "dmg": 2.0, "interval": 1.2, "speed": 0.9, "reach": 2.0},
    "magma_cube":      {"hp": 16, "dmg": 3.0, "interval": 1.2, "speed": 0.9, "reach": 2.0},
    "blaze":           {"hp": 20, "dmg": 4.0, "interval": 1.0, "speed": 0.8, "reach": 2.0,
                        "ranged": True, "range": 12.0, "accuracy": 0.7},
    "iron_golem":      {"hp": 100, "dmg": 8.0, "interval": 1.0, "speed": 1.0, "reach": 2.5},
    "warden":          {"hp": 500, "dmg": 15.0, "interval": 1.3, "speed": 1.2, "reach": 4.0},
    "wither":          {"hp": 300, "dmg": 8.0, "interval": 1.0, "speed": 1.0, "reach": 4.0},
}

# Sampling weights: the mobs the logs actually show, roughly by frequency.
SPAWN_POOL = [
    ("zombie", 26), ("skeleton", 20), ("spider", 14), ("drowned", 9),
    ("zombie_villager", 6), ("creeper", 7), ("husk", 3), ("stray", 3),
    ("cave_spider", 3), ("enderman", 3), ("witch", 2), ("pillager", 2),
    ("vindicator", 1), ("wolf", 1), ("phantom", 1), ("slime", 1),
    ("magma_cube", 1), ("polar_bear", 1), ("piglin_brute", 1), ("ravager", 1),
    ("blaze", 1), ("iron_golem", 1), ("warden", 1), ("wither", 1),
]

# Weapon tiers: name, damage per second, durability.
# Vanilla numbers: a sword lands ~1.6 hits/s, so DPS = attack_damage * 1.6.
WEAPONS = [
    (0, "fist", 4.0, 0),
    (1, "wooden_sword", 6.4, 59),
    (2, "stone_sword", 8.0, 131),
    (3, "iron_sword", 9.6, 250),
    (4, "diamond_sword", 11.2, 1561),
    (5, "netherite_sword", 12.8, 2031),
]
WEAPON_WEIGHTS = [8, 14, 26, 30, 18, 4]

# Armour sets in points (0..20).
ARMOR_CHOICES = [(0, 34), (2, 12), (5, 14), (8, 16), (11, 13), (15, 8), (20, 3)]

# ---------------------------------------------------------------------------
# Action model
# ---------------------------------------------------------------------------

ATTACK_SPEED = 2.0        # blocks/s while closing on the target
RETREAT_SPEED = 4.0
RETREAT_SPEED_WATER = 1.2
RETREAT_SPEED_CAVE = 2.6
STEP_SECONDS = 0.25
HORIZON_SECONDS = 3.0
STEPS = int(round(HORIZON_SECONDS / STEP_SECONDS))

# Cost coefficients, in hit points.  Stated explicitly so the labels are
# auditable: "how much damage is this worth, and what does it cost in progress".
PROGRESS_COST_TASK = 4.5      # abandoning an in-flight task
PROGRESS_COST_IDLE = 1.0      # extra cost of doing nothing when already idle
RESIDUAL_WEIGHT = 3.0         # value of "the threat is no longer adjacent"
RESIDUAL_RETREAT_SAFE = 0.0
RESIDUAL_RETREAT_FOLLOWED = 0.6
DEATH_COST = 100.0            # any action that kills the bot is never chosen

# Runtime safety floor.  These mirror combat.js / survival-policy.js and are
# never overridable by the model; a sample where they fire is flagged.
FLOOR_HEALTH = 10.0
FLOOR_CREEPER_DISTANCE = 5.0

# How many of the opponent set are "already engaged" -- this drives the crowding
# term, and it is the main thing the rule cannot express.
MAX_ATTACKERS = 3


def _weighted(rng: random.Random, choices) -> int:
    total = sum(weight for _, weight in choices)
    roll = rng.random() * total
    for value, weight in choices:
        roll -= weight
        if roll <= 0:
            return value
    return choices[-1][0]


def _mob_entry(name: str, distance: float) -> dict:
    stat = MOBS[name]
    return {
        "name": name,
        "distance": distance,
        "hp": float(stat["hp"]),
        "max_hp": float(stat["hp"]),
        "cooldown": 0.0,
    }


def sample_state(rng: random.Random, index: int) -> dict:
    """Draw one decision state.  Deterministic for a given (rng, index)."""
    # Health: mostly healthy, sometimes mid-fight.  The floor band is included
    # on purpose so a model can be *shown* it must retreat there, but it is
    # flagged and excluded from the head-to-head band.
    roll = rng.random()
    if roll < 0.07:
        health = rng.uniform(2.0, 6.0)
    elif roll < 0.19:
        health = rng.uniform(6.0, 10.0)
    elif roll < 0.62:
        health = rng.uniform(10.0, 16.0)
    else:
        health = rng.uniform(16.0, 20.0)
    food = rng.uniform(3.0, 20.0) if rng.random() < 0.8 else rng.uniform(0.0, 5.0)

    weapon_index = _weighted(rng, list(enumerate(WEAPON_WEIGHTS)))
    tier, weapon_name, dps, durability = WEAPONS[weapon_index]
    if tier > 0:
        # A sample is only reachable if the weapon has not already broken.
        durability_left = rng.uniform(0.05, 1.0)
    else:
        durability_left = 0.0

    armor = _weighted(rng, ARMOR_CHOICES)
    shield = rng.random() < 0.18

    in_cave = rng.random() < 0.55
    in_water = rng.random() < (0.18 if not in_cave else 0.10)
    in_lava = rng.random() < 0.03
    light = rng.randint(0, 15) if in_cave else rng.randint(4, 15)
    sky_exposed = (not in_cave) and rng.random() < 0.85
    on_ground = rng.random() < 0.95
    blocked_behind = rng.random() < 0.18
    night = (not sky_exposed) or rng.random() < 0.45

    count = _weighted(rng, [(0, 26), (1, 30), (2, 24), (3, 14), (4, 6)])
    names = []
    for _ in range(count):
        names.append(_weighted(rng, SPAWN_POOL))
    # Closest mob inside melee reach, the rest spread out.
    mobs = []
    for i, name in enumerate(names):
        if i == 0:
            distance = rng.uniform(1.4, 6.0)
        else:
            distance = rng.uniform(3.0, 14.0)
        if in_water and name == "drowned":
            distance = min(distance, 6.0)
        mobs.append(_mob_entry(name, distance))
    mobs.sort(key=lambda item: item["distance"])

    damage_recent = 0.0
    if health < 16.0 and count:
        damage_recent = rng.uniform(0.0, 20.0 - health)
    damage_10s = min(20.0, damage_recent + rng.uniform(0.0, 4.0)) if count else 0.0
    time_since_damage = rng.uniform(0.0, 10.0) if damage_10s > 0 else 10.0

    task = rng.random() < 0.62
    task_type = rng.choice(["dig_block", "mine_descent", "explore", "soil_staircase", "craft"])

    return {
        "index": index,
        "health": round(health, 2),
        "food": round(food, 2),
        "weapon_tier": tier,
        "weapon_name": weapon_name,
        "weapon_dps": dps,
        "weapon_durability": round(durability_left, 3),
        "armor": armor,
        "shield": shield,
        "in_cave": in_cave,
        "in_water": in_water,
        "in_lava": in_lava,
        "light": light,
        "sky_exposed": sky_exposed,
        "on_ground": on_ground,
        "blocked_behind": blocked_behind,
        "night": night,
        "mobs": mobs,
        "damage_recent": round(damage_recent, 2),
        "damage_10s": round(damage_10s, 2),
        "time_since_damage": round(time_since_damage, 2),
        "task_active": task,
        "task_type": task_type,
    }


def _effective_speed(stat: dict, state: dict) -> float:
    speed = stat.get("speed", 1.0)
    if state["in_water"] and "water_speed" in stat:
        speed = stat["water_speed"]
    elif state["in_water"]:
        speed *= 0.55
    if state["in_cave"]:
        speed *= 0.9
    return speed


def _armor_reduction(armor: float) -> float:
    return min(0.80, max(0.0, armor) * 0.04)


def rollout(state: dict, action: str) -> Tuple[float, float, bool, float]:
    """Roll ``action`` forward three seconds.

    Returns ``(damage_taken, target_hp_remaining_ratio, killed, residual_threat)``
    where ``residual_threat`` is the number of hostile mobs still within melee
    reach at the end of the window -- the thing the rule cannot reason about.
    Fully deterministic: fixed step count, per-mob hit timers advanced by exactly
    ``STEP_SECONDS``.  No RNG anywhere.
    """
    step = STEP_SECONDS
    health = state["health"]
    reduction = _armor_reduction(state["armor"])

    mobs = []
    for mob in state["mobs"]:
        copy = dict(mob)
        stat = MOBS[copy["name"]]
        copy["_speed"] = _effective_speed(stat, state)
        copy["_next_hit"] = stat["interval"] * 0.5  # phase offset, not a free hit
        copy["_fuse"] = None
        copy["_detonated"] = False
        copy["_closing"] = True
        mobs.append(copy)

    # The bot attacks the nearest mob the rule would actually engage.  Creatures
    # on the never-engage list are never the attack target, but they still hurt.
    target = None
    for mob in sorted(mobs, key=lambda item: item["distance"]):
        if not spec.is_never_engage(mob["name"]):
            target = mob
            break

    retreat_speed = RETREAT_SPEED
    if state["in_water"]:
        retreat_speed = RETREAT_SPEED_WATER
    elif state["in_cave"]:
        retreat_speed = RETREAT_SPEED_CAVE
    if state["blocked_behind"] or state["in_lava"]:
        retreat_speed = 0.0
    if not state["on_ground"]:
        retreat_speed *= 0.5

    weapon_dps = state["weapon_dps"]
    if state["in_water"]:
        weapon_dps *= 0.55
    if state["weapon_durability"] < 0.05 and state["weapon_tier"] > 0:
        weapon_dps = 4.0  # about to break

    damage = 0.0
    killed = False
    elapsed = 0.0

    for _ in range(STEPS):
        elapsed += step

        # --- bot movement --------------------------------------------------
        if action == "retreat":
            for mob in mobs:
                mob["distance"] += retreat_speed * step
        elif action == "attack" and target is not None and target["hp"] > 0:
            stat = MOBS[target["name"]]
            reach = stat["reach"] - 0.3
            if target["distance"] > reach:
                target["distance"] = max(reach, target["distance"] - ATTACK_SPEED * step)
            else:
                target["hp"] = max(0.0, target["hp"] - weapon_dps * step)
                if target["hp"] <= 0:
                    killed = True

        # --- remaining mobs close in --------------------------------------
        for mob in mobs:
            if mob["hp"] <= 0 or mob is target and action == "attack":
                continue
            if action == "retreat":
                # Chasing mobs move at their own speed while the bot retreats;
                # when the bot cannot retreat (speed 0) they close normally.
                mob["distance"] = max(0.0, mob["distance"] - mob["_speed"] * step) if retreat_speed <= 0 \
                    else max(0.0, mob["distance"] + (retreat_speed - mob["_speed"]) * step)
            else:
                mob["distance"] = max(0.0, mob["distance"] - mob["_speed"] * step)

        # --- per-mob damage ------------------------------------------------
        for mob in mobs:
            if mob["hp"] <= 0:
                continue
            stat = MOBS[mob["name"]]
            if stat.get("explosive"):
                if mob["_detonated"]:
                    continue
                if mob["distance"] <= stat["reach"]:
                    if mob["_fuse"] is None:
                        mob["_fuse"] = elapsed + stat["fuse"]
                    elif elapsed >= mob["_fuse"]:
                        mob["_detonated"] = True
                        damage += stat["blast"] * (1.0 - min(0.7, reduction))
                continue
            in_range = mob["distance"] <= (stat.get("range", stat["reach"]) if stat.get("ranged") else stat["reach"])
            if not in_range:
                continue
            mob["_next_hit"] -= step
            if mob["_next_hit"] > 0:
                continue
            mob["_next_hit"] = stat["interval"]
            if stat.get("ranged") and random_accuracy_miss(mob, elapsed):
                continue
            damage += stat["dmg"] * (1.0 - reduction * 0.75)

        health = state["health"] - damage
        if health <= 0:
            break

    if target is not None:
        target_ratio = target["hp"] / max(1e-6, target["max_hp"])
    else:
        target_ratio = 0.0

    residual = 0.0
    for mob in mobs:
        if mob["hp"] <= 0 or mob["_detonated"]:
            continue
        stat = MOBS[mob["name"]]
        reach = stat.get("range", stat["reach"]) if stat.get("ranged") else stat["reach"]
        if mob["distance"] <= reach + 0.5:
            residual += 1.0
    return damage, target_ratio, killed, residual


MISS_SEQUENCE = [0.17, 0.83, 0.41, 0.62, 0.08, 0.94, 0.29, 0.55, 0.71, 0.13]


def _stable_offset(name: str) -> int:
    """Deterministic string hash.

    ``hash(str)`` is salted per process, which would make the simulator produce
    different labels in a different mood.  A tiny explicit fold avoids that.
    """
    total = 0
    for position, character in enumerate(str(name)):
        total = (total * 31 + ord(character) + position) & 0xFFFF
    return total


def random_accuracy_miss(mob: dict, elapsed: float) -> bool:
    """Deterministic "accuracy" for ranged mobs.

    Uses a fixed low-discrepancy sequence indexed by the mob name and the step
    count, so the same state always produces the same hits and misses.  This is a
    fixed schedule, not a random draw: rerunning the generator gives identical
    labels on every machine and process.
    """
    stat = MOBS[mob["name"]]
    accuracy = stat.get("accuracy", 0.6)
    step_index = int(round(elapsed / STEP_SECONDS))
    draw = MISS_SEQUENCE[(step_index + _stable_offset(mob["name"]) % 7) % len(MISS_SEQUENCE)]
    return draw > accuracy


def teacher(state: dict, damage: Dict[str, float], ratio: Dict[str, float],
            killed: Dict[str, bool], residual: Dict[str, float], floor: bool) -> str:
    """Pick the cheapest action by the stated cost function.

    Cost = damage taken in the 3 s window
         + RESIDUAL_WEIGHT * (threat still in reach at the end)
         + progress the action spends
         + DEATH_COST if the bot dies

    The point of the residual term is that raw damage alone is myopic: standing
    still and trading hits can look fine for three seconds while three mobs close
    in.  A retreat that leaves the bot still surrounded (blocked corridor, water)
    is penalised by the same term, which is exactly the judgement the current
    rule cannot make.
    """
    if floor:
        return "retreat"
    costs = {}
    for action in spec.ACTIONS:
        cost = damage[action] + RESIDUAL_WEIGHT * residual[action]
        if action == "retreat":
            cost += PROGRESS_COST_TASK if state["task_active"] else 0.0
        elif action == "keep_working":
            cost += 0.0 if state["task_active"] else PROGRESS_COST_IDLE
        if state["health"] - damage[action] <= 0:
            cost += DEATH_COST
        costs[action] = round(cost, 6)
    # Deterministic tie-break: keep_working < attack < retreat on equal cost,
    # because doing nothing is the least committal choice.
    order = ["keep_working", "attack", "retreat"]
    return min(order, key=lambda name: (costs[name], order.index(name)))


def floor_fires(state: dict) -> bool:
    if state["health"] <= FLOOR_HEALTH:
        return True
    if state["in_lava"]:
        return True
    for mob in state["mobs"]:
        if mob["name"] == "creeper" and mob["distance"] <= FLOOR_CREEPER_DISTANCE:
            return True
    return False


def features(state: dict) -> Tuple[dict, set]:
    """Map a simulator state onto the frozen feature vocabulary."""
    mobs = state["mobs"]
    hostiles = [m for m in mobs if m["hp"] > 0]
    close = [m for m in hostiles if m["distance"] <= 6.0]
    near = [m for m in hostiles if m["distance"] <= 12.0]
    melee = [m for m in hostiles if not MOBS[m["name"]].get("ranged") and not MOBS[m["name"]].get("explosive")]
    ranged = [m for m in hostiles if MOBS[m["name"]].get("ranged")]
    explosive = [m for m in hostiles if MOBS[m["name"]].get("explosive")]

    target = None
    for mob in mobs:
        if not spec.is_never_engage(mob["name"]):
            target = mob
            break

    nearest = min((m["distance"] for m in hostiles), default=99.0)
    buckets = spec.mob_buckets(target["name"] if target else "")

    # Escape geometry: can the bot actually move away, and how far?
    escape_available = 1.0
    escape_distance = 8.0
    if state["blocked_behind"]:
        escape_available = 0.0
        escape_distance = 0.0
    elif state["in_lava"]:
        escape_available = 0.0
        escape_distance = 1.0
    elif state["in_water"]:
        escape_distance = 3.0
    elif state["in_cave"]:
        escape_distance = 6.0

    # "Approaching" means the nearest mob has closed since the last observation.
    # The simulator only knows current geometry, so this is the honest proxy:
    # a mob inside 6 blocks with a clear path will reach melee within 3 s.
    approaching = 1.0 if (close and not state["blocked_behind"]) else 0.0

    tier = 0 if state["health"] >= 16 else 1 if state["health"] >= 12 else 2 if state["health"] >= 8 else 3 if state["health"] >= 6 else 4

    values = {
        "health": state["health"] / 20.0,
        "health_low": 1.0 if state["health"] < FLOOR_HEALTH else 0.0,
        "health_critical": 1.0 if state["health"] < 6 else 0.0,
        "food": state["food"] / 20.0,
        "health_tier": tier / 4.0,
        "threat_close": min(len(close), 4) / 4.0,
        "threat_near": min(len(near), 8) / 8.0,
        "threat_closeness": spec.clip01(1.0 - min(nearest, 12.0) / 12.0),
        "threat_melee_count": min(len(melee), 4) / 4.0,
        "threat_ranged_count": min(len(ranged), 4) / 4.0,
        "threat_explosive_count": min(len(explosive), 2) / 2.0,
        "hostiles_approaching": approaching,
        "target_is_melee": buckets["target_is_melee"],
        "target_is_ranged": buckets["target_is_ranged"],
        "target_is_explosive": buckets["target_is_explosive"],
        "target_never_engage": 1.0 if target and spec.is_never_engage(target["name"]) else 0.0,
        "target_distance": spec.clip01(1.0 - min(target["distance"], 6.0) / 6.0) if target else 0.0,
        "target_health": (target["hp"] / target["max_hp"]) if target else 0.0,
        "has_weapon": 1.0 if state["weapon_tier"] > 0 else 0.0,
        "weapon_score": min(state["weapon_dps"] * 18.0, 150.0) / 150.0,
        "weapon_durability": state["weapon_durability"],
        "armor_points": min(state["armor"], 20) / 20.0,
        "has_shield": 1.0 if state["shield"] else 0.0,
        "in_water": 1.0 if state["in_water"] else 0.0,
        "in_lava": 1.0 if state["in_lava"] else 0.0,
        "on_ground": 1.0 if state["on_ground"] else 0.0,
        "in_cave": 1.0 if state["in_cave"] else 0.0,
        "light_level": min(state["light"], 15) / 15.0,
        "sky_exposed": 1.0 if state["sky_exposed"] else 0.0,
        "blocked_behind": 1.0 if state["blocked_behind"] else 0.0,
        "damage_3s": min(state["damage_recent"], 20.0) / 20.0,
        "damage_10s": min(state["damage_10s"], 20.0) / 20.0,
        "time_since_damage": min(state["time_since_damage"], 10.0) / 10.0,
        "under_attack": 1.0 if state["damage_recent"] > 0 else 0.0,
        "escape_available": escape_available,
        "escape_distance": min(escape_distance, 8.0) / 8.0,
        "task_active": 1.0 if state["task_active"] else 0.0,
        "task_is_digging": 1.0 if state["task_type"] in ("dig_block", "mine_descent", "soil_staircase") else 0.0,
        "night": 1.0 if state["night"] else 0.0,
    }
    return values, set(values.keys())


def generate_world(world_seed: int, samples: int) -> List[dict]:
    """Generate one synthetic world's samples.  Deterministic in ``world_seed``."""
    rng = random.Random(world_seed)
    out = []
    for index in range(samples):
        state = sample_state(rng, index)
        damage = {}
        ratio = {}
        killed = {}
        residual = {}
        for action in spec.ACTIONS:
            dmg, remaining, did_kill, left = rollout(state, action)
            damage[action] = dmg
            ratio[action] = remaining
            killed[action] = did_kill
            residual[action] = left
        floored = floor_fires(state)
        action = teacher(state, damage, ratio, killed, residual, floored)
        values, known = features(state)
        vector, mask, problems = spec.build_vector(values, known)
        out.append({
            "source": "synthetic",
            "world_id": f"sim-{world_seed}",
            "index": index,
            "action": action,
            "floor": floored,
            # Regression target: damage actually taken under the chosen action.
            "expected_damage": min(damage[action], spec.MAX_DAMAGE) / spec.MAX_DAMAGE,
            "expected_damage_known": 1,
            "damage_by_action": {name: round(value, 4) for name, value in damage.items()},
            "residual_by_action": {name: round(value, 4) for name, value in residual.items()},
            "features": vector,
            "mask": mask,
            "known_features": sorted(known),
            "problems": problems,
            # Kept for auditing only; the model never sees these.
            "audit": {
                "health": state["health"],
                "mobs": [{"name": m["name"], "distance": round(m["distance"], 2)} for m in state["mobs"]],
                "weapon": state["weapon_name"],
                "armor": state["armor"],
                "task": state["task_type"] if state["task_active"] else None,
                "in_water": state["in_water"],
                "in_lava": state["in_lava"],
                "in_cave": state["in_cave"],
                "blocked_behind": state["blocked_behind"],
            },
        })
    return out


def generate(worlds: int = 48, samples_per_world: int = 320, base_seed: int = 20261201) -> dict:
    all_samples = []
    for world in range(worlds):
        all_samples.extend(generate_world(base_seed + world * 7919, samples_per_world))
    counts: Dict[str, int] = {}
    floor_count = 0
    for sample in all_samples:
        counts[sample["action"]] = counts.get(sample["action"], 0) + 1
        floor_count += 1 if sample["floor"] else 0
    return {
        "source": "synthetic",
        "generator": "ml/pve/sim.py",
        "generator_version": 1,
        "base_seed": base_seed,
        "worlds": worlds,
        "samples_per_world": samples_per_world,
        "samples": all_samples,
        "summary": {
            "samples": len(all_samples),
            "by_action": counts,
            "floor_samples": floor_count,
        },
    }
