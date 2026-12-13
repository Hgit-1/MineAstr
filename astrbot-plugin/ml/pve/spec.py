"""Frozen feature / label vocabulary for the PVE self-defence policy.

This module is the single source of truth shared by:

* ``build_dataset.py``   -- real-log extraction and synthetic simulation
* ``train.py``           -- the PyTorch model inputs
* ``export_model.py``    -- the JSON checkpoint consumed by Node
* ``src/agent/policy-combat.js`` -- the hand-written JS forward pass

Two things are deliberately unusual compared with ``ml/feature_spec.py``:

1. **Every feature ships with an availability mask.**  The real Java logs do not
   record health, food, inventory or per-tick entity lists; they only record
   ``combat_started`` / ``autonomous_retreat`` / death causes plus occasional
   watchdog lines.  A real sample therefore knows only a handful of the 40
   features.  Rather than inventing values, ``FEATURES`` declares which entries
   a source can observe, and the model input is ``[values..., mask...]``.  A
   feature whose mask bit is 0 carries 0.0 and the network learns to ignore it.
   In production (``policy-combat.js``) every feature is observable from the
   Bot's own client view, so the mask is all ones; the mask exists so the
   offline real-log evaluation stays honest.

2. **Nothing here can leak future or hidden state.**  Every feature is something
   the client already knows at the decision instant: own vitals, own position and
   block under it, the already-rendered entity list, the held item, and damage
   already taken.  No seed, no chunk cache, no target's future position, no
   "did the fight end well" flag.
"""

from __future__ import annotations

FEATURE_SPEC_VERSION = 1
DATASET_VERSION = 1

# ---------------------------------------------------------------------------
# Action vocabulary (the three-way decision)
# ---------------------------------------------------------------------------

ACTIONS = ["attack", "retreat", "keep_working"]
ACTION_INDEX = {name: i for i, name in enumerate(ACTIONS)}
ACTION_DIM = len(ACTIONS)

# ``keep_working`` is the null action: the rule keeps its current task and does
# not start a fight.  It is *not* "ignore the mob forever" -- the agent still
# re-decides on the next tick, and the hard rules (low health, creeper, lava,
# water) run before the model is ever consulted.

# ---------------------------------------------------------------------------
# Entity taxonomy used to bucket "what is in front of me"
# ---------------------------------------------------------------------------

# Damage flavour per mob.  Anything unknown falls back to ``melee`` at the
# bucket level and keeps ``unknown`` in the one-hot, never silently "ranged".
MELEE_MOBS = {
    "zombie", "zombie_villager", "husk", "drowned", "skeleton", "stray", "bogged",
    "spider", "cave_spider", "silverfish", "endermite", "vex", "vindicator",
    "pillager", "ravager", "piglin_brute", "hoglin", "zoglin", "slime",
    "magma_cube", "phantom", "polar_bear", "wolf", "iron_golem", "goat", "bee",
}
RANGED_MOBS = {
    "skeleton", "stray", "bogged", "pillager", "blaze", "witch", "shulker",
    "ghast", "evoker", "guardian", "elder_guardian", "drowned",
}
EXPLOSIVE_MOBS = {"creeper", "wither", "ender_dragon", "wither_skeleton"}

# Mirrors ``NEVER_AUTO_ENGAGE`` in ``src/agent/combat.js``.  Kept as data here so
# the trainer can assert the taxonomy never drifts from the rule's denylist.
NEVER_ENGAGE = {
    "bee", "creeper", "ender_dragon", "enderman", "ghast", "goat", "iron_golem",
    "piglin", "polar_bear", "spider", "trader_llama", "warden", "wither",
    "wolf", "zombified_piglin",
}

# ``RETREAT_ON_SIGHT`` in combat.js.
RETREAT_ON_SIGHT = {"creeper", "ender_dragon", "warden", "wither"}


