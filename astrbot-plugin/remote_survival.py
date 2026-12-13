"""Remote policy. Only a model reply can select a plan; the server verifies its effects."""
import asyncio
import json
import time

from . import survival_planner as planner
from .task_graph import PlanError


def menu(run, evidence, targets, goal, starter, seek, observation):
    choices = {}

    def offer(plan):
        if not plan:
            return
        try:
            graph, bound, checks = planner.validate_candidate(plan, goal, evidence, targets, local_probe=True)
        except PlanError:
            return
        if not planner.baritone_supported(graph):
            return
        actions = [a for n in graph for a in n['actions']]
        label = ' + '.join(a['op'] + ' ' + a.get('item', bound.get(a.get('target'), {}).get('name', '')).removeprefix('minecraft:')
                           for a in actions)
        choices.setdefault(label, (graph, bound, checks))

    # Optional torch crafting consumes handle stock, and is unrelated to
    # executing an already authorized tunnel. Keep real ore/tool plans.
    if seek == 'iron_ore' and starter and all(
            a.get('item') == 'minecraft:torch' for n in starter['nodes'] for a in n['actions']):
        starter = None
    offer(starter)
    inv = evidence['inventory']
    def n(item):
        return inv.get('minecraft:' + item, 0)

    def route(name, description):
        choices[description] = name

    wood = sum(n(w+'_log') * 4 + n(w+'_planks') for w in planner.STARTER_WOODS)
    # A reachable log already satisfies a search. Keep its direct harvest
    # available even after a table has consumed the first four planks.
    log_here = None
    if wood < 16 and not n('stone_pickaxe') and not n('wooden_pickaxe'):
        key = planner.observed_key(targets, *(w+'_log' for w in planner.STARTER_WOODS))
        if key:
            log_here = key
            nodes = planner.dig_nodes(targets[key]['name'].removeprefix('minecraft:'), key, targets, evidence)
            offer(dict(schema_version=1, objective=nodes[-1]['produces'][0], nodes=nodes))
    if n('wooden_pickaxe') and not n('stone_pickaxe') and n('cobblestone') < 3:
        if run.get('baritone_probe_relocate') == 'seeking':
            route('stone_site', 'move to a fresh dry test site')
        if run.get('baritone_probe_sites', 0) < 2:
            route('stone_probe', 'dig short stairs for 14 cobblestone (two picks and furnace) and return')
    if (n('stone_pickaxe') == 1 and n('cobblestone') >= 3 and n('raw_iron') < 3
            and planner.observed_key(targets, 'crafting_table') and not run.get('spare_tool_failures')):
        spare, _ = planner.spare_tool_plan(evidence, targets)
        offer(spare)
    if observation.get('loose_iron') and n('raw_iron') < 3:
        output = planner.fact('raw_iron', n('raw_iron') + 1)
        offer(dict(schema_version=1, objective=output, nodes=[dict(
            id='loose_iron', title='拾取可见粗铁', requires=[], produces=[output], done_when=[output],
            actions=[dict(op='collect_items', item='minecraft:raw_iron', count=16)],
            budget=dict(attempts=1, seconds=16))]))
    if observation.get('boat_landing'):
        route('boat_cross', 'launch boat and sail to visible opposite bank')
    table = planner.observed_key(targets, 'crafting_table')
    if table and not any(k.endswith('_boat') and v for k,v in inv.items()):
        for species in planner.STARTER_WOODS:
            if n(species+'_planks') < 5:
                continue
            item = species+'_boat'
            output = planner.fact(item)
            offer(dict(schema_version=1, objective=output, nodes=[dict(
                id='craft_boat', title='为水路制作船',
                requires=[dict(fact=planner.block_fact(table,'crafting_table')),
                          dict(fact=planner.fact(species+'_planks',5))],
                produces=[output], done_when=[output],
                actions=[dict(op='craft', item='minecraft:'+item, count=1)],
                budget=dict(attempts=1,seconds=20))]))
    if run.get('baritone_worksite_recovery'):
        route('worksite', 'change worksite')
    if seek == 'iron_ore':
        route('iron_ore', 'approach visible iron or expose adjacent vein, survey if none')
        if not observation.get('mine_gallery') and not observation.get('gallery_mine'):
            route('scout', 'explore land for exposed iron up to 10 viewpoints, stop at cover or ore')
        horizon = observation.get('horizon') or {}
        gallery = observation.get('mine_gallery') or observation.get('gallery_mine')
        if not gallery:
            for side in ('north', 'east', 'south', 'west'):
                sector = horizon.get(side, {})
                if sector.get('dry', 0) and sector.get('farthest', 0) >= 4:
                    route('land_' + side, 'explore dry land ' + side + ' up to 5 walks for exposed iron')
        if not run.get('baritone_mine_failures'):
            route('mine_shallow', 'shallow probe down at most 6 from entry then sideways; stop at cave or ore')
            route('mine_leg', 'dig safe branch up to 4 legs; stop at ore or cave')
            route('mine_drift', 'long Y16 expedition up to 10 legs; backtrack at hazards, stop at ore or cave')
    elif seek and not (seek == 'wood' and (log_here or (wood >= 8 and starter))):
        route(seek, 'search for ' + seek)
    if not starter and not seek:
        if run.get('iron_stations', {}).get('crafting_table') and not n('crafting_table'):
            route('table_return', 'return to own workbench')
        route('worksite', 'find dry crafting and placement site')
        if wood < 5:
            route('wood', 'find wood')
    if run.get('baritone_escape_pending') or run.get('baritone_mine_failures') or not choices:
        route('escape', 'move out of a dead end')
    route('look', 'observe again without moving')
    return choices


