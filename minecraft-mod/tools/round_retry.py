#!/usr/bin/env python3
"""Run one survival round, waiting for the machine's single client slot.

The broker allows exactly one live Minecraft per machine and never kills
another owner's client. Round 100's first attempt acquired the lease and was
then refused because the build workflow's client was still alive, so a round
launcher has to retry: check the client registry, wait while another owner's
client is alive, and only then hand the round to ``client_broker.py run``.

The retry loop never holds the lease itself. ``client_broker.py run`` acquires
it, starts the client, runs the driver and releases on exit; a wrapper that
also acquired it deadlocked against its own child on the first attempt.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import client_broker  # noqa: E402


def foreign_client(owner: str):
    """The live client belonging to another owner, or None."""
    for record in client_broker.status().get('owners', []):
        other = record.get('owner')
        if other == owner or not record.get('alive') or not record.get('spawn_pid'):
            continue
        return record
    return None


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--owner', default='main')
    cli.add_argument('--deadline-seconds', type=float, default=3600)
    cli.add_argument('--poll-seconds', type=float, default=15)
    cli.add_argument('--attempts', type=int, default=8,
                     help='How many times to hand the round to client_broker.py run')
    cli.add_argument('rest', nargs=argparse.REMAINDER,
                     help='Arguments after -- are passed to client_broker.py run')
    args = cli.parse_args()
    rest = list(args.rest)
    if rest and rest[0] == '--':
        rest = rest[1:]
    if not rest:
        print('usage: round_retry.py -- <client_broker.py run arguments>', file=sys.stderr)
        return 2

    deadline = time.time() + args.deadline_seconds
    attempt = 0
    while time.time() < deadline and attempt < args.attempts:
        busy = foreign_client(args.owner)
        if busy:
            print(f'[{time.strftime("%H:%M:%S")}] 等待 {busy.get("owner")} 的客户端结束'
                  f'（pid={busy.get("spawn_pid")}，world={busy.get("world")!r}）', flush=True)
            time.sleep(args.poll_seconds)
            continue
        attempt += 1
        print(f'[{time.strftime("%H:%M:%S")}] 机器空闲，第 {attempt} 次交给 broker 开跑', flush=True)
        command = [sys.executable, str(TOOLS / 'client_broker.py'), 'run', args.owner, *rest]
        code = subprocess.call(command)
        # A round that actually ran exits with the driver's status; only a
        # start-time refusal is worth retrying, and `run` reports those as 1.
        if code == 0:
            return 0
        print(f'[{time.strftime("%H:%M:%S")}] broker 退出码 {code}，重新排队', flush=True)
        time.sleep(args.poll_seconds)
    print('等待超时：机器始终没有空闲的客户端槽位', file=sys.stderr)
    return 3


if __name__ == '__main__':
    raise SystemExit(main())