def mob_buckets(name: str) -> dict:
    """One-hot damage flavour for a normalised entity name."""
    name = str(name or "").lower().replace("minecraft:", "")
    return {
        "target_is_melee": 1.0 if name in MELEE_MOBS and name not in EXPLOSIVE_MOBS else 0.0,
        "target_is_ranged": 1.0 if name in RANGED_MOBS else 0.0,
        "target_is_explosive": 1.0 if name in EXPLOSIVE_MOBS else 0.0,
    }


def is_never_engage(name: str) -> bool:
    return str(name or "").lower().replace("minecraft:", "") in NEVER_ENGAGE


# ---------------------------------------------------------------------------
# State features
# ---------------------------------------------------------------------------
# name, range, what it means, which sources can observe it.
#   "both"  -> real logs and the simulator
#   "sim"   -> only the simulator (the JS runtime can also see it; it is listed
#              in RUNTIME_OBSERVABLE so production masks are all ones)
#
# Normalisation always lands in [0, 1].  Monotone direction is chosen so that
# "larger is more dangerous" unless the name says otherwise.

FEATURES = [
    # --- own vitals -------------------------------------------------------
    {"name": "health", "source": "sim", "norm": "clip(hp/20)"},
    {"name": "health_low", "source": "both", "norm": "1 if hp<10 else 0 (rule threshold)"},
    {"name": "health_critical", "source": "both", "norm": "1 if hp<6 else 0"},
    {"name": "food", "source": "sim", "norm": "clip(food/20)"},
    {"name": "health_tier", "source": "sim", "norm": "tier/4 from survival-policy"},
    # --- threat field -----------------------------------------------------
    {"name": "threat_close", "source": "sim", "norm": "min(hostiles within 6,4)/4"},
    {"name": "threat_near", "source": "sim", "norm": "min(hostiles within 12,8)/8"},
    {"name": "threat_closeness", "source": "both", "norm": "1-clip(nearest/12)"},
    {"name": "threat_melee_count", "source": "sim", "norm": "min(n,4)/4"},
    {"name": "threat_ranged_count", "source": "sim", "norm": "min(n,4)/4"},
    {"name": "threat_explosive_count", "source": "sim", "norm": "min(n,2)/2"},
    {"name": "hostiles_approaching", "source": "sim", "norm": "1 if any closing velocity"},
    # --- chosen target ----------------------------------------------------
    {"name": "target_is_melee", "source": "both", "norm": "0/1"},
    {"name": "target_is_ranged", "source": "both", "norm": "0/1"},
    {"name": "target_is_explosive", "source": "both", "norm": "0/1"},
    {"name": "target_never_engage", "source": "both", "norm": "1 if in rule denylist"},
    {"name": "target_distance", "source": "both", "norm": "1-clip(d/6)"},
    {"name": "target_health", "source": "sim", "norm": "clip(target_hp/target_max)"},
    # --- own kit ----------------------------------------------------------
    {"name": "has_weapon", "source": "sim", "norm": "0/1"},
    {"name": "weapon_score", "source": "sim", "norm": "clip(score/150)"},
    {"name": "weapon_durability", "source": "sim", "norm": "clip(remaining/max)"},
    {"name": "armor_points", "source": "sim", "norm": "clip(armor/20)"},
    {"name": "has_shield", "source": "sim", "norm": "0/1"},
    # --- terrain ----------------------------------------------------------
    {"name": "in_water", "source": "both", "norm": "0/1"},
    {"name": "in_lava", "source": "sim", "norm": "0/1"},
    {"name": "on_ground", "source": "sim", "norm": "0/1"},
    {"name": "in_cave", "source": "both", "norm": "1 if y<56"},
    {"name": "light_level", "source": "sim", "norm": "clip(light/15)"},
    {"name": "sky_exposed", "source": "sim", "norm": "0/1"},
    {"name": "blocked_behind", "source": "sim", "norm": "1 if no walkable retreat cell"},
    # --- damage history ---------------------------------------------------
    {"name": "damage_3s", "source": "sim", "norm": "clip(dmg3/20)"},
    {"name": "damage_10s", "source": "sim", "norm": "clip(dmg10/20)"},
    {"name": "time_since_damage", "source": "sim", "norm": "clip(dt/10)"},
    {"name": "under_attack", "source": "both", "norm": "1 if any damage in last 3 s"},
    # --- escape -----------------------------------------------------------
    {"name": "escape_available", "source": "sim", "norm": "0/1"},
    {"name": "escape_distance", "source": "sim", "norm": "1-clip(d/8)"},
    # --- task context -----------------------------------------------------
    {"name": "task_active", "source": "both", "norm": "0/1"},
    {"name": "task_is_digging", "source": "both", "norm": "0/1"},
    {"name": "night", "source": "sim", "norm": "0/1"},
]

