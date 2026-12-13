"""Test the iron imitation data extraction and opt-in planner boundary."""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("mineastr_iron_policy_test")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
policy = importlib.import_module(f"{package.__name__}.iron_policy")
planner = importlib.import_module(f"{package.__name__}.survival_planner")
trainer = importlib.import_module(f"{package.__name__}.ml.train_iron_policy")


def learned_weights():
    return dict(version=1, features=list(policy.FEATURES), caps=list(policy.CAPS),
                labels=["mine_raw_iron", "mine_coal"],
                weights=[[0] * (len(policy.FEATURES) + 1), [0] * len(policy.FEATURES) + [1]])


class IronPolicyTests(unittest.TestCase):
    def test_only_available_actions_are_ranked_and_missing_weights_disable_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "weights.json")
            with patch.dict(os.environ, {"MINEASTR_IRON_POLICY": str(path)}):
                self.assertIsNone(policy.configured_policy())
                path.write_text(json.dumps(learned_weights()), encoding="utf-8")
                loaded = policy.configured_policy()
                self.assertEqual(loaded.rank({}, ["mine_raw_iron", "mine_coal", "mine_log"]),
                                 ["mine_coal", "mine_raw_iron"])
            with patch.dict(os.environ, {"MINEASTR_IRON_POLICY": ""}):
                self.assertIsNone(policy.configured_policy())

    def test_verified_candidates_limit_the_coal_before_iron_override(self):
        evidence = {"dimension": "minecraft:overworld", "inventory": {"minecraft:stone_pickaxe": 1}}
        targets = {name: {"name": name + "_ore", "dimension": evidence["dimension"], "x": x, "y": 64, "z": 0}
                   for x, name in enumerate(("iron", "coal"))}
        default = planner.iron_plan(evidence, targets)
        model = policy.Policy(learned_weights())
        self.assertEqual(default["nodes"][0]["id"], "tools_break_raw_iron")
        result = planner.imitation_iron_plan(evidence, targets, default, model)
        self.assertEqual(result["nodes"][0]["actions"], [{"op": "dig_block", "target": "coal"}])
        self.assertIs(default, planner.imitation_iron_plan(evidence, targets, default, None))
        self.assertIs(default, planner.imitation_iron_plan(evidence, {"iron": targets["iron"]}, default, model))
        evidence["inventory"]["minecraft:coal"] = 1
        self.assertIs(default, planner.imitation_iron_plan(evidence, targets, default, model))

    def test_examples_use_past_inventory_and_smelt_anchors_before_consumption(self):
        events = [
            ("session_start", {"world": {"id": "first"}}),
            ("inventory_snapshot", {"slots": []}),
            ("block_break", {"previous": "minecraft:oak_log"}),
            ("inventory_snapshot", {"slots": [{"id": "minecraft:raw_iron", "count": 3}]}),
            ("inventory_snapshot", {"slots": []}),
            ("smelt", {"item": "minecraft:iron_ingot"}),
            ("craft", {"item": "minecraft:iron_pickaxe"}),
            ("session_stop", {"dropped": 0}),
        ]
        with tempfile.TemporaryDirectory() as temp:
            lines = [dict(v=1, src="human", session="a", kind=kind, t_ms=t * 1000, **values)
                     for t, (kind, values) in enumerate(events)]
            Path(temp, "0001.jsonl").write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
            episode = trainer.read_episode(Path(temp))
        self.assertEqual(episode.seconds_to_iron, 6)
        self.assertEqual(episode.rows, ((policy.features({}), "mine_log"),
                                       (policy.features({"minecraft:raw_iron": 3}), "smelt_iron"),
                                       (policy.features({}), "craft_iron_pickaxe")))

    def test_fuel_choice_evaluation_matches_runtime_inventory_gate(self):
        ready = policy.features({"minecraft:stone_pickaxe": 1})
        fueled = policy.features({"minecraft:stone_pickaxe": 1, "minecraft:coal": 1})
        empty = policy.features({})
        training = [(ready, "mine_coal"), (ready, "mine_raw_iron")]
        held_out = [*training, (empty, "mine_coal"), (fueled, "mine_raw_iron")]
        report = trainer.evaluate(learned_weights(), training, held_out)
        self.assertEqual(report["fuel_free_choice"], dict(
            examples=2, scored=2, correct=1, always_iron_correct=1, always_coal_correct=1))
        coal_only = training[:1]
        report = trainer.evaluate(trainer.fit(coal_only), coal_only, held_out)
        self.assertEqual(report["fuel_free_choice"], dict(
            examples=2, scored=0, correct=0, always_iron_correct=1, always_coal_correct=1))

    def test_world_split_excludes_all_episodes_from_held_out_world(self):
        empty = policy.features({})
        episodes = [trainer.Episode("a", ((empty, "mine_log"),), 100),
                    trainer.Episode("a", ((empty, "mine_log"),), 110),
                    trainer.Episode("b", ((empty, "mine_raw_iron"),), 120)]
        _, report = trainer.train(episodes)
        first, second = report["folds"]
        self.assertEqual((first["training_examples"], first["examples"], first["correct_top1"]), (1, 2, 0))
        self.assertEqual((second["training_examples"], second["examples"], second["correct_top1"]), (2, 1, 0))


if __name__ == "__main__":
    unittest.main()
