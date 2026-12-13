"""Offline "should this step be abandoned?" head (docs/ml-strategy-review.md §5.4 B).

This trains a *suggestion* score, never a veto: the rules keep every stop reason
they already have (low health, water/lava, protected blocks, no-support digging,
route rollback). The value of the head is only that it can rank which legal step
is most likely to come back blocked.

Label
-----
``success_observed == 1 and success == 0`` -> 1 (the server receipt says the op
failed). Verified receipts count as 0. Unobserved outcomes are dropped: a node
whose window ended before a receipt arrived says nothing about success.

Features
--------
The frozen 50-dim client-visible state vector (``feature_spec.build_state``) plus
a one-hot of the dispatched op's tactic. No seed, chunk cache or future frame.

Reported metrics
----------------
* AUC / accuracy / Brier per split, split by world as the scorer is.
* The honest baselines: "predict the op's own training base rate" and "predict
  blocked iff cave_enter" -- both use only what the rules already know, so any
  claim that the head adds information has to beat them.
* Within-op AUC, since the headline number is dominated by op identity.

The slogan for the result is: if it cannot beat the op-rate baseline out of
sample, it is a memorised lookup table and must not be wired into the runtime.

Usage:
    ml/.venv/bin/python ml/train_resolve_head.py --epochs 500 --out ml/runs/resolve
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import feature_spec as spec  # noqa: E402
from data import load_dataset  # noqa: E402

TACTICS = list(spec.TACTICS)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def load_rows(dataset_path: Path | None = None) -> Tuple[List[dict], dict]:
    dataset = load_dataset(dataset_path)
    rows = []
    # ``load_dataset`` exposes splits; walk every split once so each world is
    # seen exactly once even though several splits share the raw run list.
    seen = set()
    for split in ("train", "val", "test"):
        for sample in dataset[split].samples:
            key = (sample["world_id"], sample["run"], sample["t"])
            if key in seen:
                continue
            seen.add(key)
            if not sample["success_observed"]:
                continue
            one_hot = [1.0 if sample["tactic"] == name else 0.0 for name in TACTICS]
            rows.append({
                "x": list(sample["state"]) + one_hot,
                "y": 0.0 if sample["success"] else 1.0,
                "world": sample["world_id"],
                "split": split,
                "op": sample["op"],
                "reason": sample["blocked_reason"],
            })
    return rows, {"path": str(dataset.path)}


def standardize(train: Sequence[dict], rows: Sequence[dict]) -> List[dict]:
    width = len(train[0]["x"])
    means = [sum(row["x"][i] for row in train) / len(train) for i in range(width)]
    stds = []
    for i in range(width):
        variance = sum((row["x"][i] - means[i]) ** 2 for row in train) / len(train)
        stds.append(math.sqrt(variance) or 1.0)
    return [{
        "x": [(row["x"][i] - means[i]) / stds[i] for i in range(width)],
        "y": row["y"], "op": row["op"], "split": row["split"],
    } for row in rows]


# ---------------------------------------------------------------------------
# Model: logistic regression, deterministic, no torch
# ---------------------------------------------------------------------------

def sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exponent = math.exp(value)
    return exponent / (1.0 + exponent)


def fit(train: Sequence[dict], epochs: int, learning_rate: float, l2: float) -> Tuple[List[float], float]:
    width = len(train[0]["x"])
    weights = [0.0] * width
    bias = 0.0
    for _ in range(epochs):
        gradient = [0.0] * width
        gradient_bias = 0.0
        for row in train:
            probability = sigmoid(bias + sum(w * v for w, v in zip(weights, row["x"])))
            error = probability - row["y"]
            for i in range(width):
                gradient[i] += error * row["x"][i]
            gradient_bias += error
        scale = learning_rate / len(train)
        for i in range(width):
            weights[i] -= scale * gradient[i] + learning_rate * l2 * weights[i]
        bias -= scale * gradient_bias
    return weights, bias


def predict(weights: Sequence[float], bias: float, rows: Sequence[dict]) -> List[float]:
    return [sigmoid(bias + sum(w * v for w, v in zip(weights, row["x"]))) for row in rows]


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def auc(scores: Sequence[float], labels: Sequence[float]) -> float | None:
    positives = [s for s, y in zip(scores, labels) if y >= 0.5]
    negatives = [s for s, y in zip(scores, labels) if y < 0.5]
    if not positives or not negatives:
        return None
    wins = sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in positives for b in negatives)
    return wins / (len(positives) * len(negatives))


def summarize(rows: Sequence[dict], probabilities: Sequence[float]) -> dict:
    if not rows:
        return {"samples": 0}
    labels = [row["y"] for row in rows]
    # The op-rate baseline: a step is predicted blocked when its op failed more
    # often than not during training. Pure lookup, no features.
    return {
        "samples": len(rows),
        "positive_rate": round(sum(labels) / len(labels), 4),
        "auc": _round(auc(probabilities, labels)),
        "accuracy": round(sum(1 for p, y in zip(probabilities, labels) if (p >= 0.5) == (y >= 0.5)) / len(rows), 4),
        "precision": _ratio(sum(1 for p, y in zip(probabilities, labels) if p >= 0.5 and y >= 0.5),
                            sum(1 for p in probabilities if p >= 0.5)),
        "recall": _ratio(sum(1 for p, y in zip(probabilities, labels) if p >= 0.5 and y >= 0.5), int(sum(labels))),
        "brier": round(sum((p - y) ** 2 for p, y in zip(probabilities, labels)) / len(rows), 4),
    }


def _round(value):
    return round(value, 4) if value is not None else None


def _ratio(numerator: int, denominator: int):
    return round(numerator / denominator, 4) if denominator else None


def op_rate_baseline(train: Sequence[dict]) -> Dict[str, float]:
    counts = defaultdict(lambda: [0, 0])
    for row in train:
        counts[row["op"]][0] += 1
        counts[row["op"]][1] += int(row["y"] >= 0.5)
    return {op: blocked / total for op, (total, blocked) in counts.items()}


def baseline_report(rows: Sequence[dict], rates: Dict[str, float], cave_only: bool) -> dict:
    if not rows:
        return {"samples": 0}
    predictions = []
    for row in rows:
        if cave_only:
            predicted = 1.0 if row["op"] == "cave_enter" else 0.0
        else:
            predicted = 1.0 if rates.get(row["op"], 0.0) > 0.5 else 0.0
        predictions.append(predicted)
    labels = [row["y"] for row in rows]
    correct = sum(1 for p, y in zip(predictions, labels) if (p >= 0.5) == (y >= 0.5))
    true_positive = sum(1 for p, y in zip(predictions, labels) if p >= 0.5 and y >= 0.5)
    return {
        "samples": len(rows),
        "accuracy": round(correct / len(rows), 4),
        "precision": _ratio(true_positive, sum(1 for p in predictions if p >= 0.5)),
        "recall": _ratio(true_positive, int(sum(labels))),
    }


def within_op(rows: Sequence[dict], probabilities: Sequence[float], minimum: int = 8) -> dict:
    grouped: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    for row, probability in zip(rows, probabilities):
        grouped[row["op"]].append((probability, row["y"]))
    report = {}
    for op, pairs in sorted(grouped.items()):
        if len(pairs) < minimum:
            continue
        positives = sum(1 for _, y in pairs if y >= 0.5)
        report[op] = {
            "n": len(pairs),
            "positives": positives,
            "positive_rate": round(positives / len(pairs), 3),
            # Random inside the op is 0.5; the op prior cannot beat that at all.
            "within_op_auc": _round(auc([p for p, _ in pairs], [y for _, y in pairs])),
        }
    return report


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train the offline 'abandon this step?' suggestion head")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--epochs", type=int, default=500)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--l2", type=float, default=1e-3)
    parser.add_argument("--out", type=Path, default=HERE / "runs" / "resolve")
    args = parser.parse_args(argv)

    rows, meta = load_rows(args.dataset)
    if not rows:
        raise SystemExit("no labelled samples")
    by_split = {name: [row for row in rows if row["split"] == name] for name in ("train", "val", "test")}
    if not by_split["train"]:
        raise SystemExit("no training samples")

    train = standardize(by_split["train"], by_split["train"])
    weights, bias = fit(train, args.epochs, args.learning_rate, args.l2)

    report = {
        "dataset": meta["path"],
        "features": {"state_dim": spec.STATE_DIM, "tactics": TACTICS, "width": len(weights)},
        "labels": {
            "definition": "success_observed==1 and success==0",
            "total": len(rows),
            "positives": int(sum(row["y"] for row in rows)),
            "top_reasons": Counter(row["reason"] for row in rows if row["y"] >= 0.5).most_common(8),
        },
        "worlds": {name: len({row.get("world", "") for row in part}) for name, part in by_split.items()},
        "splits": {},
    }
    rates = op_rate_baseline(train)
    for name in ("train", "val", "test"):
        part = standardize(train, by_split[name])
        probabilities = predict(weights, bias, part)
        report["splits"][name] = {
            "model": summarize(part, probabilities),
            "baseline_op_rate": baseline_report(part, rates, cave_only=False),
            "baseline_cave_only": baseline_report(part, rates, cave_only=True),
            "within_op": within_op(part, probabilities),
        }

    named = [f["name"] for f in spec.STATE_FEATURES]
    named += [f"act_count_{op}" for op in spec.ACTION_VOCAB]
    named += [f"act_last_{op}" for op in spec.ACTION_VOCAB]
    named += [f"tactic_{name}" for name in TACTICS]
    report["top_weights"] = [
        {"feature": named[i], "weight": round(weights[i], 4)}
        for i in sorted(range(len(weights)), key=lambda i: -abs(weights[i]))[:12]
    ]
    report["intercept"] = round(bias, 4)

    val = report["splits"]["val"]
    test = report["splits"]["test"]
    report["verdict"] = {
        "beats_op_rate_val": bool(val["model"]["accuracy"] > val["baseline_op_rate"]["accuracy"]),
        "beats_op_rate_test": bool(test["model"]["accuracy"] > test["baseline_op_rate"]["accuracy"]),
    }

    args.out.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    (args.out / "report.json").write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
