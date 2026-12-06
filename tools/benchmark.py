#!/usr/bin/env python3
"""Development benchmark: fixed seeds, one real round per terrain, comparable rows.

Acceptance and development are different questions and must not share samples:

* **acceptance** is a fresh world with a blank seed, so a single result says
  "this code can do it on an unknown world". It cannot say whether a change
  helped, because every acceptance run changes the terrain too.
* **development** is a fixed set of seeds. The same seed is replayed before and
  after a change, so the delta is the change and not the world.

This tool only ever produces development rows. A fixed-seed round is NEVER an
acceptance sample: the seed is known in advance, so the result is not evidence
that the agent can handle an unseen world. Keep the two tables apart in every
report (the acceptance file is `auto-survival-plugin/SURVIVAL-ACCEPTANCE.md`).

What it measures, per round:

* every milestone tick the server confirmed (`progress.log`), and the total
  wall clock the driver measured;
* per-action dispatch count and seconds, summed from the agent's own persisted
  task records (`<world>/data/mineastr/agent/tasks.json`, fields
  ``started_at_ms``/``finished_at_ms``) - this is the same number the round-72
  phase table used, recomputed rather than hand-copied;
* the blocked reason when the run did not reach the goal;
* a delta against the previous benchmark file of the same name.

Usage::

    # first fixed-seed baseline (forest only; the cheapest real terrain)
    python3 tools/benchmark.py --name forest --seeds forest=-2360454841290595300

    # after a change: same seed, new name, printed as a delta
    python3 tools/benchmark.py --name forest-v1 --seeds forest=-2360454841290595300 \
        --compare forest

    # more terrains (each one is a full real round)
    python3 tools/benchmark.py --name suite-v0 \
        --seeds forest=-2360454841290595300,plains=-45681407829415023

The round runs through the same broker + driver as acceptance (`client_broker.py
run` with `demo_driver.py`), so nothing here can start a second client or kill
someone else's.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
PLUGIN = ROOT.parent / 'auto-survival-plugin'
sys.path.insert(0, str(TOOLS))

import prepare_world  # noqa: E402
import runtime_paths  # noqa: E402

TEMPLATE_DEFAULT = 'New World (88)'
TERRAIN_TITLES = {
    'forest': '森林（橡木/桦木）',
    'plains': '平原',
    'desert': '沙漠/恶地',
    'snow': '雪原',
    'canyon': '峡谷/山地',
}


# --------------------------------------------------------------------------
# Round bookkeeping
# --------------------------------------------------------------------------
def benchmark_dir() -> Path:
    return runtime_paths.runtime_dir() / 'benchmarks'


def progress_rows() -> list[dict]:
    path = runtime_paths.progress_log()
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def next_round() -> int:
    numbers = [row.get('round') for row in progress_rows() if type(row.get('round')) is int]
    return (max(numbers) + 1) if numbers else 1


def record_for(round_number: int) -> dict | None:
    for row in reversed(progress_rows()):
        if row.get('kind') == 'round' and row.get('round') == round_number:
            return row
    return None


# --------------------------------------------------------------------------
# Action table (the same accounting as the round-72 phase table)
# --------------------------------------------------------------------------
def action_table(save: Path) -> dict:
    """Per-op count and seconds from the agent's persisted task records.

    The source is the agent's own `tasks.json` for that save: one record per
    dispatched task with `started_at_ms` and `finished_at_ms`, written by the
    runtime that actually executed it. A task that never finished has no end
    stamp and is counted separately, never as zero seconds.
    """
    path = save / 'data' / 'mineastr' / 'agent' / 'tasks.json'
    if not path.is_file():
        return {'available': False, 'reason': f'没有任务记录：{path}', 'ops': {}, 'unfinished': 0}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return {'available': False, 'reason': f'任务记录无法解析：{error}', 'ops': {}, 'unfinished': 0}
    ops: dict[str, dict] = {}
    unfinished = 0
    for task in payload.get('recent_tasks') or []:
        op = str(task.get('task_type') or '?')
        started, finished = task.get('started_at_ms'), task.get('finished_at_ms')
        span = ((finished - started) / 1000.0
                if type(started) is int and type(finished) is int and finished >= started else None)
        entry = ops.setdefault(op, {'count': 0, 'seconds': 0.0, 'states': {}})
        entry['count'] += 1
        state = str(task.get('state') or '?')
        entry['states'][state] = entry['states'].get(state, 0) + 1
        if span is None:
            unfinished += 1
        else:
            entry['seconds'] += span
    total = sum(entry['seconds'] for entry in ops.values())
    for entry in ops.values():
        entry['seconds'] = round(entry['seconds'], 2)
        entry['share'] = round(entry['seconds'] / total, 4) if total else 0.0
    ordered = dict(sorted(ops.items(), key=lambda item: -item[1]['seconds']))
    return {'available': True, 'path': str(path), 'ops': ordered,
            'total_seconds': round(total, 2), 'unfinished': unfinished,
            'task_records': sum(entry['count'] for entry in ops.values())}


def cancellation_table(action: dict) -> list[str]:
    """Ops with a canceled/failed dispatch: the direct source of wasted seconds."""
    out = []
    for op, entry in (action.get('ops') or {}).items():
        bad = {state: count for state, count in entry.get('states', {}).items()
               if state in ('canceled', 'failed')}
        if bad:
            out.append(f'{op}: ' + ', '.join(f'{state}={count}' for state, count in bad.items())
                       + f'（共 {entry["seconds"]} s，{entry["count"]} 次）')
    return out


# --------------------------------------------------------------------------
# One real round
# --------------------------------------------------------------------------
def prepare(seed: int, world: str, template: str) -> None:
    for saves in (None, ROOT / 'run-main' / 'saves'):
        target = saves or (ROOT / 'run' / 'saves')
        if (target / world).exists():
            import shutil
            shutil.rmtree(target / world)
        prepare_world.prepare(template, world, 'easy', 1000, seed, saves)


def run_round(round_number: int, world: str, *, display: str, port: int,
              max_seconds: float | None, video: bool) -> dict:
    trace = runtime_paths.trace_path(round_number)
    log = runtime_paths.round_log(round_number)
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(TOOLS / 'client_broker.py'), 'run', 'main',
            '--display', display, '--world', world, '--game-dir', 'run-main',
            '--port', str(port), '--trace', str(trace), '--log', str(log),
            '--wait', '180', '--lease-seconds', '600', '--',
            sys.executable, str(TOOLS / 'demo_driver.py'),
            '--round', str(round_number), '--port', str(port), '--display', display,
            '--world', world, '--ready-seconds', '120']
    if max_seconds is not None:
        argv.extend(['--max-seconds', str(max_seconds)])
    if not video:
        argv.append('--no-video')
    started = time.time()
    finished = subprocess.run(argv, cwd=ROOT, text=True, capture_output=True)
    elapsed = round(time.time() - started, 1)
    return {'exit': finished.returncode, 'elapsed': elapsed,
            'stdout_tail': (finished.stdout or '')[-2000:],
            'stderr_tail': (finished.stderr or '')[-2000:]}


def round_row(terrain: str, seed: int, world: str, run: dict, round_number: int) -> dict:
    # The driver writes its progress line just before it exits, so the row for
    # this exact round number is the record of this exact round.
    record = record_for(round_number) or {}
    save = ROOT / 'run-main' / 'saves' / world
    action = action_table(save)
    milestones = record.get('milestones') or {}
    ticks = {key.split(':')[-1]: value for key, value in milestones.items()
             if isinstance(value, int)}
    return {
        'terrain': terrain,
        'seed': seed,
        'world': world,
        'round': record.get('round'),
        'run_id': record.get('run_id'),
        'verified': bool(record.get('verified')),
        'duration_s': record.get('duration_s'),
        'blocked_reason': record.get('blocked_reason') or '',
        'milestones': milestones,
        'milestone_ticks': ticks,
        'iron_pickaxe_tick': ticks.get('iron_pickaxe'),
        'final_tick': record.get('final_tick'),
        'deaths': record.get('deaths'),
        'runtime_hash': record.get('runtime_hash'),
        'initial_inventory': record.get('initial_inventory') or {},
        'actions': action,
        'cancellations': cancellation_table(action),
        'wall_clock_s': run.get('elapsed'),
        'driver_exit': run.get('exit'),
        'driver_tail': run.get('stdout_tail') or run.get('stderr_tail'),
    }


# --------------------------------------------------------------------------
# Rendering and comparison
# --------------------------------------------------------------------------
def render(rows: list[dict], previous: dict | None) -> str:
    out = []
    out.append('| 地形 | 种子 | 轮次 | 总时长 s | 铁镐 tick | 阻塞原因 |')
    out.append('|---|---|---|---|---|---|')
    for row in rows:
        out.append('| {terrain} | {seed} | {round} | {duration} | {tick} | {reason} |'.format(
            terrain=TERRAIN_TITLES.get(row['terrain'], row['terrain']),
            seed=row['seed'], round=row.get('round'),
            duration=row.get('duration_s'), tick=row.get('iron_pickaxe_tick') or '—',
            reason=(row.get('blocked_reason') or ('达标' if row.get('verified') else ''))[:60]))
    for row in rows:
        out.append('')
        out.append(f"### {TERRAIN_TITLES.get(row['terrain'], row['terrain'])} "
                   f"（{row['world']}，run `{(row.get('run_id') or '')[:8]}`，"
                   f"runtime `{(row.get('runtime_hash') or '')[:12]}`）")
        action = row.get('actions') or {}
        if not action.get('available'):
            out.append(f"动作表不可用：{action.get('reason')}")
            continue
        out.append('| 动作 | 次数 | 秒 | 占比 | 状态 |')
        out.append('|---|---|---|---|---|')
        for op, entry in action['ops'].items():
            states = ', '.join(f'{state}={count}' for state, count in sorted(entry['states'].items()))
            out.append(f"| {op} | {entry['count']} | {entry['seconds']} | "
                       f"{entry['share'] * 100:.1f}% | {states} |")
        out.append(f"合计 {action['total_seconds']} s / {action['task_records']} 条派发"
                   + (f"，{action['unfinished']} 条无完成时间戳" if action.get('unfinished') else ''))
        if row.get('cancellations'):
            out.append('')
            out.append('被取消或失败的动作：' + '；'.join(row['cancellations']))
    if previous:
        out.append('')
        out.append('### 与上一版基准的差值')
        before = {row['terrain']: row for row in previous.get('rows') or []}
        out.append('| 地形 | 上一版 s | 本版 s | Δ s | 上一版铁镐 tick | 本版铁镐 tick |')
        out.append('|---|---|---|---|---|---|')
        for row in rows:
            old = before.get(row['terrain'])
            if not old:
                out.append(f"| {TERRAIN_TITLES.get(row['terrain'], row['terrain'])} | — | "
                           f"{row.get('duration_s')} | 首次 | — | {row.get('iron_pickaxe_tick') or '—'} |")
                continue
            delta = (row.get('duration_s') or 0) - (old.get('duration_s') or 0)
            out.append(f"| {TERRAIN_TITLES.get(row['terrain'], row['terrain'])} | "
                       f"{old.get('duration_s')} | {row.get('duration_s')} | {delta:+.2f} | "
                       f"{old.get('iron_pickaxe_tick') or '—'} | {row.get('iron_pickaxe_tick') or '—'} |")
    return '\n'.join(out)


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--name', required=True, help='benchmark name (file under runtime-state/benchmarks)')
    cli.add_argument('--seeds', required=True,
                     help='terrain=seed pairs, comma separated: forest=-2360...,plains=...')
    cli.add_argument('--compare', help='previous benchmark name to print a delta against')
    cli.add_argument('--template', default=TEMPLATE_DEFAULT)
    cli.add_argument('--display', default=os.environ.get('BENCH_DISPLAY', ':78'))
    cli.add_argument('--port', type=int, default=8775)
    cli.add_argument('--max-seconds', type=float,
                     help='override the cap (default: 420 s, 600 s for a desert start)')
    cli.add_argument('--rounds', type=int, default=1, help='rounds per seed (default 1)')
    cli.add_argument('--no-video', dest='video', action='store_false', default=False)
    cli.add_argument('--record', dest='video', action='store_true')
    args = cli.parse_args()

    pairs = []
    for chunk in args.seeds.split(','):
        chunk = chunk.strip()
        if not chunk:
            continue
        terrain, _, seed = chunk.partition('=')
        if not seed:
            cli.error(f'种子格式应为 terrain=seed：{chunk!r}')
        pairs.append((terrain.strip(), int(seed)))

    benchmark_dir().mkdir(parents=True, exist_ok=True)
    rows = []
    for terrain, seed in pairs:
        for attempt in range(args.rounds):
            number = next_round()
            world = f'Bench {args.name} {terrain}' + (f' {attempt + 1}' if args.rounds > 1 else '')
            world = world[:40]
            prepare(seed, world, args.template)
            run = run_round(number, world, display=args.display, port=args.port,
                            max_seconds=args.max_seconds, video=args.video)
            row = round_row(terrain, seed, world, run, number)
            rows.append(row)
            print(f"[benchmark] {terrain} round={row.get('round')} "
                  f"duration={row.get('duration_s')} verified={row.get('verified')} "
                  f"blocked={row.get('blocked_reason')!r}", flush=True)

    previous = None
    if args.compare:
        path = benchmark_dir() / f'{args.compare}.json'
        if path.is_file():
            previous = json.loads(path.read_text(encoding='utf-8'))
        else:
            print(f'[benchmark] 没有找到对比基准 {path}', file=sys.stderr)
    payload = {'name': args.name, 'created_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
               'fixed_seed': True,
               'note': '固定种子开发基准，不是验收样本', 'rows': rows}
    path = benchmark_dir() / f'{args.name}.json'
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    print(render(rows, previous))
    print(f'\n已写入 {path}')
    return 0 if all(row.get('driver_exit') is not None for row in rows) else 1


if __name__ == '__main__':
    raise SystemExit(main())
