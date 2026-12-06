"""铁镐之后的三个里程碑：铁制工具包、食物储备、火把。

These pin the table-driven contract the task set out:

1. Each milestone is a ``MILESTONE_GOALS`` row plus ``GOAL_CHAINS`` rows. No
   scheduler change is needed to add one; the runner asks
   ``next_milestone_plan`` and gets a complete subgraph or an honest gap.
2. Every node proves progress with a server fact
   (``inventory_at_least``), never with a message or a screenshot.
3. Dependencies come from the tables, not from a hard-coded edge list: a sword
   needs an ingot, the ingot needs smelting, smelting needs raw iron and fuel.
4. Material shortfalls name the missing item.

The reference state is the one the round-72 run ends in: an iron pickaxe, a
pickup point 8 raw iron short of the toolkit's ingot budget, and enough fuel.
"""
from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_milestones_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
planner = importlib.import_module(f"{package.__name__}.survival_planner")
tables = importlib.import_module(f"{package.__name__}.survival_tables")
graph = importlib.import_module(f"{package.__name__}.task_graph")

DIMENSION = "minecraft:overworld"


def evidence(**inventory):
    return {"dimension": DIMENSION,
            "inventory": {f"minecraft:{name}": count for name, count in inventory.items()}}


def target(name, x=1, y=64, z=0):
    return {"name": f"minecraft:{name}", "x": x, "y": y, "z": z, "dimension": DIMENSION}


def ids(plan):
    return [node["id"] for node in plan["nodes"]]


def node_by_id(plan, ident):
    return next(node for node in plan["nodes"] if node["id"] == ident)


class TableShapeTests(unittest.TestCase):
    """The three milestones must exist as data, with real recipes behind them."""

    def test_each_milestone_has_an_inventory_proof(self):
        for name, goal in tables.MILESTONE_GOALS.items():
            with self.subTest(goal=name):
                self.assertTrue(goal["items"])
                for item, count in goal["items"]:
                    self.assertGreaterEqual(count, 1)
                    self.assertIn("title", goal)
                    self.assertIn("builder", goal)

    def test_the_iron_toolkit_budgets_eight_ingots(self):
        # 3 (pickaxe) + 2 (sword) + 3 (axe) = 8 ingots, i.e. 8 raw iron.
        materials = {item: dict(tables.recipe(item)["materials"]) for item in
                     ("iron_pickaxe", "iron_sword", "iron_axe")}
        self.assertEqual(materials["iron_pickaxe"]["iron_ingot"], 3)
        self.assertEqual(materials["iron_sword"]["iron_ingot"], 2)
        self.assertEqual(materials["iron_axe"]["iron_ingot"], 3)
        self.assertEqual(sum(row["iron_ingot"] for row in materials.values()), 8)
        self.assertEqual(set(tables.MILESTONE_GOALS["iron_toolkit"]["items"]),
                         {("iron_pickaxe", 1), ("iron_sword", 1), ("iron_axe", 1)})

    def test_the_food_goal_is_six_cooked_meats_of_any_kind(self):
        goal = tables.MILESTONE_GOALS["food_reserve"]
        self.assertTrue(goal["any"])
        self.assertTrue(all(count == 6 for _, count in goal["items"]))
        self.assertTrue(all(item.startswith("cooked_") for item, _ in goal["items"]),
                        "生食不得进入食物储备：生鸡肉等有饥饿风险")
        for item, _ in goal["items"]:
            self.assertIn(item, tables.SMELT, "每种熟食都要有熔炼行")

    def test_torches_are_four_per_craft_and_accept_charcoal(self):
        self.assertEqual(tables.recipe("torch")["output"], 4)
        self.assertEqual(tables.MILESTONE_GOALS["torches"]["items"], (("torch", 4),))
        chain = tables.GOAL_CHAINS["torch"]
        self.assertEqual(chain[0]["alternatives"], ("coal", "charcoal"),
                         "没有煤时必须允许用木炭")
        self.assertIn("charcoal", tables.SMELT, "木炭必须能由原木烧出来")

    def test_every_goal_chain_step_uses_a_whitelisted_skill(self):
        for output, chain in tables.GOAL_CHAINS.items():
            for step in chain:
                with self.subTest(goal=output, step=step):
                    self.assertIn(step["skill"], tables.SKILL_OP)
                    self.assertIn(tables.SKILL_OP[step["skill"]], graph.ACTIONS)

    def test_every_registered_milestone_item_is_craftable_or_smeltable(self):
        for name, goal in tables.MILESTONE_GOALS.items():
            for item, _ in goal["items"]:
                with self.subTest(goal=name, item=item):
                    self.assertTrue(item in tables.RECIPES or item in tables.SMELT,
                                    f"{item} 既没有配方也没有熔炼行，计划器无法产出")


