#!/usr/bin/env python3
"""Read the server's own block table for arbitrary coordinates.

`place_block` decisions in this project must be based on what the *server* says
is at a cell, never on a client-side guess (the NeoForge session cannot decode
every block state).  This tool opens a survival run exactly like the plugin does
and reads cells through `survival_evidence`, printing a small grid plus, for
every air cell, which of its six neighbours offers a sturdy face.

Two read modes:
  --cells x,y,z x,y,z ...      explicit list
  --around x,y,z --radius 3    a cube around a point

Usage:
    python3 tools/read_blocks.py --around 32,69,-86 --radius 3
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

from aiohttp import web

PLUGIN = Path(__file__).resolve().parents[2] / 'auto-survival-plugin'
package = types.ModuleType('mineastr_read')
package.__path__ = [str(PLUGIN)]
sys.modules[package.__name__] = package
task_runner = importlib.import_module('mineastr_read.task_runner')

connections: dict[str, web.WebSocketResponse] = {}
pending: dict[str, asyncio.Future] = {}


class Adapter:
    async def survival_server_ids(self):
        return list(connections)

    async def query_survival(self, server, op, params=None):
        query = {'status': 'agent_status', 'observe': 'agent_observe'}.get(op, 'survival_' + op)
        return await self.send(server, dict(query=query, **(params or {})))

    async def submit_survival_action(self, *a, **k):
        raise RuntimeError('read-only tool')

    async def send(self, server, data, timeout=25):
        ident = __import__('uuid').uuid4().hex
        future = asyncio.get_running_loop().create_future()
        pending[ident] = future
        try:
            await connections[server].send_json(dict(type='query', message_id=ident, **data))
            return await asyncio.wait_for(future, timeout)
        finally:
            pending.pop(ident, None)


async def handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    server = None
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if data.get('type') == 'hello':
                server = data['server_id']
                connections[server] = ws
                await ws.send_json(dict(type='configuration', protocol=2, bot_display_name='AstrBot'))
            elif data.get('type') == 'query_result':
                future = pending.get(data.get('message_id'))
                if future and not future.done():
                    future.set_result(data)
    finally:
        if connections.get(server) is ws:
            connections.pop(server, None)
    return ws


AIR = {'minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'}


async def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--cells', nargs='*', default=[])
    cli.add_argument('--around')
    cli.add_argument('--radius', type=int, default=3)
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()

    cells = [tuple(int(p) for p in cell.split(',')) for cell in args.cells]
    if args.around:
        ax, ay, az = (int(p) for p in args.around.split(','))
        r = args.radius
        cells += [(x, y, z) for x in range(ax - r, ax + r + 1)
                  for y in range(ay - 2, ay + r + 1) for z in range(az - r, az + r + 1)]
    if not cells:
        raise SystemExit('需要 --cells 或 --around')

    app = web.Application()
    app.router.add_get('/ws', handler)
    host = web.AppRunner(app)
    await host.setup()
    report: dict = {'cells': {}}
    try:
        await web.TCPSite(host, '127.0.0.1', 8765).start()
        adapter = Adapter()
        for _ in range(120):
            if connections:
                key = next(iter(connections))
                sess = (await adapter.query_survival(key, 'session')).get('data', {})
                status = (await adapter.query_survival(key, 'status')).get('data', {})
                if sess.get('available') and sess.get('owner_online'):
                    break
            await asyncio.sleep(1)
        else:
            raise SystemExit('没有可用的单人世界会话')
        report['session_world'] = sess.get('world_id')
        report['agent'] = {k: (status.get('agent') or {}).get(k) for k in ('position', 'dimension', 'username')}
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            r = task_runner.SurvivalRunner(lambda: adapter, None, path=Path(folder) / 'runs.json')
            result = await r.control(dict(action='start', server_id=key, world_id=sess['world_id']), 'owner')
            run = r.runs[result['run_id']]
            granted = await r._query(adapter, run, 'start')
            r.tokens[run['run_id']] = granted['authorization']
            wanted = {}
            # The server only accepts target keys matching
            # `[a-z][a-z0-9_-]{0,47}`, so a comma-separated "x,y,z" key is
            # refused outright. run_build.py used exactly that key and every
            # evidence read came back as "Minecraft 拒绝请求或未返回确认".
            # Keys are therefore positional aliases; the coordinate travels in
            # the value.
            for start in range(0, len(cells), 24):
                chunk = cells[start:start + 24]
                targets = {f'c{index}': {'x': x, 'y': y, 'z': z, 'dimension': 'minecraft:overworld'}
                           for index, (x, y, z) in enumerate(chunk)}
                answer = await r._query(adapter, run, 'evidence', targets=targets)
                blocks = answer.get('blocks') or {}
                for index, (x, y, z) in enumerate(chunk):
                    value = blocks.get(f'c{index}')
                    name = value if isinstance(value, str) else (value or {}).get('name')
                    if name is not None:
                        report['cells'][f'{x},{y},{z}'] = name
            report['inventory'] = (await r._query(adapter, run, 'evidence')).get('inventory')
            try:
                await r.control(dict(action='stop', run_id=run['run_id'], version=run['version']), 'owner')
            except Exception as error:  # noqa: BLE001
                report['stop_error'] = str(error)
            await asyncio.sleep(1)
            await r.close()
    finally:
        for ws in list(connections.values()):
            await ws.close()
        await host.cleanup()

    solid = {cell for cell, name in report['cells'].items() if name and name not in AIR}
    usable = []
    for cell, name in report['cells'].items():
        if name not in AIR:
            continue
        x, y, z = (int(p) for p in cell.split(','))
        faces = [f'{x + dx},{y + dy},{z + dz}' for dx, dy, dz in
                 ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))]
        support = [f for f in faces if f in solid]
        if support:
            usable.append({'cell': cell, 'support': support})
    report['placeable'] = usable
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    print('agent:', json.dumps(report['agent'], ensure_ascii=False))
    print('inventory:', json.dumps(report['inventory'], ensure_ascii=False))
    for cell in sorted(report['cells']):
        print(f'  {cell:>14}  {report["cells"][cell]}')
    print('placeable air cells:', len(usable))
    for entry in usable[:12]:
        print('  ', entry['cell'], '<-', ','.join(entry['support']))
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
