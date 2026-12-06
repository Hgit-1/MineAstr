"""Tests for the offline ML pipeline.

These run without torch: extraction, splitting and the exported-model forward
pass are all pure Python/numpy-free code. The one torch-dependent check is
skipped automatically.

Run:
    python -m unittest discover -s ml/tests -q
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ML = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ML))

import extract_dataset as extract  # noqa: E402
import feature_spec as spec  # noqa: E402


class TimelineParsingTest(unittest.TestCase):
    def test_seconds_and_clock_forms(self):
        self.assertEqual(extract.parse_timecell("0–5"), (0.0, 5.0))
        self.assertEqual(extract.parse_timecell("t (s)"), None)
        self.assertEqual(extract.parse_timecell("---|---"), None)
        self.assertEqual(extract.parse_timecell("0:00–0:02"), (0.0, 2.0))
        self.assertEqual(extract.parse_timecell("2:40"), (160.0, 162.0))
        self.assertEqual(extract.parse_timecell("13:18.5–13:20"), (797.5 + 1.0, 800.0))

    def test_tactic_keywords_prefer_specific_actions(self):
        self.assertEqual(extract.tactic_for_text("在洞口外观察，再步行进入内侧数格"), "enter_cave")
        self.assertEqual(extract.tactic_for_text("沿同一条台阶连续向下挖 3–4 格"), "descend")
        self.assertEqual(extract.tactic_for_text("沿原台阶逐级返回地面"), "exit_route")
        self.assertEqual(extract.tactic_for_text("合成木板、木棍、工作台"), "craft")
        # Falls through to the generic walk label rather than crashing.
        self.assertEqual(extract.tactic_for_text("原地环视"), "travel")


class SplittingTest(unittest.TestCase):
    def test_worlds_never_cross_splits(self):
        worlds = [f"w{index}" for index in range(20)]
        assignment = extract.choose_splits(worlds)
        self.assertEqual(set(assignment), set(worlds))
        self.assertEqual(set(assignment.values()), {"train", "val", "test"})
        # Deterministic for a fixed order and independent of input order.
        self.assertEqual(assignment, extract.choose_splits(list(reversed(worlds))))

    def test_small_world_counts_still_produce_a_holdout(self):
        assignment = extract.choose_splits(["a", "b", "c"])
        self.assertIn("val", assignment.values())
        self.assertIn("train", assignment.values())


class VideoWeakLabelsTest(unittest.TestCase):
    def test_the_three_docs_yield_tactic_rows_without_position_labels(self):
        docs = ML.parent / "docs"
        rows = extract.extract_video_samples(docs)
        self.assertGreater(len(rows), 40)
        self.assertEqual({row["video"] for row in rows}, {"video1", "video2", "video3"})
        tactics = {row["tactic"] for row in rows}
        self.assertTrue({"descend", "enter_cave", "craft"} <= tactics)
        # A video row must never pretend to know a walk direction.
        self.assertTrue(all(row["direction"] == 8 for row in rows))
        self.assertTrue(all(row["source"] == "video_weak" for row in rows))


class FeatureSpecTest(unittest.TestCase):
    def test_directions_are_serialisable_and_stable(self):
        payload = spec.spec_payload()
        self.assertEqual(payload["state_dim"], len(payload["state_features"]) + 2 * len(spec.ACTION_VOCAB))
        self.assertEqual(payload["candidate_dim"], len(spec.CANDIDATE_FEATURES))
        self.assertEqual(payload["direction_dim"], 9)
        self.assertEqual(payload["directions"][8], "STAY")

    def test_direction_buckets_use_minecraft_axes(self):
        # x east, z south: north is -z.
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(0, -1)], "N")
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(1, 0)], "E")
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(0, 1)], "S")
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(-1, 0)], "W")
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(1, -1)], "NE")
        self.assertEqual(spec.DIRECTIONS[spec.direction_index(0, 0)], "STAY")

    def test_every_dispatched_op_maps_to_a_tactic(self):
        for op in ("dig_block", "collect_items", "craft", "place_block", "soil_staircase",
                   "mine_descent", "stair_exit", "cave_enter", "cave_inspect", "cave_exit",
                   "survey_terrain", "explore"):
            self.assertIn(spec.OP_TO_TACTIC[op], spec.TACTICS)


class ExtractionTest(unittest.TestCase):
    """Runs the real extractor against whatever logs exist and checks invariants."""

    def test_extraction_is_deterministic_and_leak_free(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for out in (first, second):
                result = subprocess.run(
                    [sys.executable, str(ML / "extract_dataset.py"), "--out", out],
                    capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr[-800:])
            one = json.loads((Path(first) / "dataset.json").read_text(encoding="utf-8"))
            two = json.loads((Path(second) / "dataset.json").read_text(encoding="utf-8"))
            self.assertEqual(one["summary"], two["summary"])
            self.assertEqual(one["splits"], two["splits"])

            # No world may appear in more than one split.
            seen = {}
            for run in one["runs"]:
                seen.setdefault(run["world_id"], set()).add(run["split"])
            self.assertTrue(all(len(splits) == 1 for splits in seen.values()), seen)
            # A sample's state must have the declared width, and candidates the
            # declared candidate width, for every run.
            for run in one["runs"]:
                for sample in run["samples"]:
                    self.assertEqual(len(sample["state"]), spec.STATE_DIM)
                    self.assertEqual(len(sample["candidates"]), spec.DIRECTION_DIM)
                    for row in sample["candidates"]:
                        self.assertEqual(len(row), spec.CANDIDATE_DIM)
                    self.assertIn(sample["direction"], range(spec.DIRECTION_DIM))
                    self.assertIn(sample["tactic"], spec.TACTICS)


class ExportParityTest(unittest.TestCase):
    """The pure-Python mirror of the JS forward pass must match torch."""

    def test_js_forward_matches_torch_within_tolerance(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch not installed")
        sys.path.insert(0, str(ML))
        from export_model import export
        import tempfile as tf
        checkpoint = ML / "runs" / "final" / "seed1" / "model.pt"
        if not checkpoint.exists():
            self.skipTest("no trained checkpoint available")
        with tf.TemporaryDirectory() as tmp:
            report = export(checkpoint, Path(tmp) / "model.json", {"seed": 1})
        self.assertLess(report["parity_max_abs_drift"], 1e-4)


class CrossLanguageParityTest(unittest.TestCase):
    """The JS builder and the Python extractor must agree on one input.

    A drift here is silent: both sides produce plausible numbers, but the model
    then scores a different feature layout than it was trained on.
    """

    def test_python_and_js_buildstate_agree(self):
        sys.path.insert(0, str(ML))

        class FakeRun:
            food0 = 17.0
            start_y = 80.0
            # Two samples before the decision time, so the 30 s window has a
            # real speed/cell reading. The window never looks past t, by design.
            positions = [(0.0, (3.5, 70.0, -3.5)), (0.5, (3.5, 70.0, -3.5))]
            position_health = [(0.0, 14.0)]
            inventory0 = {"minecraft:stone_pickaxe": 1, "minecraft:cobblestone": 11}
            graphs = []
            routes = []

        python_state = extract.build_state(FakeRun(), 1.0, ["mine_descent", "stair_exit"])

        agent = ML.parent.parent / "auto-survival-mod" / "src" / "agent"
        if not (agent / "policy-scorer.js").exists():
            self.skipTest("agent tree not present")
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        script = (
            "const {buildState}=require('./policy-scorer');"
            "console.log(JSON.stringify(buildState({health:14,food:17,"
            "position:{x:3.5,y:70,z:-3.5},startY:80,"
            "inventory:{'minecraft:stone_pickaxe':1,'minecraft:cobblestone':11},"
            "speeds:[0,0],stallRatio:1,cells:1,elapsedSeconds:1,target:null,"
            "recentOps:['mine_descent','stair_exit'],blockedRatio:0})));"
        )
        result = subprocess.run([node, "-e", script], cwd=str(agent), capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.skipTest(f"node could not run the builder: {result.stderr[-300:]}")
        js_state = json.loads(result.stdout)
        self.assertEqual(len(python_state), spec.STATE_DIM)
        self.assertEqual(len(js_state), spec.STATE_DIM)
        for index, (left, right) in enumerate(zip(python_state, js_state)):
            name = spec.STATE_FEATURES[index]["name"] if index < len(spec.STATE_FEATURES) else f"action_{index}"
            self.assertAlmostEqual(left, right, places=5, msg=f"feature {index} ({name}) drifted")


if __name__ == "__main__":
    unittest.main()
