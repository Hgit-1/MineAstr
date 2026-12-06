"""A stone pickaxe cannot carry a surface-to-iron shaft.

The arithmetic is settled: one stone pickaxe has 131 durability, a staircase
tread costs three blocks, so a pickaxe lasts ~43 treads while the band the iron
lives in is 50-60 treads below the surface. Round 89 measured the consequence -
above y=22 the median tread cost 3 s, below it 23 s, because the pickaxe was
gone and every block was punched by hand (3 blocks x 7.5 s).

Two earlier attempts at "carry a spare" both regressed and were reverted:

* round 91 checked only the first ingredient. Sticks had already been consumed
  by the first pickaxe, so the craft failed, retried, and blocked the whole run
  at t=160 for the rest of the round.
* rounds 92/93 fixed the ingredient check but left the rule inside
  ``iron_plan``'s already-made-pickaxe branch, which ``dispatch_starter``
  bypasses - so the rule never ran at all.

The properties pinned here are therefore about *where* the rule lives and *what
it proves*, not only about the recipe:

1. ``dispatch_starter`` is the reachable layer; the rule is consulted there
   before any goal chain, and it is the reason the descent is deferred.
2. The whole dependency chain is resolved in one pass: cobblestone, sticks,
   planks, logs. A check that stops at cobblestone is round 91.
3. A plan is only emitted when every input is already on hand (or can be made
   from material on hand), so a craft cannot fail for a missing prerequisite.
   When material really is missing the rule reports the gap and emits nothing -
   an honest "not yet" instead of a retry loop.
4. The proof is one server fact: ``inventory_at_least stone_pickaxe 2``. The
   server already selects the best tool per dig, so the spare is picked up the
   moment the first stack breaks; no swap logic is needed.
"""
from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_spare_pickaxe_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
planner = importlib.import_module(f"{package.__name__}.survival_planner")
tables = importlib.import_module(f"{package.__name__}.survival_tables")
runner = importlib.import_module(f"{package.__name__}.task_runner")

TABLE_TARGET = {"name": "minecraft:crafting_table", "dimension": "minecraft:overworld",
                "x": 1, "y": 64, "z": 0}
AIR_TARGET = {"name": "minecraft:air", "dimension": "minecraft:overworld",
              "x": 3, "y": 64, "z": 0}
LOG_TARGET = {"name": "minecraft:spruce_log", "dimension": "minecraft:overworld",
              "x": -4, "y": 64, "z": 2}
COBBLE_TARGET = {"name": "minecraft:stone", "dimension": "minecraft:overworld",
                 "x": 6, "y": 63, "z": -3}
COBBLE_TARGET_2 = {"name": "minecraft:cobblestone", "dimension": "minecraft:overworld",
                   "x": 6, "y": 63, "z": -2}


def evidence(**inventory):
    return {"dimension": "minecraft:overworld",
            "inventory": {f"minecraft:{name}": count for name, count in inventory.items()}}


def observed(*extra):
    out = {"block_1": TABLE_TARGET}
    for index, block in enumerate(extra, start=2):
        out[f"block_{index}"] = block
    return out


def node_ids(plan):
    return [node["id"] for node in plan["nodes"]]


