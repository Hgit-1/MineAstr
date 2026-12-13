#!/usr/bin/env python3
"""Report the live server view of the cells around the Bot.

The build workstream needs a factual map of the ground before deciding whether a
refusal is a real obstruction or a rule that misfires.  This prints, straight
from the mod's `agent_observe` payload:

* the Bot's position, dimension and held/backpack contents,
* every observed block within `--distance`, grouped per cell,
* for each candidate target cell, whether it is air and which neighbour offers
  a sturdy face, which is exactly what `place_block` requires.

Usage:
    python3 tools/observe_ground.py [--distance 12] [--json out.json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from aiohttp import web

connections: dict[str, web.WebSocketResponse] = {}
pending: dict[str, asyncio.Future] = {}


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


async def ask(ws, payload, timeout=20):
    ident = uuid.uuid4().hex
    future = asyncio.get_running_loop().create_future()
    pending[ident] = future
    try:
        await ws.send_json(dict(type='query', message_id=ident, **payload))
        return await asyncio.wait_for(future, timeout)
    finally:
        pending.pop(ident, None)


async def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--distance', type=int, default=12)
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()

    app = web.Application()
    app.router.add_get('/ws', handler)
    host = web.AppRunner(app)
    await host.setup()
    report: dict = {}
    try:
        await web.TCPSite(host, '127.0.0.1', 8765).start()
        for _ in range(120):
            if connections:
                break
            await asyncio.sleep(1)
        else:
            raise SystemExit('No Minecraft platform connected')
        ws = next(iter(connections.values()))
        status = (await ask(ws, dict(query='agent_status'))).get('data', {})
        agent = status.get('agent') or {}
        report['position'] = agent.get('position')
        report['dimension'] = agent.get('dimension')
        report['health'] = agent.get('health')
        report['food'] = agent.get('food')
        inventory = (await ask(ws, dict(query='agent_observe', distance=args.distance))).get('data', {})
        targets = inventory.get('targets') or {}
        report['observed'] = len(targets)
        report['blocks'] = targets
        fp = f"{int(float(agent['position']['x']))},{int(float(agent['position']['y']))},{int(float(agent['position']['z']))}"
        report['feet_cell'] = fp
        # A place target is usable when it is air and at least one 6-neighbour
        # is a full block: that is the reference face mineflayer needs.
        solid = {key for key, value in targets.items()
                 if str(value.get('name', '')).split('/')[0] not in
                 ('air', 'cave_air', 'void_air', 'water', 'short_grass', 'tall_grass')}
        candidates = []
        for key, value in targets.items():
            if str(value.get('name')) not in ('air', 'cave_air', 'void_air'):
                continue
            x, y, z = (int(part) for part in key.split(','))
            faces = [f'{x + dx},{y + dy},{z + dz}' for dx, dy, dz in
                     ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))]
            support = [f for f in faces if f in solid]
            if support:
                candidates.append({'cell': key, 'name': value.get('name'), 'support': support})
        report['placeable_now'] = candidates[:40]
        report['placeable_count'] = len(candidates)
    finally:
        for ws in list(connections.values()):
            await ws.close()
        await host.cleanup()

    text = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    if args.json:
        args.json.write_text(text, encoding='utf-8')
    print(json.dumps({k: report.get(k) for k in ('position', 'feet_cell', 'observed', 'placeable_count')},
                     ensure_ascii=False))
    print('candidates:', json.dumps(report.get('placeable_now', [])[:12], ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