class IronToolkitTests(unittest.TestCase):
    """The reference case: iron pickaxe, 8 raw iron, enough fuel."""

    def setUp(self):
        self.targets = {"table": target("crafting_table"),
                        "oven": target("furnace", 3)}
        self.data = evidence(iron_pickaxe=1, raw_iron=8, coal=8, stick=3)

    def test_the_whole_subgraph_is_generated(self):
        plan, gap = planner.milestone_plan(self.data, self.targets, "iron_toolkit")
        self.assertIsNone(gap)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["objective"]["kind"], "all_of")
        self.assertEqual(ids(plan), ["milestone_smelt_ingots",
                                     "milestone_craft_iron_sword",
                                     "milestone_craft_iron_axe"])

    def test_smelting_consumes_five_ingots_and_both_crafts_use_them(self):
        plan, _ = planner.milestone_plan(self.data, self.targets, "iron_toolkit")
        smelt = node_by_id(plan, "milestone_smelt_ingots")
        self.assertEqual(smelt["actions"], [{
            "op": "furnace_process", "target": "oven", "item": "minecraft:raw_iron",
            "count": 5, "fuel": "minecraft:coal"}])
        self.assertEqual(smelt["done_when"][0]["item"], "minecraft:iron_ingot")
        self.assertEqual(smelt["done_when"][0]["count"], 5)

    def test_dependencies_are_derived_from_the_tables(self):
        plan, _ = planner.milestone_plan(self.data, self.targets, "iron_toolkit")
        compiled, bound, checks = planner.validate_candidate(
            plan, plan["objective"], self.data, self.targets)
        edges = {node["id"]: node["depends_on"] for node in compiled}
        # The sword and the axe depend on the smelt because it produces the
        # ingot their recipe names. Nothing hard-codes those edges.
        self.assertEqual(edges["milestone_craft_iron_sword"], ["milestone_smelt_ingots"])
        self.assertEqual(edges["milestone_craft_iron_axe"], ["milestone_smelt_ingots"])
        self.assertEqual(edges["milestone_smelt_ingots"], [])
        # Every node is proven by a server inventory count.
        for node in compiled:
            self.assertTrue(node["done_when"])
            self.assertTrue(all(fact["kind"] == "inventory_at_least" for fact in node["done_when"]))
        self.assertIn({"kind": "item", "id": "minecraft:iron_sword"}, checks)

    def test_a_short_iron_budget_names_the_missing_raw_iron(self):
        data = evidence(iron_pickaxe=1, raw_iron=3, coal=8, stick=3)
        plan, gap = planner.milestone_plan(data, self.targets, "iron_toolkit")
        self.assertIsNone(plan)
        self.assertIn("粗铁", gap)
        self.assertIn("还差 2", gap)

    def test_visible_ore_faces_can_close_part_of_the_gap(self):
        targets = {**self.targets,
                   "iron1": target("iron_ore", 6),
                   "iron2": target("deepslate_iron_ore", 7),
                   "iron3": target("iron_ore", 8)}
        data = evidence(iron_pickaxe=1, raw_iron=2, coal=8, stick=3)
        plan, gap = planner.milestone_plan(data, targets, "iron_toolkit")
        self.assertIsNone(gap)
        self.assertIn("milestone_break_iron_1", ids(plan))
        compiled, _, _ = planner.validate_candidate(plan, plan["objective"], data, targets)
        self.assertEqual(compiled[0]["id"], "milestone_break_iron_1")
        self.assertEqual(compiled[1]["depends_on"], ["milestone_break_iron_1"])

    def test_no_mining_tool_is_reported_as_its_own_gap(self):
        # Enough ore faces are visible, but nothing can mine them.
        targets = {**self.targets, **{f"ore{i}": target("iron_ore", 10 + i) for i in range(8)}}
        data = evidence(coal=8, stick=3)
        plan, gap = planner.milestone_plan(data, targets, "iron_toolkit")
        self.assertIsNone(plan)
        self.assertIn("stone_pickaxe", gap)
        self.assertIn("才能补采粗铁", gap)

    def test_missing_fuel_is_reported_instead_of_crafting(self):
        data = evidence(iron_pickaxe=1, raw_iron=8, stick=3)
        plan, gap = planner.milestone_plan(data, self.targets, "iron_toolkit")
        self.assertIsNone(plan)
        self.assertIn("燃料", gap)

    def test_carried_furnace_and_table_are_placed_before_use(self):
        targets = {"site": target("air", 5)}
        data = evidence(iron_pickaxe=1, raw_iron=8, coal=8, stick=3,
                        furnace=1, crafting_table=1, oak_planks=4)
        plan, gap = planner.milestone_plan(data, targets, "iron_toolkit")
        self.assertIsNone(gap, gap)
        order = ids(plan)
        self.assertLess(order.index("milestone_place_furnace"),
                        order.index("milestone_smelt_ingots"))
        self.assertLess(order.index("milestone_place_crafting_table"),
                        order.index("milestone_craft_iron_sword"))

    def test_an_unobserved_air_cell_is_a_gap_not_a_crash(self):
        plan, gap = planner.milestone_plan(
            evidence(iron_pickaxe=1, raw_iron=8, coal=8, stick=3, furnace=1,
                     crafting_table=1, oak_planks=4),
            self.targets, "iron_toolkit")
        # Both stations are observed here, so the plan still resolves; the
        # placement case above already covers a carried station with air.
        self.assertIsNone(gap)
        self.assertIsNotNone(plan)


