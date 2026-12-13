#!/usr/bin/env python3
"""Fit and evaluate an inventory-conditioned policy from NeoForge recorder JSONL."""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import types
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# Load the plugin modules without starting AstrBot or importing its dependencies.
root = Path(__file__).resolve().parents[1]
package = types.ModuleType("_mineastr_iron_training")
package.__path__ = [str(root)]
sys.modules[package.__name__] = package
policy = importlib.import_module(f"{package.__name__}.iron_policy")


@dataclass(frozen=True)
class Episode:
    world: str
    rows: tuple
    seconds_to_iron: float


def read_episode(path):
    inventory = None
    recent = deque()
    start = iron_at = None
    complete = False
    rows = []
    segments = (segment for segment in path.glob("*.jsonl") if segment.stem.isdecimal())
    for segment in sorted(segments, key=lambda p: int(p.stem)):
        with segment.open(encoding="utf-8") as source:
            for line in source:
                event = json.loads(line)
                if event.get("v") != 1 or event.get("src") != "human":
                    continue
                kind, now = event["kind"], event["t_ms"]
                while recent and recent[0][0] < now - 90_000:
                    recent.popleft()
                if kind == "session_start":
                    if start is not None:
                        raise ValueError(f"Multiple sessions in {path}")
                    start = event
                if start is None or event["session"] != start["session"]:
                    continue
                if kind == "session_stop":
                    complete = event.get("dropped") == 0
                    continue
                if iron_at is not None:
                    continue
                if kind == "inventory_snapshot":
                    counts = Counter()
                    for slot in event["slots"]:
                        counts[slot["id"]] += slot["count"]
                    # Skip demonstrations that started with supplies in the backpack.
                    if inventory is None and counts:
                        return None
                    inventory = counts
                    if counts.get("minecraft:raw_iron", 0):
                        recent.append((now, counts))
                    continue
                if inventory is None:
                    continue
                label = {
                    "block_break": ("dig_block", "previous"),
                    "block_place": ("place_block", "current"),
                    "craft": ("craft", "item"),
                }.get(kind)
                state = inventory
                if label:
                    label = policy.action_label(label[0], event.get(label[1], ""))
                elif kind == "smelt" and event.get("item") == "minecraft:iron_ingot":
                    # Smelt records the output pickup, after its input was consumed.
                    # Anchor to the most recent raw-iron-bearing snapshot before it.
                    if recent:
                        state = recent[-1][1]
                        label = "smelt_iron"
                    recent.clear()
                if label:
                    example = (policy.features(state), label)
                    if not rows or rows[-1] != example:
                        rows.append(example)
                if label == "craft_iron_pickaxe":
                    iron_at = now
    if iron_at is None or not complete:
        return None
    return Episode(str(start["world"]["id"]), tuple(rows), (iron_at - start["t_ms"]) / 1000)


def fit(rows):
    """Train a small class-weighted softmax model with L2 regularization."""
    counts = Counter(label for _, label in rows)
    labels = [label for label in policy.ACTIONS if label in counts]
    x = np.asarray([(*values, 1.0) for values, _ in rows], dtype=np.float64)
    truth = np.eye(len(labels))[[labels.index(label) for _, label in rows]]
    scale = np.asarray([counts[label] ** -0.5 for _, label in rows])
    scale /= scale.sum()
    weights = np.zeros((len(labels), x.shape[1]))
    for _ in range(1200):
        logits = x @ weights.T
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs /= probs.sum(axis=1, keepdims=True)
        gradient = ((probs - truth) * scale[:, None]).T @ x
        gradient[:, :-1] += 0.01 * weights[:, :-1]
        weights -= 0.5 * gradient
    return {"version": 1, "features": list(policy.FEATURES), "caps": list(policy.CAPS),
            "labels": labels, "weights": weights.tolist()}


def evaluate(artifact, train, test):
    weights = np.asarray(artifact["weights"])
    labels = artifact["labels"]
    top1 = Counter()
    top3 = 0
    votes = Counter(label for _, label in train)
    majority = max(labels, key=votes.get)
    totals = Counter(label for _, label in test)
    confusion = Counter()
    pairwise = dict(examples=0, scored=0, correct=0, always_iron_correct=0, always_coal_correct=0)
    fuel_index = policy.FEATURES.index("fuel")
    stone_pickaxe_index = policy.FEATURES.index("stone_pickaxe")
    choice = {"mine_raw_iron", "mine_coal"}
    can_score_choice = choice <= set(labels)
    for values, truth in test:
        scores = weights @ np.asarray((*values, 1.0))
        order = [labels[i] for i in np.argsort(-scores, kind="stable")]
        top1[truth] += order[0] == truth
        top3 += truth in order[:3]
        if order[0] != truth:
            confusion[f"{truth} -> {order[0]}"] += 1
        # Candidate visibility is unobserved. Compare preferences assuming
        # both ores were available in these stone-pickaxe, fuel-free states.
        if values[stone_pickaxe_index] > 0 and values[fuel_index] == 0 and truth in choice:
            pairwise["examples"] += 1
            pairwise["always_iron_correct"] += truth == "mine_raw_iron"
            pairwise["always_coal_correct"] += truth == "mine_coal"
            if can_score_choice:
                preference = next(label for label in order if label in choice)
                pairwise["scored"] += 1
                pairwise["correct"] += preference == truth
    return {"examples": len(test), "correct_top1": sum(top1.values()), "correct_top3": top3,
            "fuel_free_choice": pairwise,
            "majority_label": majority, "majority_correct": totals[majority],
            "macro_recall": sum(top1[label] / size for label, size in totals.items()) / len(totals),
            "by_label": {label: {"correct": top1[label], "total": n} for label, n in sorted(totals.items())},
            "confusion": dict(confusion.most_common())}


def train(episodes):
    worlds = sorted({episode.world for episode in episodes})
    if len(worlds) < 2:
        raise ValueError("At least two distinct successful worlds are required for held-out evaluation")
    folds = []
    for world in worlds:
        train_rows = [row for e in episodes if e.world != world for row in e.rows]
        test_rows = [row for e in episodes if e.world == world for row in e.rows]
        folds.append({"held_out_world": world, "training_examples": len(train_rows),
                      **evaluate(fit(train_rows), train_rows, test_rows)})
    all_rows = [row for e in episodes for row in e.rows]
    report = {"episodes": [{"world": e.world, "examples": len(e.rows), "seconds_to_iron": e.seconds_to_iron}
                           for e in episodes],
              "folds": folds, "pooled": {key: sum(f[key] for f in folds) for key in
                                         ("examples", "correct_top1", "correct_top3", "majority_correct")}}
    return fit(all_rows), report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, help="Parent directory containing human recording directories")
    parser.add_argument("--out", type=Path, required=True, help="Local output directory")
    args = parser.parse_args()
    episodes = [episode for path in sorted(args.recordings.iterdir())
                if path.is_dir() and "_human_" in path.name and (episode := read_episode(path)) is not None]
    artifact, report = train(episodes)
    args.out.mkdir(parents=True, exist_ok=True)
    for filename, payload in (("weights.json", artifact), ("evaluation.json", report)):
        destination = args.out / filename
        temp = destination.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        temp.replace(destination)
    print(json.dumps({"episodes": report["episodes"], **report["pooled"]}, indent=2))


if __name__ == "__main__":
    main()