class SparePickaxeChainTests(unittest.TestCase):
    def test_cobblestone_is_not_the_whole_check(self):
        """Round 91's exact shape: cobble on hand, sticks already consumed."""
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, crafting_table=1, spruce_planks=2), observed())
        self.assertIsNone(gap, f"nothing is missing here, got gap {gap!r}")
        self.assertIsNotNone(plan, "a craftable spare must produce a plan")
        ids = node_ids(plan)
        self.assertIn("spare_stick", ids)
        self.assertIn("spare_stone_pickaxe", ids)
        self.assertLess(ids.index("spare_stick"), ids.index("spare_stone_pickaxe"),
                        "sticks must be made before the pickaxe that consumes them")

    def test_sticks_are_made_from_planks_that_are_made_from_logs(self):
        """The chain is resolved in one pass, not one ingredient at a time."""
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, crafting_table=1, spruce_log=1),
            observed())
        self.assertIsNone(gap)
        ids = node_ids(plan)
        self.assertLess(ids.index("tools_spare_planks"), ids.index("spare_stick"))
        self.assertLess(ids.index("spare_stick"), ids.index("spare_stone_pickaxe"))

    def test_ready_material_crafts_the_spare_without_extra_steps(self):
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1), observed())
        self.assertIsNone(gap)
        self.assertEqual(node_ids(plan), ["spare_stone_pickaxe"])
        pickaxe = plan["nodes"][0]
        self.assertEqual(pickaxe["actions"], [{"op": "craft", "item": "minecraft:stone_pickaxe", "count": 1}])
        self.assertEqual(pickaxe["produces"], [{"kind": "inventory_at_least",
                                                "item": "minecraft:stone_pickaxe", "count": 2}],
                         "the proof is the second pickaxe in the server backpack")

    def test_two_pickaxes_never_craft_a_third(self):
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=2, cobblestone=9, stick=8, crafting_table=1), observed())
        self.assertIsNone(plan)
        self.assertIsNone(gap)

    def test_missing_cobblestone_becomes_a_dig_not_a_dead_end(self):
        # Round 96's exact state at t=122: one stone pickaxe, one cobblestone,
        # a table and sticks. The rule reported "need 2 more cobblestone" and
        # emitted no node, so the descent started on one pickaxe.
        data = evidence(stone_pickaxe=1, cobblestone=1, stick=4, crafting_table=1)
        plan, gap = planner.spare_tool_plan(data, observed(COBBLE_TARGET, COBBLE_TARGET_2))
        self.assertIsNone(gap)
        ids = node_ids(plan)
        self.assertIn("spare_break_cobblestone_1", ids)
        self.assertIn("spare_break_cobblestone_2", ids, "two missing blocks need two digs")
        self.assertEqual(ids[-1], "spare_stone_pickaxe",
                         "the chain ends in the spare, not in the raw material")
        graph, _, checks = planner.validate_candidate(
            plan, {"kind": "milestone", "mark": "nether_entered"}, data,
            observed(COBBLE_TARGET, COBBLE_TARGET_2))
        picked = [node for node in graph if node["id"] == "spare_stone_pickaxe"][0]
        self.assertTrue(picked["depends_on"],
                        "the spare depends on the digs that supply its cobblestone")

    def test_missing_cobblestone_without_a_visible_face_is_an_honest_gap(self):
        data = evidence(stone_pickaxe=1, cobblestone=1, stick=4, crafting_table=1)
        plan, gap = planner.spare_tool_plan(data, observed())
        self.assertIsNone(plan)
        self.assertIn("圆石", gap)

    def test_one_visible_face_cannot_supply_two_missing_blocks(self):
        # A block is mined once; the honest answer names the shortfall.
        data = evidence(stone_pickaxe=1, cobblestone=1, stick=4, crafting_table=1)
        plan, gap = planner.spare_tool_plan(data, observed(COBBLE_TARGET))
        self.assertIsNone(plan)
        self.assertIn("还差", gap)

    def test_missing_wood_is_reported_with_the_chain_position(self):
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, crafting_table=1), observed())
        self.assertIsNone(plan)
        self.assertIsNotNone(gap)
        self.assertTrue("木板" in gap or "原木" in gap, f"gap must name wood, got {gap!r}")

    def test_a_table_in_the_backpack_is_placed_before_it_is_used(self):
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1),
            {"block_9": AIR_TARGET})
        self.assertIsNone(gap)
        ids = node_ids(plan)
        self.assertLess(ids.index("spare_crafting_table"), ids.index("spare_stone_pickaxe"))

    def test_no_table_anywhere_reports_the_gap(self):
        plan, gap = planner.spare_tool_plan(
            evidence(stone_pickaxe=1, cobblestone=3, stick=2), {})
        self.assertIsNone(plan)
        self.assertIn("工作台", gap)

    def test_the_emitted_graph_compiles(self):
        """The rule is only useful if the graph validator accepts it."""
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        plan, _ = planner.spare_tool_plan(data, observed())
        graph, _, checks = planner.validate_candidate(
            plan, {"kind": "milestone", "mark": "nether_entered"}, data, observed())
        self.assertEqual([node["id"] for node in graph], ["spare_stone_pickaxe"])
        self.assertIn({"kind": "craft", "id": "minecraft:stone_pickaxe"}, checks)

    def test_an_iron_pickaxe_does_not_trigger_a_stone_spare(self):
        plan, gap = planner.spare_tool_plan(
            evidence(iron_pickaxe=1, cobblestone=3, stick=2, crafting_table=1), observed())
        self.assertIsNone(plan)
        self.assertIsNone(gap)


