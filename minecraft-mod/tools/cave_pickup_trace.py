#!/usr/bin/env python3
"""Summarize actual raw-iron pickups and sampled player movement after a finished cave run.

This offline reader uses only the report and the player's own states. Never open a save,
read entity-snapshot contents or send information back to Minecraft.
"""
import argparse
import hashlib
import json
from pathlib import Path

from cave_benchmark import cave_breaks


def extract(report, rows):
    s = report['scheduler_iron']
    who, run, start, end = report['bot_uuid'], s['run_id'], s['recording'], s['recording_end']
    if not s.get('end_reason') or not start.get('session') or start['session'] != end.get('session') or not end.get('complete'):
        raise ValueError('A finished run with matching complete recording is required')
    pickups = []
    for uid, t in s['task_receipts'].items():
        r = t.get('terrain_result') or {}
        if (not uid.startswith('surv-' + run + '-') or t.get('task_id') != uid or t.get('task_type') != 'collect_items'
                or r.get('operation') != 'collect_items' or r.get('item_id') != 'minecraft:raw_iron'):
            continue
        pickups.append({k: t[k] for k in ('task_id', 'created_at_ms', 'updated_at_ms', 'state', 'goal', 'message')}
                       | {'server_result': r, 'sampled_positions': []})
    for row in rows:
        if (row.get('session') != start['session'] or row.get('uuid') != who or row.get('kind') != 'player_state'
                or row.get('dimension') != 'minecraft:overworld' or row.get('src') != 'agent'):
            continue
        for p in pickups:
            if p['created_at_ms'] <= row['t_ms'] <= p['updated_at_ms']:
                p['sampled_positions'].append({k: row[k] for k in ('tick', 'pos')})
    return {'session': start['session'], 'run_id': run, 'bot_uuid': who,
            'cave_breaks': cave_breaks(s, who), 'final_raw_iron': s['evidence']['inventory'].get('minecraft:raw_iron', 0),
            'pickups': sorted(pickups, key=lambda p: p['created_at_ms'])}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('run', type=Path)
    cli.add_argument('--archive', type=Path, help='create a new JSON file; never overwrite evidence')
    args = cli.parse_args()
    raw = (args.run / 'result.json').read_bytes()
    report = json.loads(raw)
    # The recording directory in the report may have moved. Trust only its basename, under this run.
    local = args.run / 'host' / 'mineastr' / 'recordings' / Path(report['scheduler_iron']['recording']['dir']).name
    parts = sorted(local.glob('*.jsonl'))
    if not parts:
        raise SystemExit('No recording segments found')

    def states():
        for part in parts:
            with part.open('rb') as stream:
                for line in stream:
                    if b'"kind":"player_state"' in line:
                        yield json.loads(line)

    trace = {'source': args.run.name, 'report_sha256': hashlib.sha256(raw).hexdigest(), **extract(report, states())}
    if args.archive:
        with args.archive.open('x', encoding='utf-8') as stream:
            json.dump(trace, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
    for p in trace['pickups']:
        poses, result = p['sampled_positions'], p['server_result']
        distinct = {tuple(s['pos'][k] for k in 'xyz') for s in poses}
        print(f"{p['state']}: {result['inventory_before']} to {result['inventory_after']} raw iron; "
              f"{len(poses)} player samples, {len(distinct)} distinct positions")


if __name__ == '__main__':
    main()
