"""Tests for the PVE pipeline: spec, extraction, simulator, splits, export.

Run:
    ml/.venv/bin/python -m unittest discover -s ml/pve/tests -q
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ML = Path(__file__).resolve().parent.parent.parent
PVE = ML / "pve"
sys.path.insert(0, str(ML))
sys.path.insert(0, str(PVE))

import build_dataset  # noqa: E402
import data as pvedata  # noqa: E402
import export_model  # noqa: E402
import extract_real  # noqa: E402
import sim  # noqa: E402
import spec  # noqa: E402


class SpecTest(unittest.TestCase):
    def test_state_dim_is_values_plus_mask(self):
        self.assertEqual(spec.STATE_DIM, spec.FEATURE_COUNT * 2)
        self.assertEqual(spec.ACTIONS, ["attack", "retreat", "keep_working"])

    def test_unknown_values_are_masked_out_not_guessed(self):
        vector, mask, problems = spec.build_vector({"health": 0.9, "in_water": 1.0}, {"health"})
        self.assertEqual(vector[spec.FEATURE_INDEX["health"]], 0.9)
        self.assertEqual(mask[spec.FEATURE_INDEX["health"]], 1.0)
        self.assertEqual(vector[spec.FEATURE_INDEX["in_water"]], 0.0)
        self.assertEqual(mask[spec.FEATURE_INDEX["in_water"]], 0.0)
        self.assertTrue(problems, "a value outside the declared observable set is reported")

    def test_values_are_clipped_to_unit_interval(self):
        vector, _, _ = spec.build_vector(
            {"health": 17.0, "food": -3.0, "light_level": float("nan")},
            {"health", "food", "light_level"})
        for value in vector[:spec.FEATURE_COUNT]:
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)

    def test_denylists_match_the_javascript_rule(self):
        combat_js = (ML.parent.parent / "auto-survival-mod/src/agent/combat.js").read_text(encoding="utf-8")
        for name in sorted(spec.NEVER_ENGAGE):
            self.assertIn(f"'{name}'", combat_js, f"{name} not in combat.js NEVER_AUTO_ENGAGE")
        for name in sorted(spec.RETREAT_ON_SIGHT):
            self.assertIn(f"'{name}'", combat_js, f"{name} not in combat.js RETREAT_ON_SIGHT")


class SimulatorTest(unittest.TestCase):
    def test_generation_is_deterministic(self):
        first = sim.generate(worlds=2, samples_per_world=20)
        second = sim.generate(worlds=2, samples_per_world=20)
        self.assertEqual(json.dumps(first["samples"]), json.dumps(second["samples"]))

    def test_a_different_world_seed_produces_different_samples(self):
        first = sim.generate_world(1, 10)
        second = sim.generate_world(2, 10)
        self.assertNotEqual(json.dumps(first), json.dumps(second))

    def test_every_sample_is_marked_synthetic(self):
        for sample in sim.generate(worlds=1, samples_per_world=25)["samples"]:
            self.assertEqual(sample["source"], "synthetic")
            self.assertTrue(sample["world_id"].startswith("sim-"))

    def test_features_and_labels_are_consistent(self):
        for sample in sim.generate(worlds=1, samples_per_world=40)["samples"]:
            self.assertIn(sample["action"], spec.ACTIONS)
            self.assertEqual(len(sample["features"]), spec.FEATURE_COUNT)
            self.assertEqual(len(sample["mask"]), spec.FEATURE_COUNT)
            self.assertTrue(all(bit == 1.0 for bit in sample["mask"]),
                            "the simulator observes every feature")
            self.assertGreaterEqual(sample["expected_damage"], 0.0)
            self.assertLessEqual(sample["expected_damage"], 1.0)

    def test_floor_samples_are_labelled_retreat(self):
        samples = sim.generate(worlds=2, samples_per_world=60)["samples"]
        floors = [sample for sample in samples if sample["floor"]]
        self.assertTrue(floors, "the generator should include floor-band samples")
        for sample in floors:
            self.assertEqual(sample["action"], "retreat")
            audit = sample["audit"]
            health = audit["health"]
            creeper = any(mob["name"] == "creeper" and mob["distance"] <= 5.0
                          for mob in audit["mobs"])
            self.assertTrue(health <= 10.0 or creeper or audit["in_lava"])

    def test_retreating_never_takes_more_damage_than_standing_still(self):
        """A logic sanity check on the damage model, not a statistical claim."""
        samples = sim.generate(worlds=1, samples_per_world=50)["samples"]
        checked = 0
        for sample in samples:
            if sample["floor"] or sample["audit"]["in_water"]:
                continue
            damage = sample["damage_by_action"]
            if sample["audit"]["mobs"] and not sample["audit"]["blocked_behind"]:
                self.assertLessEqual(damage["retreat"], damage["keep_working"] + 1e-9)
                checked += 1
        self.assertGreater(checked, 5)

    def test_rollout_is_pure(self):
        rng_source = sim.sample_state(__import__("random").Random(7), 0)
        snapshot = json.dumps(rng_source, sort_keys=True)
        sim.rollout(rng_source, "attack")
        sim.rollout(rng_source, "retreat")
        self.assertEqual(json.dumps(rng_source, sort_keys=True), snapshot)


class ExtractionTest(unittest.TestCase):
    def test_clock_parsing(self):
        self.assertEqual(extract_real.parse_clock("[2811月2026 02:41:54.727] [x]"), 2 * 3600 + 41 * 60 + 54.727)
        self.assertIsNone(extract_real.parse_clock("no clock here"))

    def test_combat_events_become_samples(self):
        lines = [
            "[2811月2026 02:41:54.727] [MineAstr-Agent-IO/INFO] [com.mineastr.MineAstr/]: "
            "MineAstr Agent 开始自主防卫：target=zombie id=1420 distance=3.3",
            "[2811月2026 02:41:57.000] [MineAstr-Agent-IO/WARN] [com.mineastr.MineAstr/]: "
            "MineAstr Agent 自主撤退：threat=zombie reason=low_health target={\"x\":1,\"y\":2,\"z\":3}",
        ]
        timeline = extract_real.LogTimeline("fake.log.gz", "fake")
        timeline.parse(iter(lines))
        samples = extract_real.samples_from_timeline(timeline)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["action"], "retreat")
        self.assertEqual(samples[0]["source"], "real")

    def test_a_death_in_the_window_is_attributed_to_the_decision(self):
        lines = [
            "[2811月2026 02:41:54.727] [MineAstr-Agent-IO/INFO] [com.mineastr.MineAstr/]: "
            "MineAstr Agent 开始自主防卫：target=skeleton id=1 distance=4.0",
            "[2811月2026 02:41:57.700] [Server thread/INFO] "
            "[net.minecraft.server.MinecraftServer/]: AstrBot was shot by Skeleton",
        ]
        timeline = extract_real.LogTimeline("fake.log.gz", "fake")
        timeline.parse(iter(lines))
        samples = extract_real.samples_from_timeline(timeline)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["outcome"], "death")

    def test_real_samples_only_claim_observable_features(self):
        lines = [
            "[2811月2026 02:41:54.727] [MineAstr-Agent-IO/INFO] [com.mineastr.MineAstr/]: "
            "MineAstr Agent 开始自主防卫：target=zombie id=1 distance=3.0",
        ]
        timeline = extract_real.LogTimeline("fake.log.gz", "fake")
        timeline.parse(iter(lines))
        sample = extract_real.samples_from_timeline(timeline)[0]
        known = set(sample["known_features"])
        # The log never records these; a sample that claims them is cheating.
        for forbidden in ("health", "food", "armor_points", "target_health", "damage_3s"):
            self.assertNotIn(forbidden, known)
            self.assertEqual(sample["mask"][spec.FEATURE_INDEX[forbidden]], 0.0)

    def test_missing_health_is_masked_not_assumed_full(self):
        lines = [
            "[2811月2026 02:41:54.727] [MineAstr-Agent-IO/INFO] [com.mineastr.MineAstr/]: "
            "MineAstr Agent 开始自主防卫：target=zombie id=1 distance=3.0",
        ]
        timeline = extract_real.LogTimeline("fake.log.gz", "fake")
        timeline.parse(iter(lines))
        sample = extract_real.samples_from_timeline(timeline)[0]
        self.assertEqual(sample["features"][spec.FEATURE_INDEX["health"]], 0.0)
        self.assertEqual(sample["mask"][spec.FEATURE_INDEX["health"]], 0.0)


class SplitTest(unittest.TestCase):
    def test_split_is_stable_and_keyed_by_world(self):
        self.assertEqual(build_dataset.split_for("sim-1"), build_dataset.split_for("sim-1"))
        assignment = build_dataset.assign([{"world_id": f"sim-{index}"} for index in range(50)])
        self.assertGreater(len(set(assignment.values())), 1)

    def test_no_world_lands_in_two_splits(self):
        samples = [{"world_id": f"sim-{index}"} for index in range(200) for _ in range(3)]
        assignment = build_dataset.assign(samples)
        tagged = build_dataset.tag(samples, assignment)
        mapping = {}
        for sample in tagged:
            mapping.setdefault(sample["world_id"], set()).add(sample["split"])
        self.assertTrue(all(len(splits) == 1 for splits in mapping.values()))


class ExportTest(unittest.TestCase):
    def test_reference_forward_matches_pytorch(self):
        try:
            import torch
            from model import PveNet
        except ImportError:
            self.skipTest("torch unavailable")
        torch.manual_seed(3)
        model = PveNet(hidden=32)
        model.eval()
        model_json = {"architecture": export_model.architecture(model)}
        vector = [0.5] * spec.STATE_DIM
        reference = export_model.js_forward(model_json, vector)
        with torch.no_grad():
            output = model(torch.tensor([vector], dtype=torch.float32))
            expected = torch.softmax(output["logits"], dim=1)[0].tolist()
        for left, right in zip(reference["probabilities"], expected):
            self.assertAlmostEqual(left, right, places=5)

    def test_parameter_budget(self):
        try:
            from model import PveNet
        except ImportError:
            self.skipTest("torch unavailable")
        self.assertLess(PveNet().num_parameters(), 50_000)

    def test_export_roundtrip_and_parity(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch unavailable")
        dataset_path = PVE / "data" / "dataset.json"
        checkpoint = PVE / "runs" / "final" / "seed2" / "model.pt"
        if not dataset_path.exists() or not checkpoint.exists():
            self.skipTest("no trained checkpoint in this checkout")
        directory = Path(tempfile.mkdtemp())
        try:
            import subprocess
            result = subprocess.run(
                [sys.executable, str(PVE / "export_model.py"),
                 "--run", str(checkpoint.parent),
                 "--out", str(directory / "model.json"),
                 "--parity-out", str(directory / "parity.json")],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            model = json.loads((directory / "model.json").read_text(encoding="utf-8"))
            self.assertEqual(model["format"], "mineastr-pve-combat/1")
            self.assertLess(model["parameters"], 50_000)
            parity = json.loads((directory / "parity.json").read_text(encoding="utf-8"))
            self.assertLess(parity["max_delta_python_vs_exported"], 2e-4)
        finally:
            shutil.rmtree(directory, ignore_errors=True)


class DatasetTest(unittest.TestCase):
    def test_real_and_synthetic_never_pool(self):
        path = PVE / "data" / "dataset.json"
        if not path.exists():
            self.skipTest("no dataset in this checkout")
        dataset = pvedata.load(path)
        self.assertIn("real", dataset)
        self.assertIn("synthetic", dataset)
        self.assertTrue(all(s["source"] == "real" for s in dataset["real"]["samples"]))
        self.assertTrue(all(s["source"] == "synthetic" for s in dataset["synthetic"]["samples"]))
        for split in ("train", "val", "test"):
            self.assertIn(split, dataset["split_counts"]["synthetic"])


if __name__ == "__main__":
    unittest.main()
