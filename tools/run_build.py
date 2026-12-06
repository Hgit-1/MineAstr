#!/usr/bin/env python3
"""Drive the 3x3 shelter build through the real server authority.

This is the in-game counterpart of ``tools/build_eval.py``.  The offline tool
proves a *plan* is internally consistent; this one asks the Minecraft server to
place the blocks and then reads the result back from the server.

Evidence rules, deliberately the same as the survival runs:

* nothing is given to the agent: the cobblestone must already be in its
  backpack, gathered by the run itself (pass ``--require-inventory`` to refuse
  a start otherwise);
* every placed cell is confirmed by re-reading the block from the server, not
  by trusting the action receipt;
* the only pixels used for scoring come from ``capture_build_shots.py``, which
  just grabs the window - no compositing.

It drives the same WebSocket the plugin uses (8765) and reuses the plugin's own
``SurvivalRunner`` for authorisation, so the same lease/expiry rules apply.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
import tempfile
import types
import uuid
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / 'auto-survival-plugin'
TASKS = Path(__file__).resolve().parent / 'build_tasks.py'

from aiohttp import web  # noqa: E402

package = types.ModuleType('mineastr_build')
package.__path__ = [str(PLUGIN)]
sys.modules[package.__name__] = package
runner = importlib.import_module('mineastr_build.task_runner')
observed_targets = getattr(runner, 'observed_targets', None)
if observed_targets is None:
    import importlib as _il
    observed_targets = _il.import_module('mineastr_build.task_graph').observed_targets

connections: dict[str, web.WebSocketResponse] = {}
pending: dict[str, asyncio.Future] = {}


class Adapter:
    async def survival_server_ids(self):
        return list(connections)

    async def query_survival(self, server, op, params=None):
        query = {'status': 'agent_status', 'observe': 'agent_observe'}.get(op, 'survival_' + op)
        return await self.send(server, dict(query=query, **(params or {})))

    async def submit_survival_action(self, server, world, run, auth, tid, op, args):
        print('DISPATCH', op, json.dumps(args, ensure_ascii=False)[:160], flush=True)
        return await self.send(server, dict(query='agent_task', task_id=tid, task_type=op, args=args,
                                            survival_run_id=run, survival_authorization=auth,
                                            survival_world_id=world))

    async def send(self, server, data):
        ident = __import__('uuid').uuid4().hex
        future = asyncio.get_running_loop().create_future()
        pending[ident] = future
        try:
            await connections[server].send_json(dict(type='query', message_id=ident, **data))
            return await asyncio.wait_for(future, 20)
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
            if data['type'] == 'hello':
                server = data['server_id']
                connections[server] = ws
                await ws.send_json(dict(type='configuration', protocol=2, bot_display_name='AstrBot'))
            elif data['type'] == 'query_result':
                future = pending.get(data.get('message_id'))
                if future and not future.done():
                    future.set_result(data)
    finally:
        if connections.get(server) is ws:
            connections.pop(server, None)
    return ws


def load_task(name: str):
    sys.path.insert(0, str(TASKS.parent))
    import build_tasks
    tasks = build_tasks.load_tasks()
    for task in tasks:
        if task['name'] == name:
            return task
    raise SystemExit(f'no such build task: {name} (have {[t["name"] for t in tasks]})')


async def blocks(adapter, server, run, cells):
    """Ask the server what is actually at each cell.

    The only acceptable answer is the server's own block table: it comes back
    inside the same ``survival_evidence`` payload the survival runs use for
    their milestone proof, keyed by the target cell.
    """
    keys = list(cells)
    got = {}
    for start in range(0, len(keys), 12):
        chunk = keys[start:start + 12]
        targets = {}
        for key in chunk:
            x, y, z = (int(part) for part in key.split(','))
            targets[key] = {"x": x, "y": y, "z": z, "dimension": 'minecraft:overworld',
                            "name": cells[key]}
        reply = await adapter.query_survival(server, 'evidence', dict(
            run_id=run['run_id'], world_id=run['world_id'], targets=targets))
        data = reply.get('data') or {}
        for key, value in (data.get('blocks') or {}).items():
            got[key] = value if isinstance(value, str) else (value or {}).get('name')
    return got


async def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--task', default='shelter-3x3')
    cli.add_argument('--require-inventory', action='store_true',
                     help='refuse to start unless the backpack already holds every block the task needs')
    cli.add_argument('--out', type=Path, default=Path('/tmp/mineastr-build-run.json'))
    args = cli.parse_args()
    task = load_task(args.task)

    app = web.Application()
    app.router.add_get('/ws', handler)
    host = web.AppRunner(app)
    await host.setup()
    try:
        await web.TCPSite(host, '127.0.0.1', 8765).start()
        adapter = Adapter()
        for _ in range(90):
            if len(connections) > 1:
                raise SystemExit('Multiple worlds are connected; isolate the build client first')
            if connections:
                k = next(iter(connections))
                sess = (await adapter.query_survival(k, 'session')).get('data', {})
                status = (await adapter.query_survival(k, 'status')).get('data', {}).get('agent', {})
                if sess.get('available') and sess.get('owner_online') and not sess.get('paused') \
                        and status.get('state') == 'online':
                    break
            await asyncio.sleep(1)
        else:
            raise SystemExit('No ready singleplayer')

        with tempfile.TemporaryDirectory() as folder:
            r = runner.SurvivalRunner(lambda: adapter, None, path=Path(folder) / 'runs.json')
            result = await r.control(dict(action='start', server_id=k, world_id=sess['world_id']), 'owner')
            run = r.runs[result['run_id']]
            print('RUN', run['run_id'], sess['world_id'], flush=True)
            granted = await r._query(adapter, run, 'start')
            r.tokens[run['run_id']] = granted['authorization']
            initial = await r._query(adapter, run, 'evidence')
            inventory = initial.get('inventory') or {}
            print('INITIAL inventory', json.dumps(inventory, ensure_ascii=False), flush=True)
            need = task.get('inventory') or {}
            async def gather_cobblestone(need):
                """Mine and pick up `need` cobblestone through the server, no gifts."""
                got = 0
                for _ in range(need * 3):
                    have = (await r._query(adapter, run, 'evidence')).get('inventory', {})
                    got = have.get('minecraft:cobblestone', 0)
                    if got >= need:
                        break
                    seen = observed_targets(await r._query(adapter, run, 'observe', distance=16))
                    stone = next((key for key, t in seen.items()
                                  if t.get('name', '').endswith('stone')
                                  and not t.get('name', '').endswith('cobblestone')), None)
                    if stone is None:
                        print('GATHER no visible stone face', flush=True)
                        break
                    target = seen[stone]
                    base = {'x': target['x'], 'y': target['y'], 'z': target['z'],
                            'dimension': target['dimension']}
                    reply = await adapter.submit_survival_action(
                        k, sess['world_id'], run['run_id'], r.tokens[run['run_id']],
                        f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}",
                        'dig_block', base)
                    data = reply.get('data') or {}
                    taskobj = data.get('active_task') or (data.get('task') if isinstance(data.get('task'), dict) else None) \
                        or (data.get('agent') or {}).get('active_task') or {}
                    print('GATHER dig', stone, 'reply_keys=', sorted(data)[:8],
                          'state=', taskobj.get('state'), flush=True)
                    await asyncio.sleep(1.5)
                    reply = await adapter.submit_survival_action(
                        k, sess['world_id'], run['run_id'], r.tokens[run['run_id']],
                        f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}",
                        'collect_items', dict(item_id='minecraft:cobblestone', max_count=need, radius=8))
                    await asyncio.sleep(2)
                have = (await r._query(adapter, run, 'evidence')).get('inventory', {})
                return have.get('minecraft:cobblestone', 0)

            need_cobble = sum(1 for want in task['cells'].values()
                              if want == 'minecraft:cobblestone')
            if args.require_inventory and inventory.get('minecraft:cobblestone', 0) < need_cobble:
                print(f'GATHER need {need_cobble} cobblestone, have '
                      f"{inventory.get('minecraft:cobblestone', 0)}", flush=True)
                gathered = await gather_cobblestone(need_cobble)
                report_inventory_after = (await r._query(adapter, run, 'evidence')).get('inventory', {})
                print('GATHER result', gathered, json.dumps(report_inventory_after, ensure_ascii=False),
                      flush=True)
                if gathered < need_cobble:
                    raise SystemExit(f'could only gather {gathered} of {need_cobble} cobblestone')
            if args.require_inventory:
                missing = {item: count for item, count in need.items()
                           if inventory.get(item, 0) < count}
                if missing:
                    raise SystemExit(f'backpack is missing {missing}; gather it first')

            report = {'task': task['name'], 'run_id': run['run_id'],
                      'world_id': sess['world_id'], 'inventory_before': inventory, 'cobblestone_needed': sum(1 for want in task['cells'].values() if want == 'minecraft:cobblestone'),
                      'nodes': [], 'cells': {}, 'verified': False}

            async def place(node, step):
                """One authorised place_block, confirmed by re-reading the server."""
                target = step['target']
                x, y, z = (int(part) for part in target.split(','))
                reply = await adapter.submit_survival_action(
                    k, sess['world_id'], run['run_id'], r.tokens[run['run_id']],
                    f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}",
                    'place_block',
                    dict(x=x, y=y, z=z, dimension='minecraft:overworld', item_id=step['item'],
                         station=2))
                state = ((reply.get('data') or {}).get('active_task') or {}).get('state')
                seen = await blocks(adapter, k, run, {target: step['item']})
                ok = seen.get(target) == step['item']
                print('PLACE', target, step['item'], 'state=', state, 'server=', seen.get(target),
                      'ok=', ok, flush=True)
                return ok

            for node in task['nodes']:
                if node['id'] == 'approach':
                    continue  # the Bot is already beside the site; placement is what we measure
                failures = 0
                for step in node['actions']:
                    if step['op'] != 'place_block':
                        continue
                    if await place(node['id'], step):
                        report['cells'][step['target']] = step['item']
                    else:
                        failures += 1
                report['nodes'].append({'id': node['id'], 'placed': len(node['actions']) - failures,
                                        'failed': failures})
            final = await blocks(adapter, k, run, task['cells'])
            report['server_blocks'] = final
            present = sum(1 for key, want in task['cells'].items() if final.get(key) == want)
            report['cells_present'] = present
            report['cells_expected'] = len(task['cells'])
            report['verified'] = present == len(task['cells'])
            await r.control(dict(action='stop', run_id=run['run_id'], version=run['version']), 'owner')
            await asyncio.sleep(2)
            await r.close()
    finally:
        for ws in list(connections.values()):
            await ws.close()
        await host.cleanup()
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print('RESULT', json.dumps({k: report[k] for k in ('cells_present', 'cells_expected', 'verified')},
                               ensure_ascii=False), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
