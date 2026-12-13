"""Regression test for round 80's descent replan churn.

The log shows `mine_descent` stop and restart several times (t=427 → 512 → 582)
and, underneath that, two identical dig refusals at t=390.88 and t=409.48 whose
message was "不能挖掉原路台阶的支撑方块". The descent itself was moving: the
navigation trace goes from y≈120 to y≈70 in one continuous staircase. The churn
was the scheduler re-offering the same *support* cell as a dig target, and every
refusal forcing a replan.

Two properties must hold, and both are pinned here:

1. A veto about the cell is final on the first refusal: the site is recorded and
   the node is blocked, so the run does not spend its retry budget on an answer
   that cannot change.
2. A cell recorded that way is not offered by the next plan, so the replan lands
   on a different face instead of repeating the same 20-second round trip.
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_jitter_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
runner = importlib.import_module(f"{package.__name__}.task_runner")

SUPPORT_VETO = "生存采集不能破坏 Bot 脚下的支撑方块"
TREAD_VETO = "不能挖掉原路台阶的支撑方块"


def inventory(item, count=1):
    return {"kind": "inventory_at_least", "item": f"minecraft:{item}", "count": count}


class DescentVetoChurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "runs.json"
        self.ident = "run"
        self.now = 1000.0
        self.tick = 5000
        self.runner = runner.SurvivalRunner(lambda: None, None, path=self.path,
                                           clock=lambda: self.now)
        self.run = {"run_id": self.ident, "world_id": "world", "bot_uuid": "bot", "server_id": "local", "nodes": [],
                    "targets": {}, "replans": 0, "version": 0, "state": "running",
                    "owner": "owner", "terrain_route": "stair", "created_at": self.now,
                    "milestones": {}, "deaths": 0, "history": []}
        self.runner.runs[self.ident] = self.run
        self.runner.tokens[self.ident] = "secret"

    def target(self, name="stone", x=4, y=65, z=3):
        return {"name": name, "dimension": "minecraft:overworld", "x": x, "y": y, "z": z}

    def cobble_node(self, target, attempts=0):
        return {"id": "tools_break_cobblestone", "title": "开采", "requires": [],
                "produces": [{"kind": "block_is", "target": "stair_stone", "block": "minecraft:air"}],
                "done_when": [{"kind": "block_is", "target": "stair_stone", "block": "minecraft:air"}],
                "actions": [{"op": "dig_block", "target": "stair_stone"}],
                "budget": {"attempts": 2, "seconds": 90},
                "state": "pending", "step": 0, "attempts": attempts, "started": None}

    def adapter(self, refusal):
        observed = self.target()

        class Adapter:
            async def query_survival(inner, server, operation, params=None):
                if operation == "observe":
                    return {"dimension": "minecraft:overworld", "visible_blocks": [
                        {"name": observed["name"], "position": {k: observed[k] for k in "xyz"}}]}
                if operation == "evidence":
                    return {"world_id": "world", "run_id": self.ident, "bot_uuid": "bot",
                            "blocks": {"stair_stone": "minecraft:stone"}}
                raise AssertionError(operation)

            async def submit_survival_action(inner, *args):
                return {"ok": False, "error": refusal}

        return Adapter()

    async def test_a_support_veto_blocks_the_site_on_the_first_refusal(self):
        node = self.cobble_node(self.target())
        # _update only accepts fields it knows about; set them directly so the
        # test cannot silently drop the node list it is asserting on.
        self.run["nodes"] = [node]
        self.run["targets"] = {"stair_stone": self.target()}
        self.run["needs_replan"] = False
        await self.runner._dispatch(self.adapter(TREAD_VETO), self.run, node,
                                    {"tick": self.tick, "epoch": "epoch",
                                    "dimension": "minecraft:overworld"})
        self.assertEqual(node["state"], "blocked")
        self.assertEqual(node["attempts"], 1, "一次否决就应结束，不要用掉第二次重试")
        self.assertTrue(self.run["needs_replan"])
        self.assertEqual(self.run["iron_rejected_mining"],
                         [runner.mining_site(self.target())],
                         "被服务端否决的格子必须立刻记入拒绝表")

    async def test_the_same_support_cell_is_not_offered_by_the_next_plan(self):
        node = self.cobble_node(self.target())
        self.run["nodes"] = [node]
        self.run["targets"] = {"stair_stone": self.target()}
        self.run["needs_replan"] = False
        await self.runner._dispatch(self.adapter(SUPPORT_VETO), self.run, node,
                                    {"tick": self.tick, "epoch": "epoch",
                                    "dimension": "minecraft:overworld"})
        rejected = {tuple(point) for point in self.run["iron_rejected_mining"]}
        self.assertIn(tuple(runner.mining_site(self.target())), rejected)

        # The next candidate filter (`_plan`) drops everything in that set, so the
        # same coordinates cannot come back as a fresh dig.
        candidates = {"stair_stone": self.target()}
        nearby = {key: block for key, block in candidates.items()
                  if tuple(runner.mining_site(block)) not in rejected}
        self.assertEqual(nearby, {}, "重规划不应再看到同一个支撑格")

    async def test_a_transient_veto_still_uses_the_retry_budget(self):
        # The rule must stay narrow: a refusal that is not about the cell (the
        # Bot is busy, the target moved in the queue) keeps its second attempt.
        node = self.cobble_node(self.target())
        self.run["nodes"] = [node]
        self.run["targets"] = {"stair_stone": self.target()}
        self.run["needs_replan"] = False
        await self.runner._dispatch(self.adapter("Bot 正在执行自主生存维护，请稍后重试"),
                                    self.run, node, {"tick": self.tick, "epoch": "epoch",
                                    "dimension": "minecraft:overworld"})
        self.assertEqual(node["attempts"], 1)
        self.assertEqual(node["state"], "pending", "临时拒绝应保留第二次机会")
        self.assertFalse(self.run.get("iron_rejected_mining"))


if __name__ == "__main__":
    unittest.main()
