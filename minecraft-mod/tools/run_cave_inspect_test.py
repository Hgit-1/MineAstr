#!/usr/bin/env python3
"""One isolated vanilla 1.21.1 + Mineflayer cave test, including independent server positions and a real Rerun archive."""
import argparse
import hashlib
import json
import math
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import rerun as rr
import cave_probe_fork as fork

TOOLS = Path(__file__).resolve().parent
ORE = (142, 65, 1)  # used only to construct and score the fixture; never sent to the action
POS = re.compile(r'CaveTester has the following entity data: \[([^\]]+)\]')


def spawn(cmd, cwd, lines, label, log):
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, bufsize=1)
    def read_output():
        with log.open('w') as f:
            for line in p.stdout:
                f.write(line); f.flush()
                lines.put((label, line.rstrip(), time.monotonic()))
        lines.put((label, None, time.monotonic()))
    threading.Thread(target=read_output, daemon=True).start()
    return p


def send(p, line):
    p.stdin.write(line + '\n'); p.stdin.flush()


def stop(p, command):
    if not p or p.poll() is not None:
        return
    try:
        send(p, command)
        p.wait(timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        p.terminate()
        try: p.wait(timeout=5)
        except subprocess.TimeoutExpired: p.kill(); p.wait()


def wait_for(q, label, match, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try: src, line, _ = q.get(timeout=max(.01, end - time.monotonic()))
        except queue.Empty: break
        if src == label and line is None: raise RuntimeError(f'{label} closed before {match}')
        if src == label and match in line: return
    raise TimeoutError(f'{label}: waiting for {match}')


def xyz(p): return [p[k] for k in 'xyz']


def motion_stats(samples):
    longest = max_gap = 0.; windows = []; anchor = prev = None
    def finish_window():
        nonlocal longest
        if anchor is None or prev is None: return
        duration = prev['t'] - anchor['t']; longest = max(longest, duration)
        if duration >= 5:
            windows.append({'phase': anchor['phase'], 'from_s': anchor['t'], 'to_s': prev['t'],
                            'duration_s': duration, 'position': anchor['position']})
    for r in samples:
        gap = r['t'] - prev['t'] if prev else 0.; max_gap = max(gap, max_gap)
        if anchor is None or gap > 1 or math.dist(xyz(anchor['position']), xyz(r['position'])) >= .10:
            finish_window(); anchor = r
        prev = r
    finish_window()
    return longest, max_gap, windows


def evidence(out, rows):
    branched = any(r['type'] == 'start' and r.get('fixture') == 'fork' for r in rows)
    ore = fork.ORE if branched else ORE
    server_poses = [r for r in rows if r['type'] == 'server_position']
    poses = [r for r in server_poses if r['phase'] == 'inspect']
    measured = server_poses if branched else poses
    rounds = [r for r in rows if r['type'] == 'round_end']
    seen = next((r for r in rows if r['type'] == 'survival_cave_iron_seen'), None)
    longest, max_gap, windows = motion_stats(measured)
    rr.init('mineastr_cave_inspection'); rr.save(str(out / 'cave.rrd'))
    rr.log('world', rr.ViewCoordinates.RIGHT_HAND_Y_UP, static=True)
    if branched:
        # Render the floor plan offline only. None of these points go to the game client.
        plan = [[(0,64,0), fork.FORK, fork.TIP], [fork.FORK, fork.BEND, (66,64,24)]]
        rr.log('world/fixture/floor_plan', rr.LineStrips3D([
            [[x+.5, y-.2, z+.5] for x, y, z in leg] for leg in plan], colors=[128, 128, 128]), static=True)
    if measured:
        rr.log('world/server_trail', rr.LineStrips3D([[xyz(r['position']) for r in measured]]), static=True)
    for row in rows:
        rr.set_time('replay_time', duration=row['t'])
        if row['type'] in ('pose', 'server_position'):
            color = [90, 170, 245] if row['type'] == 'server_position' else [95, 200, 140]
            rr.log('world/' + row['type'], rr.Points3D([xyz(row['position'])], radii=.16, colors=color)); continue
        rr.log('timeline/events', rr.TextLog(json.dumps(row, ensure_ascii=False)))
        if row['type'] == 'survival_cave_iron_seen':
            rr.log('world/seen_iron', rr.Points3D([[v + .5 for v in xyz(row['target'])]], radii=.4, colors=[240,140,45]))
    rr.get_global_data_recording().flush()
    first = rounds[0]['receipt'] if rounds else {}
    last = rounds[-1]['receipt'] if rounds else {}
    first_poses = [r for r in poses if rounds and r['t'] <= rounds[0]['t']]
    checks = {
        'finished': any(r['type'] == 'done' for r in rows) and not any(r['type'] in ('failed', 'test_error') for r in rows),
        'in_motion_scans_each_round': bool(rounds) and all(r['receipt'].get('moving_samples', 0) > 0 for r in rounds),
        'found_fixture_ore': bool(seen and last.get('target')) and tuple(xyz(seen['target'])) == tuple(xyz(last['target'])) == ore
                             and last.get('stop_reason') == 'iron_visible',
        'no_observed_stall': len(measured) >= 2 and max_gap <= 1 and longest < 5,
    }
    extra = {}
    if branched:
        fork_checks, extra = fork.score(rows, seen, rounds)
        checks.update(fork_checks)
    else:
        checks['default_round_then_resume'] = (len(rounds) == 2 and first.get('new_cells') == 128 and first.get('can_continue') is True
                                               and first.get('stop_reason') == 'round_budget' and last.get('route_new_cells', 0) > 128)
        checks['server_confirmed_over_100_in_first_round'] = bool(first_poses) and first_poses[-1]['position']['x'] - first_poses[0]['position']['x'] > 100
        checks['server_confirmed_final_stance'] = bool(poses and last.get('position')) and [math.floor(v) for v in xyz(poses[-1]['position'])] == xyz(last['position'])
    return {'backend': 'vanilla Minecraft 1.21.1 / Mineflayer, controlled ' + ('fork and return' if branched else 'corridor'),
            'timeline': 'replay_time', 'passed': all(checks.values()), 'checks': checks, **extra,
            'server_samples_during_inspection': len(poses), 'total_monitored_server_samples': len(measured), 'max_server_sample_gap_s': max_gap,
            'stall_definition': 'within 0.10 block for >=5 s, consecutive server samples no more than 1 s apart',
            'stall': windows[0] if windows else None, 'all_stalls': windows, 'longest_stationary_window_s': longest,
            'first_seen': seen, 'rounds': rounds, 'navigation_failures': [r for r in rows if r['type'] in ('failed','test_error','survival_exit_step_failed','survival_cave_edge_failed','navigation_watchdog_triggered')],
            'last_server_sample': measured[-1] if measured else None, 'rrd': str(out / 'cave.rrd')}


def write_report(out, rows, error):
    result = evidence(out, rows) if rows else {'passed': False, 'rrd': None}
    result['error'] = error
    result['trace_sha256'] = hashlib.sha256((out / 'trace.jsonl').read_bytes()).hexdigest()
    result['source_sha256'] = next((r.get('source_sha256') for r in rows if r['type'] == 'start'), None)
    (out / 'result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    print(out / 'result.json', flush=True)
    if error: print(error, flush=True)
    return 0 if result['passed'] and not error else 1


def server_position(line, phase):
    m = POS.search(line)
    if not m: return None
    pos = [float(n.strip().rstrip('dD')) for n in m[1].split(',')]
    return {'type': 'server_position', 'phase': phase, 'position': dict(zip('xyz', pos))}


def final_snapshot(server, q, phase, zero, rows):
    # Barrier so an outstanding periodic position read cannot serve as final proof.
    send(server, 'say FINAL_SAMPLE_BEGIN')
    wait_for(q, 'server', 'FINAL_SAMPLE_BEGIN', 5)
    for cmd in ['data get entity CaveTester Pos', 'data get entity CaveTester Health',
                'execute at CaveTester if block ~ ~-1 ~ minecraft:stone if block ~ ~ ~ minecraft:air '
                'if block ~ ~1 ~ minecraft:air if block ~ ~2 ~ minecraft:air run say FINAL_DRY_CELL', 'say FINAL_SAMPLE_END']:
        send(server, cmd)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try: src, line, ts = q.get(timeout=max(.01, deadline - time.monotonic()))
        except queue.Empty: break
        if src != 'server' or line is None: continue
        if 'FINAL_SAMPLE_END' in line: return
        r = server_position(line, phase)
        if r: r['final'] = True
        elif 'FINAL_DRY_CELL' in line: r = {'type': 'server_final_dry_stance'}
        else:
            m = re.search(r'CaveTester has the following entity data: ([-.\d]+)[fF]', line)
            if m: r = {'type': 'server_final_health', 'health': float(m[1])}
        if r: rows.append({**r, 't': max(0., ts - zero)})
    raise TimeoutError('Missing final server observation')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--fixture', choices=['straight', 'fork'], default='straight', help='fork includes a blind second branch and a physical return outside')
    cli.add_argument('output', type=Path, help='new directory for a live run, or original trace directory for --from-trace')
    cli.add_argument('--from-trace', action='store_true', help='regenerate the derived report and RRD without starting a game')
    cli.add_argument('--jar', type=Path, default=Path.home()/'.gradle/caches/neoformruntime/artifacts/minecraft_1.21.1_server.jar')
    cli.add_argument('--eula-file', type=Path, help='an already accepted local Minecraft server eula.txt (required for live run)')
    a = cli.parse_args(); out = a.output.resolve()
    if a.from_trace:
        rows = [json.loads(line) for line in (out / 'trace.jsonl').read_text().splitlines() if line]
        error = next((r.get('message', r['type']) for r in rows if r['type'] in ('failed', 'test_error')), None)
        return write_report(out, rows, error)
    if not a.eula_file or 'eula=true' not in a.eula_file.read_text().lower().splitlines():
        cli.error('provide a previously accepted eula.txt')
    source_hashes = {f: hashlib.sha256((TOOLS.parent / 'src/agent' / f).read_bytes()).hexdigest() for f in
                     ['cave-walk.js', 'survival-policy.js', 'survival-actions.js', 'navigation.js', 'terrain-routes.js']}
    jar = a.jar.resolve(strict=True)
    out.mkdir(parents=True, exist_ok=False); server_dir = out / 'instance'; server_dir.mkdir()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    shutil.copyfile(a.eula_file, server_dir/'eula.txt')
    (server_dir/'server.properties').write_text(f'server-ip=127.0.0.1\nserver-port={port}\nonline-mode=false\n'
        'difficulty=peaceful\nlevel-seed=42\nlevel-type=minecraft\\:flat\ngenerate-structures=false\n'
        'gamemode=survival\nview-distance=8\nsimulation-distance=5\nspawn-protection=0\nmax-players=1\n')
    q = queue.Queue(); server = client = None; zero = None; rows = []; phase = 'enter'; error = None
    try:
        server = spawn(['java','-XX:ActiveProcessorCount=4','-Xms384m','-Xmx1g','-jar',str(jar),'nogui'], server_dir, q, 'server', out/'server.log')
        wait_for(q, 'server', 'Done (', 100)
        branched = a.fixture == 'fork'
        xmin, zmin, xmax, zmax = fork.BOUNDS if branched else (-4, -3, 151, 3)
        send(server, f'forceload add {xmin} {zmin} {xmax} {zmax}')
        # Force-load is asynchronous. Do not count fixture setup as navigation.
        loaded = ' '.join(f'if loaded {16*x} 64 {16*z}' for x in range(xmin//16, xmax//16+1) for z in range(zmin//16, zmax//16+1))
        ready = False
        for _ in range(30):
            send(server, f'execute {loaded} run say FIXTURE_LOADED')
            try: wait_for(q, 'server', 'FIXTURE_LOADED', 1); ready = True; break
            except TimeoutError: pass
        if not ready: raise RuntimeError('Fixture chunks did not become available')
        build = fork.COMMANDS if branched else ['fill -4 63 -3 151 63 3 stone', 'fill 3 64 -1 150 66 1 stone',
                'fill 3 64 0 149 65 0 air', 'setblock 142 65 1 iron_ore',
                'execute if block 142 65 1 iron_ore if block 3 66 0 stone if block 140 64 0 air run say CAVE_BUILT']
        for c in ['gamerule doMobSpawning false', 'gamerule spawnRadius 0', 'setworldspawn 0 64 0', *build]:
            send(server, c)
        wait_for(q, 'server', 'CAVE_BUILT', 12)
        client_args = ['node',str(TOOLS/'cave_probe_client.js'),str(port),str(out)] + (['--exit'] if branched else [])
        client = spawn(client_args, TOOLS.parent, q, 'client', out/'client.log')
        wait_for(q, 'client', '"type":"joined"', 35)
        for c in ['tp CaveTester 0.5 64 0.5 -90 0', 'give CaveTester minecraft:stone_pickaxe', 'say CLIENT_EQUIPPED']: send(server, c)
        wait_for(q, 'server', 'CLIENT_EQUIPPED', 8); send(client, 'run')
        deadline = time.monotonic() + (300 if branched else 190); poll_at = 0; done = False
        while not done and time.monotonic() < deadline:
            if zero is not None and time.monotonic() >= poll_at:
                send(server, 'data get entity CaveTester Pos'); poll_at = time.monotonic() + (.1 if branched else .2)
            try: src, line, ts = q.get(timeout=.1)
            except queue.Empty: continue
            if line is None: raise RuntimeError(f'{src} exited unexpectedly')
            if src == 'client':
                try: event = json.loads(line)
                except (ValueError, TypeError): continue
                if event['type'] == 'start':
                    zero = ts
                    event['source_sha256'] = source_hashes
                    event['fixture'] = a.fixture
                if event['type'] == 'failed' and zero is None: raise RuntimeError(event['message'])
                if event['type'] == 'round_start': phase = 'inspect'
                if event['type'] == 'exit_start': phase = 'exit'
                if event['type'] in ('failed','done'): done = True
            else:
                event = server_position(line, phase)
                if event is None: continue
            if zero is not None:
                event['t'] = max(0., ts-zero); rows.append(event)
                if event['type'] in ('start','entry','round_end','exit_start','exit_end','failed'): print(event, flush=True)
        if not done: raise TimeoutError('Measured run exceeded its deadline')
        if any(r['type']=='failed' for r in rows): error = 'action failed (see timeline)'
        if branched and zero is not None: final_snapshot(server, q, phase, zero, rows)
    except Exception as exc:
        error = str(exc)
        if zero is not None: rows.append({'type':'test_error','message':error,'t':time.monotonic()-zero})
    finally:
        stop(client,'quit'); stop(server,'stop')
    (out/'trace.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
    return write_report(out, rows, error)


if __name__ == '__main__': raise SystemExit(main())