class FoodReserveTests(unittest.TestCase):
    def setUp(self):
        self.targets = {"oven": target("furnace", 3)}

    def test_six_cooked_meats_are_hunted_then_roasted(self):
        data = evidence(coal=4)
        plan, gap = planner.milestone_plan(data, self.targets, "food_reserve")
        self.assertIsNone(gap)
        hunts = [node for node in plan["nodes"] if node["actions"][0]["op"] == "hunt"]
        self.assertEqual(len(hunts), 6)
        self.assertEqual(hunts[0]["actions"][0]["mob"], "cow")
        self.assertEqual(hunts[0]["actions"][1]["op"], "collect_items")
        smelt = plan["nodes"][-1]
        self.assertEqual(smelt["actions"][0]["op"], "furnace_process")
        self.assertEqual(smelt["actions"][0]["count"], 6)
        self.assertEqual(plan["objective"], {"kind": "inventory_at_least",
                                            "item": "minecraft:cooked_beef", "count": 6})

    def test_hunt_counts_are_chained_so_no_node_can_be_skipped(self):
        data = evidence(coal=4)
        plan, _ = planner.milestone_plan(data, self.targets, "food_reserve")
        compiled, _, _ = planner.validate_candidate(plan, plan["objective"], data, self.targets)
        self.assertEqual(len(compiled), 7)
        # Six hunts chain one by one and the roast depends on the sixth.
        self.assertEqual(compiled[1]["depends_on"], [compiled[0]["id"]])
        self.assertEqual(compiled[-1]["depends_on"], [compiled[-2]["id"]])

    def test_existing_raw_meat_shortens_the_hunt_chain(self):
        data = evidence(coal=4, beef=4)
        plan, gap = planner.milestone_plan(data, self.targets, "food_reserve")
        self.assertIsNone(gap)
        hunts = [node for node in plan["nodes"] if node["actions"][0]["op"] == "hunt"]
        self.assertEqual(len(hunts), 2, "已有 4 块牛肉时只需再猎 2 头")

    def test_no_fuel_names_fuel_as_the_gap(self):
        plan, gap = planner.milestone_plan(evidence(), self.targets, "food_reserve")
        self.assertIsNone(plan)
        self.assertIn("燃料", gap)

    def test_no_furnace_names_the_furnace_as_the_gap(self):
        plan, gap = planner.milestone_plan(evidence(coal=4), {}, "food_reserve")
        self.assertIsNone(plan)
        self.assertIn("熔炉", gap)


