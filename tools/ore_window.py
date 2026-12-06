#!/usr/bin/env python3
"""Offline "ore visibility window" audit for a recorded descent.

Why this exists
---------------
The forest baseline (round 107) spent 290.66 s of a 501.44 s round on two
`mine_descent` dispatches and never saw a single iron ore, even though the
offline replay found ore 2-3 blocks outside the stair wall. That is a *search
strategy* result, not a speed result: a single 1-wide shaft samples a very thin
slab of the world.

This tool answers the question with numbers instead of intuition:

* for every tread of a recorded shaft, how many iron blocks are inside the
  action's own visibility rule (<= 4.25 blocks from the eye, clear line of
  sight)?
* what does the cumulative curve look like as a function of depth?
* if the same 64-step budget were spent on a chain of *offset* shafts instead of
  one, how much more ore would be covered?

It only reads saves and logs; it never launches a client and never writes to a
save.

Finding the shaft without the driver log
----------------------------------------
Round 72's driver log lived in /tmp and is gone. Player-dug cells are `air`
while natural cavities are `cave_air`, so the treads can be recovered from the
save alone: a tread is a cell that is air, has air above it (head room), and
solid ground below. Chaining those into a descending sequence recovers the
shaft.

Usage::

    python3 tools/ore_window.py sha --world "Bench forest-v0 forest" --json
    python3 tools/ore_window.py curve --world "New World (81)" --json
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import region_blocks as rb  # noqa: E402

MOD_ROOT = ROOT
SAVES_ROOTS = (MOD_ROOT / 'run' / 'saves', MOD_ROOT / 'run-main' / 'saves')

AIR_NAMES = {'minecraft:air', 'minecraft:cave_air'}
IRON = ('minecraft:iron_ore', 'minecraft:deepslate_iron_ore')
# The action's own reach: `visibleNearbyMineral` accepts a face within 4.25
# blocks of the eye with a clear sight line.
SIGHT_RANGE = 4.25
EYE_HEIGHT = 1.62


# --------------------------------------------------------------------------
# Save loading
# --------------------------------------------------------------------------
def save_path(world: str) -> Path:
    """The copy of a save that actually has terrain.

    The benchmark copies a world into both `run/saves` and `run-main/saves`, but
    only the client's tree (`run-main` by default) accumulates region data; the
    other copy can hold `level.dat` with an empty `region/`. Picking it by
    `level.dat` alone therefore reads zero blocks and silently reports "no ore",
    so the region directory is part of the test.
    """
    candidates = []
    for root in SAVES_ROOTS:
        candidate = root / world
        if (candidate / 'level.dat').is_file():
            regions = list((candidate / 'region').glob('*.mca')) if (candidate / 'region').is_dir() else []
            candidates.append((len(regions), candidate))
    usable = [candidate for count, candidate in candidates if count]
    if usable:
        return max(usable, key=lambda p: len(list((p / 'region').glob('*.mca'))))
    if candidates:
        return candidates[0][1]
    raise SystemExit(f'找不到存档 {world!r}（查过 {[str(r) for r in SAVES_ROOTS]}）')


def load_blocks(world: str, box=None) -> tuple[dict, set]:
    """Solid blocks plus the *player-dug* air cells of the world's chunks.

    Two separate structures, because the distinction is the whole point: the
    generator writes `cave_air` for natural cavities and `air` for anything a
    player (or the Bot) carved. Returning only solids made "is this cell a
    shaft tread" unanswerable, which is why the first version of this tool found
    zero shafts in a save that demonstrably contains one.

    ``box`` is ``((x0, y0, z0), (x1, y1, z1))`` inclusive.
    """
    save = save_path(world)
    blocks: dict[tuple[int, int, int], str] = {}
    dug: set[tuple[int, int, int]] = set()
    for reg in sorted((save / 'region').glob('*.mca')):
        parts = reg.stem.split('.')
        rx, rz = int(parts[1]), int(parts[2])
        rx0, rz0 = rx * 32, rz * 32
        if box is not None:
            (x0, y0, z0), (x1, y1, z1) = box
            if (rx0 + 31) * 16 < x0 or rx0 * 16 > x1:
                continue
            if (rz0 + 31) * 16 < z0 or rz0 * 16 > z1:
                continue
        header = reg.read_bytes()[:4096]
        for index in range(1024):
            entry = struct.unpack('>I', header[4 * index:4 * index + 4])[0]
            if entry == 0:
                continue
            cx, cz = rx0 + index % 32, rz0 + index // 32
            bx0, bz0 = cx * 16, cz * 16
            if box is not None:
                (x0, y0, z0), (x1, y1, z1) = box
                if bx0 + 15 < x0 or bx0 > x1 or bz0 + 15 < z0 or bz0 > z1:
                    continue
            data = rb.chunk_payload(str(reg), cx, cz)
            if not data:
                continue
            try:
                chunk = rb.read_root(rb.Reader(data))
            except Exception:
                continue
            for sy, palette, longs in rb.section_blocks(chunk):
                if sy is None:
                    continue
                y0 = sy * 16
                if box is not None:
                    (x0, y0b, z0), (x1, y1b, z1) = box
                    if y0 + 15 < y0b or y0 > y1b:
                        continue
                names = [p.get('Name', '') for p in palette]
                if not longs:
                    name = names[0] if names else 'minecraft:air'
                    if name == 'minecraft:cave_air':
                        continue
                    if name == 'minecraft:air':
                        for ly in range(16):
                            for lz in range(16):
                                for lx in range(16):
                                    dug.add((bx0 + lx, y0 + ly, bz0 + lz))
                        continue
                    for ly in range(16):
                        for lz in range(16):
                            for lx in range(16):
                                blocks[(bx0 + lx, y0 + ly, bz0 + lz)] = name
                    continue
                bits = rb.bits_for(len(palette))
                values = rb.unpack(longs, bits, 4096)
                for idx, value in enumerate(values):
                    name = names[value] if value < len(names) else '?'
                    if name == 'minecraft:cave_air':
                        continue
                    cell = (bx0 + idx % 16, y0 + idx // 256, bz0 + (idx // 16) % 16)
                    if name == 'minecraft:air':
                        dug.add(cell)
                    else:
                        blocks[cell] = name
    return blocks, dug


# --------------------------------------------------------------------------
# Shaft recovery from blocks alone
# --------------------------------------------------------------------------
def find_shafts(blocks: dict, dug: set, min_length: int = 12) -> list[list[tuple[int, int, int]]]:
    """Descending chains of player-dug treads.

    A tread is a player-dug cell (`dug`, i.e. `air` and not `cave_air`) with its
    head cell also player-dug and a solid block below. Chains grow by one of
    four horizontal neighbours that is one block *lower*, which is exactly the
    shape `excavateStep` cuts.
    """
    treads = set()
    for cell in dug:
        x, y, z = cell
        if (x, y - 1, z) not in blocks:      # floor must be solid
            continue
        if (x, y, z) not in dug:             # the cell itself is open by definition
            continue
        head = (x, y + 1, z)
        if head in blocks:                   # head room must be open
            continue
        treads.add((x, y, z))
    visited: set = set()
    chains = []
    for start in sorted(treads, key=lambda p: (-p[1], p[0], p[2])):
        if start in visited:
            continue
        chain = [start]
        visited.add(start)
        current = start
        while True:
            options = []
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nxt = (current[0] + dx, current[1] - 1, current[2] + dz)
                if nxt in treads and nxt not in visited:
                    options.append(nxt)
            if not options:
                break
            # Prefer the neighbour that continues the previous heading.
            if len(chain) >= 2:
                prev = chain[-2]
                hx, hz = current[0] - prev[0], current[2] - prev[2]
                options.sort(key=lambda n: ((n[0] - current[0]) != hx) + ((n[2] - current[2]) != hz))
            current = options[0]
            visited.add(current)
            chain.append(current)
        if len(chain) >= min_length:
            chains.append(chain)
    chains.sort(key=len, reverse=True)
    return chains


# --------------------------------------------------------------------------
# Visibility
# --------------------------------------------------------------------------
def blocked(blocks: dict, cell) -> bool:
    return blocks.get(cell) is not None


def clear_line(blocks: dict, eye, target) -> bool:
    """DDA through the block grid; a solid cell strictly between blocks."""
    ex, ey, ez = eye
    tx, ty, tz = target
    dx, dy, dz = tx - ex, ty - ey, tz - ez
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    if distance == 0:
        return True
    steps = int(distance * 12) + 1
    target_cell = (math.floor(tx), math.floor(ty), math.floor(tz))
    last = None
    for i in range(1, steps):
        t = i / steps
        cell = (math.floor(ex + dx * t), math.floor(ey + dy * t), math.floor(ez + dz * t))
        if cell == target_cell:
            return True
        if cell != last and blocked(blocks, cell):
            return False
        last = cell
    return True


def visible_iron(blocks: dict, iron: set, eye) -> list:
    found = []
    for cell in iron:
        centre = (cell[0] + .5, cell[1] + .5, cell[2] + .5)
        distance = math.dist(centre, eye)
        if distance > SIGHT_RANGE:
            continue
        if clear_line(blocks, eye, centre):
            found.append((cell, round(distance, 2)))
    return sorted(found, key=lambda item: item[1])


def curve(blocks: dict, chain: list, iron: set) -> list:
    rows = []
    seen = set()
    for depth_index, tread in enumerate(chain):
        eye = (tread[0] + .5, tread[1] + EYE_HEIGHT, tread[2] + .5)
        visible = visible_iron(blocks, iron, eye)
        for cell, _ in visible:
            seen.add(cell)
        rows.append({
            'step': depth_index,
            'tread': list(tread),
            'depth': chain[0][1] - tread[1],
            'visible_here': [list(cell) + [dist] for cell, dist in visible],
            'visible_count': len(visible),
            'cumulative': len(seen),
        })
    return rows


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('command', choices=('curve', 'shafts', 'offsets'))
    cli.add_argument('--world', required=True)
    cli.add_argument('--json', action='store_true')
    cli.add_argument('--min-length', type=int, default=12)
    cli.add_argument('--offsets', default='0,8,16',
                     help='horizontal offsets to test, in blocks')
    cli.add_argument('--depth', type=int, default=64)
    cli.add_argument('--center', help='x,z centre of the region to load (default: whole save)')
    cli.add_argument('--radius', type=int, default=48,
                     help='half-width of the box around --center')
    cli.add_argument('--shaft', help='recover the shaft from terrain around x,y,z')
    args = cli.parse_args()

    box = None
    if args.center:
        cx, cz = (int(v) for v in args.center.split(','))
        r = args.radius
        box = ((cx - r, -64, cz - r), (cx + r, 320, cz + r))

    if args.command in ('curve', 'shafts'):
        # Load a window big enough for any shaft in these saves.
        blocks, dug = load_blocks(args.world, box)
        iron = {p for p, name in blocks.items() if name in IRON}
        chains = find_shafts(blocks, dug, args.min_length)
        if args.command == 'shafts':
            payload = [{'length': len(c), 'top': list(c[0]), 'bottom': list(c[-1])}
                       for c in chains[:8]]
            print(json.dumps(payload, ensure_ascii=False, indent=1) if args.json else payload)
            return 0
        if not chains:
            raise SystemExit('没有找回任何竖井（min-length 太大了？）')
        rows = curve(blocks, chains[0], iron)
        result = {'world': args.world, 'iron_total': len(iron),
                  'shaft_length': len(chains[0]), 'top': list(chains[0][0]),
                  'bottom': list(chains[0][-1]), 'curve': rows,
                  'steps_with_visible_iron': sum(1 for r in rows if r['visible_count']),
                  'cumulative_at_bottom': rows[-1]['cumulative']}
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=1))
        else:
            print(f"{args.world}: shaft {len(chains[0])} steps "
                  f"{chains[0][0]} -> {chains[0][-1]}")
            for r in rows:
                if r['visible_count'] or r['step'] % 8 == 0:
                    print(f"  step {r['step']:3d} y={r['tread'][1]:4d} "
                          f"visible={r['visible_count']:2d} cum={r['cumulative']:3d}")
            print(f"steps with visible iron: {result['steps_with_visible_iron']}/{len(rows)}")
            print(f"cumulative at bottom: {result['cumulative_at_bottom']}")
        return 0

    # offsets: how much ore would N parallel shafts cover versus one?
    blocks, dug = load_blocks(args.world, box)
    iron = {p for p, name in blocks.items() if name in IRON}
    chains = find_shafts(blocks, dug, args.min_length)
    if not chains:
        raise SystemExit('没有找回任何竖井')
    main_chain = chains[0]
    coverage = {}
    for offset in (int(v) for v in args.offsets.split(',')):
        seen = set()
        for tread in main_chain:
            probe = (tread[0] + offset, tread[1], tread[2])
            eye = (probe[0] + .5, probe[1] + EYE_HEIGHT, probe[2] + .5)
            for cell, _ in visible_iron(blocks, iron, eye):
                seen.add(cell)
        coverage[offset] = len(seen)
    payload = {'world': args.world, 'shaft_length': len(main_chain),
               'offset_coverage': coverage}
    print(json.dumps(payload, ensure_ascii=False, indent=1) if args.json else payload)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