class FurnaceResumeTests(unittest.TestCase):
    def setUp(self):
        self.site = {"x": 2, "y": 64, "z": 3, "dimension": "minecraft:overworld"}
        self.run = {"targets": {"f": self.site}}
        self.node = {"actions": [{"op": "furnace_process", "target": "f", "count": 3}],
                     "step": 0, "attempts": 0, "budget": {"attempts": 2}}
        self.task = {"task_type": "furnace_process", "goal": {k: self.site[k] for k in "xyz"},
                     "work_result": {"operation": "furnace_process", "resumable": True,
                                     "input_count": 3, "collected": 0}}
        self.evidence = {"dimension": "minecraft:overworld", "blocks": {"f": "minecraft:furnace"},
                         "inventory": {}}

    def resume(self):
        return runner.SurvivalRunner._resume_furnace(self.run, self.node, self.task, self.evidence)

    def test_resume_exact_batch_without_requiring_consumed_inputs_again(self):
        self.assertTrue(self.resume())
        self.assertTrue(self.node["resume_furnace"])
        self.assertEqual(self.run["iron_stations"]["furnace"], {**self.site, "name": "furnace"})
        self.assertFalse(self.resume(), "resuming consumes the retry budget")

    def test_reject_different_receipt_or_replaced_furnace(self):
        self.task["goal"]["x"] += 1
        self.assertFalse(self.resume())
        self.task["goal"]["x"] -= 1
        self.evidence["blocks"]["f"] = "minecraft:air"
        self.assertFalse(self.resume())
        self.assertNotIn("resume_furnace", self.node)


class SparePickaxeDispatchTests(unittest.TestCase):
    """The rule must be reachable from the entry point that actually runs."""

    def test_dispatch_starter_returns_the_spare_before_any_goal_chain(self):
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        plan = planner.dispatch_starter(data, observed())
        self.assertIsNotNone(plan)
        self.assertEqual(node_ids(plan), ["spare_stone_pickaxe"],
                         "the spare must be offered by dispatch_starter, not only by iron_plan")

    def test_iron_plan_alone_would_not_offer_it(self):
        """This is why the rule cannot live inside iron_plan (rounds 92/93)."""
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        self.assertIsNone(planner.iron_plan(data, observed()),
                          "iron_plan returns None once the stone pickaxe exists")

    def test_the_descent_waits_for_the_spare(self):
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        plan = planner.dispatch_starter(data, observed())
        run = {"nodes": [], "targets": {}, "replans": 0, "version": 0, "state": "running",
               "terrain_mine_tried": False, "iron_natural_rounds": 3, "cave_sectors_searched": 3,
               "cave_absence_streak": 3, "relocations": 0}
        probe = runner.SurvivalRunner(lambda: None, None,
                                      path=Path(tempfile.mkdtemp()) / "runs.json")
        self.assertIsNone(probe._terrain_route(run, data, plan, "iron_ore"),
                          "a pending spare plan must keep the shaft closed")

    def test_spare_ingredients_without_a_station_only_delay_descent_once(self):
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        run = {"terrain_mine_tried": False, "iron_natural_rounds": 3, "cave_sectors_searched": 3,
               "cave_absence_streak": 3, "relocations": 0}
        with tempfile.TemporaryDirectory() as temp:
            probe = runner.SurvivalRunner(lambda: None, None, path=Path(temp) / "runs.json")
            self.assertEqual(probe._terrain_route(run, data, None, "iron_ore")[0]["id"], "survey_terrain")
            self.assertEqual(probe._terrain_route(run, data, None, "iron_ore")[0]["id"], "mine_descent")

    def test_a_spare_that_keeps_failing_stops_being_offered(self):
        """Round 91's lesson: the spare may never block the round."""
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        self.assertIsNone(planner.dispatch_starter(data, observed(), allow_spare=False))
        self.assertIsNone(planner.spare_tool_gap(data, observed()),
                          "the gap report is only for a real material gap")

    def test_the_gap_helper_matches_the_plan_helper(self):
        data = evidence(stone_pickaxe=1, cobblestone=1, stick=2, crafting_table=1)
        plan, gap = planner.spare_tool_plan(data, observed())
        self.assertIsNone(plan)
        self.assertEqual(planner.spare_tool_gap(data, observed()), gap)


class UndergroundIronPlanTests(unittest.TestCase):
    table = dict(TABLE_TARGET, y=36)
    furnace = dict(TABLE_TARGET, name="minecraft:furnace", x=-1, y=36)
    pocket = dict(AIR_TARGET, x=0, y=36, z=1)
    stocked = evidence(stone_pickaxe=1, raw_iron=3, stick=2, coal=1, furnace=1)

    def test_smelt_at_a_verified_furnace_on_dry_ground(self):
        targets = {"table": self.table, "furnace": self.furnace}
        checked = {"dry_worksite": True, "workstations": ["table", "furnace"]}
        plan = planner.underground_iron_plan(self.stocked, targets, checked)
        self.assertEqual(node_ids(plan), ["tools_smelt"])
        self.assertEqual(plan["nodes"][0]["actions"][0]["count"], 3)
        self.assertIsNone(planner.underground_iron_plan(self.stocked, targets, {**checked, "dry_worksite": False}))

    def test_a_visible_air_cell_is_not_enough_to_place_a_station(self):
        targets = {"table": self.table, "air": self.pocket}
        checked = {"dry_worksite": True, "workstations": ["table"]}
        self.assertIsNone(planner.underground_iron_plan(self.stocked, targets, checked))
        plan = planner.underground_iron_plan(self.stocked, targets, {**checked, "station_pockets": ["air"]})
        self.assertEqual(node_ids(plan), ["tools_place_furnace"])

    def test_insufficient_fuel_keeps_the_return_plan(self):
        data = evidence(stone_pickaxe=1, raw_iron=3, stick=2, birch_planks=2)
        targets = {"table": self.table, "furnace": self.furnace}
        checked = {"dry_worksite": True, "workstations": ["table", "furnace"]}
        self.assertIsNone(planner.underground_iron_plan(data, targets, checked))


