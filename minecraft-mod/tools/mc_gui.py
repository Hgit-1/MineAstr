#!/usr/bin/env python3
"""Minimal X11 input/screenshot helper for driving the dev client.

``xdotool`` / ``wmctrl`` / ``ydotool`` are not installed on this machine, which
is why earlier build attempts reported that the client could not be driven
through its menus.  ``python-xlib`` is installed and the X server advertises
the XTEST extension, so real pointer/keyboard events are possible.

This tool is deliberately dumb: it does one action per invocation and prints
what it did.  Callers take a screenshot, look at it, then decide the next
action.  It never guesses coordinates on its own.

Usage:
    python3 tools/mc_gui.py shot out.png --display :99
    python3 tools/mc_gui.py click 400 300 --display :99
    python3 tools/mc_gui.py key Return --display :99
    python3 tools/mc_gui.py type "hello" --display :99
    python3 tools/mc_gui.py window --display :99        # geometry of the MC window
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# xwininfo prints:  0x200008 "Minecraft NeoForge* 1.21.1": ("..." "...")  854x480+213+272  +213+272
WINDOW = re.compile(r'^\s*(0x[0-9a-f]+)\s+"([^"\n]*)"(?::\s*\([^)\n]*\))?\s+'
                    r'(\d+)x(\d+)\+(-?\d+)\+(-?\d+)', re.MULTILINE)


def _display(name: str | None):
    from Xlib import display as xdisplay
    return xdisplay.Display(name or os.environ.get('DISPLAY') or ':0')


def window(display_name: str | None = None):
    """Return (id, title, width, height, x, y) for the Minecraft window."""
    env = {**os.environ, 'DISPLAY': display_name or os.environ.get('DISPLAY', ':0')}
    tree = subprocess.run(['xwininfo', '-root', '-tree'], env=env, text=True,
                          capture_output=True, check=True).stdout
    best = None
    for match in WINDOW.finditer(tree):
        ident, title, width, height, x, y = match.groups()
        if 'minecraft' not in title.lower():
            continue
        candidate = (ident, title, int(width), int(height), int(x), int(y))
        if best is None or candidate[2] * candidate[3] > best[2] * best[3]:
            best = candidate
    return best


def click(display_name: str | None, x: int, y: int, absolute: bool = True):
    from Xlib import X
    from Xlib.ext import xtest
    app = _display(display_name)
    if absolute:
        geo = window(display_name)
        if geo:
            # xwininfo reports the frame position; the client surface is the
            # same origin for an undecorated Xvfb root window.
            x, y = x + geo[4], y + geo[5]
    root = app.screen().root
    root.warp_pointer(x, y)
    app.sync()
    time.sleep(0.05)
    xtest.fake_input(app, X.MotionNotify, x=x, y=y)
    xtest.fake_input(app, X.ButtonPress, 1)
    app.sync()
    time.sleep(0.06)
    xtest.fake_input(app, X.ButtonRelease, 1)
    app.sync()
    return x, y


def key(display_name: str | None, name: str, hold: float = 0.0):
    from Xlib import X, XK
    from Xlib.ext import xtest
    app = _display(display_name)
    code = app.keysym_to_keycode(XK.string_to_keysym(name))
    if not code:
        raise SystemExit(f'no keycode for {name!r}')
    xtest.fake_input(app, X.KeyPress, code)
    app.sync()
    if hold:
        time.sleep(hold)
    xtest.fake_input(app, X.KeyRelease, code)
    app.sync()
    return code


SPECIAL = {' ': 'space', '\n': 'Return', '-': 'minus', '.': 'period', ',': 'comma',
           '_': 'underscore', '/': 'slash', ':': 'colon', "'": 'apostrophe'}


def type_text(display_name: str | None, text: str):
    from Xlib import X
    from Xlib.ext import xtest
    app = _display(display_name)
    shift = app.keysym_to_keycode(0xFFE1)
    for char in text:
        name = SPECIAL.get(char, char)
        code = app.keysym_to_keycode(__import__('Xlib.XK', fromlist=['XK']).string_to_keysym(name))
        if not code:
            continue
        needs_shift = char.isupper() or char in '_:"'
        if needs_shift:
            xtest.fake_input(app, X.KeyPress, shift)
        xtest.fake_input(app, X.KeyPress, code)
        xtest.fake_input(app, X.KeyRelease, code)
        if needs_shift:
            xtest.fake_input(app, X.KeyRelease, shift)
        app.sync()
        time.sleep(0.02)
    return len(text)


def shot(display_name: str | None, out: Path, size: str | None = None):
    env = {**os.environ, 'DISPLAY': display_name or os.environ.get('DISPLAY', ':0')}
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0']
    if size:
        args += ['-video_size', size]
    args += ['-i', env['DISPLAY'], '-frames:v', '1', str(out)]
    subprocess.run(args, env=env, check=True)
    return out


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--display', help='X display, e.g. :99 (default: $DISPLAY)')
    sub = cli.add_subparsers(dest='command', required=True)
    p = sub.add_parser('shot', help='grab one PNG of the root/window')
    p.add_argument('out', type=Path)
    p.add_argument('--size', help='WxH, e.g. 854x480')
    p = sub.add_parser('click', help='click at window-relative coordinates')
    p.add_argument('x', type=int)
    p.add_argument('y', type=int)
    p.add_argument('--screen', action='store_true', help='coordinates are absolute screen coordinates')
    p = sub.add_parser('key', help='press and release one keysym name')
    p.add_argument('name')
    p = sub.add_parser('type', help='type ASCII text')
    p.add_argument('text')
    sub.add_parser('window', help='print the Minecraft window geometry')
    args = cli.parse_args()
    if args.command == 'shot':
        shot(args.display, args.out, args.size)
        print(args.out)
    elif args.command == 'click':
        print('clicked', click(args.display, args.x, args.y, absolute=not args.screen))
    elif args.command == 'key':
        print('key', key(args.display, args.name))
    elif args.command == 'type':
        print('typed', type_text(args.display, args.text))
    elif args.command == 'window':
        print(window(args.display))


if __name__ == '__main__':
    sys.exit(main())
