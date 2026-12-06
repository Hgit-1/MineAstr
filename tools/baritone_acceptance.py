#!/usr/bin/env python3
"""Private two-client Baritone movement smoke test; no survival benchmark credit."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from aiohttp import web
import client_command
import demo_driver as bridge
import prepare_world
import round_client

ROOT = Path(__file__).resolve().parents[1]
WORLD = 'Baritone Movement Fixture'
IRON_WORLD = 'Baritone Random Iron'
IRON_PICKAXE = 'minecraft:iron_pickaxe'
NAME = 'AstrBot'
BOT_ID = str(uuid.UUID(bytes=hashlib.md5(f'OfflinePlayer:{NAME}'.encode()).digest(), version=3))


def natural_run_fingerprint(out: Path, jar_name: str) -> dict[str, str]:
    """Fingerprint the loaded dev classes, planner, and Baritone jar separately."""
    classes = ROOT / 'build' / 'classes' / 'java' / 'main'
    sources = {
        'java_classes': (classes, list(classes.rglob('*.class'))),
        'survival_planner': (bridge.PLUGIN, list(bridge.PLUGIN.glob('*.py'))),
        'baritone_jar': (out / 'bot' / 'mods', [out / 'bot' / 'mods' / jar_name]),
        'harness': (ROOT / 'tools', [Path(__file__).resolve(), Path(bridge.__file__).resolve()]),
    }
    hashes = {}
    for name, (root, paths) in sources.items():
        if not paths:
            raise RuntimeError(f'Missing files for runtime fingerprint: {name}')
        digest = hashlib.sha256()
        for file in sorted(paths):
            digest.update(file.relative_to(root).as_posix().encode() + b'\x00')
            digest.update(hashlib.sha256(file.read_bytes()).digest())
        hashes[name] = digest.hexdigest()
    return hashes


def prepare(out: Path, jar: Path, port: int, *, random_iron=False, water=False, workstations=False, seed=None,
            replay_spawn=None):
    if replay_spawn is not None and (not random_iron or seed is None):
        raise ValueError('A replay spawn requires a fixed natural-world seed')
    if seed is not None and not random_iron:
        raise ValueError('A replay seed requires the natural-world mode')
    if random_iron and (water or workstations):
        raise ValueError('Prepared fixtures must use a separate world')
    out.mkdir(parents=True, exist_ok=False)
    source = ROOT / 'run-main'
    for role in ('host', 'bot'):
        game = out / role
        round_client.prepare_game_dir(game, source, port)
        mods = game / 'mods'
        if mods.is_symlink():
            mods.unlink()
        mods.mkdir(exist_ok=True)
        if role == 'bot':
            shutil.copy2(jar, mods / jar.name)
        # Fresh defaults for each fixture; never touch the installed game.
        options = game / 'options.txt'
        if options.exists():
            text = options.read_text()
            text = re.sub(r'^pauseOnLostFocus:.*$', 'pauseOnLostFocus:false', text, flags=re.M)
            text = re.sub(r'^renderDistance:.*$', 'renderDistance:6', text, flags=re.M)
            options.write_text(text)
    prepare_world.SAVES = source / 'saves'
    if random_iron:
        settings = prepare_world.prepare('Round 106', IRON_WORLD, 'easy', 1000, seed, out / 'host' / 'saves')
        settings['random_seed'] = seed is None
        level = Path(settings['path'])
        data = prepare_world.root_data(prepare_world.load_level(level))
        if replay_spawn is not None:
            # World spawn uses the heightmap, which may put a player on a tree
            # over the original start. Seed just the offline Bot's saved position
            # (no items or effects); verify the actual start before authorization.
            tag = prepare_world.Tag
            players = level.parent / 'playerdata'
            players.mkdir(exist_ok=True)
            x, y, z = replay_spawn
            prepare_world.save_level(players / f'{BOT_ID}.dat', {
                'DataVersion': data['DataVersion'], 'Dimension': tag(8, 'minecraft:overworld'),
                'Pos': tag(9, (6, [x + .5, float(y), z + .5])),
            })
            settings['replay_spawn'] = dict(zip('xyz', replay_spawn))
        generator = data['WorldGenSettings'].value['dimensions'].value['minecraft:overworld'].value['generator'].value
        if generator['type'].value != 'minecraft:noise' or (level.parent / 'datapacks').exists() and any((level.parent / 'datapacks').iterdir()):
            raise RuntimeError('Random iron diagnostic requires natural terrain and no world datapacks')
        return settings
    prepare_world.prepare('Round 106', WORLD, 'peaceful', None, None, out / 'host' / 'saves')
    level = out / 'host' / 'saves' / WORLD / 'level.dat'
    root = prepare_world.load_level(level)
    data = prepare_world.root_data(root)
    tag = prepare_world.Tag
    settings = {'biome': tag(8, 'minecraft:plains'), 'lakes': tag(1, 0), 'features': tag(1, 0),
                'structure_overrides': tag(9, (8, [])), 'layers': tag(9, (10, [
                    {'height': tag(3, h), 'block': tag(8, 'minecraft:' + block)}
                    for h, block in [(1, 'bedrock'), (12, 'dirt'), (1, 'grass_block')]
                ]))}
    data['WorldGenSettings'].value['dimensions'].value['minecraft:overworld'].value['generator'] = tag(10, {
        'type': tag(8, 'minecraft:flat'), 'settings': tag(10, settings)})
    prepare_world.save_level(level, root)
    # Put one grass block above the floor, so its vanilla drop stays on an
    # exposed surface instead of sometimes hiding in a one-block hole.
    pack = level.parent / 'datapacks' / 'baritone-fixture'
    functions = pack / 'data' / 'baritone_fixture' / 'function'
    tags = pack / 'data' / 'minecraft' / 'tags' / 'function'
    functions.mkdir(parents=True)
    tags.mkdir(parents=True)
    (pack / 'pack.mcmeta').write_text(json.dumps({'pack': {'pack_format': 48, 'description': 'Baritone acceptance geometry only'}}))
    (tags / 'tick.json').write_text(json.dumps({'values': ['baritone_fixture:tick']}))
    (functions / 'tick.mcfunction').write_text(
        'execute as @a[name=FixtureOwner,tag=!baritone_fixture_ready,limit=1] if loaded 2 -50 0 if loaded -20 -50 0 run function baritone_fixture:setup\n'
        'execute as @a[name=AstrBot,tag=!baritone_fixture_wood,x=-22.5,y=-50,z=0.5,distance=..0.85] run function baritone_fixture:wood\n'
        'execute as @a[name=AstrBot,tag=!baritone_fixture_stone,x=-24.5,y=-50,z=3.5,distance=..0.85] run function baritone_fixture:stone\n')
    (functions / 'setup.mcfunction').write_text(
        'setblock 2 -50 0 minecraft:grass_block\n'
        'setblock -21 -49 0 minecraft:iron_ore\n'
        'setblock -20 -49 0 minecraft:deepslate_iron_ore\n'
        'setblock -19 -49 0 minecraft:iron_ore\n'
        'fill -21 -50 -1 -19 -49 -1 minecraft:stone\n'
        'fill -21 -50 1 -19 -49 1 minecraft:stone\n'
        'fill -21 -48 0 -19 -48 0 minecraft:stone\n'
        'tag @s add baritone_fixture_ready\n')
    (functions / 'wood.mcfunction').write_text(
        'item replace entity @s hotbar.0 with minecraft:wooden_pickaxe\ntag @s add baritone_fixture_wood\n')
    (functions / 'stone.mcfunction').write_text(
        'item replace entity @s hotbar.3 with minecraft:stone_pickaxe\ntag @s add baritone_fixture_stone\n')
    if workstations:
        # Seed ingredients, never iron or a finished workstation. The iron
        # still comes from the ordinary dig/pickup fixture in this same run.
        with (functions / 'stone.mcfunction').open('a') as ingredients:
            ingredients.write('give @s minecraft:oak_planks 7\ngive @s minecraft:stick 2\n'
                              'give @s minecraft:cobblestone 8\n')
    if water:
        with (functions / 'setup.mcfunction').open('a') as setup:
            setup.write(
                'fill 11 -55 2 26 -55 8 minecraft:stone\n'
                'fill 11 -54 2 26 -51 8 minecraft:water\n'
                'fill 10 -54 1 27 -51 1 minecraft:stone\n'
                'fill 10 -54 9 27 -51 9 minecraft:stone\n'
                'fill 10 -54 2 10 -51 8 minecraft:stone\n'
                'fill 27 -54 2 27 -51 8 minecraft:stone\n')
        with (functions / 'tick.mcfunction').open('a') as tick:
            tick.write(
                'execute as @a[name=AstrBot,tag=!water_start] run tp @s 8.5 -50 5.5 -90 0\n'
                'tag @a[name=AstrBot,tag=!water_start] add water_start\n')


async def run(out: Path, port: int, *, water=False, workstations=False, random_world=None, stop_at='iron_pickaxe',
              runtime_jar: str | None = None):
    class FixtureAdapter(bridge.Adapter):
        async def send(self, server, data):
            reply = await super().send(server, data)
            uid = str(data.get('task_id', ''))
            iron = report.get('scheduler_iron', {})
            if iron.get('run_id') and uid.startswith(f'surv-{iron["run_id"]}-'):
                result = reply.get('data', {})
                if reply.get('ok') is False or result.get('ok') is False:
                    args = data.get('args', {})
                    iron.setdefault('refusals', []).append({'op': data.get('task_type'), 'seek': args.get('seek'),
                                                            'result': result or reply})
            return reply

    adapter = FixtureAdapter()
    app = web.Application()
    app.router.add_get('/ws', bridge.handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', port).start()
    processes = []
    world = IRON_WORLD if random_world else WORLD
    report = {'bot_uuid': BOT_ID, 'world_name': world, 'checks': {}}
    if random_world:
        if not runtime_jar:
            raise ValueError('Natural runs need the installed Baritone jar name')
        report['world_settings'] = random_world
        report['backend'] = 'baritone'
        report['runtime_fingerprint'] = natural_run_fingerprint(out, runtime_jar)
    base = client_command.base_argv()
    if not base:
        raise RuntimeError('Run Gradle client capture first')

    def launch(role, args, env):
        program_args = out / f'{role}-args.txt'
        program_args.write_text(Path(base[-1][1:]).read_text() + '\n' + '\n'.join(args) + '\n')
        argv = list(base)
        argv[-1] = '@' + str(program_args)
        config = dict(os.environ, ALSOFT_DRIVERS='null', LIBGL_ALWAYS_SOFTWARE='1', **env)
        config.pop('XAUTHORITY', None)
        with (out / f'{role}.log').open('w') as log:
            process = subprocess.Popen(['xvfb-run', '-a', '-s', '-screen 0 960x540x24', *argv],
                                       cwd=out / role, env=config, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        processes.append(process)
        return process

    async def until(predicate, seconds=90):
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            if any(p.poll() is not None for p in processes):
                raise RuntimeError('Fixture client exited; inspect host.log / bot.log')
            value = await predicate()
            if value:
                return value
            await asyncio.sleep(.5)
        raise TimeoutError('Fixture condition timed out')

    try:
        launch('host', ['--username', 'FixtureOwner', '--quickPlaySingleplayer', f'"{world}"'], {
            'MINEASTR_EXECUTION_BACKEND': 'baritone', 'MINEASTR_BARITONE_BOT_UUID': BOT_ID})

        async def endpoint():
            log = (out / 'host.log').read_text(errors='replace')
            match = re.search(r'Baritone backend awaiting configured Bot client: AstrBot at 127\.0\.0\.1:(\d+)', log)
            return match.group(1) if match else None

        mc_port = await until(endpoint, 120)
        launch('bot', ['--username', NAME, '--quickPlayMultiplayer', f'127.0.0.1:{mc_port}'], {
            'MINEASTR_BARITONE_CLIENT_UUID': BOT_ID})

        async def ready():
            if len(bridge.connections) != 1:
                return None
            server_id = next(iter(bridge.connection_meta.values()))['server_id']
            local = bridge.response_data(await adapter.send(server_id, {'query': 'agent_status'}))
            if local.get('control_ready') and local.get('agent', {}).get('state') == 'online':
                bridge.require_backend(local, 'baritone')
                return server_id, local['agent']

        key, initial = await until(ready, 120)
        report['initial'] = initial
        session = bridge.response_data(await adapter.query_survival(key, 'session'))
        assert session['world_name'] == world, session
        if random_world:
            if expected_spawn := random_world.get('replay_spawn'):
                actual_spawn = {axis: int(initial['position'][axis] // 1) for axis in 'xyz'}
                if actual_spawn != expected_spawn:
                    raise RuntimeError(f'Replay spawn differed: expected {expected_spawn}, got {actual_spawn}')
            await random_iron_check(out, adapter, key, session, report, stop_at=stop_at)
            return
        pos = initial['position']
        origin = {axis: int(pos[axis] // 1) for axis in 'xyz'}
        dim = initial['dimension']

        async def send(query, **args):
            result = await adapter.send(key, dict(query=query, **args))
            return result

        async def status():
            return bridge.response_data(await send('agent_status')).get('agent', {})

        async def task(uid, target, **extra):
            return await send('agent_task', task_id=uid, task_type='goto',
                              args={**target, 'dimension': dim, 'timeout_seconds': 45, **extra})

        async def terminal(uid):
            state = await status()
            receipt = adapter._find_agent_task(state, uid)
            return receipt if receipt and receipt.get('state') in {'completed', 'failed', 'canceled'} else None

        if water:
            await water_checks(report['checks'], task, terminal, status, send, until, dim)
            report['verified_water'] = True
            return

        target = {**origin, 'x': origin['x'] + 12}
        report['checks']['submit'] = bridge.response_data(await task('fixture-goto', target))
        receipt = await until(lambda: terminal('fixture-goto'), 60)
        report['checks']['goto'] = receipt
        assert receipt['state'] == 'completed', receipt
        arrived = await status()
        report['checks']['position'] = arrived['position']
        assert all(int(arrived['position'][axis] // 1) == target[axis] for axis in 'xyz'), arrived
        target['x'] += 32
        bridge.response_data(await task('fixture-cancel', target))
        await asyncio.sleep(.5)
        report['checks']['cancel_dispatch'] = bridge.response_data(await send('agent_cancel', task_id='fixture-cancel'))
        receipt = await until(lambda: terminal('fixture-cancel'), 15)
        report['checks']['cancel'] = receipt
        assert receipt['state'] == 'canceled', receipt
        report['checks']['unsupported'] = await send('agent_task', task_id='fixture-farm', task_type='farm_tend',
                                                      confirmed_irreversible=True, args=origin)
        assert report['checks']['unsupported']['data']['code'] == 'unsupported_action'
        report['verified_movement'] = True
        report['checks']['observation'] = bridge.response_data(await send('agent_observe', distance=16))
        assert report['checks']['observation']['visible_blocks'], report['checks']['observation']

        # Run the real plugin scheduler, using the same authorization and fresh
        # evidence protocol as ordinary survival runs. No injected plan or items.
        async def no_model(_adapter, _prompt):
            raise bridge.runner_module.PlanError('本轮不使用模型')
        scheduler = bridge.runner_module.SurvivalRunner(lambda: adapter, no_model,
                                                        path=out / 'scheduler.json')
        created = await scheduler.control(dict(action='start', server_id=key, world_id=session['world_id']), 'owner')
        run = scheduler.runs[created['run_id']]
        history = report['scheduler'] = {'run_id': run['run_id'], 'receipts': []}
        seen = set()
        async def scheduled_survey():
            await scheduler._advance(adapter, run)
            agent = await status()
            for item in agent['recent_tasks']:
                if item['task_id'].startswith('surv-') and item['task_id'] not in seen:
                    seen.add(item['task_id'])
                    history['receipts'].append(item)
            history['state'] = run['state']
            history['reason'] = run['reason']
            # Wait until the scheduler itself has reconciled a completed survey.
            if run['inflight'] is None and any(t['task_type'] == 'survey_terrain' and t['state'] == 'completed'
                                                for t in history['receipts']):
                return True
            if run['state'] == 'blocked':
                raise RuntimeError(f'Scheduler blocked: {run["reason"]}')
        await until(scheduled_survey, 90)
        evidence = await scheduler._query(adapter, run, 'evidence')
        assert evidence['bot_uuid'] == BOT_ID and not evidence['inventory'], evidence
        history['evidence'] = evidence
        await scheduler.control(dict(action='stop', run_id=run['run_id'], version=run['version']), 'owner')
        async def stopped():
            await scheduler._advance(adapter, run)
            return run['state'] == 'stopped'
        await until(stopped, 20)
        history['state'] = run['state']
        report['verified_scheduler_survey'] = True

        # Exercise the client interaction only after the verified empty-inventory
        # scheduler session has stopped. The flat world offers grass, not hidden ore.
        state = await status()
        pos = state['position']
        origin = {axis: int(pos[axis] // 1) for axis in 'xyz'}
        # Approach the raised test block from the west. This makes it a
        # currently visible dig target and leaves the Bot outside pickup range.
        for label, x in [('staging', -4), ('stand', -1)]:
            uid = f'fixture-dig-{label}'
            bridge.response_data(await task(uid, {'x': x, 'y': -50, 'z': 0}))
            walk = await until(lambda: terminal(uid), 30)
            assert walk['state'] == 'completed', walk
        before_dig = await status()
        pos = before_dig['position']
        origin = {axis: int(pos[axis] // 1) for axis in 'xyz'}
        target = {'x': 2, 'y': -50, 'z': 0}
        observed = bridge.response_data(await send('agent_observe', distance=16))
        assert any(item['name'] == 'minecraft:grass_block' and item['position'] == target
                   for item in observed['visible_blocks']), observed
        report['checks']['dig_target'] = {'position': pos, 'target': target}
        report['checks']['dig_submit'] = await send('agent_task', task_id='fixture-dig',
                         task_type='dig_block', confirmed_irreversible=True, args={**target, 'dimension': dim})
        bridge.response_data(report['checks']['dig_submit'])
        receipt = await until(lambda: terminal('fixture-dig'), 15)
        report['checks']['dig'] = receipt
        assert receipt['state'] == 'completed' and receipt['block_before'] == 'minecraft:grass_block' and receipt['block_after'] == 'minecraft:air', receipt
        report['checks']['dig_support_refusal'] = await send('agent_task', task_id='fixture-dig-support',
                         task_type='dig_block', confirmed_irreversible=True,
                         args={**origin, 'y': origin['y'] - 1, 'dimension': dim})
        assert report['checks']['dig_support_refusal']['data']['code'] == 'unsafe_or_unreachable_block'
        report['verified_single_block_dig'] = True

        # Keep the Bot at the dig stand: any movement to the drop must come
        # from the pickup task itself, not from test setup.
        async def collect(uid, item, confirmed=True):
            return await send('agent_task', task_id=uid, task_type='collect_items',
                              confirmed_irreversible=confirmed, args={'item_id': item, 'max_count': 1, 'radius': 4})
        missing = report['checks']['pickup_missing'] = await collect('fixture-missing', 'raw_iron')
        assert missing.get('data', {}).get('code') == 'no_visible_drop', missing
        unapproved = report['checks']['pickup_without_confirmation'] = await collect('fixture-unapproved', 'dirt', False)
        assert unapproved.get('ok') is False and '明确确认' in str(unapproved), unapproved
        protected = report['checks']['pickup_with_temporary_protection'] = await send(
            'agent_task', task_id='fixture-pickup-protected', task_type='collect_items',
            confirmed_irreversible=True, args={'item_id': 'dirt', 'max_count': 1, 'radius': 4,
                                              'protected_regions': [[dim, 0, -51, -1, 2, -49, 1]]})
        assert protected.get('ok') is False and '临时禁区' in str(protected), protected
        # Submit the pickup via the existing scheduler's authorization and
        # reconciliation path, with one explicit test node rather than the
        # end-game planner (which has no reason to seek dirt on this fixture).
        created = await scheduler.control(dict(action='start', server_id=key, world_id=session['world_id']), 'owner')
        pickup_run = scheduler.runs[created['run_id']]
        await scheduler._advance(adapter, pickup_run)  # Register run and capture initial evidence before compiling the test node.
        assert pickup_run['bot_uuid'] == BOT_ID and pickup_run['inflight'] is None, pickup_run
        planner = bridge.runner_module.survival_planner
        goal = planner.fact('dirt')
        plan = {'schema_version': 1, 'nodes': [{'id': 'fixture_collect_dirt', 'title': 'Collect one dirt drop',
                'requires': [], 'produces': [goal], 'done_when': [goal],
                'actions': [{'op': 'collect_items', 'item': 'minecraft:dirt', 'count': 1}],
                'budget': {'attempts': 2, 'seconds': 30}}]}
        scheduler._update(pickup_run, nodes=planner.compile_graph(plan, {}, goal), needs_replan=False)
        pickup_history = report['scheduler_pickup'] = {'run_id': pickup_run['run_id'], 'plan': plan}
        async def pickup_verified():
            await scheduler._advance(adapter, pickup_run)
            if pickup_run['state'] == 'blocked':
                raise RuntimeError(f'Pickup scheduler blocked: {pickup_run["reason"]}')
            for candidate in (await status())['recent_tasks']:
                if candidate['task_id'].startswith(f'surv-{pickup_run["run_id"]}-'):
                    pickup_history['receipt'] = candidate
            verified = pickup_run['nodes'][0]['state'] == 'verified' and pickup_run['inflight'] is None
            if verified and 'receipt' not in pickup_history:
                raise AssertionError('Backpack changed before a pickup task produced a receipt')
            return verified
        await until(pickup_verified, 35)
        receipt = report['checks']['pickup'] = pickup_history['receipt']
        result = receipt['terrain_result']
        assert receipt['state'] == 'completed' and result['item_id'] == 'minecraft:dirt', receipt
        assert result['picked_up'] == 1 and result['inventory_before'] == 0 and result['inventory_after'] == 1, receipt
        pickup_history['evidence'] = await scheduler._query(adapter, pickup_run, 'evidence')
        assert pickup_history['evidence']['bot_uuid'] == BOT_ID
        assert pickup_history['evidence']['inventory'].get('minecraft:dirt') == 1
        await scheduler.control(dict(action='stop', run_id=pickup_run['run_id'], version=pickup_run['version']), 'owner')
        async def pickup_stopped():
            await scheduler._advance(adapter, pickup_run)
            return pickup_run['state'] == 'stopped'
        await until(pickup_stopped, 20)
        pickup_history['state'] = pickup_run['state']
        report['verified_scheduler_pickup'] = True
        after = report['checks']['pickup_already_collected'] = await collect('fixture-pickup-repeat', 'dirt')
        assert after.get('data', {}).get('code') == 'no_visible_drop', after
        report['verified_pickup'] = True

        # Normal planner, not an injected mining graph. The fixture supplies
        # ore geometry and tools only; all mined blocks and drops are vanilla.
        iron = report['scheduler_iron'] = {'receipts': [], 'raw_iron_counts': [0]}
        first, second, third = [dict(x=x, y=-49, z=0) for x in (-21, -20, -19)]

        async def walk_to(label, x, z):
            uid = f'fixture-iron-{label}'
            bridge.response_data(await task(uid, dict(x=x, y=-50, z=z)))
            result = await until(lambda: terminal(uid), 25)
            assert result['state'] == 'completed', result

        async def visible_ore():
            obs = bridge.response_data(await send('agent_observe', distance=16))
            return [b['position'] for b in obs['visible_blocks'] if b['name'] in (
                    'minecraft:iron_ore', 'minecraft:deepslate_iron_ore')]

        async def dig_direct(uid, point):
            return await send('agent_task', task_id=uid, task_type='dig_block', confirmed_irreversible=True,
                              args={**point, 'dimension': dim})

        await walk_to('approach', -26, 0)
        await walk_to('wood-only', -23, 0)
        iron['visible_before'] = await visible_ore()
        assert iron['visible_before'] == [first], iron
        iron['wooden_pickaxe_refusal'] = await dig_direct('fixture-iron-wooden-refusal', first)
        assert iron['wooden_pickaxe_refusal'].get('data', {}).get('code') == 'no_correct_hotbar_tool', iron
        await walk_to('stone-hotbar', -25, 3)
        await walk_to('return', -30, 0)
        await walk_to('out-of-reach', -27, 0)
        observation = bridge.response_data(await send('agent_observe', distance=16))
        iron['visible_out_of_reach'] = [b for b in observation['visible_blocks'] if b['name'] in (
            'minecraft:iron_ore', 'minecraft:deepslate_iron_ore')]
        assert iron['visible_out_of_reach'] == [dict(name='minecraft:iron_ore', position=first, dig_reachable=False)], iron
        iron['out_of_reach_refusal'] = await dig_direct('fixture-iron-distant-refusal', first)
        assert iron['out_of_reach_refusal'].get('data', {}).get('code') == 'unsafe_or_unreachable_block', iron
        iron['hidden_ore_refusal'] = await dig_direct('fixture-iron-hidden-refusal', second)
        assert iron['hidden_ore_refusal'].get('data', {}).get('code') == 'unsafe_or_unreachable_block', iron

        report['checks']['unauthorized_craft'] = await send(
            'agent_task', task_id='fixture-craft-no-lease', task_type='craft', confirmed_irreversible=True,
            args={'item_id': 'minecraft:stick', 'count': 1})
        assert report['checks']['unauthorized_craft']['data']['code'] == 'survival_authorization_required'
        created = await scheduler.control(dict(action='start', server_id=key, world_id=session['world_id']), 'owner')
        mine_run = scheduler.runs[created['run_id']]
        iron['run_id'] = mine_run['run_id']
        seen = set()

        async def mine_verified():
            await scheduler._advance(adapter, mine_run)
            if mine_run['state'] == 'blocked':
                raise RuntimeError(f'Iron scheduler blocked: {mine_run["reason"]}')
            for record in (await status())['recent_tasks']:
                uid = record['task_id']
                if uid.startswith(f'surv-{mine_run["run_id"]}-') and uid not in seen:
                    seen.add(uid)
                    iron['receipts'].append(record)
            if 'visible_after_first' not in iron and any(r.get('goal') == first and
                    r['state'] == 'completed' and r['task_type'] == 'dig_block' for r in iron['receipts']):
                iron['visible_after_first'] = await visible_ore()
            if not mine_run['bot_uuid']:
                return False
            iron['evidence'] = await scheduler._query(adapter, mine_run, 'evidence')
            raw_iron = iron['evidence']['inventory'].get('minecraft:raw_iron', 0)
            if raw_iron != iron['raw_iron_counts'][-1]:
                iron['raw_iron_counts'].append(raw_iron)
            return (mine_run['inflight'] is None and raw_iron == 3
                    and all(n['state'] == 'verified' for n in mine_run['nodes']) and bool(mine_run['nodes']))

        await until(mine_verified, 55)
        assert iron['visible_after_first'] == [second], iron
        digs = [r for r in iron['receipts'] if r['task_type'] == 'dig_block' and r.get('block_before') in
                ('minecraft:iron_ore', 'minecraft:deepslate_iron_ore')]
        iron['other_digs'] = [r for r in iron['receipts'] if r['task_type'] == 'dig_block' and r not in digs]
        assert not iron['other_digs'], iron
        approach = iron['receipts'][0]
        assert approach['task_type'] == 'survey_terrain' and approach['state'] == 'completed', iron
        assert approach['goal'] == approach['terrain_result']['position'], iron
        assert approach['terrain_result'].get('visible_lead') == first, iron
        assert approach['terrain_result'].get('lead_reachable_on_arrival') is True, iron
        assert sum((approach['goal'][a] - first[a]) ** 2 for a in 'xyz') <= 12, iron
        assert approach['updated_at_ms'] <= digs[0]['created_at_ms'], iron
        assert [r['goal'] for r in digs] == [first, second, third], iron
        assert [r['block_before'] for r in digs] == ['minecraft:iron_ore', 'minecraft:deepslate_iron_ore',
                                                      'minecraft:iron_ore'], iron
        assert all(r['state'] == 'completed' and r['block_after'] == 'minecraft:air'
                   and r['mining_tool'] == 'minecraft:stone_pickaxe' and r['tool_slot'] == 3 for r in digs), iron
        pickups = [r['terrain_result'] for r in iron['receipts'] if r['task_type'] == 'collect_items'
                   and r['state'] == 'completed']
        assert iron['raw_iron_counts'] == [0, 1, 2, 3], iron
        # A drop can also fall inside ordinary pickup range while the Bot is
        # standing still. Count that via inventory evidence, not a fake receipt.
        assert pickups and all(p['item_id'] == 'minecraft:raw_iron' and p['picked_up'] == 1
                               and p['inventory_after'] == p['inventory_before'] + 1 for p in pickups), iron
        assert iron['evidence']['bot_uuid'] == BOT_ID, iron
        if workstations:
            work = report['workstations'] = {'receipts': [], 'before': iron['evidence']['inventory']}
            recording = await scheduler._query(adapter, mine_run, 'record_start')
            work['recording'] = recording
            assert recording['started'], recording
            await workstation_checks(scheduler, adapter, mine_run, status, until, work)
            work['recording_end'] = await scheduler._query(adapter, mine_run, 'record_stop')
            report['verified_workstations'] = True
        await scheduler.control(dict(action='stop', run_id=mine_run['run_id'], version=mine_run['version']), 'owner')

        async def iron_stopped():
            await scheduler._advance(adapter, mine_run)
            return mine_run['state'] == 'stopped'

        await until(iron_stopped, 20)
        report['verified_scheduler_iron'] = True
    finally:
        if runtime_jar and random_world:
            try:
                report['runtime_sources_match'] = report['runtime_fingerprint'] == natural_run_fingerprint(out, runtime_jar)
            except (OSError, RuntimeError):
                report['runtime_sources_match'] = False
            result = report.get('scheduler_iron', {})
            recorder = result.get('recording_end') or {}
            report['accepted_random_iron'] = bool(
                random_world.get('random_seed') and result.get('verified_iron_pickaxe')
                and report['runtime_sources_match'] and recorder.get('complete')
                and recorder.get('records', 0) > 0 and recorder.get('dropped') == 0)
        (out / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        for process in reversed(processes):
            client_command._stop_own_tree(process, grace=10)
        await runner.cleanup()


async def random_iron_check(out, adapter, key, session, report, *, stop_at='iron_pickaxe'):
    """Natural terrain, real survival scheduler and server-recorded Bot actions."""
    async def no_model(_adapter, _prompt):
        raise bridge.runner_module.PlanError('本轮不使用模型')

    scheduler = bridge.runner_module.SurvivalRunner(lambda: adapter, no_model, path=out / 'scheduler.json')
    created = await scheduler.control(dict(action='start', server_id=key, world_id=session['world_id']), 'owner')
    run = scheduler.runs[created['run_id']]
    result = report['scheduler_iron'] = {
        'run_id': run['run_id'], 'goal': stop_at, 'milestones': {}, 'events': [], 'task_receipts': {},
    }
    task_prefix = f'surv-{run["run_id"]}-'
    granted = await scheduler._query(adapter, run, 'start')
    scheduler.tokens[run['run_id']] = granted['authorization']
    initial = result['initial'] = await scheduler._query(adapter, run, 'evidence')
    assert initial['bot_uuid'] == BOT_ID and initial['inventory'] == {} and initial['deaths'] == 0, initial
    recording = result['recording'] = await scheduler._query(adapter, run, 'record_start')
    assert recording['started'], recording
    loop = asyncio.get_running_loop()
    start = loop.time()
    cap = result['time_limit_seconds'] = bridge.round_time_limit(initial)
    prev = None
    try:
        while loop.time() - start < cap:
            await scheduler._tick(run)
            evidence = result['evidence'] = await scheduler._query(adapter, run, 'evidence', targets=run['targets'])
            elapsed = round(loop.time() - start, 2)
            inventory = evidence['inventory']
            if any(n > 0 and item.endswith(('_log', '_stem')) for item, n in inventory.items()):
                result['milestones'].setdefault('first_log', elapsed)
            for mark, item, count in (
                    ('wooden_pickaxe', 'wooden_pickaxe', 1), ('first_cobblestone', 'cobblestone', 1),
                    ('three_cobblestone', 'cobblestone', 3), ('stone_pickaxe', 'stone_pickaxe', 1),
                    ('raw_iron', 'raw_iron', 1), ('three_raw_iron', 'raw_iron', 3),
                    ('iron_ingot', 'iron_ingot', 1), ('three_iron_ingots', 'iron_ingot', 3),
                    ('iron_pickaxe', 'iron_pickaxe', 1)):
                if inventory.get('minecraft:' + item, 0) >= count:
                    result['milestones'].setdefault(mark, elapsed)
            current = (run['state'], run['reason'], tuple((n['id'], n['state']) for n in run['nodes']))
            if current != prev:
                state = bridge.response_data(await adapter.send(key, {'query': 'agent_status'}))
                for receipt in state.get('agent', {}).get('recent_tasks', []):
                    task_id = receipt.get('task_id', '')
                    if task_id.startswith(task_prefix):
                        result['task_receipts'][task_id] = receipt
                result['events'].append({'seconds': elapsed, 'state': current[0], 'reason': current[1], 'nodes': current[2]})
                (out / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
                prev = current
            if stop_at in result['milestones'] or run['state'] == 'blocked':
                break
            await asyncio.sleep(.5)
    finally:
        result['elapsed_seconds'] = round(loop.time() - start, 2)
        result['final_state_before_cleanup'] = run['state']
        result['final_reason_before_cleanup'] = run['reason']
        result['verified_goal'] = (stop_at in result['milestones'] and result['evidence']['deaths'] == 0
                                   and result['milestones'][stop_at] <= cap)
        result['verified_iron_pickaxe'] = stop_at == 'iron_pickaxe' and result['verified_goal']
        result['recording_end'] = await scheduler._query(adapter, run, 'record_stop')
        await scheduler.control(dict(action='stop', run_id=run['run_id'], version=run['version']), 'owner')
        for _ in range(40):
            if run['state'] == 'stopped':
                break
            await scheduler._tick(run)
            await asyncio.sleep(.25)
        result['cleanup_state'] = run['state']


async def workstation_checks(scheduler, adapter, run, status, until, work):
    seen = set()

    async def advance():
        await scheduler._advance(adapter, run)
        state = await status()
        for receipt in state['recent_tasks']:
            uid = receipt['task_id']
            if uid.startswith(f'surv-{run["run_id"]}-') and uid not in seen and receipt['task_type'] in {
                    'craft', 'place_block', 'furnace_process'}:
                seen.add(uid)
                work['receipts'].append(receipt)
        if run['state'] == 'blocked':
            raise RuntimeError(f'Workstation scheduler blocked: {run["reason"]}')
        return state

    async def batch_started():
        state = await advance()
        active = state.get('active_task') or {}
        return active if active.get('task_type') == 'furnace_process' else None

    first = work['first_batch'] = await until(batch_started, 60)
    assert first['work_result']['input_count'] == 3, first
    await scheduler.control(dict(action='pause', run_id=run['run_id'], version=run['version']), 'owner')

    async def paused():
        await advance()
        return run['state'] == 'paused'

    await until(paused, 15)
    canceled = next(r for r in work['receipts'] if r['task_id'] == first['task_id'])
    assert canceled['state'] == 'canceled' and canceled['work_result']['resumable'], canceled
    await scheduler.control(dict(action='resume', run_id=run['run_id'], version=run['version']), 'owner')
    await advance()
    work['recording_after_resume'] = await scheduler._query(adapter, run, 'record_start')
    assert work['recording_after_resume']['started'], work['recording_after_resume']

    async def iron_pick_verified():
        await advance()
        evidence = await scheduler._query(adapter, run, 'evidence')
        work['after'] = evidence
        return (evidence['inventory'].get(IRON_PICKAXE) == 1 and run['inflight'] is None
                and any(n['id'] == 'tools_iron_pickaxe' and n['state'] == 'verified' for n in run['nodes']))

    await until(iron_pick_verified, 90)
    batches = [r for r in work['receipts'] if r['task_type'] == 'furnace_process']
    assert [r['state'] for r in batches] == ['canceled', 'completed'], batches
    resumed = batches[1]['work_result']
    assert batches[0]['goal'] == batches[1]['goal'] and resumed['inventory_raw_before'] == 3, batches
    assert resumed['inventory_raw_after_insert'] == 0 and resumed['collected'] == resumed['inventory_ingots_after'] == 3, batches
    assert all(work['after']['inventory'].get(item, 0) == 0 for item in (
        'minecraft:raw_iron', 'minecraft:iron_ingot', 'minecraft:stick')), work
    assert work['after']['bot_uuid'] == BOT_ID, work
    assert len([r for r in work['receipts'] if r['state'] == 'completed' and r['task_type'] == 'place_block']) == 2, work


async def water_checks(checks, task, terminal, status, send, until, dimension):
    async def arrive(uid, x, y, z, **extra):
        dispatch = await task(uid, dict(x=x, y=y, z=z), **extra)
        checks[uid + '_dispatch'] = dispatch
        assert bridge.response_data(dispatch)['accepted'], dispatch
        receipt = await until(lambda: terminal(uid), 55)
        checks[uid] = receipt
        assert receipt['state'] == 'completed', receipt
        return receipt.get('terrain_result', {})

    await arrive('water-dry-approach', 9, -50, 5)
    swim = await arrive('water-surface', 19, -51, 5)
    assert swim['breathable_surface_arrival'] and swim['water_transit_observed'], swim
    assert swim['air_supply'] >= 280, swim
    denied = checks['implicit_dive_refusal'] = await task('water-implicit-dive', dict(x=19, y=-54, z=5))
    assert denied['data']['code'] == 'unsafe_water_goal', denied
    wet_dig = await send('agent_task', task_id='water-dig', task_type='dig_block', confirmed_irreversible=True,
                         args=dict(x=19, y=-55, z=5, dimension=dimension))
    checks['underwater_dig_refusal'] = wet_dig
    assert wet_dig['data']['code'] == 'unsafe_or_unreachable_block', wet_dig

    # Let the Bot settle near the center of the surface column before diving.
    await asyncio.sleep(.8)
    dive = await arrive('water-dive', 19, -54, 5, water_mode='dive')
    assert dive['dive_depth_observed'] and dive['breathable_ascent_verified'], dive
    assert dive['minimum_air_observed'] > 150, dive
    await asyncio.sleep(1)
    uid = 'water-dive-cancel'
    dispatch = checks[uid + '_dispatch'] = await task(uid, dict(x=19, y=-54, z=5), water_mode='dive')
    assert bridge.response_data(dispatch)['accepted'], dispatch

    async def submerged():
        state = await status()
        return state if state.get('active_task') and state['position']['y'] < -52.2 else None

    checks[uid + '_submerged'] = await until(submerged, 5)
    canceled = checks[uid + '_cancel'] = bridge.response_data(await send('agent_cancel', task_id=uid))
    assert canceled['canceled'], canceled
    receipt = checks[uid] = await until(lambda: terminal(uid), 15)
    assert receipt['state'] == 'canceled', receipt
    await asyncio.sleep(.6)
    settled = checks[uid + '_settled'] = await status()
    assert settled['position']['y'] > -52, settled
    cross = await arrive('water-dry-exit', 29, -50, 5)
    assert cross['water_transit_observed'] and cross['position'] == dict(x=29, y=-50, z=5), cross


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('--jar', type=Path, required=True)
    cli.add_argument('--port', type=int, default=19083)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--water', action='store_true', help='test surface swimming, short dives, and cancellation')
    mode.add_argument('--workstations', action='store_true', help='test same-Bot workstation setup, smelting and resume')
    mode.add_argument('--random-iron', action='store_true', help='run an empty-inventory natural-world iron diagnostic')
    cli.add_argument('--seed', type=int, help='replay a known natural world; does not count as a random run')
    cli.add_argument('--stop-at', choices=('first_log', 'wooden_pickaxe', 'stone_pickaxe', 'iron_pickaxe'),
                     default='iron_pickaxe', help='select the server-inventory milestone for a natural-world replay')
    cli.add_argument('--replay-spawn', nargs=3, type=int, metavar=('X', 'Y', 'Z'),
                     help='pin and verify the original Bot spawn block for a fixed-seed replay')
    args = cli.parse_args()
    if args.replay_spawn is not None and args.seed is None:
        cli.error('--replay-spawn requires --seed')
    if (args.seed is not None or args.stop_at != 'iron_pickaxe') and not args.random_iron:
        cli.error('--seed and --stop-at require --random-iron')
    out = args.output.resolve()
    random_world = prepare(out, args.jar.resolve(), args.port, random_iron=args.random_iron,
                           water=args.water, workstations=args.workstations, seed=args.seed, replay_spawn=args.replay_spawn)
    asyncio.run(run(out, args.port, water=args.water, workstations=args.workstations, random_world=random_world,
                    stop_at=args.stop_at, runtime_jar=args.jar.resolve().name))


if __name__ == '__main__':
    main()
