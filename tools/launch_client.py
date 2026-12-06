#!/usr/bin/env python3
"""Launch an isolated Minecraft dev client that goes straight into a world.

Ownership lives in ``tools/client_broker.py`` now.  This script exists to *build
the command line* and describe a client; it does not start, stop, or kill
anything by itself.  Every real launch goes through the broker:

    python3 tools/launch_client.py --owner build --display :77 \
        --world "New World (88)" --log /tmp/client-77.log

which is equivalent to ``client_broker.acquire('build')`` +
``client_broker.ensure_running('build', spec)``; the JSON line printed is the
broker's answer.

Why the ownership change
------------------------
The previous version re-captured Gradle's command line by enumerating every
``net.neoforged.devlaunch.Main`` process and sending SIGTERM.  In round 81 that
killed the survival round's client five times, replaced the saved world's id,
and invalidated its authorization.  ``tools/client_command.py`` now captures the
command line inside a private process session, and the broker only ever stops a
pid it recorded itself.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import client_broker  # noqa: E402
import client_command  # noqa: E402


def build_spec(owner: str, display: str, world: str, log: Path,
               recapture: bool = False) -> client_broker.ClientSpec:
    argv = None if recapture else client_command.base_argv()
    if argv is None:
        argv = client_command.capture()
    command = client_command.command_for(world or None, argv, owner=owner)
    return client_broker.ClientSpec(
        argv=command, cwd=ROOT / 'run', env=client_command.client_env(display),
        display=display, world=world or '', log=log)


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--display', default=':77')
    cli.add_argument('--world', default='', help='Level name to quick-play into; empty = title screen')
    cli.add_argument('--log', type=Path, default=Path('/tmp/mineastr-build-client.log'))
    cli.add_argument('--wait', type=float, default=240.0, help='Seconds to wait for the window')
    cli.add_argument('--owner', default='build', help='Who owns the client while it runs')
    cli.add_argument('--lease-seconds', type=float, default=7200,
                     help='How long to wait for the lock before giving up')
    cli.add_argument('--recapture', action='store_true', help='Ignore the cached command line')
    cli.add_argument('--no-start', action='store_true', help='Only print the resolved command line')
    args = cli.parse_args()

    spec = build_spec(args.owner, args.display, args.world, args.log, args.recapture)
    if args.no_start:
        print(json.dumps({'owner': args.owner, 'display': args.display, 'world': args.world,
                          'argv': spec.argv, 'cwd': str(spec.cwd)}, ensure_ascii=False))
        return 0
    try:
        lease = client_broker.acquire(args.owner, timeout=args.lease_seconds)
    except TimeoutError as error:
        print(json.dumps({'owner': args.owner, 'error': str(error)}, ensure_ascii=False))
        return 2
    try:
        payload = client_broker.ensure_running(args.owner, spec, timeout=args.wait, leased=True)
    finally:
        # The lease covers the start only; a launcher that held it for the
        # client's lifetime starved every other round on the machine.
        lease.release()
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return 0 if payload.get('window_id') else 1


if __name__ == '__main__':
    sys.exit(main())
