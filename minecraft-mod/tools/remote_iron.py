"""Serial remote or directly controlled survival acceptance. Each client pair owns a bounded systemd cgroup."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from cave_benchmark import verdict, pickaxe_verdict

ROOT = Path(__file__).resolve().parents[1]
UNIT = 'mineastr-remote-iron.service'
ENV = ('MINEASTR_LLM_BASE_URL', 'MINEASTR_LLM_MODEL', 'MINEASTR_LLM_ANTHROPIC', 'MINEASTR_LLM_PROXY')
BOOT = """import os,sys,runpy
os.environ['MINEASTR_LLM_API_KEY']=sys.stdin.readline().strip()
sys.argv=sys.argv[1:]
sys.path.insert(0,'tools')
runpy.run_path(sys.argv[0],run_name='__main__')
"""


def idle():
    state = subprocess.check_output(['systemctl', '--user', 'show', UNIT, '-p', 'ActiveState',
                                     '--value'], text=True).strip()
    if state not in ('inactive', 'failed'):
        return False
    # Even if the manager already unloaded the transient unit, check all
    # remaining descendants of this service, without touching other games.
    uid = os.getuid()
    folder = Path(f'/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice') / UNIT
    try:
        return 'populated 1' not in (folder/'cgroup.events').read_text().splitlines()
    except FileNotFoundError:
        return True


def one(out, jar, seed, spawn, operator=False):
    if not idle():
        raise RuntimeError('Previous service is still active')
    start = (['--property=UnsetEnvironment=' + ' '.join((*ENV,'MINEASTR_LLM_API_KEY')), sys.executable, '-B']
             if operator else [*['--setenv='+k for k in ENV], '--setenv=no_proxy=127.0.0.1,localhost',
                               '--setenv=NO_PROXY=127.0.0.1,localhost', sys.executable, '-B', '-c', BOOT])
    cmd = ['systemd-run', '--user', '--pipe', '--wait', '--collect', '--unit='+UNIT,
           '--same-dir', '-p', 'MemoryMax=14G', '-p', 'RuntimeMaxSec=1260',
           '-p', 'KillMode=control-group', '-p', 'TimeoutStopSec=25',
           *start,
           'tools/baritone_acceptance.py', str(out), '--random-iron', '--seconds', '1000',
           '--ai-mode', 'operator' if operator else 'remote', '--visible-iron', '--jar', str(jar), '--port', '19157']
    if seed is not None:
        cmd.extend(['--seed', str(seed), '--replay-spawn', *map(str, spawn)])
    with out.with_suffix('.log').open('x') as log:
        code = subprocess.run(cmd, input=b'' if operator else (os.environ['MINEASTR_LLM_API_KEY']+'\n').encode(),
                              stdout=log, stderr=subprocess.STDOUT, cwd=ROOT).returncode
    for _ in range(30):
        if idle():
            break
        time.sleep(1)
    if not idle():
        raise RuntimeError('Client cleanup incomplete')
    out.with_suffix('.exit').write_text(str(code))
    return verify(out, seed, spawn, code, operator)


def verify(out, seed, spawn, code, operator=False):
    report = json.loads((out/'result.json').read_text())
    run = json.loads((out/'scheduler.json').read_text())[0]
    gallery = verdict(report, report['bot_uuid'])
    checks = pickaxe_verdict(report, report['bot_uuid'])
    checks['visible_iron_policy'] = report.get('ore_policy') == 'visible'
    checks['budget_1000'] = report.get('scheduler_iron', {}).get('time_limit_seconds') == 1000
    world = report['world_settings']
    decisions = run.get('ai_decisions', [])
    mode = 'operator' if operator else 'remote'
    source = 'operator' if operator else 'ai_skill'
    checks[mode] = (report.get('ai_mode') == mode and
                    ('llm_preflight' not in report if operator else report.get('llm_preflight', {}).get('ok') is True)
                    and bool(decisions) and all(d['source']==source and d['options'][d['selected']]==d['reason']
                                                for d in decisions))
    if seed is not None:
        checks['survival_settings'] = (world.get('game_type') == 0 and world.get('allow_commands') == 0
                                       and world.get('difficulty', 0) > 0 and all((world.get('game_rules') or {}).get(k) == 'true'
                                       for k in ('doDaylightCycle', 'doWeatherCycle')))
        checks['same_spawn'] = world.get('seed') == seed and world.get('replay_spawn') == dict(zip('xyz', spawn))
    passed = code == 0 and all(v for k,v in checks.items() if seed is None or k != 'fresh_survival_world')
    return dict(path=out.name, passed=passed, checks=checks, cleanup=True, gallery_checks=gallery,
                mining_checks=report.get('mining_checks'),
                fingerprint=report['runtime_fingerprint'], seed=world['seed'], replay=seed is not None,
                marks=report['scheduler_iron']['milestones'], end=report['scheduler_iron'].get('end_reason'))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('--jar', type=Path, required=True)
    cli.add_argument('--seed', type=int, required=True)
    cli.add_argument('--spawn', type=int, nargs=3, required=True)
    cli.add_argument('--resume', action='store_true', help='Recheck recorded rounds and wait for a current run before continuing')
    cli.add_argument('--operator', action='store_true', help='Wait for per-observation local replies without any provider')
    args = cli.parse_args()
    if not args.operator and (not all(os.getenv(k) for k in (*ENV,'MINEASTR_LLM_API_KEY')) or os.getenv('MINEASTR_LLM_ANTHROPIC') != '1'):
        cli.error('Remote Anthropic provider, session credentials and proxy required')
    root = args.output.resolve()
    root.mkdir(exist_ok=args.resume, parents=True)
    with (root.parent/'.iron.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seeds = set()
        results = []
        for i in range(6):
            out = root/('replay' if not i else f'random-{i}')
            seed = args.seed if not i else None
            if args.resume and out.exists():
                while not idle():
                    time.sleep(2)
                row = verify(out, seed, args.spawn, int(out.with_suffix('.exit').read_text()), args.operator)
            else:
                row = one(out, args.jar.resolve(), seed, args.spawn, args.operator)
            if i and (row['seed'] in seeds or row['fingerprint'] != results[0]['fingerprint']):
                row['passed'] = False
            seeds.add(row['seed'])
            results.append(row)
            (root/'summary.json').write_text(json.dumps(results, indent=2, ensure_ascii=False))
            print(row['path'], row['passed'], row['marks'], row['end'], flush=True)
            if not row['passed']:
                return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
