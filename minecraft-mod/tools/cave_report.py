#!/usr/bin/env python3
"""Inspect recorded player receipts, or save a portable summary of a completed benchmark.

Offline, read-only with respect to Minecraft: never opens a save, or sends targets to the Bot.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from cave_benchmark import cave_breaks, verdict


def summarize(path):
    raw = path.read_bytes()
    report = json.loads(raw)
    s, bot = report.get('scheduler_iron', {}), report.get('bot_uuid')
    rec, ev, world = s.get('recording_end', {}), s.get('evidence', {}), report.get('world_settings', {})
    tasks = sorted(s.get('task_receipts', {}).values(), key=lambda r: r.get('updated_at_ms', 0))
    events = s.get('events') or [{}]
    failed = [r for r in tasks if r.get('state') == 'failed']
    ores = cave_breaks(s, bot)
    return {
        'report_sha256': hashlib.sha256(raw).hexdigest(), 'world_id': ev.get('world_id'),
        'run_id': s.get('run_id'), 'bot_uuid': bot, 'seed': world.get('seed'),
        'spawn': report.get('initial', {}).get('position'), 'biome': s.get('initial', {}).get('biome'),
        'time_limit_seconds': s.get('time_limit_seconds'),
        'random': world.get('random_seed'), 'seconds': s.get('elapsed_seconds', events[-1].get('seconds')),
        'start_day_tick': world.get('day_time'), 'game_rules': {key: (world.get('game_rules') or {}).get(key)
                for key in ('doDaylightCycle', 'doWeatherCycle', 'doMobSpawning', 'keepInventory')},
        'end': s.get('end_reason'), 'last_action': events[-1].get('reason'),
        'milestones': s.get('milestones'), 'inventory': ev.get('inventory'), 'deaths': ev.get('deaths'),
        'verified_cave_ore_positions': ores,
        'visited_gallery': bool(ores) or any(r.get('terrain_result', {}).get('mine_gallery') is True for r in tasks),
        'run_error': s.get('run_error'), 'cleanup_error': s.get('cleanup_error'),
        'task_failures': dict(Counter(r.get('message', 'unknown') for r in failed).most_common(4)),
        'recording': {k: rec.get(k) for k in ('session', 'complete', 'records', 'dropped')},
        'runtime_fingerprint': report.get('runtime_fingerprint'), 'checks': verdict(report, bot),
        'accepted': report.get('accepted_random_iron') is True and all(verdict(report, bot).values()),
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('directory', type=Path, help='batch directory or single run')
    cli.add_argument('--archive', type=Path, help='write evidence summary to a NEW file, only after benchmark cleanup')
    args = cli.parse_args()
    root = args.directory
    single = (root / 'result.json').is_file()
    paths = [root / 'result.json'] if single else [root / f'round-{i}/result.json' for i in (1, 2, 3)]
    rounds = []
    for path in paths:
        try:
            r = summarize(path)
        except (FileNotFoundError, json.JSONDecodeError):
            if args.archive:
                raise SystemExit(f'No complete report: {path}')
            continue
        rounds.append(r)
        print(f'{path.parent.name}: {r["seconds"]}s {r["biome"]}; cave ores={len(r["verified_cave_ore_positions"])}; '
              f'marks={r["milestones"]}; {r["end"] or r["last_action"]}; inventory={r["inventory"]}')
        if r['task_failures']:
            print('  failures:', r['task_failures'])
    if args.archive:
        if not all(r['end'] and r['recording']['complete'] is not None for r in rounds):
            raise SystemExit('Run has not finished')
        bundle = {'format': 1, 'source': root.name, 'observed_rounds': rounds}
        if not single:
            batch = json.loads((root / 'batch.json').read_bytes())
            if [r['accepted'] for r in rounds] != [r['accepted'] for r in batch['rounds']]:
                raise SystemExit('Batch summary and individual reports disagree')
            bundle['passed_three'] = batch['passed_three']
        args.archive.parent.mkdir(parents=True, exist_ok=True)
        with args.archive.open('x', encoding='utf-8') as file:
            json.dump(bundle, file, indent=2, ensure_ascii=False)
            file.write('\n')


if __name__ == '__main__':
    main()
