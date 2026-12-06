#!/usr/bin/env python3
"""Estimate resource discovery for *executed* Minecraft survey legs, by held-out seed.

Unchosen alternatives have no outcome. This evaluates prediction, not whether
re-ranking the alternatives would improve a live run.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RESOURCES = ("wood", "stone", "iron_ore", "coal_ore")
SUCCESS = {"reachable_resource", "exposed_resource", "cave_entrance"}
OBSERVED = SUCCESS | {"landed", "no_progress", "navigation_failed", "unsafe_landing"}
FEATURES = ("horizontal_distance", "elevation_change", "rule_score", "visited", "exact", "recall", *RESOURCES)


@dataclass(frozen=True)
class Example:
    seed: int
    seek: str
    features: tuple
    outcome: str
    seconds: float

    @property
    def label(self):
        return self.outcome in SUCCESS


def event_to_example(seed, event):
    if event.get("type") != "survey_attempt" or event.get("version") != 1:
        return None
    seek, outcome = event.get("seek"), event.get("outcome")
    choices, selected, start = event.get("choices"), event.get("selected"), event.get("start")
    if seek not in RESOURCES or outcome not in OBSERVED or not isinstance(choices, list):
        return None
    if type(selected) is not int or not 0 <= selected < len(choices):
        return None
    choice = choices[selected]
    if not isinstance(choice, dict):
        return None
    target, score, ms = choice.get("point"), choice.get("score"), event.get("elapsed_ms")
    if not isinstance(start, list) or len(start) != 3 or not isinstance(target, list) or len(target) != 3:
        return None
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (*start, *target, score, ms)) or ms < 0:
        return None
    values = (math.hypot(target[0] - start[0], target[2] - start[2]) / 16,
              (target[1] - start[1]) / 12, max(-3.0, min(3.0, score / 100)),
              *(float(choice.get(flag) is True) for flag in ("visited", "exact", "recall")),
              *(float(seek == resource) for resource in RESOURCES))
    return Example(seed, seek, values, outcome, ms / 1000)


def read_round(path):
    # A fresh save has a new world ID even on the same seed. Group by the
    # server-recorded seed, not by save name, to prevent cross-fold leakage.
    sessions = sorted(path.glob("game/mineastr/recordings/*_agent_*/0001.jsonl"))
    traces = sorted(path.glob("rounds/round-*-route.jsonl"))
    if len(sessions) != 1 or len(traces) != 1:
        return []
    with sessions[0].open(encoding="utf-8") as stream:
        header = json.loads(stream.readline())
    seed = header.get("world", {}).get("seed")
    if header.get("kind") != "session_start" or type(seed) is not int:
        return []
    with traces[0].open(encoding="utf-8") as stream:
        return [example for line in stream
                if (example := event_to_example(seed, json.loads(line))) is not None]


def fit(examples):
    matrix = np.asarray([(*r.features, 1.0) for r in examples], dtype=float)
    truth = np.asarray([r.label for r in examples], dtype=float)
    params = np.zeros(matrix.shape[1])
    for _ in range(500):
        probability = 1 / (1 + np.exp(-np.clip(matrix @ params, -30, 30)))
        gradient = (matrix.T @ (probability - truth)) / len(truth)
        gradient[:-1] += 0.08 * params[:-1]
        params -= 0.3 * gradient
    return params


def summarize(rows):
    seeds = sorted({r.seed for r in rows})
    report = {"attempts": len(rows), "seeds": len(seeds), "outcomes": dict(Counter(r.outcome for r in rows)),
              "by_seek": {seek: dict(Counter(r.outcome for r in rows if r.seek == seek)) for seek in RESOURCES},
              "held_out": [], "pooled": None}
    if len(seeds) < 3 or len({r.label for r in rows}) < 2:
        return report
    squared, prior_squared = [], []
    for seed in seeds:
        train = [r for r in rows if r.seed != seed]
        hold = [r for r in rows if r.seed == seed]
        if len({r.label for r in train}) < 2:
            continue
        params = fit(train)
        matrix = np.asarray([(*r.features, 1.0) for r in hold])
        labels = np.asarray([r.label for r in hold], dtype=float)
        probability = 1 / (1 + np.exp(-np.clip(matrix @ params, -30, 30)))
        # A smoothed, resource-specific frequency is a stronger comparator
        # than predicting the most common result for every kind of survey.
        prior = np.asarray([(1 + sum(t.label for t in train if t.seek == r.seek))
                            / (2 + sum(t.seek == r.seek for t in train)) for r in hold])
        error = (probability - labels) ** 2
        prior_error = (prior - labels) ** 2
        squared.extend(error)
        prior_squared.extend(prior_error)
        report["held_out"].append({"seed": seed, "attempts": len(hold), "discoveries": int(labels.sum()),
                                   "brier": float(error.mean()), "prior_brier": float(prior_error.mean())})
    if squared:
        report["pooled"] = {"scored": len(squared), "brier": float(np.mean(squared)),
                            "prior_brier": float(np.mean(prior_squared))}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round_dirs", nargs="+", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    rows = [row for path in dict.fromkeys(p.resolve() for p in args.round_dirs) for row in read_round(path)]
    report = json.dumps(summarize(rows), ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.write_text(report, encoding="utf-8")
    print(report, end="")


if __name__ == "__main__":
    main()
