#!/usr/bin/env python3
"""Run three predeclared fresh survival worlds. Never replace a failed round with another seed."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from cave_benchmark import verdict


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('--jar', required=True, type=Path)
    cli.add_argument('--port', type=int, default=19350, help='first of three unused local ports')
    cli.add_argument('--jobs', type=int, choices=(1, 2), default=1, help='two costs four Minecraft clients')
    cli.add_argument('--seconds', type=float, default=600,
                     help='per-round cap in seconds (e.g. 1000); passed to each round as --seconds')
    cli.add_argument('--ai-mode', choices=('off', 'skill', 'graph', 'code', 'auto'), default=None,
                     help='AI tier: off keeps the historical no-model run; auto/skill/graph/code wire the remote generator (needs MINEASTR_LLM_* env); default is auto when a provider is configured, else off')
    args = cli.parse_args()
    if args.seconds <= 0:
        cli.error('--seconds must be positive')
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    def one(i):
        path = out / f'round-{i+1}'
        command = [sys.executable, str(Path(__file__).with_name('baritone_acceptance.py')), str(path),
                   '--jar', str(args.jar.resolve()), '--random-iron', '--port', str(args.port + i),
                   '--seconds', str(args.seconds)]
        if args.ai_mode:
            command += ['--ai-mode', args.ai_mode]
        with (out / f'round-{i+1}.log').open('w') as log:
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
        try:
            r = json.loads((path / 'result.json').read_text())
        except (OSError, ValueError):
            r = {}
        s = r.get('scheduler_iron') or {}
        return {'round': i+1, 'exit': code, 'seed': (r.get('world_settings') or {}).get('seed'),
                'biome': (s.get('initial') or {}).get('biome'), 'milestones': s.get('milestones', {}),
                'end_reason': s.get('end_reason', 'missing end of run'), 'elapsed': s.get('elapsed_seconds'),
                'fingerprint': r.get('runtime_fingerprint'), 'checks': verdict(r, r.get('bot_uuid')),
                'accepted': code == 0 and r.get('accepted_random_iron') is True and all(verdict(r, r.get('bot_uuid')).values())}
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rounds = list(pool.map(one, range(3)))
    stable = (all(r['accepted'] for r in rounds) and len({r['seed'] for r in rounds}) == 3
              and all(r['fingerprint'] and r['fingerprint'] == rounds[0]['fingerprint'] for r in rounds))
    (out / 'batch.json').write_text(json.dumps({'passed_three': stable, 'rounds': rounds}, indent=2, ensure_ascii=False))
    print(f"{sum(r['accepted'] for r in rounds)}/3 accepted; same-version stability: {stable}; {out / 'batch.json'}")
    return 0 if stable else 1


if __name__ == '__main__':
    sys.exit(main())