FEATURE_NAMES = [f["name"] for f in FEATURES]
FEATURE_COUNT = len(FEATURES)
FEATURE_INDEX = {name: i for i, name in enumerate(FEATURE_NAMES)}

# Sources that can observe each feature.  ``runtime`` is what production sees.
REAL_OBSERVABLE = {f["name"] for f in FEATURES if f["source"] in ("both", "sim")}
# The trainer needs the *declared* set, not what one log happened to contain;
# per-sample masks are computed at extraction time.
RUNTIME_OBSERVABLE = {f["name"] for f in FEATURES}

STATE_DIM = FEATURE_COUNT * 2  # values + availability mask


def zero_vector() -> list:
    return [0.0] * FEATURE_COUNT


def clip01(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return 0.0 if number < 0.0 else 1.0 if number > 1.0 else number


def build_vector(values: dict, known: set) -> tuple:
    """Return ``(vector, mask, problems)`` for one decision.

    ``values`` maps feature name -> raw value already normalised by the caller
    (or a pre-normalised number).  Names not present are treated as unknown.
    ``known`` is the set of feature names the source could observe for this
    sample; a name in ``values`` but not in ``known`` is still masked out, which
    makes it impossible to accidentally "know" something through a bug.
    """
    vector = []
    mask = []
    problems = []
    for name in FEATURE_NAMES:
        available = name in known and name in values
        if name in values and not available:
            problems.append(f"{name}: value present but not declared observable")
        raw = values.get(name) if available else None
        vector.append(clip01(raw) if available else 0.0)
        mask.append(1.0 if available else 0.0)
    return vector, mask, problems


def encode(values: dict, known: set) -> list:
    vector, mask, _ = build_vector(values, known)
    return vector + mask


# ---------------------------------------------------------------------------
# Label / target definitions
# ---------------------------------------------------------------------------

# ``expected_damage`` is "hit points lost in the next DAMAGE_WINDOW seconds under
# the action that was actually taken", clipped to [0, 20] and divided by 20.  It
# is a regression head used for auditing and for the "is this fight worth it"
# diagnostic; the class head is what the agent acts on.
DAMAGE_WINDOW_SECONDS = 3.0
MAX_DAMAGE = 20.0


def spec_dict() -> dict:
    """The frozen layout embedded in every exported checkpoint."""
    return {
        "version": FEATURE_SPEC_VERSION,
        "dataset_version": DATASET_VERSION,
        "features": [dict(f) for f in FEATURES],
        "feature_names": list(FEATURE_NAMES),
        "feature_count": FEATURE_COUNT,
        "state_dim": STATE_DIM,
        "actions": list(ACTIONS),
        "action_dim": ACTION_DIM,
        "damage_window_seconds": DAMAGE_WINDOW_SECONDS,
        "max_damage": MAX_DAMAGE,
        "never_engage": sorted(NEVER_ENGAGE),
        "retreat_on_sight": sorted(RETREAT_ON_SIGHT),
    }
