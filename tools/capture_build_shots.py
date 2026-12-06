#!/usr/bin/env python3
"""Capture repeatable screenshots of one Minecraft window on a chosen display.

Design constraints that matter for an honest build evaluation:

* It never sends input, never opens a chat/command bar, and never moves the
  player.  Whoever owns the client (the agent's own ``goto`` / look actions)
  positions the camera; this tool only grabs what is already on screen.
* It pins to an explicit ``--display`` and optionally the window title, so it
  cannot accidentally capture the client another workstream is driving.
* Every frame is a real X11 grab via ``ffmpeg -f x11grab``; the PNGs it writes
  are what the metrics score.  No compositing, no simulated blocks.

Usage:
    python tools/capture_build_shots.py --display :77 --out-dir shots \
        --views front,top,side --settle 2.0
It waits ``--settle`` seconds before each grab so the caller can rotate the
camera between shots (by re-running with ``--tag top`` after calling its own
look action, for example).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path

WINDOW = re.compile(r'^\s*(0x[0-9a-f]+)\s+"([^"\n]*)"', re.MULTILINE)


def windows(display: str, match: str):
    env = {**os.environ, 'DISPLAY': display}
    tree = subprocess.run(['xwininfo', '-root', '-tree'], env=env, text=True,
                          capture_output=True, check=True).stdout
    found = []
    for ident, title in WINDOW.findall(tree):
        if match.lower() in title.lower() and int(ident, 16) > 1:
            found.append((ident, title))
    return found


def capture(display: str, window: str | None, path: Path, size: str | None = None,
            source: str | None = None):
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0']
    if size:
        args += ['-video_size', size]
    if window:
        args += ['-window_id', str(int(window, 16))]
    args += ['-i', source or display, '-frames:v', '1', '-c:v', 'png', str(path)]
    subprocess.run(args, env={**os.environ, 'DISPLAY': display}, check=True,
                   capture_output=True, timeout=30)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--display', required=True, help='Isolated X display, e.g. :77')
    cli.add_argument('--title', default='Minecraft', help='Window title substring')
    cli.add_argument('--out-dir', type=Path, required=True)
    cli.add_argument('--tag', default='view', help='Name stem for this shot')
    cli.add_argument('--settle', type=float, default=0.0, help='Seconds to wait before grabbing')
    cli.add_argument('--size', help='Force WxH instead of the window size, e.g. 854x480')
    args = cli.parse_args()
    if args.settle:
        time.sleep(args.settle)
    found = windows(args.display, args.title)
    if not found:
        raise SystemExit(json.dumps({'error': 'window not found', 'display': args.display,
                                     'title': args.title}, ensure_ascii=False))
    ident, title = found[0]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path = args.out_dir / f'{args.tag}.png'
    capture(args.display, ident, path, args.size)
    print(json.dumps({'display': args.display, 'window': title, 'id': ident,
                      'path': str(path), 'bytes': path.stat().st_size}, ensure_ascii=False))


if __name__ == '__main__':
    main()
