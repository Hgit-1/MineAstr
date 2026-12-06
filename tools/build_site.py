#!/usr/bin/env python3
"""Choose a build site that is *made* buildable, not one that already is.

Why this exists
---------------
The authored plans want one flat platform: a 3x3 floor, walls on top, a roof on
top of that. The old site rule demanded a natural patch whose columns already
shared one height, had no canopy above and no water — ``spread == 0`` and a
36-cell buildable footprint. On real saves that rule fails exactly where the Bot
actually spawns:

* under a tree canopy (``acacia_leaves`` at head height),
* inside a cave (the region scan reports the *surface* above the cave, not the
  floor the Bot stands on),
* on a snowy plateau whose nearest naturally level grass is ~270 blocks away
  (measured in the round that produced this module).

All three are site problems, not placement problems, and all three are solvable
with a few block edits. So the rule below allows **levelling**:

* dig down a column that is too high (``dig_block``),
* fill up a column that is too low (``place_block``),
* clear at most ``clearance`` blocks above the target level (leaves, logs).

Every edit is bounded by ``max_edits`` (12 by default) and every edit is a real
server action, so the server's block table stays the evidence: after levelling,
the footprint must read as one solid level with three clear cells above it.

Two behaviours the previous rule could not express and this one does:

``surface_exit``
    When the Bot's own altitude is far below every scanned surface, it is
    underground. No number of block edits at the surface helps; the honest plan
    is to walk out of the cave first. Returning ``surface_exit`` instead of a
    phantom "flat" column 270 blocks away is what makes the cave case a
    decision instead of a timeout.

``decor``
    Snow layers, grass, ferns and flowers sit *on* the ground. They are cleared
    for free (they are not the floor) and must not force a column to be rejected
    or counted as an edit.

The module is pure: it takes the column model that ``terrain_map`` produces
(``heights`` / ``names`` / ``canopies``) and returns a plan. Nothing here opens a
region file, starts a client, or sends an action.
"""
from __future__ import annotations

# Blocks that sit on the ground and can be walked through after clearing; they
# are neither floor nor obstacle, so a column topped by one is still that
# column's natural level.
DECOR = frozenset({
    'snow', 'snow_layer', 'short_grass', 'tall_grass', 'grass', 'fern', 'large_fern',
    'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet', 'red_tulip',
    'orange_tulip', 'white_tulip', 'pink_tulip', 'oxeye_daisy', 'cornflower',
    'lily_of_the_valley', 'dead_bush', 'seagrass', 'tall_seagrass', 'kelp',
    'sweet_berry_bush', 'brown_mushroom', 'red_mushroom', 'torchflower',
    'sunflower', 'lilac', 'rose_bush', 'peony', 'glow_lichen', 'vine',
})

# Nothing can be built on or under these without a foundation the plans do not
# have, and breaking them is a different task.
LIQUID = frozenset({'water', 'lava', 'bubble_column', 'powder_snow'})

# Above-ground vegetation that must be cut to open the air cells a plan needs.
CANOPY = frozenset({
    'oak_leaves', 'spruce_leaves', 'birch_leaves', 'jungle_leaves', 'acacia_leaves',
    'dark_oak_leaves', 'mangrove_leaves', 'cherry_leaves', 'azalea_leaves',
    'flowering_azalea_leaves', 'oak_log', 'spruce_log', 'birch_log', 'jungle_log',
    'acacia_log', 'dark_oak_log', 'mangrove_log', 'cherry_log', 'bamboo',
    'sugar_cane', 'brown_mushroom_block', 'red_mushroom_block', 'mushroom_stem',
})

# A cave/spawn mismatch: the scanned surface is this far above the Bot's feet,
# so the Bot is not standing on it.
UNDERGROUND_GAP = 4


def _short(name: str) -> str:
    return str(name or '').split(':')[-1]


def _mode(values):
    """Most common value, ties broken by the lower height (a floor, not a roof)."""
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return min(counts, key=lambda value: (-counts[value], value))


