#!/usr/bin/env python3
"""Long-running read-only video server on 127.0.0.1:8939.

``publish_video.py`` is a one-shot probe: it starts a server, checks a URL and
exits.  That leaves every published link dead between rounds, which is what
happened after the 22:01 reboot.  This is the resident counterpart.

Design rules:

* It only ever *reads* ``run/publish/`` and ``runtime-state/recordings/``.
  No file is created, renamed or deleted here, so existing links keep working
  and a new recording is picked up by dropping the file into either directory.
  The second root exists because the current night's recordings must not live
  in ``/tmp`` (tmpfs): a reboot there invalidated links already handed out.
* The URL is the file name (``/run59-iron-pickaxe.mp4``), which is the form
  already recorded in SURVIVAL-ACCEPTANCE.md and docs/.
* Range requests are answered with 206 by aiohttp's ``FileResponse``; the
  player needs that to seek.
"""
from __future__ import annotations

import argparse
import html
import socket
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
PUBLISH = ROOT / 'run' / 'publish'
VIDEO_SUFFIXES = {'.mp4', '.m4v', '.webm'}


def roots():
    """Directories to serve, in order.

    ``run/publish`` holds the reviewed, permanent videos recorded in
    SURVIVAL-ACCEPTANCE.md.  ``runtime-state/recordings`` holds the current
    night's recordings; it lives in the worktree rather than ``/tmp`` so a
    reboot cannot orphan a link that was already handed out.
    """
    import runtime_paths
    candidates = [PUBLISH, runtime_paths.output_dir()]
    return [path for path in candidates if path.is_dir()]

INDEX = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MineAstr 录像</title>
<style>
body {{ margin:0; background:#111; color:#ddd; font:15px/1.6 system-ui; }}
main {{ max-width:60rem; margin:auto; padding:1.5rem; }}
h1 {{ font-size:1.3rem; }}
li {{ margin:.35rem 0; }}
a {{ color:#8fd3ff; }}
p.note {{ color:#9aa; font-size:.9rem; }}
</style>
<main>
<h1>MineAstr 录像（{count}）</h1>
<p class="note">只读静态映射：{root}</p>
<ul>{items}</ul>
</main></html>
"""


def videos(folders=None):
    found = []
    for folder in (folders or roots()):
        if not folder.is_dir():
            continue
        found += [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES]
    return sorted(found, key=lambda p: (p.name, str(p)))


async def index(_request):
    items = ''.join(
        f'<li><a href="/{html.escape(p.name)}">{html.escape(p.name)}</a> '
        f'— {p.stat().st_size:,} 字节</li>' for p in videos())
    listing = ', '.join(str(path) for path in roots())
    return web.Response(text=INDEX.format(count=len(videos()), root=listing, items=items),
                        content_type='text/html')


def resolve(name: str) -> Path | None:
    if '/' in name or '\\' in name or name.startswith('.'):
        return None
    for folder in roots():
        path = (folder / name)
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES:
            return path.resolve()
    return None


async def video(request):
    path = resolve(request.match_info['name'])
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={'Cache-Control': 'no-store'})


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--port', type=int, default=8939)
    cli.add_argument('--host', default='127.0.0.1')
    args = cli.parse_args()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((args.host, args.port)) == 0:
            raise SystemExit(f'port {args.port} already in use; refusing to replace it')
    app = web.Application()
    app.router.add_get('/', index)
    app.router.add_get('/{name}', video)
    print(f'publish server http://{args.host}:{args.port}/ roots={roots()} files={len(videos())}',
          flush=True)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == '__main__':
    main()