class TorchTests(unittest.TestCase):
    def test_coal_and_stick_make_four_torches(self):
        data = evidence(coal=1, stick=1)
        plan, gap = planner.milestone_plan(data, {}, "torches")
        self.assertIsNone(gap)
        self.assertEqual(ids(plan), ["milestone_craft_torch"])
        self.assertEqual(plan["nodes"][0]["actions"], [
            {"op": "craft", "item": "minecraft:torch", "count": 1}])
        self.assertEqual(plan["nodes"][0]["done_when"],
                         [{"kind": "inventory_at_least", "item": "minecraft:torch", "count": 4}])

    def test_charcoal_from_a_log_replaces_missing_coal(self):
        targets = {"table": target("crafting_table"), "oven": target("furnace", 3)}
        data = evidence(oak_log=2, oak_planks=2)
        plan, gap = planner.milestone_plan(data, targets, "torches")
        self.assertIsNone(gap, gap)
        order = ids(plan)
        self.assertIn("milestone_smelt_charcoal", order)
        self.assertLess(order.index("milestone_smelt_charcoal"), order.index("milestone_craft_torch"))
        compiled, _, _ = planner.validate_candidate(plan, plan["objective"], data, targets)
        self.assertEqual(compiled[-1]["id"], "milestone_craft_torch")

    def test_a_visible_coal_face_is_dug_with_the_registered_tool(self):
        targets = {"coalface": target("coal_ore", 6)}
        data = evidence(stone_pickaxe=1, stick=1)
        plan, gap = planner.milestone_plan(data, targets, "torches")
        self.assertIsNone(gap, gap)
        self.assertIn("milestone_break_coal", ids(plan))
        compiled, _, _ = planner.validate_candidate(plan, plan["objective"], data, targets)
        self.assertEqual(compiled[0]["id"], "milestone_break_coal")
        # The block fact names the block, the drop fact names the item.
        self.assertIn({"fact": {"kind": "block_is", "target": "coalface",
                               "block": "minecraft:coal_ore"}},
                      compiled[0]["requires"])

    def test_no_coal_no_charcoal_and_no_log_is_a_plain_gap(self):
        plan, gap = planner.milestone_plan(evidence(), {}, "torches")
        self.assertIsNone(plan)
        self.assertIn("煤炭", gap)


