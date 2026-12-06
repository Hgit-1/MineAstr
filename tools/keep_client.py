#!/usr/bin/env python3
"""Keep one round's client alive for the whole round - through the broker.

Why the supervisor exists
-------------------------
A round loses its client if the JVM dies (OOM, GL hiccup, a stray SIGTERM from
an older launcher).  A supervisor that restarts it on the same world and display
turns that from a lost round into a short pause.

Why it goes through the broker
------------------------------
The previous version started ``round_client.py`` in a subprocess and killed the
returned pid in its ``finally`` block.  That pid was the *launcher's* child, and
a restart raced whoever else had started a client.  Now:

* this process holds ``client_broker.acquire(owner)`` for the whole round, so no
  other owner can start a second client while this round runs;
* a restart is ``ensure_running(owner)``, which reuses a live client and starts
  a new one only when this owner's own pid is gone;
* the only process ever signalled is the pid recorded in
  ``runtime-state/client/<owner>.json``.

Usage:
    python3 tools/keep_client.py --owner main --display :78 --world "Round 085" \
        --port 8775 --trace <abs>/rounds/round-085-route.jsonl \
        --log runtime-state/logs/client-085.log \
        --marker runtime-state/rounds/round-085.active
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import client_broker  # noqa: E402
import round_client  # noqa: E402


def spec_for(args, log: Path) -> client_broker.ClientSpec:
    import client_command
    argv = client_command.base_argv()
    if argv is None:
        argv = client_command.capture()
    game_dir = round_client.ROOT / args.game_dir
    round_client.prepare_game_dir(game_dir.resolve(),
                                 (round_client.ROOT / args.source_dir).resolve(), args.port)
    trace = Path(args.trace)
    trace.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    return client_broker.ClientSpec(
        argv=client_command.command_for(args.world, argv, owner=args.owner),
        cwd=game_dir.resolve(), env=client_command.client_env(args.display, trace),
        display=args.display, world=args.world, game_dir=str(game_dir.resolve()), log=log)


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--display', required=True)
    cli.add_argument('--owner', default='main')
    cli.add_argument('--world', required=True)
    cli.add_argument('--port', type=int, default=8775)
    cli.add_argument('--game-dir', default='run-main')
    cli.add_argument('--source-dir', default='run')
    cli.add_argument('--trace', required=True)
    cli.add_argument('--log', type=Path, required=True)
    cli.add_argument('--marker', type=Path, required=True)
    cli.add_argument('--wait', type=float, default=120)
    cli.add_argument('--lease-seconds', type=float, default=1800)
    cli.add_argument('--restarts', type=int, default=6)
    args = cli.parse_args()

    args.marker.parent.mkdir(parents=True, exist_ok=True)
    args.marker.write_text('active', encoding='utf-8')
    try:
        lease = client_broker.acquire(args.owner, timeout=args.lease_seconds)
    except TimeoutError as error:
        print(json.dumps({'owner': args.owner, 'error': str(error)}, ensure_ascii=False), flush=True)
        args.marker.unlink(missing_ok=True)
        return 2
    spec = spec_for(args, args.log)
    restarts = 0
    try:
        while args.marker.exists():
            payload = client_broker.ensure_running(args.owner, spec, timeout=args.wait, leased=True)
            if payload.get('reused'):
                time.sleep(5)
                continue
            if payload.get('error') or not payload.get('window_id'):
                if restarts >= args.restarts:
                    print(json.dumps({'owner': args.owner, 'error': 'client restarts exhausted',
                                      **payload}, ensure_ascii=False), flush=True)
                    break
                restarts += 1
                print(json.dumps({'restart': restarts, **payload}, ensure_ascii=False), flush=True)
                time.sleep(10)
                continue
            print(json.dumps({'restart': restarts, **payload}, ensure_ascii=False), flush=True)
            while args.marker.exists() and client_broker.alive(payload.get('pid')):
                time.sleep(5)
            if client_broker.alive(payload.get('pid')):
                break  # marker removed: the round ended normally
            if restarts >= args.restarts:
                print('client restarts exhausted', flush=True)
                break
            restarts += 1
            print(json.dumps({'restart': restarts, 'reason': 'client died'}, ensure_ascii=False), flush=True)
    finally:
        # Stop only the client this owner started, then release the lease.
        client_broker.stop(args.owner, why='round finished')
        lease.release()
        args.marker.unlink(missing_ok=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
