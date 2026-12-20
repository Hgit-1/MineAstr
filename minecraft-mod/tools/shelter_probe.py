"""Live regression for the 35-cell shelter. Uses only the current survival lease."""
from __future__ import annotations


def blueprint(p, dx, dz):
    def cell(side, level, depth):
        return f"{p['x'] + dx * depth - dz * side},{p['y'] + level},{p['z'] + dz * depth + dx * side}"

    layers = [[cell(x, y, z) for z in (3, 2, 1) for x in (-1, 1, 0)
               if (x, y, z) != (0, 2, 2)] for y in range(4)]
    return layers, [cell(1, 0, 0), cell(0, 0, 0), cell(0, 1, 0)]


async def build_shelter(driver, runner, run, report=print, *, gather_from_empty=False):
    async def sample(**kwargs):
        return await runner._query(driver.adapter, run, 'evidence', **kwargs)

    def point(key, offset=0):
        x, y, z = map(int, key.split(','))
        return dict(x=x, y=y + offset, z=z, dimension='minecraft:overworld')

    state = await sample()
    inventory = state['inventory']
    material = 'minecraft:cobblestone'
    if gather_from_empty:
        # Dirt is a valid full construction block and needs no pre-seeded tool.
        # All 38 blocks (35 target cells + three temporary steps) must come
        # from normal digging/collection, verified by the server's inventory.
        if any(inventory.values()):
            raise RuntimeError('从零验收要求开局背包为空')
        if not state.get('stable_stance'):
            raise RuntimeError('采集前需要稳定站位')
        material = 'minecraft:dirt'
        gather = await driver.gather(runner, run, {material: 38})
        report('gather', gather)
        state = await sample()
        inventory = state['inventory']
        if gather['missing_after'] or inventory.get(material, 0) < 38:
            raise RuntimeError('正常采集未获足够材料；停止，未进入放置')
    if not state.get('stable_stance') or inventory.get(material, 0) < 35 or inventory.get('minecraft:dirt', 0) < 3:
        raise RuntimeError(f'需要稳定站位、35 个 {material} 和 3 泥土')
    for dx, dz in ((0, 1), (1, 0), (-1, 0), (0, -1)):
        layers, steps = blueprint(state['position'], dx, dz)
        plan = dict.fromkeys(sum(layers, []), material)
        ground = layers[0] + steps[:2]
        proof = await sample(targets={f'g{i}': point(k, -1) for i, k in enumerate(ground)})
        if len(proof.get('supports', [])) != len(ground):
            continue
        targets = {**plan, **dict.fromkeys(steps, 'minecraft:dirt')}
        air = await driver.evidence(runner, run, targets)
        if len(air) == 38 and all(v == 'minecraft:air' or v.endswith('_leaves') for v in air.values()):
            def distance(pair):
                target = point(pair[0])
                return sum((target[a] - state['position'][a]) ** 2 for a in 'xyz')

            for key, item in sorted(air.items(), key=distance):
                if item.endswith('_leaves'):
                    ok, why = await driver.edit(runner, run, 'dig_block', point(key), 'minecraft:air')
                    report('clear', key, ok, why)
                    if not ok:
                        raise RuntimeError(why)
            air = await driver.evidence(runner, run, targets)
        if len(air) == 38 and set(air.values()) == {'minecraft:air'}:
            break
    else:
        raise RuntimeError('没有可见、干燥、平整且无障碍的场地')

    async def place(key):
        ok, why = await driver.place(runner, run, key, plan.get(key, 'minecraft:dirt'))
        report('place', key, ok, why)
        if not ok:
            raise RuntimeError(why)

    async def climb(key):
        result = await driver.walk_to(runner, run, point(key, 1), tolerance=0, seconds=12)
        report('climb', key, result)
        if not result.get('ok'):
            raise RuntimeError('未确认到达安全站位')

    if (await sample())['position'] != state['position']:
        raise RuntimeError('清理后站位已改变，需要重新检查场地')
    for key in layers[0]:
        await place(key)
    await place(steps[0])
    await climb(steps[0])
    await place(steps[1])
    for key in layers[1]:
        await place(key)
    await place(steps[2])
    await climb(steps[2])
    for key in layers[2] + layers[3]:
        await place(key)
    actual = await driver.evidence(runner, run, plan)
    missing = [key for key, value in plan.items() if actual.get(key) != value]
    report('verified', 35 - len(missing), '/35', missing)
    if missing:
        raise RuntimeError('服务端未确认全部方块')
    return actual


async def main(world, port, *, gather_from_empty=False):
    """Run under client_broker against one isolated disposable world."""
    import asyncio
    import os
    import tempfile
    from pathlib import Path
    import build_loop as build

    app = build.web.Application()
    app.router.add_get('/ws', build.handler)
    host = build.web.AppRunner(app)
    await host.setup()
    adapter = build.Adapter()
    display = os.environ.get('DISPLAY', '')
    try:
        await build.web.TCPSite(host, '127.0.0.1', port).start()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = build.Session(display, root / 'client.log', world)
            info, _ = await session.wait_ready(adapter, 90)
            if info.get('world_name') != world:
                raise RuntimeError('存档名不匹配')
            driver = build.BuildRun(session, adapter, {}, root, display)
            runner = build.task_runner.SurvivalRunner(lambda: adapter, None, path=root / 'runs.json')
            try:
                result = await runner.control(dict(action='start', server_id=session.server_id,
                                                   world_id=session.world_id), 'owner')
                run = runner.runs[result['run_id']]
                granted = await runner._query(adapter, run, 'start')
                runner.tokens[run['run_id']] = granted['authorization']
                try:
                    await asyncio.sleep(2)
                    await build_shelter(driver, runner, run, gather_from_empty=gather_from_empty)
                finally:
                    await runner._query(adapter, run, 'stop')
            finally:
                await runner.close()
    finally:
        for ws in list(build.connections.values()):
            await ws.close()
        await host.cleanup()


if __name__ == '__main__':
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--world', required=True, help='Disposable save display name')
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--gather-from-empty', action='store_true', help='Require an empty inventory and gather all building blocks naturally')
    args = parser.parse_args()
    asyncio.run(main(args.world, args.port, gather_from_empty=args.gather_from_empty))