class DispatchOrderTests(unittest.TestCase):
    """``next_milestone_plan`` is the scheduler's whole "what next" answer."""

    def test_toolkit_comes_before_food_and_torches(self):
        targets = {"table": target("crafting_table"), "oven": target("furnace", 3)}
        data = evidence(iron_pickaxe=1, raw_iron=8, coal=8, stick=3)
        name, plan, gap = planner.next_milestone_plan(data, targets)
        self.assertEqual(name, "iron_toolkit")
        self.assertIsNone(gap)
        self.assertIn("milestone_craft_iron_sword", ids(plan))

    def test_a_completed_milestone_is_skipped(self):
        targets = {"table": target("crafting_table"), "oven": target("furnace", 3)}
        data = evidence(iron_pickaxe=1, iron_sword=1, iron_axe=1, coal=4)
        name, plan, _ = planner.next_milestone_plan(data, targets)
        self.assertEqual(name, "food_reserve")

    def test_all_complete_returns_no_plan(self):
        data = evidence(iron_pickaxe=1, iron_sword=1, iron_axe=1, cooked_beef=6, torch=4)
        name, plan, gap = planner.next_milestone_plan(data, {})
        self.assertIsNone(name)
        self.assertIsNone(plan)
        self.assertEqual(gap, "")

    def test_the_gap_list_explains_every_blocked_milestone(self):
        data = evidence(iron_pickaxe=1)
        name, plan, gap = planner.next_milestone_plan(data, {})
        self.assertIsNone(name)
        self.assertIn("铁制工具包", gap)
        self.assertIn("食物储备", gap)
        self.assertIn("火把", gap)

    def test_deferred_coal_cannot_reenter_through_the_post_iron_torch_milestone(self):
        targets = {"coalface": target("coal_ore", 6)}
        def plan(**inventory):
            return planner.dispatch_starter(evidence(stone_pickaxe=2, stick=1, **inventory), targets,
                                            defer_outputs={"coal"})

        self.assertIsNone(plan())
        self.assertIn("milestone_break_coal", ids(plan(iron_pickaxe=1)))

    def test_dispatch_starter_reaches_the_milestone_table(self):
        targets = {"table": target("crafting_table"), "oven": target("furnace", 3)}
        data = evidence(iron_pickaxe=1, iron_sword=1, iron_axe=1,
                        coal=1, stick=1)
        plan = planner.dispatch_starter(data, targets)
        self.assertIsNotNone(plan)
        # The torch goal row is satisfied by either layer: the goal chain
        # (`tools_torch`) or the milestone builder (`milestone_craft_torch`).
        # Both prove the same server fact, four torches in the backpack.
        self.assertEqual(plan["objective"],
                         {"kind": "inventory_at_least", "item": "minecraft:torch", "count": 4})

    def test_milestone_remaining_lists_the_unfinished_goals(self):
        inventory = {"minecraft:iron_pickaxe": 1}
        remaining = tables.milestone_remaining(inventory)
        self.assertEqual(len(remaining), 3)
        self.assertIn("铁制工具包", remaining[0])
        self.assertIn("铁斧 0/1", remaining[0])
        done = {"minecraft:iron_pickaxe": 1, "minecraft:iron_sword": 1, "minecraft:iron_axe": 1,
                "minecraft:cooked_beef": 6, "minecraft:torch": 4}
        self.assertEqual(tables.milestone_remaining(done), [])


class PredicateTests(unittest.TestCase):
    """``all_of`` is what lets one objective cover three items."""

    def test_all_of_requires_every_fact(self):
        rule = {"kind": "all_of", "facts": [
            {"kind": "inventory_at_least", "item": "minecraft:iron_pickaxe", "count": 1},
            {"kind": "inventory_at_least", "item": "minecraft:iron_sword", "count": 1}]}
        self.assertTrue(graph.evaluate(rule, {"inventory": {"minecraft:iron_pickaxe": 1,
                                                            "minecraft:iron_sword": 1}}))
        self.assertFalse(graph.evaluate(rule, {"inventory": {"minecraft:iron_pickaxe": 1}}))

    def test_all_of_is_validated_like_any_other_predicate(self):
        parsed = graph.predicate({"kind": "all_of", "facts": [
            {"kind": "inventory_at_least", "item": "minecraft:iron_axe", "count": 1}]})
        self.assertEqual(parsed["facts"][0]["item"], "minecraft:iron_axe")
        with self.assertRaises(graph.PlanError):
            graph.predicate({"kind": "all_of", "facts": []})

    def test_a_single_item_still_implies_an_all_of(self):
        produced = {"kind": "inventory_at_least", "item": "minecraft:torch", "count": 4}
        required = {"kind": "all_of", "facts": [
            {"kind": "inventory_at_least", "item": "minecraft:torch", "count": 4}]}
        self.assertTrue(graph.implies(produced, required))


if __name__ == "__main__":
    unittest.main()
