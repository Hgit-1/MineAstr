#!/usr/bin/env python3
"""Measure recall and false positives of candidate `caveMouths` fixes.

Every variant is the real detector with exactly one predicate changed, so the
recall difference is attributable to that predicate. The audit set is every
`cave_enter` attempt that has both a log and its save.

Definitions match `cave_scan.py`: ground truth is a walk-reachable mouth of a
connected covered chamber that borders open sky.

Usage:
    python3 tools/cave_variants.py --rounds 089,090,094,095,096,097,082
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cave_scan as cs  # noqa: E402

PLUGIN = Path('/home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin')
MOD = Path('/home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-mod')


def roof_dy(world, x, y, z, heights, material):
    """First non-air above the head; returns its offset when the material fits."""
    for dy in range(2, max(heights) + 1):
        name = world.block(x, y + dy, z)
        if name is None:
            return None
        if cs.is_air(name):
            continue
        if dy not in heights:
            return None
        if material == 'rock':
            return dy if cs.is_rock(name) else None
        # "solid" is any collidable non-fluid ceiling: dirt, grass, gravel,
        # snow_block, deepslate, and rock alike.
        return dy if cs.is_collidable(name) and name not in cs.FLUID else None
    return None


def accepts(world, eye, p, *, material='rock', roof_sight=True, inside_cover=False):
    x, y, z = p
    if not world.standable(x, y, z):
        return False
    if not cs.visible_cell(world, eye, x, y, z):
        return False
    dy = roof_dy(world, x, y, z, cs.ROOF_HEIGHTS, material)
    if dy is None:
        return False
    if roof_sight and not cs.eye_ray(world, eye, (x + 0.5, y + dy + 0.5, z + 0.5)):
        return False
    for dx, dz in cs.HORIZONTAL:
        for ddy in (0, -1, 1):
            ix, iy, iz = x + dx, y + ddy, z + dz
            if not world.standable(ix, iy, iz):
                continue
            # The first step in must be under cover: a sustained roof of any
            # solid material at one of the deep heights, or a second roofed
            # step. This is what separates a real entrance from a 2-cell dent
            # in the hillside.
            d2 = roof_dy(world, ix, iy, iz, cs.ROOF_HEIGHTS_DEEP, material)
            if d2 is not None:
                if not roof_sight or cs.eye_ray(world, eye, (ix + 0.5, iy + d2 + 0.5, iz + 0.5)):
                    return True
                continue
            if world.standable(ix + dx, iy, iz + dz):
                d3 = roof_dy(world, ix + dx, iy, iz + dz, cs.ROOF_HEIGHTS_DEEP, material)
                if d3 is not None and (not inside_cover or not world.open_sky(ix, iy, iz)):
                    return True
    return False


VARIANTS = {
    'current (rock roof + sight)': {},
    'solid roof + sight': {'material': 'solid'},
    'solid roof, no roof sight': {'material': 'solid', 'roof_sight': False},
    'solid roof + inside must be covered': {'material': 'solid', 'inside_cover': True},
}


def load_attempts(round_no):
    return json.loads((Path('/tmp') / f'r{round_no.zfill(3)}.json').read_text())


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--rounds', required=True)
    parser.add_argument('--y', default='24,96')
    parser.add_argument('--json')
    args = parser.parse_args(argv)
    y_min, y_max = (int(v) for v in args.y.split(','))

    totals = {name: {'tp': 0, 'fn': 0, 'honest': 0, 'fp': 0, 'accepted': 0, 'visible_mouths': 0}
              for name in VARIANTS}
    rows = []
    for rnd in [r.zfill(3) for r in args.rounds.split(',')]:
        audit = load_attempts(rnd)
        save = MOD / 'run-main' / 'saves' / f'Round {rnd}'
        for attempt in audit['attempts']:
            start = tuple(attempt['position'])
            sector = attempt['sector']
            ranges = cs.SECTOR_RANGES[sector % len(cs.SECTOR_RANGES)]
            reach = max(ranges)
            world = cs.World(save, y_min, y_max)
            world.set_window(start[0] - reach - 1, start[0] + reach + 1,
                             start[2] - reach - 1, start[2] + reach + 1)
            eye = (start[0] + 0.5, start[1] + 1.62, start[2] + 0.5)
            mouths = [m for r in world.cave_regions() for m in world.mouths_of(r)]
            reachable = [m for m in mouths
                         if math.hypot(m[0] - start[0], m[2] - start[2]) <= reach + 2
                         and cs.walk_reachable(world, start, (m[0], m[1], m[2]))]
            visible = [m for m in reachable if cs.visible_cell(world, eye, m[0], m[1], m[2])]
            points = [p for p in cs.lattice_points(start, ranges)
                      if math.hypot(p[0] - start[0], p[2] - start[2]) <= reach]
            row = {'round': rnd, 'time': attempt['time'], 'position': list(start),
                   'sector': sector, 'walkable_mouths': len(reachable),
                   'visible_mouths': len(visible)}
            for name, kwargs in VARIANTS.items():
                accepted = [p for p in points if accepts(world, eye, p, **kwargs)]
                hit = any(any(abs(p[0] - m[0]) <= 1 and abs(p[2] - m[2]) <= 1
                              and abs(p[1] - m[1]) <= 2 for m in reachable) for p in accepted)
                if reachable and hit:
                    verdict = 'tp'
                elif reachable:
                    verdict = 'fn'
                elif accepted:
                    verdict = 'fp'
                else:
                    verdict = 'honest'
                totals[name][verdict] += 1
                totals[name]['accepted'] += len(accepted)
                totals[name]['visible_mouths'] += len(visible)
                row[name] = {'verdict': verdict, 'accepted': len(accepted)}
            rows.append(row)

    print(f'{"variant":38} {"tp":>3} {"fn":>3} {"hon":>3} {"fp":>3} '
          f'{"recall":>6} {"fp_rate":>7} {"cells":>5}')
    for name in VARIANTS:
        t = totals[name]
        searched = t['tp'] + t['fn']
        n = sum(t[k] for k in ('tp', 'fn', 'honest', 'fp'))
        print(f'{name:38} {t["tp"]:3} {t["fn"]:3} {t["honest"]:3} {t["fp"]:3} '
              f'{(t["tp"] / searched if searched else float("nan")):6.3f} '
              f'{(t["fp"] / n if n else float("nan")):7.3f} {t["accepted"]:5}')
    print()
    print('per-attempt (walkable / visible mouths, then each variant):')
    for row in rows:
        marks = ' '.join(f'{name.split()[0]}={row[name]["verdict"]}' for name in VARIANTS)
        print(f'  {row["round"]} t={row["time"]:6.1f} {row["position"]} sec={row["sector"]} '
              f'walk={row["walkable_mouths"]} vis={row["visible_mouths"]}  {marks}')
    if args.json:
        Path(args.json).write_text(json.dumps({'totals': totals, 'rows': rows},
                                              ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
