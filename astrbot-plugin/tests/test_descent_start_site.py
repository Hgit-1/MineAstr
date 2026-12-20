"""A descent that never found legal ground must not pretend it cut a shaft.

Round 94 ended twice on the same fact:

1. ``mine_descent`` reported ``no_safe_cut, floor:air x4`` at y=78 after 1 s.
2. ``stair_exit`` then reported "没有可用的原路返回记录，且已知出口坐标不可达" and
   the run blocked.

The client fixes the cause (it now refuses to start a shaft on a canopy, see
``descent-start.test.js``). The scheduler has its own half of the bug: it
recorded ``terrain_route = "mine"`` for a descent that cut nothing, so the next
plan chose ``stair_exit`` and asked for a return route that could not exist.

The rule pinned here: ``no_safe_start`` is a *site* answer, not a shaft state.
The route stays closed, the site is charged, and the next plan relocates
instead of climbing out of a hole that was never dug.
"""
from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_start_site_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
runner = importlib.import_module(f"{package.__name__}.task_runner")


class DescentStartSiteTests(unittest.IsolatedAsyncioTestCase):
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
                    "cave_absence_streak": 3}
        self.probe.runs["run"] = self.run
        self.probe.tokens["run"] = "secret"
        self.evidence = {"health": 20, "dimension": "minecraft:overworld",
                         "inventory": {"minecraft:stone_pickaxe": 2,
                                       "minecraft:cobblestone": 8,
                                       "minecraft:crafting_table": 1}}

    def refused_stair(self, x=0):
        origin = {"x": x, "y": 65, "z": 0}
        self.run["inflight"] = {"sent": self.now - 3, "origin": origin}
        node = runner.survival_planner.terrain_plan("soil_staircase")[0]
        self.run["nodes"] = [node]
        self.probe._terrain_finished(self.run, node, "failed", "起点已尝试")
        self.assertEqual(self.run["terrain_history"][-1]["seconds"], 3)

    def survey(self, x):
        node = runner.survival_planner.terrain_plan("survey_terrain", seek="stone")[0]
        self.run["nodes"] = [node]
        self.probe._terrain_finished(self.run, node, "completed", receipt={"position": {"x": x, "y": 60, "z": 0}})

    def test_stair_retry_requires_real_horizontal_movement(self):
        self.refused_stair()
        self.survey(1)
        self.assertIn("stair_refusal", self.run)
        self.assertEqual(self.probe._terrain_route(self.run, self.evidence, None, "stone")[0]["id"], "survey_terrain")
        self.survey(4)
        self.assertNotIn("stair_refusal", self.run)

    def test_stair_relocation_does_not_rearm_a_previously_rejected_site(self):
        self.refused_stair(0)
        self.survey(8)
        self.assertNotIn("stair_refusal", self.run)
        self.refused_stair(8)
        self.survey(0)
        self.assertIn("stair_refusal", self.run, "going back to A must not count as a fresh site")
        self.assertEqual(self.probe._terrain_route(self.run, self.evidence, None, "stone")[0]["id"],
                         "survey_terrain")
        self.survey(12)
        self.assertNotIn("stair_refusal", self.run)

    def test_stair_relocation_stops_after_bounded_attempts(self):
        self.refused_stair()
        for _ in range(self.probe.limits.MAX_RELOCATIONS):
            self.survey(0)
        self.assertEqual(self.run["state"], "blocked")
        self.assertIn("换区达到上限", self.run["reason"])

    def finish(self, receipt):
        node = runner.survival_planner.terrain_plan("mine_descent")[0]
        self.run["nodes"] = [node]
        self.probe._terrain_finished(self.run, node, "completed", receipt=receipt)
        return node

    async def test_a_refused_start_does_not_open_a_shaft_route(self):
        node = self.finish({"operation": "mine_descent", "position": {"x": 217, "y": 78, "z": -184},
                            "can_continue": False, "stop_reason": "no_safe_start",
                            "start_refused": "floor:spruce_leaves", "depth": 0})
        self.assertNotEqual(self.run.get("terrain_route"), "mine",
                            "nothing was cut, so there is no shaft to walk out of")
        self.assertIn("no_safe_start", node["reason"])
        self.assertIn("spruce_leaves", node["reason"], "the refusal names the real floor block")

    async def test_the_next_plan_relocates_instead_of_climbing_out(self):
        self.finish({"operation": "mine_descent", "can_continue": False,
                     "stop_reason": "no_safe_start", "start_refused": "floor:air", "depth": 0})
        nodes = self.probe._terrain_route(self.run, self.evidence, None, "iron_ore")
        ids = [n["id"] for n in nodes] if nodes else []
        self.assertNotIn("stair_exit", ids,
                         "a never-dug shaft has no return route; asking for one blocks the run")
        self.assertEqual(ids, ["survey_terrain"],
                         "the site is spent: move to a different observation point")

    async def test_the_refused_node_settles_so_it_is_not_redispatched(self):
        # Round 97 logged the same refusal ~500 times because the node never
        # left `active`, so every tick re-dispatched it.
        node = self.finish({"operation": "mine_descent", "can_continue": False,
                            "stop_reason": "no_safe_start", "start_refused": "floor:air", "depth": 0})
        self.assertEqual(node["state"], "done",
                         "a terrain node that reported a result is settled, not still active")

    async def test_the_refused_node_releases_the_finished_action_for_replanning(self):
        # Round 206 stayed on the same completed receipt until the 300 s
        # deadline because the runner checks inflight before needs_replan.
        self.run["inflight"] = {"task_id": "finished-mine-descent"}
        node = self.finish({"operation": "mine_descent", "can_continue": False,
                            "stop_reason": "no_safe_start", "start_refused": "floor:crafting_table", "depth": 0})
        self.assertEqual(node["state"], "done")
        self.assertIsNone(self.run["inflight"])
        self.assertTrue(self.run["needs_replan"])

    async def test_the_site_failure_is_charged_so_the_run_still_ends(self):
        self.finish({"operation": "mine_descent", "can_continue": False,
                     "stop_reason": "no_safe_start", "start_refused": "floor:air", "depth": 0})
        self.assertGreaterEqual(self.run.get("site_blocks", 0), 1)
        self.assertTrue(self.run.get("terrain_surface_retry"),
                        "the same seed must not immediately try the same shaft again")

    async def test_a_real_shaft_stop_still_walks_out(self):
        # Regression guard: only the never-started case changes behaviour.
        self.finish({"operation": "mine_descent", "position": {"x": 1, "y": 55, "z": 2},
                     "can_continue": False, "stop_reason": "no_safe_cut",
                     "cut_refused": ["floor:water"], "depth": 12})
        self.assertEqual(self.run.get("terrain_route"), "mine")
        nodes = self.probe._terrain_route(self.run, self.evidence, None, "iron_ore")
        self.assertEqual([n["id"] for n in nodes], ["stair_exit"],
                         "a shaft that cut treads is still walked out")


if __name__ == "__main__":
    unittest.main()
