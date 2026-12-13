import asyncio
import importlib
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

pkg = types.ModuleType("remote_survival_test")
pkg.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[pkg.__name__] = pkg
tr = importlib.import_module(pkg.__name__ + ".task_runner")
remote = importlib.import_module(pkg.__name__ + ".remote_survival")
p = tr.survival_planner


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ev = dict(tick=4, health=20, inventory={}, dimension='minecraft:overworld')
        self.run_state = dict(state='running', version=1, nodes=[], reason='', replans=0,
                              run_id='test', targets={}, needs_replan=True)
        self.goal = dict(kind='milestone', mark='nether_entered')
        self.runner = tr.SurvivalRunner(lambda: self, AsyncMock(return_value='A'), path=Path('/nonexistent/mineastr-test'))
        self.runner._save = lambda: None
        self.runner._query = AsyncMock(return_value=dict(backend='baritone', dimension='minecraft:overworld', visible_blocks=[]))

    async def test_opening_and_reobservation(self):
        with patch.dict(os.environ, MINEASTR_SURVIVAL_AI_MODE='remote'):
            for i in range(2):
                await self.runner._plan(self, self.run_state, self.ev)
                self.assertEqual(self.run_state['nodes'][0]['actions'][0]['seek'], 'wood')
                self.runner._settle_baritone_survey(self.run_state, self.run_state['nodes'][0], 'completed', 'OK')
                self.ev['tick'] += 1
            self.assertEqual(self.runner.generate.await_count, 2)

    async def test_scout_authorization_ends_at_cover(self):
        self.ev['inventory'] = {'minecraft:stone_pickaxe': 1}
        self.runner.generate = AsyncMock(side_effect=['B', 'A'])
        self.runner._baritone_survey = lambda run, seek, **kwargs: run.update(last_seek=seek)
        async def choose():
            await remote.decide(self.runner, self, self.run_state, self.ev, {}, self.goal, None, 'iron_ore', {})
        await choose()
        self.assertEqual(self.run_state['last_seek'], 'iron_ore')
        self.assertEqual(self.run_state['scout_left'], 9)
        result = dict(seek='iron_ore', outcome='completed', movement='walk')
        self.run_state['last_remote_terrain'] = result
        await choose()
        self.assertEqual(self.runner.generate.await_count, 1)
        self.run_state['last_remote_terrain'] = dict(result, under_rock_roof=True)
        await choose()
        self.assertEqual(self.runner.generate.await_count, 2)
        self.assertNotIn('scout_left', self.run_state)

    async def test_cave_ends_mining_authorization(self):
        self.ev['inventory'] = {'minecraft:stone_pickaxe': 1}
        self.runner.generate = AsyncMock(side_effect=['D', 'A'])
        self.runner._baritone_survey = lambda run, seek, **kwargs: run.update(last_seek=seek)
        async def choose():
            await remote.decide(self.runner, self, self.run_state, self.ev, {}, self.goal, None, 'iron_ore', {})
        await choose()
        self.assertEqual(self.run_state['last_seek'], 'mine_leg')
        self.run_state['last_remote_terrain'] = dict(mine_stop='leg_limit', outcome='completed', mine_steps=32)
        await choose()
        self.assertEqual(self.runner.generate.await_count, 1)
        self.run_state['last_remote_terrain'] = dict(mine_stop='cave_open', outcome='completed', mine_steps=12)
        await choose()
        self.assertEqual(self.runner.generate.await_count, 2)
        self.assertEqual(self.run_state['last_seek'], 'iron_ore')
        self.assertNotIn('mine_legs_left', self.run_state)

    async def test_land_direction_excludes_water_only_and_returns_control_after_crossing(self):
        self.ev['inventory'] = {'minecraft:stone_pickaxe': 1}
        view = {'horizon': {'north': {'water': 20, 'dry': 0}, 'south': {'dry': 12, 'farthest': 40}}}
        routes = remote.menu(self.run_state, self.ev, {}, self.goal, None, 'iron_ore', view)
        self.assertIn('land_south', routes.values())
        self.assertNotIn('land_north', routes.values())
        self.assertIn('mine_shallow', routes.values())
        letter = chr(65 + list(routes.values()).index('land_south'))
        self.runner.generate = AsyncMock(side_effect=[letter, 'A'])
        async def choose():
            await remote.decide(self.runner, self, self.run_state, self.ev, {}, self.goal, None, 'iron_ore', view)
        await choose()
        self.assertEqual(self.run_state['scout_action'], 'land_south')
        self.assertEqual(self.run_state['ai_decisions'][-1]['horizon'], view['horizon'])
        self.runner._settle_baritone_survey(self.run_state, self.run_state['nodes'][0], 'completed', 'ok',
                                            dict(movement='walk', water_transit_observed=True))
        await choose()
        self.assertEqual(self.runner.generate.await_count, 2)
        self.assertNotIn('scout_action', self.run_state)

    async def test_operator_requires_live_input_and_has_no_provider_fallback(self):
        with patch.dict(os.environ, MINEASTR_SURVIVAL_AI_MODE='operator'):
            with self.assertRaises(tr.PlanError):
                await self.runner._plan(self, self.run_state, self.ev)
            self.runner.generate.assert_not_awaited()
            self.runner.generate.direct_control = True
            await self.runner._plan(self, self.run_state, self.ev)
            self.assertEqual(self.run_state['decision_source'], 'operator')
            self.assertIsInstance(self.runner.generate.await_args.args[1], dict)

    def test_boat_recipe_and_loose_iron_are_selectable(self):
        self.ev['inventory'] = {'minecraft:oak_planks': 5, 'minecraft:stone_pickaxe': 1}
        table = {'table': dict(name='crafting_table', x=1,y=70,z=1, dimension=self.ev['dimension'])}
        choices = remote.menu(self.run_state,self.ev,table,self.goal,None,'iron_ore',{'loose_iron': 3})
        self.assertIn('craft oak_boat',choices)
        self.assertIn('collect_items raw_iron',choices)
        self.assertNotIn('boat_cross',choices.values())

    async def test_no_fallback(self):
        self.runner.generate = AsyncMock(return_value='not a choice')
        with patch.dict(os.environ, MINEASTR_SURVIVAL_AI_MODE='remote'), patch.object(asyncio, 'sleep', AsyncMock()):
            with self.assertRaises(tr.PlanError):
                await self.runner._plan(self, self.run_state, self.ev)
        self.assertFalse(self.run_state['nodes'])

    async def test_auto_refusal_has_no_slice_exception(self):
        self.runner.generate = AsyncMock(side_effect=tr.PlanError('bad graph'))
        self.runner.generate.vision_model = None
        with patch.dict(os.environ, MINEASTR_SURVIVAL_AI_MODE='auto'):
            await self.runner._plan(self, self.run_state, self.ev)
        self.assertEqual(self.run_state['ai_refusals'][-1]['tier'], 'code')

    def test_packed_table_does_not_repeat_search_at_reachable_tree(self):
        self.ev['inventory'] = {'minecraft:oak_log': 3, 'minecraft:crafting_table': 1}
        trees = {'log': dict(name='oak_log', x=1, y=70, z=1, dimension=self.ev['dimension'])}
        choices = remote.menu(self.run_state, self.ev, trees, self.goal, p.iron_plan(self.ev,trees), 'wood', {})
        self.assertIn('craft oak_planks', choices)
        self.assertTrue(any('dig_block oak_log' in k for k in choices))
        self.assertNotIn('wood', choices.values())

    def test_hand_diggable_and_travel(self):
        trees = {'log': dict(name='oak_log', x=1, y=70, z=1, dimension=self.ev['dimension'])}
        options = p.goal_candidates(trees, 'wood', self.ev, baritone=True)
        self.assertIn('mine', options)
        self.assertNotIn('goto', options)
        menu = remote.menu(self.run_state, self.ev, trees, self.goal, None, 'wood', {})
        self.assertTrue(any('dig_block oak_log' in k for k in menu))
        self.ev['inventory'] = {'minecraft:wooden_pickaxe': 1}
        self.assertIn('stone_probe', remote.menu(self.run_state, self.ev, {}, self.goal, None, 'stone', {}).values())
        self.ev['inventory'] = {'minecraft:stone_pickaxe': 1}
        self.assertIn('mine_leg', remote.menu(self.run_state, self.ev, {}, self.goal, None, 'iron_ore', {}).values())
