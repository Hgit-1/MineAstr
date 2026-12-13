#!/usr/bin/env python3
"""Route-level cave-mouth recall over every surface cell a recorded run walked.

The attempt audit (`cave_recall.py`) only asks about the eight cells where the
planner chose `cave_enter`. That under-counts: a run also passes mouths while
surveying, and those are chances a working detector would have taken. This
tool samples the whole route and reports, for every sampled standing cell that
has a walk-reachable mouth inside the search disc, whether the detector would
have accepted one.

Usage:
    python3 tools/cave_route_recall.py --round 089
    python3 tools/cave_route_recall.py --round 089 --stride 4 --radius 26
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cave_scan as cs  # noqa: E402
import cave_recall as cr  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--round', required=True)
    parser.add_argument('--stride', type=int, default=4, help='sample every Nth distinct cell')
    parser.add_argument('--radius', type=int, default=26)
    parser.add_argument('--y', default='24,96')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    rnd = args.round.zfill(3)
    pts = cr.trace_positions(rnd)
    if not pts:
        print(f'no trace for round {rnd}')
        return 2
    save = cr.MOD / 'run-main' / 'saves' / f'Round {rnd}'
    if not save.exists():
        print(f'no save for round {rnd}')
        return 2
    y_min, y_max = (int(v) for v in args.y.split(','))
    world = cs.World(save, y_min, y_max)

    # Collapse the 250 ms trace into distinct standing cells, in order.
    cells = []
    last = None
    for _t, point in pts:
        cell = tuple(math.floor(v) for v in point)
        if cell == last:
            continue
        last = cell
        cells.append(cell)
    sampled = cells[::max(1, args.stride)]

    rows = []
    for cell in sampled:
        if not world.has_column(cell[0], cell[2]):
            continue
        if not world.standable(*cell):
            # The Bot may be mid-air or on a plant; the nearest standable cell
            # in the column is what a search would actually run from.
            feet = next((y for y in range(cell[1] + 1, cell[1] - 4, -1)
                         if world.standable(cell[0], y, cell[2])), None)
            if feet is None:
                continue
            cell = (cell[0], feet, cell[2])
        world.set_window(cell[0] - args.radius - 1, cell[0] + args.radius + 1,
                         cell[2] - args.radius - 1, cell[2] + args.radius + 1)
        mouths = [m for m in (m for r in world.cave_regions() for m in world.mouths_of(r)) if m]
        in_range = [m for m in mouths
                    if math.hypot(m[0] - cell[0], m[2] - cell[2]) <= args.radius]
        if not in_range:
            continue
        walkable = [m for m in in_range if cs.walk_reachable(world, cell, (m[0], m[1], m[2]))]
        if not walkable:
            continue
        eye = (cell[0] + 0.5, cell[1] + 1.62, cell[2] + 0.5)
        hit = None
        rock_roof_hit = False
        for ranges in cs.SECTOR_RANGES:
            for p in cs.lattice_points(cell, ranges):
                if math.hypot(p[0] - cell[0], p[2] - cell[2]) > max(ranges):
                    continue
                if not world.standable(*p):
                    continue
                near_any = any(abs(p[0] - m[0]) <= 1 and abs(p[2] - m[2]) <= 1
                               and abs(p[1] - m[1]) <= 2 for m in walkable)
                if not near_any:
                    continue
                if cs.detector_accepts_rock_roof(world, eye, p):
                    rock_roof_hit = True
                if cs.detector_accepts(world, eye, p):
                    hit = (p, m)
                    break
            if hit:
                break
        rows.append({'cell': list(cell), 'walkable_mouths': len(walkable),
                     'nearest_mouth': list(walkable[0][:3]),
                     'detected': hit is not None,
                     'detected_if_rock_roof': rock_roof_hit})

    detected = sum(1 for r in rows if r['detected'])
    roof_variant = sum(1 for r in rows if r['detected_if_rock_roof'])
    report = {'round': rnd, 'sampled_cells': len(sampled), 'cells_with_mouth': len(rows),
              'detected': detected, 'missed': len(rows) - detected,
              'detected_if_rock_roof': roof_variant,
              'recall': round(detected / len(rows), 3) if rows else None,
              'recall_if_rock_roof': round(roof_variant / len(rows), 3) if rows else None,
              'rows': rows}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
