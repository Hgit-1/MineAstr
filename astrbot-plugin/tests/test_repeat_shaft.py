"""Round 95 dug the same shaft, hit the same water, and walked out four times.

The log is unambiguous (t=180.99 → 183.00 → 185.01 → 187.52 → 190.03):

    mine_descent  ... 下行到 y=49；停止原因 liquid_ahead
    stair_exit    ... 已执行
    survey_terrain ... 已执行
    mine_descent  ... 下行到 y=49；停止原因 liquid_ahead   (identical)

Each cycle cost ~6 s and none of them moved the Bot. The hazard was known - it
is exactly the `liquid_ahead` the descent had just reported - but `stair_exit`
clears `terrain_route` and `terrain_stop_reason` on a clean return, and the only
gate that could stop a fresh shaft (`terrain_mine_tried`) never expires. So the
next plan reopened the same site at once.

Two properties are pinned here:

1. A shaft that ended on a hazard is not re-opened from the same site until the
   Bot has actually relocated. The returned-to-surface state keeps the reason
   long enough for the next plan to see it.
2. A hazard site is charged like a site failure: after the configured number of
   distinct hazard pulls the route relocates instead of digging the same wall.
"""
from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_repeat_shaft_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
runner = importlib.import_module(f"{package.__name__}.task_runner")

EVIDENCE = {"health": 20, "dimension": "minecraft:overworld",
            "inventory": {"minecraft:stone_pickaxe": 2, "minecraft:cobblestone": 8,
                          "minecraft:crafting_table": 1}}


class RepeatShaftTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000.0
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.probe = runner.SurvivalRunner(lambda: None, None,
                                          path=Path(self.temp.name) / "runs.json",
                                          clock=lambda: self.now)
        self.run = {"run_id": "run", "world_id": "world", "bot_uuid": "bot", "server_id": "local",
                    "nodes": [], "targets": {}, "replans": 0, "version": 0, "state": "running",
                    "owner": "owner", "created_at": self.now, "milestones": {}, "deaths": 0,
                    "history": [], "iron_natural_rounds": 3, "cave_sectors_searched": 3,
                    "cave_absence_streak": 3, "terrain_mine_tried": True}
        self.probe.runs["run"] = self.run
        self.probe.tokens["run"] = "secret"

    def cycle(self, stop="liquid_ahead", survey_position=None, *, hazard=None, opening=None):
        """One descent that stops on a hazard, its return, and the next survey.

        Round 95's real sequence is descent -> stair_exit -> survey_terrain ->
        descent. The survey in between is what re-armed the blind shaft, so it
        has to be part of the fixture.
        """
        descent = runner.survival_planner.terrain_plan("mine_descent")[0]
        self.run["nodes"] = [descent]
        self.probe._terrain_finished(self.run, descent, "completed", receipt={
            "operation": "mine_descent", "position": hazard or {"x": 4, "y": 49, "z": -6},
            "can_continue": False, "stop_reason": stop, "depth": 21,
            **({"anchor": opening} if opening else {})})
        exit_node = runner.survival_planner.terrain_plan("stair_exit", active_route="stair_route")[0]
        self.run["nodes"] = [exit_node]
        self.probe._terrain_finished(self.run, exit_node, "completed", receipt={
            "operation": "stair_exit", "position": opening or {"x": 4, "y": 70, "z": -6}, "recovered": True})
        survey = runner.survival_planner.terrain_plan("survey_terrain", seek="iron_ore")[0]
        self.run["nodes"] = [survey]
        self.probe._terrain_finished(self.run, survey, "completed", receipt={
            "operation": "survey_terrain",
            "position": survey_position or {"x": 4, "y": 70, "z": -6}})
        return exit_node

    def next_ops(self):
        nodes = self.probe._terrain_route(self.run, EVIDENCE, None, "iron_ore")
        return [n["id"] for n in nodes] if nodes else []

    async def test_the_first_hazard_still_walks_out(self):
        self.cycle()
        ops = self.next_ops()
        self.assertNotIn("mine_descent", ops,
                         "after a hazard return the next plan must not re-dig the same site")
        self.assertTrue(ops and ops[0] in {"survey_terrain", "cave_enter"},
                        f"the route must relocate or try a cave, got {ops}")

    async def test_a_hazard_return_keeps_the_reason_for_the_next_plan(self):
        # Immediately after the return, before any survey, the reason survives
        # in its own key so the next plan can see it.
        descent = runner.survival_planner.terrain_plan("mine_descent")[0]
        self.run["nodes"] = [descent]
        self.probe._terrain_finished(self.run, descent, "completed", receipt={
            "operation": "mine_descent", "position": {"x": 4, "y": 49, "z": -6},
            "can_continue": False, "stop_reason": "liquid_ahead", "depth": 21})
        exit_node = runner.survival_planner.terrain_plan("stair_exit", active_route="stair_route")[0]
        self.run["nodes"] = [exit_node]
        self.probe._terrain_finished(self.run, exit_node, "completed", receipt={
            "operation": "stair_exit", "position": {"x": 4, "y": 70, "z": -6}})
        self.assertEqual(self.run.get("terrain_last_stop"), "liquid_ahead",
                         "the hazard is remembered after the return, not silently cleared")
        self.assertNotIn("mine_descent", self.next_ops())

    async def test_an_in_place_survey_does_not_reopen_the_site(self):
        # Round 95's surveys completed without the Bot leaving its cell, and the
        # very next plan cut the same wall again. A survey that did not move is
        # not a relocation and may not re-arm the blind shaft.
        self.cycle()
        self.assertNotIn("mine_descent", self.next_ops(),
                         "an in-place survey must not unlock the same site")

    async def test_repeated_cycles_without_relocation_never_dig_again(self):
        for _ in range(4):
            self.cycle()
            self.assertNotIn("mine_descent", self.next_ops(),
                             "a fresh shaft at the same site is the round-95 loop")

    async def test_the_route_still_recovers_after_a_real_relocation(self):
        self.cycle()
        # A survey that genuinely moved into a new area clears the veto.
        survey = runner.survival_planner.terrain_plan("survey_terrain", seek="iron_ore")[0]
        self.run["nodes"] = [survey]
        self.probe._terrain_finished(self.run, survey, "completed", receipt={
            "operation": "survey_terrain", "position": {"x": 60, "y": 71, "z": 40}})
        ops = self.next_ops()
        self.assertEqual(ops, ["mine_descent"],
                         "a new area is allowed to cut a new shaft")

    async def test_round_314_survey_inside_shaft_does_not_reopen_it(self):
        self.cycle(hazard={"x": -6, "y": 54, "z": -3},
                   opening={"x": -10, "y": 64, "z": -9},
                   survey_position={"x": -8, "y": 62, "z": -9})
        self.assertNotIn("mine_descent", self.next_ops())
        self.assertEqual(self.run["terrain_stop_anchor"], {"x": -10, "y": 64, "z": -9})
        survey = runner.survival_planner.terrain_plan("survey_terrain", seek="iron_ore")[0]
        self.run["nodes"] = [survey]
        self.probe._terrain_finished(self.run, survey, "completed", receipt={
            "operation": "survey_terrain", "position": {"x": -15, "y": 64, "z": -10}})
        self.assertEqual(self.next_ops(), ["mine_descent"])
        self.assertNotIn("terrain_stop_anchor", self.run)

    async def test_a_site_stop_is_not_treated_as_a_hazard(self):
        # depth_limit/sand_below already relaunch by design; this test only
        # guards that the hazard rule does not swallow them.
        self.cycle(stop="sand_below")
        self.assertIsNone(self.run.get("terrain_last_stop"))


if __name__ == "__main__":
    unittest.main()
