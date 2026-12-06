#!/usr/bin/env python3
"""Resident read-only task-graph page on 127.0.0.1:8938.

The AstrBot plugin already renders the live plan graph in ``views/task-graph``,
but that page needs the AstrBot host (``window.AstrBotPluginView``) and a
running plugin.  During an unattended recording there is no host, so this
server reproduces the same picture from the snapshot the demo driver writes to
``auto-survival-plugin/runtime-state/flow-state.json`` (``DEMO_GRAPH_SNAPSHOT``).
That path is inside the worktree because ``/tmp`` is tmpfs on this machine and
a reboot used to leave this page with nothing to read.

It deliberately reuses the plugin's own ``flow.js`` (layout + ``data-trace``
highlighting) and ``style.css`` instead of re-implementing the drawing, so the
web page and the video overlay describe the same thing.  The snapshot file is
read on every request; the page polls ``/state`` once a second.

Nothing here writes to the snapshot or to the plugin tree.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
from pathlib import Path

from aiohttp import web

MOD_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_VIEWS = MOD_ROOT.parent / 'auto-survival-plugin' / 'views' / 'task-graph'
sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_paths  # noqa: E402

# Default: the persistent snapshot inside the plugin worktree.  ``/tmp`` is
# tmpfs here, so a snapshot written there disappears on reboot and the page has
# nothing to show.  ``--state`` still overrides it.
STATE = runtime_paths.flow_state_path()

PAGE = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MineAstr 生存任务图（实时快照）</title>
<link rel="stylesheet" href="/style.css">
<style>
body{margin:0}main{max-width:72rem;margin:auto;padding:1rem}
#meta{color:var(--muted);font-size:.9rem}
.flow-scroll svg{max-width:none}
</style>
</head><body><main>
<p class="eyebrow">MINEASTR / 实验功能</p>
<h1>生存任务图</h1>
<p id="meta">等待快照…</p>
<section id="runs" aria-label="运行记录"></section>
</main>
<script type="module">
import {drawFlow} from '/flow.js';
const labels = {
  running:'运行中',pausing:'正在暂停',paused:'已暂停',stopping:'正在停止',finishing:'正在核验结束',
  stopped:'已停止',completed:'已完成',blocked:'已阻塞',pending:'等待依赖',recovering:'正在核对未决动作',
  active:'执行或核验中',verified:'已核验',held:'已挂起',canceled:'已取消',done:'已完成本轮',
};
const runs = document.querySelector('#runs');
const meta = document.querySelector('#meta');
function el(tag, text, className){const n=document.createElement(tag); if(text!=null)n.textContent=String(text); if(className)n.className=className; return n;}
function render(data){
  const run = (data.runs || [])[0];
  if (!run) { meta.textContent = '快照里没有运行记录'; runs.replaceChildren(); return; }
  const running = !['completed','stopped','blocked','failed'].includes(run.state);
  meta.textContent = `运行 ${run.run_id} · ${labels[run.state] ?? run.state} · ${run.nodes.length} 个节点`;
  const box = el('section', null, 'run');
  const head = el('div', null, 'run-heading');
  head.append(el('h2', run.goal || '目标'), el('span', labels[run.state] ?? run.state, 'badge'));
  const scroll = el('div', null, 'flow-scroll');
  scroll.append(drawFlow(run.nodes, labels, running));
  box.append(head, scroll);
  runs.replaceChildren(box);
}
async function tick(){
  try {
    const response = await fetch('/state', {cache:'no-store'});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    render(await response.json());
    meta.dataset.ok = 'true';
  } catch (error) {
    meta.textContent = `快照不可用（${error.message}），继续重试…`;
  }
  setTimeout(tick, 1000);
}
tick();
</script></body></html>
"""


async def index(_request):
    return web.Response(text=PAGE, content_type='text/html')


async def state(_request):
    try:
        payload = STATE.read_text()
        json.loads(payload)  # reject a half-written snapshot rather than serve it
    except (OSError, ValueError) as error:
        raise web.HTTPServiceUnavailable(text=f'snapshot unavailable: {error}')
    return web.Response(text=payload, content_type='application/json',
                        headers={'Cache-Control': 'no-store'})


async def asset(request):
    name = request.match_info['name']
    if name not in {'flow.js', 'style.css'}:
        raise web.HTTPNotFound()
    path = PLUGIN_VIEWS / name
    if not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={'Cache-Control': 'no-store'})


def main():
    global STATE
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--port', type=int, default=8938)
    cli.add_argument('--host', default='127.0.0.1')
    cli.add_argument('--state', type=Path, default=STATE)
    args = cli.parse_args()
    STATE = args.state
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((args.host, args.port)) == 0:
            raise SystemExit(f'port {args.port} already in use; refusing to replace it')
    app = web.Application()
    app.router.add_get('/', index)
    app.router.add_get('/state', state)
    app.router.add_get('/{name}', asset)
    print(f'task graph http://{args.host}:{args.port}/ state={STATE}', flush=True)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == '__main__':
    main()
