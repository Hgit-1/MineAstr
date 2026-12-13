"""Round 89's cave search was unbounded in wall-clock terms.

The round spent 365 s on nine `no_mouth` scans in three bursts of three. Each
burst was legal on its own: `CAVE_SEARCHES_BEFORE_TUNNEL` counted consecutive
empty areas, and the counter was reset by an event in between (a completed
relocation, a successful entry, the six-block shaft that entry unlocked). The
bot therefore searched, dug six blocks, hit water, climbed out, and searched the
same area three more times.

The budget is a *total* one: two empty areas (25 s cap) and then a shaft, with a
third attempt available only when a mouth was actually seen and could not be
entered. After the third attempt the route digs regardless of the reason. Four
properties are pinned here:

1. The attempt counter is monotonic across the run - neither a successful
   entry, a cave exit, nor a shaft refunds it.
2. The spent wall clock is monotonic and is itself sufficient: once
   `CAVE_SEARCH_SECONDS` is gone the route must cut a shaft instead of waiting
   for another attempt.
3. The gate is consulted *before* another scan is offered, not only on the plan
   that follows a failed scan (round 89's actual bug: the following
   `survey_terrain` cleared the relocation flag and the scan was offered again
   without ever asking the gate).
4. The numbers stay inside the range the user asked for, and the total number of
   attempts is capped (`CAVE_SEARCHES_BEFORE_TUNNEL + CAVE_ENTRY_RETRIES`).
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_cave_budget_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
runner = importlib.import_module(f"{package.__name__}.task_runner")


def terrain_node(op, **extra):
    return {"id": op, "title": op, "requires": [], "produces": [], "done_when": [],
            "actions": [{"op": op, **extra}],
            "budget": {"attempts": 1, "seconds": 60},
            "state": "active", "step": 0, "attempts": 0,
            "started": 0.0, "terrain": True, "depends_on": []}


class CaveSearchBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.runner = runner.SurvivalRunner(
            lambda: None, None, path=Path(self.temp.name) / "runs.json",
            clock=lambda: self.now)
        self.run = {"run_id": "run", "world_id": "world", "bot_uuid": "bot", "server_id": "local",
                    "nodes": [], "targets": {}, "replans": 0, "version": 0, "state": "running",
                    "owner": "owner", "created_at": self.now, "milestones": {}, "deaths": 0,
                    "history": []}
        self.runner.runs["run"] = self.run
        self.runner.tokens["run"] = "secret"
        self.evidence = {"health": 20, "inventory": {"minecraft:stone_pickaxe": 1}}

    # --- helpers that mirror the real dispatch/reconcile contract -----------
    def scan(self, sector, seconds):
        """One dispatched `cave_enter` that scans for `seconds` and finds nothing.

        `_dispatch` stamps the start; `_terrain_finished` charges both the count
        and the elapsed clock at settlement, whatever the outcome. Doing that
        here keeps the test on the real contract instead of inventing a second
        one.
        """
        self.run["cave_search_started"] = self.now
        self.now += seconds
        node = terrain_node("cave_enter")
        self.runner._terrain_finished(
            self.run, node, "failed",
            f"[cave:no_mouth] 这一扇区没有安全可达且能进入的可见矿洞 nearest=-1 "
            f"sector={sector} sweep={sector + 1}")

    def relocate(self):
        self.runner._terrain_finished(self.run, terrain_node("survey_terrain", seek="iron_ore"),
                                      "completed")

    def next_op(self):
        return self.runner._terrain_route(self.run, self.evidence, None, "iron_ore")[0]["id"]

    # --- properties --------------------------------------------------------
    async def test_the_budget_unlocks_the_shaft_and_one_more_scan_is_never_offered(self):
        budget = self.runner.limits.CAVE_SEARCHES_BEFORE_TUNNEL
        for attempt in range(budget):
            self.assertEqual(self.next_op(), "cave_enter", f"attempt {attempt + 1}")
            self.scan(attempt, seconds=1.0)
            last = attempt + 1 >= budget
            # Every failure is answered by a relocation - except the one that
            # spent the budget, which opens the shaft immediately.
            self.assertEqual(self.next_op(), "mine_descent" if last else "survey_terrain")
            if not last:
                self.relocate()
        self.assertEqual(self.next_op(), "mine_descent",
                         "the gate is asked again, and still answers shaft")

    async def test_a_relocation_does_not_re_arm_the_search(self):
        # Round 89's actual loop: the scan fails, the route relocates, and the
        # relocation cleared the flag the cave-first branch was reading. Asking
        # the gate before offering a scan is what breaks the loop.
        budget = self.runner.limits.CAVE_SEARCHES_BEFORE_TUNNEL
        for attempt in range(budget):
            self.scan(attempt, seconds=1.0)
            if attempt + 1 < budget:
                self.relocate()
                self.assertIsNone(self.run.get("terrain_surface_retry"),
                                  "a relocation clears that flag - the gate must not depend on it")
        self.assertEqual(self.next_op(), "mine_descent")
        self.relocate()
        self.assertEqual(self.next_op(), "mine_descent",
                         "no fourth scan after a relocation")

    async def test_a_successful_entry_does_not_refund_the_attempt_budget(self):
        self.assertEqual(self.next_op(), "cave_enter")
        self.run["cave_search_started"] = self.now
        self.now += 3
        self.runner._terrain_finished(self.run, terrain_node("cave_enter"), "completed",
                                      receipt={"operation": "cave_enter",
                                               "position": {"x": 1, "y": 60, "z": 1}})
        self.assertEqual(self.run.get("iron_natural_rounds"), 1,
                         "a successful entry still spent one attempt")
        self.assertEqual(self.run.get("cave_search_spent"), 3.0,
                         "and its wall clock is charged like any other")
        # Walk back out of the cave: leaving is not a refund either.
        self.run["terrain_route"] = "cave"
        self.runner._terrain_finished(self.run, terrain_node("cave_exit"), "completed")
        self.assertEqual(self.run.get("iron_natural_rounds"), 1)
        self.assertEqual(self.run.get("cave_search_spent"), 3.0)

    async def test_the_total_wall_clock_budget_ends_the_search_before_the_attempt_limit(self):
        seconds = self.runner.limits.CAVE_SEARCH_SECONDS
        budget = self.runner.limits.CAVE_SEARCHES_BEFORE_TUNNEL
        # One slow scan is still fewer attempts than the counter allows, but the
        # clock is gone - and the clock is the budget that actually matters. The
        # recorded spread of a working scan is 0.5-17 s, so a scan that eats the
        # whole 25 s is already the 089 tail (362.88 s) in miniature.
        self.scan(0, seconds=seconds)
        self.assertLess(self.run["iron_natural_rounds"], budget,
                        "the attempt count alone would still allow another scan")
        self.assertGreaterEqual(self.run["cave_search_spent"], seconds)
        self.assertEqual(self.next_op(), "mine_descent",
                         "the wall clock alone must stop the search")
        self.relocate()
        self.assertEqual(self.next_op(), "mine_descent",
                         "no further scan after the clock is spent")

    async def test_a_shaft_that_hits_water_does_not_re_arm_the_search(self):
        # Round 89's exact loop: three scans, a shaft that hit water after six
        # blocks, then three more scans of the same area.
        budget = self.runner.limits.CAVE_SEARCHES_BEFORE_TUNNEL
        for attempt in range(budget):
            self.scan(attempt, seconds=1.0)
            if attempt + 1 < budget:
                self.relocate()
        self.assertEqual(self.next_op(), "mine_descent")
        self.runner._terrain_finished(
            self.run, terrain_node("mine_descent"), "completed",
            receipt={"operation": "mine_descent", "can_continue": False,
                     "stop_reason": "liquid_ahead", "position": {"x": 0, "y": 52, "z": 0}})
        self.assertEqual(self.run.get("iron_natural_rounds"), budget,
                         "the shaft is not a refund either")
        self.runner._terrain_finished(self.run, terrain_node("stair_exit"), "completed")
        self.assertNotEqual(self.next_op(), "cave_enter",
                            "the same area must not be scanned a fourth time")

    async def test_the_telemetry_reports_the_spent_clock(self):
        self.scan(0, seconds=4.0)
        state = runner.survival_planner.cave_search_state(self.run)
        self.assertEqual(state["spent_seconds"], 4.0)
        self.assertEqual(state["attempts"], 1)


class CaveSearchBudgetTableTests(unittest.TestCase):
    def test_the_budget_is_the_users_range(self):
        limits = runner.SurvivalRunner(
            lambda: None, None, path=Path(tempfile.mkdtemp()) / "r.json").limits
        self.assertGreaterEqual(limits.CAVE_SEARCH_SECONDS, 20)
        self.assertLessEqual(limits.CAVE_SEARCH_SECONDS, 30)
        # Two empty areas before the shaft (lowered from three on 2026-12-04).
        # Three is still an allowed value - a third scan is legal when a mouth
        # was seen - so the band is 2..3, not 2..2.
        self.assertGreaterEqual(limits.CAVE_SEARCHES_BEFORE_TUNNEL, 2)
        self.assertLessEqual(limits.CAVE_SEARCHES_BEFORE_TUNNEL, 3)

    def test_two_no_mouth_attempts_release_the_shaft(self):
        # The measured policy: a cave is an accelerator, not a gate. Two empty
        # areas and the route digs, even though the historical default was 3.
        limits = runner.SurvivalRunner(
            lambda: None, None, path=Path(tempfile.mkdtemp()) / "r.json").limits
        self.assertEqual(limits.CAVE_SEARCHES_BEFORE_TUNNEL, 2,
                         "the measured budget is two scans")
        empty = {"iron_natural_rounds": 2, "cave_absence_streak": 2,
                 "cave_sectors_searched": 2, "relocations": 1}
        self.assertTrue(runner.survival_planner.cave_descent_allowed(empty, limits))
        one = {**empty, "iron_natural_rounds": 1, "cave_absence_streak": 1}
        self.assertFalse(runner.survival_planner.cave_descent_allowed(one, limits),
                         "one scan is not yet evidence about the area")

    def test_a_seen_mouth_buys_exactly_one_more_attempt(self):
        # `mouth_unsafe`/`entry_failed` are site answers, so they must not count
        # as "this area has no cave". They buy one more scan - not one per
        # failure - because the measured policy caps the total at
        # CAVE_SEARCHES_BEFORE_TUNNEL + CAVE_ENTRY_RETRIES.
        limits = runner.SurvivalRunner(
            lambda: None, None, path=Path(tempfile.mkdtemp()) / "r.json").limits
        self.assertEqual(limits.CAVE_SEARCHES_BEFORE_TUNNEL + limits.CAVE_ENTRY_RETRIES, 3,
                         "the hard total is three attempts")
        seen = {"iron_natural_rounds": 2, "cave_absence_streak": 0,
                "cave_sectors_searched": 2, "relocations": 1}
        self.assertFalse(runner.survival_planner.cave_descent_allowed(seen, limits),
                         "a seen-but-blocked mouth keeps the cave route alive")
        spent = {**seen, "iron_natural_rounds": 3}
        self.assertTrue(runner.survival_planner.cave_descent_allowed(spent, limits),
                      "a third failed attempt must release the shaft")