class SparePickaxeRunnerGuardTests(unittest.IsolatedAsyncioTestCase):
    """A spare that cannot be crafted must stop being offered (round 91)."""

    async def asyncSetUp(self):
        self.now = 1000.0
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.probe = runner.SurvivalRunner(lambda: None, None,
                                          path=Path(self.temp.name) / "runs.json",
                                          clock=lambda: self.now)
        self.run = {"run_id": "run", "world_id": "world", "bot_uuid": "bot", "server_id": "local",
                    "nodes": [], "targets": {}, "replans": 0, "version": 0, "state": "running",
                    "owner": "owner", "created_at": self.now, "milestones": {}, "deaths": 0, "history": []}
        self.probe.runs["run"] = self.run
        self.probe.tokens["run"] = "secret"

    def spare_node(self):
        node = {"id": "spare_stone_pickaxe", "title": "合成备用石镐（下行前）",
                "actions": [{"op": "craft", "item": "minecraft:stone_pickaxe", "count": 1}],
                "requires": [],
                "produces": [{"kind": "inventory_at_least", "item": "minecraft:stone_pickaxe", "count": 2}],
                "done_when": [{"kind": "inventory_at_least", "item": "minecraft:stone_pickaxe", "count": 2}],
                "budget": {"attempts": 2, "seconds": 90}, "state": "active",
                "step": 0, "attempts": 0}
        self.run["nodes"] = [node]
        return node

    async def blocked_once(self):
        node = self.spare_node()
        self.run["inflight"] = {"node": node["id"], "task_id": "t1", "sent": self.now, "tick": 10,
                                "epoch": "e1"}
        adapter = types.SimpleNamespace(
            _find_agent_task=lambda agent, ident: {"task_id": "t1", "task_type": "craft",
                                                   "state": "failed", "message": "没有可用配方，或背包材料或空间不足"},
            query_survival=self.query)
        await self.probe._reconcile(adapter, self.run, {"epoch": "e1", "tick": 20}, self.run["inflight"])

    async def query(self, server, operation, params=None):
        if operation == "status":
            return {"data": {"agent": {}}}
        return {"data": {"world_id": "world", "run_id": "run", "bot_uuid": "bot",
                         "tick": 20, "epoch": "e1", "inventory": {}}}

    async def test_completed_underground_pickaxe_exits_before_surface_milestone(self):
        async def query(_server, operation, params=None):
            self.assertEqual(operation, "observe")
            return {"data": {"backend": "mineflayer"}}

        adapter = types.SimpleNamespace(query_survival=query)
        for route, expected in (("mine", "stair_exit"), ("stair", "stair_exit"), ("cave", "cave_exit")):
            with self.subTest(route=route):
                self.run.update(terrain_route=route, needs_replan=True)
                await self.probe._plan(adapter, self.run, evidence(iron_pickaxe=1))
                self.assertEqual(self.run["nodes"][0]["actions"][0]["op"], expected)
                self.assertFalse(self.run["needs_replan"])

    async def test_one_blocked_spare_still_allows_a_retry(self):
        await self.blocked_once()
        self.assertEqual(self.run.get("spare_tool_failures"), 1)
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        self.assertIsNotNone(planner.dispatch_starter(data, observed()),
                             "one failure is a transient; the rule may try once more")

    async def test_two_blocked_spare_nodes_stop_the_rule(self):
        await self.blocked_once()
        await self.blocked_once()
        self.assertEqual(self.run.get("spare_tool_failures"), 2)
        data = evidence(stone_pickaxe=1, cobblestone=3, stick=2, crafting_table=1)
        self.assertIsNone(
            planner.dispatch_starter(data, observed(),
                                     allow_spare=self.run.get("spare_tool_failures", 0) < 2),
            "round 91's 160 s craft loop must be impossible after two honest failures")


if __name__ == "__main__":
    unittest.main()