def footprint_columns(centre, footprint: int):
    """The square of columns a plan needs, centred on ``centre``."""
    half = max(0, footprint // 2)
    return [(centre[0] + dx, centre[1] + dz)
            for dx in range(-half, half + 1) for dz in range(-half, half + 1)]


def evaluate(heights, names, canopies, centre, footprint: int, clearance: int = 3):
    """Price the edits that make ``centre`` buildable, or say why it cannot be.

    Returns a dict with ``ok``, ``level`` (the shared ground height the floor is
    anchored to), ``digs`` / ``fills`` / ``cuts`` (absolute coordinates) and
    ``reason`` when refused. The cost is ``len(digs) + len(fills) + len(cuts)``
    but the caller applies its own budget; this function never decides how many
    edits are acceptable.
    """
    columns = footprint_columns(centre, footprint)
    if any(column not in heights for column in columns):
        return {'ok': False, 'reason': 'footprint_not_loaded'}
    surfaces = [_short(names.get(column)) for column in columns]
    if any(block in LIQUID for block in surfaces):
        return {'ok': False, 'reason': 'liquid'}
    # A column whose top is a decoration reports the level underneath it; the
    # decoration itself is free to clear.
    raw = [heights[column] for column in columns]
    level = _mode(raw)
    digs, fills, cuts = [], [], []
    for column, height in zip(columns, raw):
        x, z = column
        if height > level:
            for y in range(level + 1, height + 1):
                digs.append((x, y, z))
        elif height < level:
            for y in range(height + 1, level + 1):
                fills.append((x, y, z))
        canopy = canopies.get(column, -32768)
        # Only canopy that actually intrudes into the air cells the plan needs
        # has to be cut. A tree ten blocks overhead does not obstruct a
        # three-block-tall build, and counting it would make every forest column
        # look unaffordable.
        if level + 1 <= canopy <= level + clearance:
            for y in range(level + 1, canopy + 1):
                cuts.append((x, y, z))
    for column, block in zip(columns, surfaces):
        if block in CANOPY:
            # A trunk/bush whose top *is* the reported surface has no ground
            # under it in the scan, so treat its column as needing a cut too.
            x, z = column
            cuts.append((x, level + 1, z))
    return {'ok': True, 'level': level, 'digs': digs, 'fills': fills, 'cuts': cuts,
            'edits': len(digs) + len(fills) + len(cuts), 'columns': len(columns),
            'spread': max(raw) - min(raw), 'decor': sorted({block for block in surfaces
                                                            if block in DECOR})}


def _band_priority(distance: int, near: int, far: int):
    """Prefer the near band, then the far band, then anything else."""
    if near <= distance <= far:
        return (0, abs(distance - (near + far) // 2), distance)
    if distance < near:
        return (1, near - distance, distance)
    return (2, distance - far, distance)


def plan_site(heights, names, canopies, footprint: int, origin, *,
              near: int = 8, far: int = 16, max_edit_budget: int = 12,
              clearance: int = 3, fallback: int = 32, limit: int = 6,
              foot_y=None, max_walk: int | None = None):
    """Pick the cheapest buildable square within ``near..far``, then ``fallback``.

    ``origin`` is ``(x, z)`` of the Bot; ``foot_y`` is its feet height when the
    caller knows it. When the Bot is clearly underground the answer is
    ``surface_exit`` — the caller must walk out before any levelling matters.

    ``max_walk`` bounds the straight-line distance a site may be from the Bot.
    A build round starts at night on a survival world, so a "good site" 60
    blocks away is not a site: the walk alone crosses spawns, and round 1 died
    twice on that walk. With a bound, the scan reports ``no_site_within_walk``
    and the caller can wait for daylight instead of starting a doomed trek.
    """
    origin_x, origin_z = int(origin[0]), int(origin[1])
    if not heights:
        return {'ok': False, 'mode': 'no_data', 'reason': 'no_columns_scanned'}
    if foot_y is not None:
        nearest_surface = min(abs(heights[column] - (int(foot_y) - 1)) for column in heights)
        if nearest_surface >= UNDERGROUND_GAP:
            return {'ok': False, 'mode': 'surface_exit',
                    'reason': f'bot_y={int(foot_y)} 与扫描地表相差 {nearest_surface} 格，先出洞',
                    'gap': nearest_surface}

    ranked = []
    beyond_walk = 0
    for (x, z) in heights:
        distance = max(abs(x - origin_x), abs(z - origin_z))
        if distance > fallback:
            continue
        if max_walk is not None and distance > max_walk:
            beyond_walk += 1
            continue
        priced = evaluate(heights, names, canopies, (x, z), footprint, clearance)
        if not priced.get('ok') or priced['edits'] > max_edit_budget:
            continue
        ranked.append({
            'x': x, 'z': z, 'level': priced['level'], 'edits': priced['edits'],
            'digs': priced['digs'], 'fills': priced['fills'], 'cuts': priced['cuts'],
            'spread': priced['spread'], 'distance': distance, 'decor': priced['decor'],
            'ground_block': _short(names.get((x, z))),
        })
    if not ranked:
        if beyond_walk and max_walk is not None:
            return {'ok': False, 'mode': 'no_site_within_walk',
                    'reason': f'{max_walk} 格内没有整平代价 ≤ {max_edit_budget} 的场地'
                              f'（{beyond_walk} 个候选在步行上限之外）',
                    'beyond_walk': beyond_walk, 'max_walk': max_walk}
        return {'ok': False, 'mode': 'no_site',
                'reason': f'半径 {fallback} 格内没有整平代价 ≤ {max_edit_budget} 的场地'}
    ranked.sort(key=lambda row: (_band_priority(row['distance'], near, far)[0],
                                 row['edits'],
                                 _band_priority(row['distance'], near, far)[1]))
    best = ranked[0]
    return {'ok': True, 'mode': 'levelled' if best['edits'] else 'natural',
            'site': best, 'candidates': ranked[:limit],
            'budget': max_edit_budget, 'footprint': footprint,
            'max_walk': max_walk}


def strict_sites(heights, names, canopies, footprint: int, origin, *, max_distance: int = 48,
                 limit: int = 12):
    """The pre-levelling rule, kept only to reproduce the old failure in tests.

    Requires a naturally level footprint (``spread == 0``), no canopy at or
    above the ground and no water — the rule that reported "no site" on the
    canopy spawn and made the snow plateau report its nearest site ~270 blocks
    away. Returns the sites it accepts, so a fixture can assert the list is
    empty while :func:`plan_site` succeeds.
    """
    half = max(0, footprint // 2)
    found = []
    for (x, z), height in heights.items():
        columns = [(x + dx, z + dz) for dx in range(-half, half + 1)
                   for dz in range(-half, half + 1)]
        values = [heights.get(column) for column in columns]
        if any(value is None for value in values):
            continue
        if max(values) - min(values) != 0:
            continue
        if any(canopies.get(column, -32768) >= height for column in columns):
            continue
        if any(_short(names.get(column)) in LIQUID or _short(names.get(column)) in DECOR
               for column in columns):
            continue
        distance = abs(x - origin[0]) + abs(z - origin[1])
        if distance > max_distance:
            continue
        found.append({'x': x, 'z': z, 'level': height, 'distance': distance})
    found.sort(key=lambda row: row['distance'])
    return found[:limit]
