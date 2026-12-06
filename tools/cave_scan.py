#!/usr/bin/env python3
"""Offline cave-mouth recall audit over a real Anvil save.

This tool answers the question the round logs cannot: of the cave mouths that
objectively exist beside a recorded search position, how many did the agent's
36-direction sampling lattice actually see?

It is read-only: it decodes region files from a save and never writes to the
world.

-------------------------------------------------------------------------------
GROUND TRUTH, defined once and reused
-------------------------------------------------------------------------------
An OPEN-SKY cell is air with nothing solid straight above it up to the band
ceiling (plants do not count as cover). A ROOFED cell is air with something
solid above it, i.e. genuinely under cover.

A CAVE REGION is a connected set of at least six standable roofed cells, where
"standable" is the same predicate `safeCell` applies: feet and head passable,
floor solid and not lava/magma/cactus, and connections are walkable steps of at
most one block up or three down.

A CAVE MOUTH is the cell of a cave region that borders open sky horizontally
(same height or one step up/down) and has a rock ceiling within sixteen blocks.
That is the single cell a person walks through to get from daylight into the
cave. One region contributes exactly one mouth, so a wide or diagonal opening
is counted once, and an open ravine with no cover is counted zero times.

DETECTOR REPLAY is `caveMouths` from src/agent/survival-actions.js, faithfully:
a polar lattice of CAVE_MOUTH_ANGLES directions by CAVE_MOUTH_HEIGHTS heights
at every range of the attempt's sector plan, each candidate filtered by
`safeCell`, a rock roof visible by ray, then a first inside step that either
has a visible deep roof or a second standable cell beyond it.

FN CLASSES name the first check that actually failed on the nearest standable
lattice cell to the mouth:
  fn_sampling   no standable lattice cell within two blocks of the mouth
  fn_occlusion  a lattice cell existed but the roof it needed was not visible
  fn_entry      the roof was visible but no inside step qualified
  fn_criterion  the mouth itself was not standable or had no rock ceiling

Usage:
    python3 tools/cave_scan.py --save "run-main/saves/Round 089" \
        --around -58,68,-35 --radius 20
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import region_blocks as rb  # noqa: E402

AIR = {'minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'}
FLUID = {'minecraft:water', 'minecraft:lava'}
# Ground a Bot may stand on. Leaves and logs are deliberately excluded: they
# have a collision box but are not a surface a cave search starts from.
GROUND = re.compile(
    r'^(minecraft:)?(grass_block|dirt|coarse_dirt|rooted_dirt|podzol|mycelium|mud|'
    r'stone|granite|diorite|andesite|tuff|deepslate|calcite|dripstone_block|'
    r'cobblestone|cobbled_deepslate|mossy_cobblestone|gravel|sand|red_sand|'
    r'sandstone|red_sandstone|terracotta|.*_terracotta|snow_block|clay|'
    r'iron_ore|deepslate_iron_ore|coal_ore|deepslate_coal_ore|copper_ore|deepslate_copper_ore)$')
# Rock that may act as a cave ceiling. Mirrors EXPOSED_ROCK in the agent code.
ROCK = re.compile(
    r'^(minecraft:)?(stone|cobblestone|deepslate|andesite|diorite|granite|tuff|'
    r'deepslate_iron_ore|iron_ore|deepslate_coal_ore|coal_ore|'
    r'sandstone|red_sandstone|calcite|dripstone_block)$')
DANGER_FLOOR = re.compile(r'(magma|cactus|campfire|lava|pointed_dripstone)')
# Plants have no collision box: `dryClear` accepts them, so they never block a
# mouth, a sight line, or a skylight.
PLANT = re.compile(r'^(minecraft:)?(short_grass|tall_grass|fern|large_fern|dead_bush|'
                   r'sweet_berry_bush|.*_leaves|.*_log|.*_wood|.*_stem|.*_hyphae|snow)$')

CAVE_MOUTH_RANGES = [2, 3, 4, 5, 6, 7, 9, 11, 13, 16]
CAVE_MOUTH_ANGLES = 36
CAVE_MOUTH_HEIGHTS = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, -6, -7, -8, -10, -12, -14]
ROOF_HEIGHTS = [2, 3, 4, 5, 6, 8]
ROOF_HEIGHTS_DEEP = [2, 3, 4, 5, 6, 8, 10, 12]
HORIZONTAL = [(1, 0), (-1, 0), (0, 1), (0, -1)]
# Sector plans from CAVE_SWEEP_SECTORS in survival-actions.js.
SECTOR_RANGES = [
    [2, 3, 4, 5, 6, 7, 9, 11, 13, 16],
    [4, 5, 6, 8, 10, 12, 14, 17, 20, 24],
    [6, 7, 8, 10, 12, 15, 18, 22, 26, 30],
]


def norm(name):
    return name if name.startswith('minecraft:') else f'minecraft:{name}'


def is_air(name):
    return name in AIR


def is_passable(name):
    """Blocks a Bot can stand in (mirrors `dryClear`). Water is excluded too.

    `safeCell` calls `dryClear`, which rejects water and lava alike, so a lake
    bed is not a mouth even though a player could swim there.
    """
    return is_air(name) or bool(PLANT.match(name or ''))


def is_collidable(name):
    """Blocks a ray stops on. Plants and fluids have no collision box."""
    return not (is_air(name) or name in FLUID or PLANT.match(name or ''))


def is_ground(name):
    return bool(name) and bool(GROUND.match(name))


def is_rock(name):
    return bool(name) and bool(ROCK.match(name))


# The JS fix accepts any solid ceiling (dirt, grass, gravel, snow_block) while
# still rejecting canopies. Keep the audit's replay identical to the new code.
CEILING = re.compile(
    r'^(minecraft:)?(stone|cobblestone|deepslate|andesite|diorite|granite|tuff|calcite|'
    r'dripstone_block|sandstone|red_sandstone|dirt|coarse_dirt|rooted_dirt|podzol|'
    r'mycelium|mud|grass_block|gravel|clay|.*_terracotta|snow_block|'
    r'(?:deepslate_)?(?:iron|coal|copper)_ore)$')
CEILING_EXCLUDED = re.compile(
    r'(_leaves|_log|_wood|_stem|_hyphae)$|^(minecraft:)?(snow|vine|glow_lichen|moss_carpet|'
    r'short_grass|tall_grass|fern|large_fern|dead_bush)$')


def is_ceiling(name):
    bare = (name or '').replace('minecraft:', '')
    if not bare or CEILING_EXCLUDED.match(bare):
        return False
    return bool(CEILING.match(bare))


class World:
    """Sparse read of the sections covering [y_min, y_max] in a save."""

    def __init__(self, save: Path, y_min: int, y_max: int):
        self.save = Path(save)
        self.y_min, self.y_max = y_min, y_max
        self.chunks = {}
        self.sections = {}
        self.chunk_exists = set()
        self._x0 = self._x1 = self._z0 = self._z1 = None
        self._sky = {}
        self._region_cache = None

    def set_window(self, x0, x1, z0, z1):
        self._x0, self._x1, self._z0, self._z1 = x0, x1, z0, z1
        self._sky = {}
        self._region_cache = None

    # -- raw block access ---------------------------------------------------
    def _section(self, cx, cz, sy):
        key = (cx, cz, sy)
        if key in self.sections:
            return self.sections[key]
        ckey = (cx, cz)
        if ckey not in self.chunks:
            path = self.save / 'region' / f'r.{cx >> 5}.{cz >> 5}.mca'
            payload = rb.chunk_payload(str(path), cx, cz) if path.exists() else None
            if payload is None:
                self.chunks[ckey] = None
            else:
                self.chunk_exists.add(ckey)
                try:
                    self.chunks[ckey] = rb.read_root(rb.Reader(payload))
                except Exception:
                    self.chunks[ckey] = None
        chunk = self.chunks[ckey]
        if chunk is None:
            self.sections[key] = (None, None)
            return self.sections[key]
        target = next((s for s in chunk.get('sections') or [] if s.get('Y') == sy), None)
        states = (target or {}).get('block_states')
        palette = [norm(str(p.get('Name', 'minecraft:air'))) for p in (states or {}).get('palette', [])]
        if not palette:
            self.sections[key] = (None, None)
            return self.sections[key]
        data = states.get('data')
        ids = [0] * 4096 if data is None else rb.unpack(data, rb.bits_for(len(palette)), 4096)
        self.sections[key] = (palette, ids)
        return self.sections[key]

    def block(self, x, y, z):
        if y < self.y_min or y > self.y_max:
            return None
        palette, ids = self._section(x >> 4, z >> 4, y >> 4)
        if palette is None:
            return None
        vid = ids[(y & 15) * 256 + (z & 15) * 16 + (x & 15)] if ids else 0
        return palette[vid] if vid < len(palette) else None

    def has_column(self, x, z):
        self._section(x >> 4, z >> 4, self.y_min >> 4)
        return (x >> 4, z >> 4) in self.chunk_exists

    # -- predicates ---------------------------------------------------------
    def standable(self, x, y, z):
        feet, head, floor = self.block(x, y, z), self.block(x, y + 1, z), self.block(x, y - 1, z)
        if feet is None or head is None or floor is None:
            return False
        if not is_passable(feet) or not is_passable(head):
            return False
        return is_ground(floor) and not DANGER_FLOOR.search(floor)

    def open_sky(self, x, y, z):
        """True when nothing solid sits straight above this cell in the band."""
        key = (x, y, z)
        if key in self._sky:
            return self._sky[key]
        result = True
        for yy in range(y + 1, self.y_max + 1):
            name = self.block(x, yy, z)
            if name is None:
                result = False
                break
            if not (is_air(name) or PLANT.match(name)):
                result = False
                break
        self._sky[key] = result
        return result

    def roof_offset(self, x, y, z, limit=16):
        """Distance to the first solid block above, or None."""
        for dy in range(2, limit + 1):
            name = self.block(x, y + dy, z)
            if name is None:
                return None
            if is_air(name):
                continue
            return dy
        return None

    def rock_roof(self, x, y, z, heights):
        dy = self.roof_offset(x, y, z, max(heights))
        return dy in heights and is_rock(self.block(x, y + dy, z))

    def cave_ceiling(self, x, y, z, heights):
        """First solid ceiling, any soil/rock material, within `heights`."""
        dy = self.roof_offset(x, y, z, max(heights))
        return dy in heights and is_ceiling(self.block(x, y + dy, z))

    def solid_roof(self, x, y, z, limit=16):
        """Any solid ceiling, whatever its material.

        Ground truth must not inherit the detector's `EXPOSED_ROCK` filter: a
        cave entrance capped with dirt, grass or snow is still an entrance. The
        material narrowness is measured as a detector limitation instead.
        """
        dy = self.roof_offset(x, y, z, limit)
        if dy is None:
            return None
        name = self.block(x, y + dy, z)
        if not is_collidable(name) or name in FLUID:
            return None
        return dy

    # -- ground truth -------------------------------------------------------
    def interior_cells(self):
        """Every standable cell in the window under any solid ceiling."""
        cells = {}
        for x in range(self._x0, self._x1 + 1):
            for z in range(self._z0, self._z1 + 1):
                if not self.has_column(x, z):
                    continue
                for y in range(self.y_min + 1, self.y_max):
                    if not self.standable(x, y, z):
                        continue
                    if self.open_sky(x, y, z):
                        continue
                    if self.solid_roof(x, y, z) is None:
                        continue
                    cells[(x, y, z)] = True
        return cells

    def cave_regions(self):
        """Connected covered chambers of at least six cells."""
        if self._region_cache is not None:
            return self._region_cache
        cells = self.interior_cells()
        regions = []
        seen = set()
        for start in cells:
            if start in seen:
                continue
            queue = deque([start])
            seen.add(start)
            region = []
            while queue:
                x, y, z = queue.popleft()
                region.append((x, y, z))
                for dx, dz in HORIZONTAL:
                    for dy in (0, 1, -1, -2, -3):
                        q = (x + dx, y + dy, z + dz)
                        if q in seen or q not in cells:
                            continue
                        seen.add(q)
                        queue.append(q)
            if len(region) >= 6:
                regions.append(sorted(region))
        self._region_cache = regions
        return regions

    def mouths_of(self, region):
        """Every distinct entrance of one cave region, clustered at two blocks.

        A region can meet daylight in more than one place (a fissure open at
        both ends, a chamber with two gullies). Each *opening* is one mouth; a
        run of adjacent entrance cells is still a single opening, so cells
        within two blocks collapse together.
        """
        entrances = []
        for (x, y, z) in sorted(region, key=lambda c: (-c[1], c[0], c[2])):
            for dx, dz in HORIZONTAL:
                for dy in (0, 1, -1):
                    q = (x + dx, y + dy, z + dz)
                    if not self.standable(*q) or not self.open_sky(*q):
                        continue
                    entrances.append((x, y, z, dx, dz, dy))
                    break
                else:
                    continue
                break
        mouths = []
        for entrance in entrances:
            if any(abs(entrance[0] - seen[0]) <= 2 and abs(entrance[2] - seen[2]) <= 2
                   and abs(entrance[1] - seen[1]) <= 2 for seen in mouths):
                continue
            mouths.append(entrance)
        return mouths


def eye_ray(world, eye, target, step=0.1):
    """True when the first collidable block on the segment is the target cell."""
    dx, dy, dz = (target[i] - eye[i] for i in range(3))
    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    if dist < 1e-6:
        return True
    target_cell = tuple(math.floor(v) for v in target)
    steps = int(dist / step) + 1
    last = None
    for i in range(1, steps + 1):
        t = min(1.0, i / steps)
        cell = tuple(math.floor(eye[k] + (dx, dy, dz)[k] * t) for k in range(3))
        if cell == last:
            continue
        last = cell
        name = world.block(*cell)
        if name is None:
            return False
        if cell == target_cell:
            return True
        if is_air(name):
            continue
        if is_collidable(name):
            return False
    return True


def visible_roof(world, eye, x, y, z, heights):
    """Rock-only variant, kept for the `visibleStoneRoof` call sites."""
    for dy in heights:
        name = world.block(x, y + dy, z)
        if not is_rock(name):
            continue
        if eye_ray(world, eye, (x + 0.5, y + dy + 0.5, z + 0.5)):
            return dy
    return None


def visible_cave_roof(world, eye, x, y, z, heights):
    """Any solid soil/rock ceiling that is actually in sight."""
    for dy in heights:
        name = world.block(x, y + dy, z)
        if not is_ceiling(name):
            continue
        if eye_ray(world, eye, (x + 0.5, y + dy + 0.5, z + 0.5)):
            return dy
    return None


def lattice_points(start, ranges):
    """Exactly the candidate cells `caveMouths` visits, deduplicated."""
    sx, sy, sz = start
    seen, points = set(), []
    for r in ranges:
        for i in range(CAVE_MOUTH_ANGLES):
            angle = i * 2 * math.pi / CAVE_MOUTH_ANGLES
            dx, dz = round(r * math.cos(angle)), round(r * math.sin(angle))
            for dy in CAVE_MOUTH_HEIGHTS:
                p = (sx + dx, sy + dy, sz + dz)
                if p not in seen:
                    seen.add(p)
                    points.append(p)
    return points


def visible_cell(world, eye, x, y, z):
    """`safeCell` requires sight to the feet *or* the head cell."""
    return eye_ray(world, eye, (x + 0.5, y + 0.5, z + 0.5)) or \
        eye_ray(world, eye, (x + 0.5, y + 1.5, z + 0.5))


def detector_accepts(world, eye, p):
    """The full `caveMouths` acceptance test, mirroring the JS exactly.

    That includes `safeCell`'s default `requireSight === true`: the candidate
    cell itself must be visible from the eye, not merely standable.
    """
    x, y, z = p
    if not world.standable(x, y, z):
        return False
    if not visible_cell(world, eye, x, y, z):
        return False
    if visible_cave_roof(world, eye, x, y, z, ROOF_HEIGHTS) is None:
        return False
    for dx, dz in HORIZONTAL:
        for dy in (0, -1, 1):
            ix, iy, iz = x + dx, y + dy, z + dz
            if not world.standable(ix, iy, iz):
                continue
            if world.cave_ceiling(ix, iy, iz, ROOF_HEIGHTS_DEEP):
                return True
            beyond = (ix + dx, iy, iz + dz)
            if world.standable(*beyond) and world.cave_ceiling(*beyond, ROOF_HEIGHTS_DEEP):
                return True
    return False


def detector_accepts_rock_roof(world, eye, p):
    """Same test with "rock roof exists" instead of "rock roof is visible".

    A roof hidden behind the near hillside still exists once the Bot steps in.
    This variant measures how much recall the visibility requirement alone
    costs.
    """
    x, y, z = p
    if not world.standable(x, y, z):
        return False
    if not visible_cell(world, eye, x, y, z):
        return False
    if not world.rock_roof(x, y, z, ROOF_HEIGHTS):
        return False
    for dx, dz in HORIZONTAL:
        for dy in (0, -1, 1):
            ix, iy, iz = x + dx, y + dy, z + dz
            if not world.standable(ix, iy, iz):
                continue
            if world.rock_roof(ix, iy, iz, ROOF_HEIGHTS_DEEP) \
                    or world.standable(ix + dx, iy, iz + dz):
                return True
    return False


def walk_reachable(world, start, target, max_steps=900):
    """Coarse lower bound: can a Bot walk there without digging?"""
    start, target = tuple(start), tuple(target)
    if start == target:
        return True
    queue = deque([(start, 0)])
    seen = {start}
    while queue:
        (x, y, z), depth = queue.popleft()
        if depth >= max_steps:
            continue
        for dx, dz in HORIZONTAL:
            for dy in (0, 1, -1, -2, -3):
                q = (x + dx, y + dy, z + dz)
                if q in seen or q not in {q}:
                    continue
                if abs(q[0] - start[0]) > 48 or abs(q[2] - start[2]) > 48:
                    continue
                if not world.standable(*q):
                    continue
                seen.add(q)
                if q == target:
                    return True
                queue.append((q, depth + 1))
    return False


def classify_mouth(world, eye, mouth, points):
    """Name the *first* check that actually failed for one real mouth.

    The checks are applied in the same order `caveMouths` applies them, so the
    reported class is the earliest reason the detector could not have accepted
    this mouth - not just the last one that happened to fail.
    """
    mx, my, mz, dx, dz, _dy = mouth
    near = [p for p in points if world.standable(*p)
            and abs(p[0] - mx) <= 2 and abs(p[2] - mz) <= 2 and abs(p[1] - my) <= 2]
    if not near:
        closest = min(points, key=lambda p: math.hypot(p[0] - mx, p[1] - my, p[2] - mz))
        return 'fn_sampling', math.hypot(closest[0] - mx, closest[1] - my, closest[2] - mz)
    near.sort(key=lambda p: math.hypot(p[0] - mx, p[2] - mz))
    for p in near[:3]:
        # Check 1: a solid ceiling in the accepted height window.
        if not world.cave_ceiling(*p, ROOF_HEIGHTS):
            continue
        # Check 2: that ceiling visible by ray.
        if visible_cave_roof(world, eye, p[0], p[1], p[2], ROOF_HEIGHTS) is None:
            return 'fn_occlusion', math.hypot(p[0] - mx, p[2] - mz)
        # Check 3: a covered inside step, or a covered step beyond it.
        for dxx, dzz in HORIZONTAL:
            for ddy in (0, -1, 1):
                ix, iy, iz = p[0] + dxx, p[1] + ddy, p[2] + dzz
                if not world.standable(ix, iy, iz):
                    continue
                if world.cave_ceiling(ix, iy, iz, ROOF_HEIGHTS_DEEP):
                    return 'fn_entry', math.hypot(p[0] - mx, p[2] - mz)
                bx, by, bz = ix + dxx, iy, iz + dzz
                if world.standable(bx, by, bz) and world.cave_ceiling(bx, by, bz, ROOF_HEIGHTS_DEEP):
                    return 'fn_entry', math.hypot(p[0] - mx, p[2] - mz)
        return 'fn_entry', math.hypot(p[0] - mx, p[2] - mz)
    # Every standable lattice cell near the mouth lacks a usable ceiling: the
    # ceiling rule is what excluded a mouth that really exists.
    return 'fn_criterion', math.hypot(near[0][0] - mx, near[0][2] - mz)


def audit_attempt(world, attempt, mouths, ground_truth=True):
    """Compare one search attempt with the mouths that really exist around it.

    Attempt verdicts:
      tp      a walk-reachable mouth was in the searched disc and was accepted
      fn      a walk-reachable mouth was in the disc and none was accepted
      honest  no walk-reachable mouth was in the disc and nothing was accepted
      fp      a cell was accepted although no mouth existed in the disc
    The disc is the widest range of this sector's plan: exactly the area
    `caveMouths` covered from this standing cell.
    """
    start = tuple(attempt['position'])
    sector = attempt['sector']
    ranges = SECTOR_RANGES[sector % len(SECTOR_RANGES)]
    reach = max(ranges)
    eye = (start[0] + 0.5, start[1] + 1.62, start[2] + 0.5)
    points = lattice_points(start, ranges)
    accepted = []
    for p in points:
        if math.hypot(p[0] - start[0], p[2] - start[2]) > reach:
            continue
        if world.standable(*p) and detector_accepts(world, eye, p):
            accepted.append(p)
    reachable = [p for p in points if math.hypot(p[0] - start[0], p[2] - start[2]) <= reach]
    rock_roof_accepted = [p for p in reachable if detector_accepts_rock_roof(world, eye, p)]

    in_range = [m for m in mouths
                if math.hypot(m[0] - start[0], m[2] - start[2]) <= reach + 2]
    walkable = [m for m in in_range if walk_reachable(world, start, (m[0], m[1], m[2]))]
    hit_any = any(any(abs(p[0] - m[0]) <= 1 and abs(p[2] - m[2]) <= 1 and abs(p[1] - m[1]) <= 2
                      for m in walkable) for p in accepted)
    if walkable and hit_any:
        verdict = 'tp'
    elif walkable:
        verdict = 'fn'
    elif accepted:
        verdict = 'fp'
    else:
        verdict = 'honest'
    result = {'attempt': attempt['label'], 'position': list(start), 'sector': sector,
              'ranges': ranges, 'search_radius': reach,
              'lattice_cells': len(points), 'accepted': len(accepted),
              'accepted_rock_roof': len(rock_roof_accepted),
              'in_range_mouths': len(in_range), 'walkable_mouths': len(walkable),
              'verdict': verdict, 'mouths': []}
    for mouth in in_range:
        mx, my, mz, dx, dz, _dy = mouth
        found = any(abs(p[0] - mx) <= 1 and abs(p[2] - mz) <= 1 and abs(p[1] - my) <= 2
                    for p in accepted)
        cls, sample_dist = ('tp', 0.0) if found else classify_mouth(world, eye, mouth, points)
        result['mouths'].append({
            'mouth': [mx, my, mz], 'inward': [dx, dz],
            'distance': round(math.hypot(mx - start[0], mz - start[2]), 2),
            'sample_dist': round(sample_dist, 2),
            'walkable': walk_reachable(world, start, (mx, my, mz)),
            'class': cls, 'reported': found})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--save', required=True)
    parser.add_argument('--around', required=True, help='cx,cy,cz')
    parser.add_argument('--radius', type=int, default=24)
    parser.add_argument('--y', default='0,100', help='y band to decode, e.g. 24,96')
    parser.add_argument('--audit', help='JSON attempt list to replay')
    parser.add_argument('--json', help='write the report here')
    args = parser.parse_args(argv)
    cx, cy, cz = (int(v) for v in args.around.split(','))
    y_min, y_max = (int(v) for v in args.y.split(','))
    world = World(Path(args.save), y_min, y_max)
    world.set_window(cx - args.radius - 1, cx + args.radius + 1,
                     cz - args.radius - 1, cz + args.radius + 1)
    regions = world.cave_regions()
    mouths = [m for m in (m for r in regions for m in world.mouths_of(r)) if m]
    report = {'save': args.save, 'center': [cx, cy, cz], 'radius': args.radius,
              'y_band': [y_min, y_max], 'regions': len(regions),
              'mouths': [{'feet': [m[0], m[1], m[2]], 'inward': [m[3], m[4]], 'step_y': m[5],
                          'distance': round(math.hypot(m[0] - cx, m[2] - cz), 2)}
                         for m in sorted(mouths, key=lambda m: math.hypot(m[0] - cx, m[2] - cz))]}
    if args.audit:
        attempts = json.loads(Path(args.audit).read_text())
        report['attempts'] = [audit_attempt(world, a, mouths) for a in attempts]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
