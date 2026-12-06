#!/usr/bin/env python3
"""Find a build site in a real save, level it in plan, without starting the game.

Why this is needed
------------------
The authored build plans expect one platform level. A Bot that spawns under a
tree canopy with leaves at head height cannot anchor a 3×3 shelter to anything:
every candidate column fails "three cells of clear air above one ground height",
and the plan then gets anchored to a slope, which reads in the report as a
placement failure instead of a site problem.

The first version of this tool demanded a *naturally* level footprint. That is
the rule that failed on the three real saves: under a canopy there is no such
patch at all, inside a cave the scan reports the surface far overhead, and on a
snow plateau the nearest naturally level grass was ~270 blocks away. The rule is
now "find the cheapest footprint to *make* level", priced in real block edits
(``tools/build_site.py``):

* dig the columns that stand above the target level,
* fill the columns that sit below it,
* cut at most three cells of canopy above it,
* clear snow/grass for free (it is cover, not floor),

with a hard budget (12 edits by default) and a preference for 8–16 blocks from
the Bot, widening to 32 only when the near band has nothing affordable. When the
Bot is clearly underground the answer is ``surface_exit``: walk out first, and do
not pretend a surface column 270 blocks away is a local site.

This tool reads the region files directly (no client, no commands) and prints the
best site together with the exact edits that make it buildable, so the loop can
walk there and issue real ``dig_block`` / ``place_block`` actions.

Usage:
    python3 tools/find_build_site.py "run/saves/New World (88)" --footprint 7 \
        --near 8 --far 16 [--json out.json]
    python3 tools/find_build_site.py "run/saves/New World (88)" --strict   # old rule, for comparison
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_site  # noqa: E402
import terrain_map  # noqa: E402


def surface_grid(save: Path, dimension: str = 'minecraft:overworld'):
    """Ground height and canopy height for every already-generated column."""
    region = save / 'region' if dimension == 'minecraft:overworld' else \
        save / 'dimensions' / dimension.split(':')[-1] / 'region'
    if not region.is_dir():
        raise SystemExit(f'没有区域文件：{region}')
    heights, canopies, names = {}, {}, {}
    for path in sorted(region.glob('*.mca')):
        stem = path.stem.removeprefix('r.')
        region_x, region_z = (int(part) for part in stem.split('.'))
        try:
            chunks = terrain_map.read_region(path)
        except Exception:  # noqa: BLE001 - a corrupt region must not stop the scan
            continue
        for local_x, local_z, nbt in chunks:
            if nbt is None:
                continue
            height, name, canopy = terrain_map.chunk_surface(nbt)
            for index in range(256):
                # A region is 32 chunks wide, and a chunk is 16 blocks, so one
                # region spans 512 blocks. Using 32 here folded every negative
                # region back into the positive quadrant: r.-1.0 and r.0.0 both
                # wrote columns in 0..479, the later file overwrote the earlier,
                # and the scan reported the spawn's own coordinates with the
                # wrong terrain. That is why a flat 1-edit site "did not exist".
                column_x = region_x * 512 + local_x * 16 + index % 16
                column_z = region_z * 512 + local_z * 16 + index // 16
                if height[index] <= -32768:
                    continue
                heights[(column_x, column_z)] = int(height[index])
                names[(column_x, column_z)] = str(name[index])
                canopies[(column_x, column_z)] = int(canopy[index])
    return heights, names, canopies


def score_sites(heights, names, canopies, footprint: int, origin=(0, 0), limit: int = 12,
                *, near: int = 8, far: int = 16, max_edits: int = 12,
                clearance: int = 3, fallback: int = 32, foot_y=None, max_walk: int | None = None):
    """Cheapest footprint to *make* buildable, near the Bot first.

    This replaces the "naturally level only" rule. It returns the planning
    report from ``build_site.plan_site`` unchanged (``mode``/``site``/
    ``candidates``), so callers see whether the site is natural, levelled, or
    needs the Bot to leave a cave first. Sites carry ``ground_y``/``block``
    because older callers read those names.

    ``max_walk`` rejects sites further than that many blocks: a build started at
    night on a survival world must not commit to a 60-block walk across spawns.
    """
    report = build_site.plan_site(heights, names, canopies, footprint, origin,
                                  near=near, far=far, max_edit_budget=max_edits,
                                  clearance=clearance, fallback=fallback, foot_y=foot_y,
                                  limit=limit, max_walk=max_walk)

    def decorate(row):
        return {**row, 'y': row['level'] + 1, 'ground_y': row['level'],
                'block': names.get((row['x'], row['z']), '')}

    if report.get('ok'):
        report['site'] = decorate(report['site'])
        report['candidates'] = [decorate(row) for row in report['candidates']]
        report['sites'] = report['candidates']
    else:
        report.setdefault('sites', [])
    return report


def strict_sites(heights, names, canopies, footprint: int, origin=(0, 0), limit: int = 12):
    """The old "naturally level, no canopy, no water" rule, kept for comparison."""
    found = build_site.strict_sites(heights, names, canopies, footprint, origin, limit=limit)
    return [{**row, 'y': row['level'] + 1, 'ground_y': row['level'],
             'spread': 0, 'block': names.get((row['x'], row['z']), '')} for row in found]


def first_solid_row(path: Path) -> dict | None:
    """Spawn coordinates and game type as the save itself records them."""
    import gzip
    import struct
    raw = gzip.open(path, 'rb').read()

    def read(buffer, offset, tag):
        if tag == 1:
            return struct.unpack('>b', buffer[offset:offset + 1])[0], offset + 1
        if tag == 2:
            return struct.unpack('>h', buffer[offset:offset + 2])[0], offset + 2
        if tag == 3:
            return struct.unpack('>i', buffer[offset:offset + 4])[0], offset + 4
        if tag == 4:
            return struct.unpack('>q', buffer[offset:offset + 8])[0], offset + 8
        if tag == 5:
            return struct.unpack('>f', buffer[offset:offset + 4])[0], offset + 4
        if tag == 6:
            return struct.unpack('>d', buffer[offset:offset + 8])[0], offset + 8
        if tag == 8:
            length = struct.unpack('>H', buffer[offset:offset + 2])[0]
            return buffer[offset + 2:offset + 2 + length].decode('utf-8', 'replace'), offset + 2 + length
        if tag == 9:
            kind = buffer[offset]
            length = struct.unpack('>i', buffer[offset + 1:offset + 5])[0]
            offset += 5
            items = []
            for _ in range(length):
                value, offset = read(buffer, offset, kind)
                items.append(value)
            return items, offset
        if tag == 10:
            result = {}
            while True:
                if buffer[offset] == 0:
                    return result, offset + 1
                (key, value), offset = parse(buffer, offset)
                result[key] = value
        if tag == 11:
            length = struct.unpack('>i', buffer[offset:offset + 4])[0]
            offset += 4
            return list(struct.unpack('>%di' % length, buffer[offset:offset + 4 * length])), offset + 4 * length
        if tag == 12:
            length = struct.unpack('>i', buffer[offset:offset + 4])[0]
            offset += 4
            return list(struct.unpack('>%dq' % length, buffer[offset:offset + 8 * length])), offset + 8 * length
        raise ValueError(f'unsupported tag {tag}')

    def parse(buffer, offset):
        tag = buffer[offset]
        offset += 1
        if tag == 0:
            return None, offset
        length = struct.unpack('>H', buffer[offset:offset + 2])[0]
        name = buffer[offset + 2:offset + 2 + length].decode('utf-8', 'replace')
        offset += 2 + length
        if tag == 10:
            result = {}
            while True:
                if buffer[offset] == 0:
                    return (name, result), offset + 1
                (key, value), offset = parse(buffer, offset)
                result[key] = value
        value, offset = read(buffer, offset, tag)
        return (name, value), offset

    (_, root), _ = parse(raw, 0)
    data = root.get('Data', {})
    return {'spawn_x': data.get('SpawnX'), 'spawn_y': data.get('SpawnY'),
            'spawn_z': data.get('SpawnZ'), 'game_type': data.get('GameType'),
            'level_name': data.get('LevelName')}


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('save', type=Path)
    cli.add_argument('--footprint', type=int, default=7)
    cli.add_argument('--near', type=int, default=8, help='preferred minimum distance from the Bot')
    cli.add_argument('--far', type=int, default=16, help='preferred maximum distance from the Bot')
    cli.add_argument('--budget', type=int, default=12, help='maximum block edits allowed for levelling')
    cli.add_argument('--clearance', type=int, default=3, help='air cells the plan needs above the floor')
    cli.add_argument('--fallback', type=int, default=32, help='widen the search to this many blocks')
    cli.add_argument('--max-walk', type=int,
                     help='reject sites further than this many blocks from the Bot; a night-time '
                          'build must not commit to a long walk')
    cli.add_argument('--foot-y', type=int, help="the Bot's feet height, to detect a cave spawn")
    cli.add_argument('--origin', metavar='X,Z',
                     help="search around this column instead of the world's recorded spawn. "
                          "A survival world's spawn is often far from where the Bot actually is; "
                          "centring the search on the spawn made every candidate 40+ blocks away.")
    cli.add_argument('--strict', action='store_true',
                     help='use the old naturally-level-only rule, for comparison')
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()
    save = args.save if args.save.is_absolute() else Path.cwd() / args.save
    info = first_solid_row(save / 'level.dat')
    spawn_y = info.get('spawn_y')
    foot_y = args.foot_y if args.foot_y is not None else (
        int(spawn_y) if isinstance(spawn_y, int) else None)
    if args.origin:
        origin = tuple(int(part) for part in args.origin.split(','))
    else:
        origin = (int(info.get('spawn_x') or 0), int(info.get('spawn_z') or 0))
    heights, names, canopies = surface_grid(save)
    if args.strict:
        sites = strict_sites(heights, names, canopies, args.footprint, origin)
        plan = {'ok': bool(sites), 'mode': 'strict', 'sites': sites,
                'reason': '' if sites else '没有任何天然同高、无树冠、无水的场地'}
    else:
        plan = score_sites(heights, names, canopies, args.footprint, origin,
                           near=args.near, far=args.far, max_edits=args.budget,
                           clearance=args.clearance, fallback=args.fallback, foot_y=foot_y,
                           max_walk=args.max_walk)
    report = {'save': str(save), 'level': info, 'columns': len(heights),
              'origin': origin, 'footprint': args.footprint, 'foot_y': foot_y,
              'plan': plan, 'sites': plan.get('sites', [])}
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({'save': report['save'], 'columns': report['columns'],
                      'spawn': origin, 'foot_y': foot_y, 'game_type': info.get('game_type'),
                      'mode': plan.get('mode'), 'ok': bool(plan.get('ok')),
                      'reason': plan.get('reason', '')}, ensure_ascii=False))
    for site in plan.get('sites', [])[:6]:
        print(f"  {site['x']},{site['y']},{site['z']}  地面 y={site['ground_y']}  "
              f"落差 {site['spread']}  距离 {site['distance']}  {site['block']}"
              f"  整平 {site['edits']} (挖 {len(site['digs'])} / 填 {len(site['fills'])}"
              f" / 清 {len(site['cuts'])})")
    return 0 if plan.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
