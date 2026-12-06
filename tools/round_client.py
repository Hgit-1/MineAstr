#!/usr/bin/env python3
"""Start one dev client that goes straight into a prepared world.

Client ownership lives in ``tools/client_broker.py``.  This script only prepares
the private game directory and describes the client; the broker decides whether
an existing client can be reused and is the only thing that ever signals a
process.

What an unattended round needs and this script adds:

* a private game directory (``--game-dir``) so two rounds can never share a
  world, a config, or a bridge port;
* the navigation-trace variable pointed at the worktree (``isAbsolute`` is
  enforced by the recorder, so ``/tmp``-relative values are rejected there);
* the environment the acceptance runs use: local recording camera, no audio
  device, software GL.

Usage:
    python3 tools/round_client.py --owner main --display :78 --game-dir run-main \
        --world "Round 085" --port 8775 --log runtime-state/logs/client.log

It prints one JSON line: the broker's answer (pid, window id, display, log).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
PLUGIN = ROOT.parent / 'auto-survival-plugin'
sys.path.insert(0, str(TOOLS))

import client_broker  # noqa: E402
import client_command  # noqa: E402

REQUIRED = {
    'mineastr-client.toml': {'localWorldServerEnabled': 'true', 'screenshotMode': '"AUTO"'},
    'mineastr-common.toml': {'enableSingleplayerSurvivalPreview': 'true',
                             'agentFullAutonomy': 'true', 'enabled': 'true'},
}


def prepare_game_dir(path: Path, source: Path, port: int) -> None:
    """Seed a private game dir from the shared one, once.

    The bridge port and the survival flags are re-applied on every call: the
    shared ``run/config`` is edited by other workstreams (and by the mod's own
    config screen defaults), so a copied value cannot be trusted.
    """
    if path.is_dir():
        apply_config(path, port)
        return
    path.mkdir(parents=True)
    for name in ('mods', 'resourcepacks', 'defaultconfigs', 'downloads'):
        origin = source / name
        if origin.is_dir():
            os.symlink(os.path.abspath(origin), path / name)
    # The client extracts its own bundled runtime. Copy the settings, not the
    # accumulated Node.js installations from other test runs.
    def ignored_config_entries(directory, entries):
        if Path(directory) == source / 'config' / 'mineastr' and 'agent-runtime' in entries:
            return {'agent-runtime'}
        return set()

    shutil.copytree(source / 'config', path / 'config', ignore=ignored_config_entries)
    for name in ('options.txt', 'usercache.json', 'usernamecache.json'):
        if (source / name).is_file():
            shutil.copy2(source / name, path / name)
    apply_config(path, port)


def apply_config(path: Path, port: int) -> None:
    config = path / 'config'
    common = config / 'mineastr-common.toml'
    if common.is_file():
        text = common.read_text(encoding='utf-8')
        text = re.sub(r'websocketUrl = "ws://[^"]*"', f'websocketUrl = "ws://127.0.0.1:{port}/ws"', text)
        common.write_text(text, encoding='utf-8')
    for name, wanted in REQUIRED.items():
        target = config / name
        if not target.is_file():
            continue
        lines = target.read_text(encoding='utf-8').splitlines()
        for key, value in wanted.items():
            pattern = re.compile(rf'^{key}\s*=\s*.*$')
            for index, line in enumerate(lines):
                if pattern.match(line):
                    lines[index] = f'{key} = {value}'
                    break
        target.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--display', required=True)
    cli.add_argument('--game-dir', default='run-main')
    cli.add_argument('--source-dir', default='run')
    cli.add_argument('--world', required=True)
    cli.add_argument('--port', type=int, default=8775, help='bridge port this client listens on')
    cli.add_argument('--trace', help='navigation trace jsonl (absolute; default runtime-state)')
    cli.add_argument('--log', type=Path, default=PLUGIN / 'runtime-state' / 'logs' / 'client.log')
    cli.add_argument('--owner', default='main', help='Who owns the client while it runs')
    cli.add_argument('--lease-seconds', type=float, default=1800,
                     help='How long to wait for the lock before giving up')
    cli.add_argument('--lease-held', action='store_true',
                     help='The calling process already holds the lease (do not acquire or release it)')
    cli.add_argument('--wait', type=float, default=120, help='Seconds to wait for the window')
    args = cli.parse_args()

    game_dir = (ROOT / args.game_dir).resolve()
    prepare_game_dir(game_dir, (ROOT / args.source_dir).resolve(), args.port)
    trace = Path(args.trace) if args.trace else PLUGIN / 'runtime-state' / 'rounds' / 'live-route.jsonl'
    trace.parent.mkdir(parents=True, exist_ok=True)
    args.log.parent.mkdir(parents=True, exist_ok=True)

    lease = None
    payload = {}
    if not args.lease_held:
        try:
            lease = client_broker.acquire(args.owner, timeout=args.lease_seconds)
        except TimeoutError as error:
            print(json.dumps({'owner': args.owner, 'error': str(error)}, ensure_ascii=False))
            return 2
    try:
        argv = client_command.base_argv()
        if argv is None:
            argv = client_command.capture()
        spec = client_broker.ClientSpec(
            argv=client_command.command_for(args.world, argv, owner=args.owner),
            cwd=game_dir, env=client_command.client_env(args.display, trace),
            display=args.display, world=args.world, game_dir=str(game_dir),
            log=args.log)
        payload = client_broker.ensure_running(args.owner, spec, timeout=args.wait, leased=True)
        written = client_broker.write_state(args.owner, display=args.display,
                                          world=args.world, game_dir=str(game_dir),
                                          log=str(args.log))
        payload.update({'owner': args.owner, 'trace': str(trace),
                        'game_dir': str(game_dir), 'port': args.port,
                        'waited': round(lease.waited, 2) if lease else 0.0, 'state': written})
    finally:
        if lease is not None and not payload.get('window_id'):
            lease.release()
    (PLUGIN / 'runtime-state' / 'logs' / f'client-{args.owner}.json').write_text(
        json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    if lease is not None:
        # The lease covers the *start*, not the client's whole life. A launcher
        # that sat on the lock until its client exited starved every other round
        # on the machine (observed: one `round_client.py` held it for 49 minutes
        # and the queued round never started). Ownership of a running client is
        # recorded in the broker state file; serialisation of *starting* is what
        # this short-lived lease is for.
        lease.release()
    return 0 if payload.get('window_id') else 1


if __name__ == '__main__':
    sys.exit(main())