async def decide(runner, adapter, run, evidence, targets, goal, starter, seek, observation, *, operator=False):
    version = run['version']
    choices = menu(run, evidence, targets, goal, starter, seek, observation)
    options = {chr(65+i): label for i, label in enumerate(choices)}
    last_receipt = run.get('last_remote_terrain', {})
    visible_ore = (observation.get('loose_iron') or observation.get('iron_in_reach') or any(
        sector.get('iron') for sector in (observation.get('horizon') or {}).values())
        or any(b.get('name', '').removeprefix('minecraft:') in {'iron_ore', 'deepslate_iron_ore'}
               for b in observation.get('visible_blocks', [])))
    if (run.get('scout_left', 0) and last_receipt.get('seek') == run.get('scout_action', 'iron_ore')
            and last_receipt.get('outcome') == 'completed' and last_receipt.get('movement') == 'walk'
            and not last_receipt.get('under_rock_roof') and not last_receipt.get('mine_gallery')
            and not last_receipt.get('visible_lead') and not last_receipt.get('water_transit_observed') and not visible_ore and seek == 'iron_ore'
            and not observation.get('mine_gallery') and not observation.get('gallery_mine')):
        run['scout_left'] -= 1
        run.pop('last_remote_terrain', None)
        runner._baritone_survey(run, run.get('scout_action', 'iron_ore'))
        return
    run.pop('scout_left', None)
    run.pop('scout_action', None)
    if (run.get('mine_legs_left', 0) and last_receipt.get('mine_stop') == 'leg_limit'
            and last_receipt.get('outcome') == 'completed' and not last_receipt.get('mine_gallery')
            and last_receipt.get('mine_steps', 0) > 0 and not visible_ore and seek == 'iron_ore'
            and not observation.get('mine_gallery') and not observation.get('gallery_mine')):
        run['mine_legs_left'] -= 1
        run.pop('last_remote_terrain', None)
        runner._baritone_survey(run, run.get('mine_action', 'mine_leg'))
        return
    run.pop('mine_legs_left', None)
    run.pop('mine_action', None)
    logs_harvested = sum(d['reason'].startswith('dig_block ') and '_log + collect_items' in d['reason']
                         for d in run.get('ai_decisions', []))
    elapsed = max(0, round(runner.clock() - run.get('created_at', runner.clock())))
    state = dict(boat_landing=observation.get('boat_landing'), log_harvest_actions=logs_harvested, seconds_used=elapsed, seconds_left=max(0, 1000-elapsed), terrain=last_receipt, iron_sighted=bool(visible_ore), recent_land_xyz=run.get('land_trace', []),
                 surface_ore=observation.get('visible_iron_allowed', False), horizon=observation.get('horizon'), land_walks=run.get('land_walks', 0), surface_areas=len(run.get('baritone_surface_sectors', [])),
                 gallery_areas=len(run.get('baritone_cave_sectors', [])), mining_started=run.get('baritone_mine_started', False), inventory={k.removeprefix('minecraft:'): v for k,v in evidence['inventory'].items()},
                 health=evidence.get('health'), position=observation.get('position'),
                 gallery=bool(observation.get('mine_gallery') or observation.get('gallery_mine')),
                 last=[d['reason'] for d in run.get('ai_decisions', [])[-4:]],
                 result=run.get('reason', '')[:180], options=options)
    started = time.monotonic()
    if operator:
        if getattr(runner.generate, 'direct_control', None) is not True:
            raise PlanError('未连接直接操作端')
        state['visible'] = observation.get('visible_blocks', [])[:48]
        answer = await runner.generate(adapter, state)
        if answer not in options:
            raise PlanError('无效的操作选择')
    else:
        prompt = ('Minecraft survival speedrun: craft an iron pickaxe in 1000 seconds. '
                  'Choose your next skill. Harvest about four logs TOTAL including spent logs. Craft planks and tools, carry your table. '
                  'Prefer short stairs for cobble and craft two stone picks when possible. '
                  'Goal: iron pickaxe by any survival route. No minimum depth. '
                  'If surface_ore=true, use exposed iron anywhere. Otherwise use natural galleries. '
                  'When iron_sighted dig iron or approach it. Stay and check the vein after a pickup. '
                  'Horizon shows counts of visible first hits within 80 blocks. Go inland away from water. For a necessary crossing craft a boat first. '
                  'Try land exploration first for exposed iron. Avoid retracing recent_land_xyz. '
                  'If land_walks>=10 without enough iron, or seconds_used>=300, avoid aimless surface walks. '
                  'A long Y16 expedition from a dry spot can find iron before dark, stopping at the first exposed ore. '
                  'In a tunnel keep mining until ore appears. Reserve 120 seconds for smelting and crafting. '
                  'Craft furnace after 3 raw, smelt, then craft pickaxe. '
                  'Reply with exactly ONE option letter, no explanation. ' + json.dumps(state, ensure_ascii=False))
        failure = 'timeout'
        for attempt in range(16):
            remaining = 135 - (time.monotonic() - started)
            if remaining < 1:
                raise PlanError('远端决策超时，停止派发：' + failure)
            try:
                answer = (await asyncio.wait_for(runner.generate(adapter, prompt), min(30, remaining))).strip().upper()
                if answer in options:
                    break
                failure = 'invalid selection'
            except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                failure = type(exc).__name__ + ': ' + str(exc)[:80]
            failures = run.setdefault('remote_errors', [])
            failures.append(dict(tick=evidence['tick'], attempt=attempt+1, reason=failure))
            await asyncio.sleep(min(10, 2**attempt, max(0,remaining)))
        else:
            raise PlanError('远端决策不可用，停止派发：' + failure)
    if run['state'] != 'running' or run['version'] != version:
        return
    label = options[answer]
    action = choices[label]
    decision = dict(tick=evidence['tick'], seconds_used=elapsed, horizon=state['horizon'], position=state['position'], source='operator' if operator else 'ai_skill', reason=label, options=options,
                    selected=answer, seconds=round(time.monotonic()-started, 2))
    run['ai_decisions'] = [*run.get('ai_decisions', []), decision]
    run['decision_source'] = decision['source']
    run['skill_select_calls'] = len(run['ai_decisions'])
    if action == 'look':
        runner._update(run, needs_replan=True, reason='reobserve')
        return
    if action == 'scout':
        run['scout_left'] = 9
        action = 'iron_ore'
    if isinstance(action, str) and action.startswith('land_'):
        run['scout_left'] = 4
        run['scout_action'] = action
    if action == 'stone_probe':
        run['probe_goal'] = 14
    if isinstance(action, str) and action in ('mine_shallow', 'mine_leg', 'mine_drift'):
        run['mine_action'] = action
        run['mine_legs_left'] = {'mine_drift': 9, 'mine_shallow': 1, 'mine_leg': 3}[action]
    if isinstance(action, str):
        runner._baritone_survey(run, action, probe=action == 'stone_probe')
        return
    graph, bound, checks = action
    if checks and (await runner._query(adapter, run, 'validate', checks=checks)).get('invalid') != []:
        raise PlanError('服务端拒绝技能参数')
    if run['version'] == version and run['state'] == 'running':
        runner._update(run, nodes=graph, targets=bound, needs_replan=False, reason=label,
                       unproductive=run.get('unproductive', 0)+1)
