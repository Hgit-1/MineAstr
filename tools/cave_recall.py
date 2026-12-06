#!/usr/bin/env python3
"""Build the attempt list for a recorded round and audit cave-mouth recall.

Reads a round log (`[cave:...]` lines with sector/sweep) and that round's
route trace (positions every 250 ms). For each failed `cave_enter` the log's
GRAPH timestamp is turned into a trace time so the Bot's actual standing cell
is known, then `cave_scan` replays the detector's lattice from there.

Usage:
    python3 tools/cave_recall.py --round 089
    python3 tools/cave_recall.py --round 089 --radius 24
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cave_scan as cs  # noqa: E402

PLUGIN = Path('/home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin')
MOD = Path('/home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-mod')

FAIL = re.compile(r'^(\d\d):(\d\d):(\d\d) INFO run state=running reason=\[cave:([a-z_]+)\].*?nearest=(-?\d+).*?sector=(\d+) sweep=(\d+)')
POS = re.compile(r"^GRAPH ([\d.]+) \('running', '(?:\[cave:[a-z_]+\]|检查干燥洞口|走向|走到)")


def trace_positions(round_no):
    path = PLUGIN / 'runtime-state' / 'rounds' / f'round-{round_no}-route.jsonl'
    if not path.exists():
        return None
    pts = []
    for line in path.open():
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        if o.get('type') == 'position':
            pts.append((o['time_ms'], o['point']))
    return pts


def log_attempts(round_no):
    path = PLUGIN / 'runtime-state' / 'logs' / f'round-{round_no}.log'
    if not path.exists():
        return None
    first_graph = None
    attempts = []
    for line in path.open(errors='replace'):
        m = re.match(r"^GRAPH ([\d.]+) \(", line)
        if m and first_graph is None:
            first_graph = float(m.group(1))
        f = FAIL.match(line)
        if not f:
            continue
        hh, mm, ss, reason, nearest, sector, sweep = f.groups()
        attempts.append({'clock': f'{hh}:{mm}:{ss}', 'reason': reason,
                         'nearest': int(nearest), 'sector': int(sector), 'sweep': int(sweep)})
    return attempts, first_graph


def position_at(pts, t, t0):
    if not pts:
        return None
    target = t0 + t * 1000
    best = min(pts, key=lambda p: abs(p[0] - target))
    return [math.floor(v) for v in best[1]]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--round', required=True)
    parser.add_argument('--radius', type=int, default=28)
    parser.add_argument('--y', default='24,96')
    parser.add_argument('--out', help='write the audit JSON here')
    args = parser.parse_args(argv)
    rnd = args.round.zfill(3)

    got = log_attempts(rnd)
    pts = trace_positions(rnd)
    if not got:
        print(f'no cave attempts logged in round {rnd}')
        return 2
    attempts, first_graph = got
    # Log clock and GRAPH time agree; the trace starts at GRAPH 0.01. Use the
    # first POSITION record as the trace origin and the elapsed GRAPH seconds
    # as the offset.
    t0 = pts[0][0] if pts else 0
    save = MOD / 'run-main' / 'saves' / f'Round {rnd}'
    if not save.exists():
        print(f'no save for round {rnd} at {save}')
        return 2
    y_min, y_max = (int(v) for v in args.y.split(','))
    world = cs.World(save, y_min, y_max)

    records = list(attempts)

    # Re-read the log a second time to attach GRAPH times to each failure.
    path = PLUGIN / 'runtime-state' / 'logs' / f'round-{rnd}.log'
    pending = None
    times = []
    for line in path.open(errors='replace'):
        m = re.match(r"^GRAPH ([\d.]+) \('running', '([^']*)'", line)
        if m:
            pending = (float(m.group(1)), m.group(2))
        f = FAIL.match(line)
        if f and pending:
            times.append(pending[0])
    for a, t in zip(records, times):
        a['t'] = t
        a['position'] = position_at(pts, t, t0)

    report = {'round': rnd, 'save': str(save), 'radius': args.radius,
              'y_band': [y_min, y_max], 'attempts': []}
    verdicts = {'tp': 0, 'fn': 0, 'honest': 0, 'fp': 0}
    mouth_classes = {'tp': 0, 'fn_sampling': 0, 'fn_occlusion': 0,
                     'fn_criterion': 0, 'fn_entry': 0}
    for a in records:
        if a['position'] is None:
            continue
        world.set_window(a['position'][0] - args.radius - 1, a['position'][0] + args.radius + 1,
                         a['position'][2] - args.radius - 1, a['position'][2] + args.radius + 1)
        mouth_list = [m for m in (m for r in world.cave_regions() for m in world.mouths_of(r)) if m]
        audit = cs.audit_attempt(world, {'label': f"t={a['t']:.1f}", 'position': a['position'],
                                         'sector': a['sector']}, mouth_list, args.radius)
        verdicts[audit['verdict']] += 1
        for m in audit['mouths']:
            mouth_classes[m['class']] += 1
        entry = {'time': a['t'], 'clock': a['clock'], 'reason': a['reason'],
                 'position': a['position'], 'sector': a['sector'], 'sweep': a['sweep'],
                 'objective_mouths': audit['in_range_mouths'],
                 'walkable_mouths': audit['walkable_mouths'],
                 'verdict': audit['verdict'],
                 'detector_accepted': audit['accepted'],
                 'accepted_rock_roof': audit['accepted_rock_roof'],
                 'search_radius': audit['search_radius'],
                 'mouths': audit['mouths']}
        report['attempts'].append(entry)
    searched = verdicts['tp'] + verdicts['fn']
    fn_total = sum(v for k, v in mouth_classes.items() if k != 'tp')
    report['totals'] = {**verdicts,
                        'attempts': len(report['attempts']),
                        'mouth_classes': mouth_classes,
                        'attempt_recall': round(verdicts['tp'] / searched, 3) if searched else None,
                        'false_positive_rate': round(verdicts['fp'] / len(report['attempts']), 3)
                        if report['attempts'] else None,
                        'mouth_recall': round(1 - fn_total / (mouth_classes['tp'] + fn_total), 3)
                        if mouth_classes['tp'] + fn_total else None}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
