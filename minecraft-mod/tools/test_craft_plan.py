"""Route A evidence: the crafting chain for every build material, offline.

The decision in ``runtime-state/build-report.md`` is "fix server-side crafting"
rather than "substitute the materials", so the reasoning has to be checkable.
These tests read the same 1.21.1 ``minecraft-data`` snapshot the agent uses and
assert:

* every crafted cell of all six build tasks is reachable from raw, hand-dug
  materials plus the recipes the game actually ships,
* the crafting table is accounted for as a real dependency,
* the smelting-only materials (glass, stone) are modelled, not silently missing,
* a recipe that does not exist reports the input as missing instead of
  inventing a path.

Run with:  python3 -m unittest discover -s tools -p "test_craft_plan.py" -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_tasks
import craft_plan


class RegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items, cls.blocks = craft_plan.load_registry()
        cls.recipes = craft_plan.load_recipes(cls.items)

    def test_the_recipe_snapshot_has_the_materials_the_plans_use(self):
        for name in ('oak_planks', 'oak_door', 'oak_slab', 'oak_stairs', 'oak_fence',
                     'glass_pane', 'crafting_table'):
            with self.subTest(name=name):
                self.assertIn(name, self.recipes)

    def test_a_3x3_recipe_is_marked_as_needing_a_table(self):
        for name in ('oak_door', 'oak_stairs', 'oak_fence', 'oak_slab', 'glass_pane'):
            with self.subTest(name=name):
                self.assertTrue(all(row['station'] == 'crafting_table'
                                    for row in self.recipes[name]),
                                f'{name} 应是 3×3 工作台配方')

    def test_the_table_itself_is_a_2x2_recipe(self):
        self.assertTrue(all(row['station'] is None for row in self.recipes['crafting_table']),
                        '工作台自身必须在玩家 2×2 合成格里完成')

    def test_a_2x2_recipe_does_not_need_a_table(self):
        for name in ('oak_planks', 'stick'):
            with self.subTest(name=name):
                self.assertTrue(any(row['station'] is None for row in self.recipes[name]))


class ChainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items, _ = craft_plan.load_registry()
        cls.recipes = craft_plan.load_recipes(cls.items)
        cls.tasks = {task['name']: task for task in build_tasks.load_tasks()}

    def _plan(self, wanted, stock=None):
        return craft_plan.expand(self.recipes, wanted,
                                 dict(stock or {'oak_log': 64, 'cobblestone': 64, 'sand': 16}))

    def test_every_build_task_is_craftable_from_dug_materials(self):
        missed = []
        for task in self.tasks.values():
            wanted = craft_plan.task_needs(task)
            plan = self._plan(wanted)
            if not plan['ok']:
                missed.append(f'{task["name"]}: {plan["missing"]}')
        self.assertEqual(missed, [], '路线甲应当在所有建造任务上成立')

    def test_the_door_chain_runs_through_planks(self):
        plan = self._plan({'oak_door': 2})
        self.assertTrue(plan['ok'])
        steps = {step['item']: step for step in plan['steps']}
        self.assertIn('oak_planks', steps)
        self.assertEqual(steps['oak_door']['station'], 'crafting_table')
        self.assertTrue(plan['needs_table'])

    def test_a_table_is_invented_when_one_is_needed(self):
        plan = self._plan({'oak_fence': 36})
        self.assertTrue(plan['ok'])
        self.assertTrue(any(step['item'] == 'crafting_table' for step in plan['steps']),
                        '需要工作台的配方必须把工作台本身展开成一步')

    def test_one_wood_type_is_kept_across_a_plan(self):
        plan = self._plan({'oak_fence': 36})
        woods = {step['item'].removesuffix('_planks') for step in plan['steps']
                 if step['item'].endswith('_planks')}
        self.assertEqual(woods, {'oak'}, f'一份计划里不应混用树种：{woods}')

    def test_the_furnace_chain_is_available_for_smelting(self):
        plan = self._plan({'glass': 6}, {'sand': 6, 'oak_log': 8})
        self.assertTrue(plan['ok'], plan['missing'])
        self.assertTrue(any(step['item'] == 'glass' and step['station'] == 'furnace'
                            for step in plan['steps']))
        self.assertTrue(any(step['item'] == 'crafting_table' for step in plan['steps'])
                        or any(step['item'] == 'furnace' for step in plan['steps']))

    def test_glass_is_smelting_not_crafting(self):
        self.assertNotIn('glass', self.recipes, '玻璃是熔炼产物，不是合成配方')
        self.assertIn('glass', craft_plan.SMELTING)
        self.assertEqual(craft_plan.SMELTING['glass']['input'], 'sand')

    def test_an_impossible_item_is_reported_as_missing(self):
        plan = self._plan({'netherite_ingot': 1})
        self.assertFalse(plan['ok'])
        self.assertIn('netherite_ingot', plan['missing'])

    def test_raw_inputs_are_reported_as_gather_not_missing(self):
        plan = craft_plan.expand(self.recipes, {'oak_planks': 8}, {})
        self.assertTrue(plan['ok'])
        self.assertEqual(plan['missing'], {})
        self.assertEqual(plan['gather'], {'oak_log': 2})

    def test_a_table_recipe_does_not_skip_the_table_dependency(self):
        plan = craft_plan.expand(self.recipes, {'oak_door': 3}, {'oak_log': 64})
        self.assertTrue(plan['ok'])
        self.assertTrue(plan['needs_table'])
        table_steps = [step for step in plan['steps'] if step['item'] == 'crafting_table']
        self.assertEqual(len(table_steps), 1, '只应展开一张工作台')
        self.assertIsNone(table_steps[0]['station'], '工作台本身是 2×2 配方')


class ShelterIsFreeTest(unittest.TestCase):
    """The 3x3 shelter needs no crafting at all, which is why it runs first."""

    def test_shelter_needs_only_cobblestone(self):
        task = next(entry for entry in build_tasks.load_tasks() if entry['name'] == 'shelter-3x3')
        self.assertEqual(craft_plan.task_needs(task), {'cobblestone': 26})


if __name__ == '__main__':
    unittest.main()
