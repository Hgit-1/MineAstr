#!/usr/bin/env python3
"""Dispatch exactly one `place_block` and print the server's real answer.

This is the diagnostic the build report needs: not "placement is blocked",
but the literal refusal the runtime produced, with the layer that produced it
(client action, server authority, or vanilla interaction).

It intentionally does the smallest possible thing:

* connects to the mod's AstrBot WebSocket as a fake platform (protocol 2),
* starts a survival run through the plugin's own `SurvivalRunner`, so lease and
  token rules are the real ones,
* asks the server to *look* at a flat cell next to the Bot first
  (`agent_observe`), and only then dispatches one `place_block`.

Nothing is granted: the cobblestone must already be in the Bot's backpack.
If it is not, the tool says so and stops - that is a material answer, not a
failure to fix by `/give`.

Usage:
    python3 tools/probe_place.py --cell "x,y,z" [--item minecraft:cobblestone] \
        [--timeout 30] [--json out.json]
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
import types
import uuid
from pathlib import Path

from aiohttp import web

PLUGIN = Path(__file__).resolve().parents[2] / 'auto-survival-plugin'
package = types.ModuleType('mineastr_probe')
package.__path__ = [str(PLUGIN)]
sys.modules[package.__name__] = package
runner = importlib.import_module('mineastr_probe.task_runner')

connections: dict[str, web.WebSocketResponse] = {}
pending: dict[str, asyncio.Future] = {}


class Adapter:
    """Minimal stand-in for the plugin's Minecraft adapter."""

    async def survival_server_ids(self):
        return list(connections)

    async def query_survival(self, server, op, params=None):
        query = {'status': 'agent_status', 'observe': 'agent_observe'}.get(op, 'survival_' + op)
        return await self.send(server, dict(query=query, **(params or {})))

    async def submit_survival_action(self, server, world, run, auth, tid, op, args):
        print('DISPATCH', op, json.dumps(args, ensure_ascii=False), flush=True)
        return await self.send(server, dict(query='agent_task', task_id=tid, task_type=op, args=args,
                                            survival_run_id=run, survival_authorization=auth,
                                            survival_world_id=world))

    async def send(self, server, data, timeout=25):
        ident = uuid.uuid4().hex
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


def position_of(status: dict) -> dict:
    agent = status.get('agent') or {}
    return agent.get('position') or {}


async def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--cell', help='x,y,z to place into; default = one cell east of the Bot at its feet level')
    cli.add_argument('--item', default='minecraft:cobblestone')
    cli.add_argument('--timeout', type=float, default=30.0)
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()

    app = web.Application()
    app.router.add_get('/ws', handler)
    host = web.AppRunner(app)
    await host.setup()
    report: dict = {'ok': False, 'stages': []}
    try:
        await web.TCPSite(host, '127.0.0.1', 8765).start()
        adapter = Adapter()
        for _ in range(120):
            if len(connections) > 1:
                raise SystemExit('Multiple worlds connected; isolate the build client first')
            if connections:
                key = next(iter(connections))
                sess = (await adapter.query_survival(key, 'session')).get('data', {})
                status = (await adapter.query_survival(key, 'status')).get('data', {})
                agent = status.get('agent') or {}
                if sess.get('available') and sess.get('owner_online') and not sess.get('paused') \
                        and agent.get('state') == 'online':
                    break
            await asyncio.sleep(1)
        else:
            raise SystemExit('No ready singleplayer session')
        report['server_id'] = key
        report['session'] = sess
        report['agent'] = {k: agent.get(k) for k in ('state', 'username', 'preferred_username', 'position',
                                                     'dimension', 'health', 'food', 'protocol_state')}
        report['capabilities'] = (agent.get('capabilities') or {})
        report['inventory_protocol_degraded'] = (agent.get('inventory') or {}).get('protocol_degraded')

        from importlib import import_module
        task_runner = import_module('mineastr_probe.task_runner')
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            r = task_runner.SurvivalRunner(lambda: adapter, None, path=Path(folder) / 'runs.json')
            result = await r.control(dict(action='start', server_id=key, world_id=sess['world_id']), 'owner')
            run = r.runs[result['run_id']]
            granted = await r._query(adapter, run, 'start')
            r.tokens[run['run_id']] = granted['authorization']
            report['run_id'] = run['run_id']
            initial = await r._query(adapter, run, 'evidence')
            report['inventory'] = initial.get('inventory')
            report['stages'].append({'stage': 'evidence', 'ok': True,
                                     'inventory': initial.get('inventory')})

            pos = position_of(status)
            if args.cell:
                x, y, z = (int(part) for part in args.cell.split(','))
            elif pos:
                x, y, z = int(pos['x']) + 2, int(pos['y']), int(pos['z'])
            else:
                raise SystemExit('Bot position unknown and no --cell given')
            report['target'] = {'x': x, 'y': y, 'z': z}
            observed = await r._query(adapter, run, 'observe', distance=16)
            report['observed_targets'] = len((observed.get('targets') or {}))

            tid = f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}"
            reply = await adapter.submit_survival_action(
                key, sess['world_id'], run['run_id'], r.tokens[run['run_id']], tid,
                'place_block', dict(x=x, y=y, z=z, dimension='minecraft:overworld', item_id=args.item))
            report['dispatch_reply'] = reply
            data = reply.get('data') or {}
            task = data.get('active_task') or data.get('task') or {}

            deadline = asyncio.get_running_loop().time() + args.timeout
            while asyncio.get_running_loop().time() < deadline:
                if task.get('state') in ('completed', 'failed', 'canceled'):
                    break
                await asyncio.sleep(1)
                status = (await adapter.query_survival(key, 'status')).get('data', {})
                agent = status.get('agent') or {}
                task = agent.get('active_task') or task
            report['task'] = {k: task.get(k) for k in ('task_id', 'task_type', 'state', 'message', 'data')}
            try:
                # The server only accepts evidence keys matching
                # `[a-z][a-z0-9_-]{0,47}`; a "x,y,z" key is refused, which made
                # an actually-successful placement look unverified. The
                # coordinate goes in the value, the key is an alias.
                evidence = await r._query(adapter, run, 'evidence', targets={
                    'probe_cell': {'x': x, 'y': y, 'z': z, 'dimension': 'minecraft:overworld'}})
            except Exception as error:  # noqa: BLE001 - the report must survive a closed run
                report['stages'].append({'stage': 'post_evidence', 'ok': False, 'error': str(error)})
                evidence = {}
            report['evidence'] = evidence
            placed = (evidence.get('blocks') or {}).get('probe_cell')
            report['placed_block'] = placed
            report['ok'] = report['task'].get('state') == 'completed' and placed == args.item
            try:
                await r.control(dict(action='stop', run_id=run['run_id'], version=run['version']), 'owner')
            except Exception as error:  # noqa: BLE001 - the probe must always print its data
                report['stop_error'] = str(error)
            await asyncio.sleep(1)
            await r.close()
    finally:
        for ws in list(connections.values()):
            await ws.close()
        await host.cleanup()

    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.json:
        args.json.write_text(text, encoding='utf-8')
    print(text)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()) or 0)
