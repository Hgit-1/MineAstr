"""Offline evaluation: the learned scorer versus the deterministic rule baseline.

Both sides see exactly the same validation/test samples and return a *full
ordering* over the eight walk candidates, so every metric is comparable:

* **top-1 hit** -- did the first pick match the compass bucket the run moved in?
* **failed-direction percentile** -- among decisions whose server receipt says the
  action failed, where did the direction the bot took land in this ordering?
  1.0 means "pushed dead last", 0.0 means "still ranked first". Higher is better.
  This is counterfactual-free: it only inspects orderings, never pretends to know
  what would have happened on a different move.
* **failed-step share** -- the crude version: of the failed decisions, how many
  did this picker still rank first? Lower is better, but it is confounded by how
  often the picker agrees with the run at all.

Only decisions where the bot actually walked are scored. Crafting in place is
not a walk decision, and including it would reward guessing "no movement".

Usage:
    ml/.venv/bin/python ml/evaluate.py --model src/agent/models/policy-scorer.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import feature_spec as spec
from data import load_dataset
from export_model import js_forward

WALK = 8  # candidates 0..7 are walk directions; index 8 is STAY


# ---------------------------------------------------------------------------
# Orderings
# ---------------------------------------------------------------------------

OrderFn = Callable[[dict], List[int]]


def _order_by(sample: dict, key: Callable[[Sequence[float]], tuple]) -> List[int]:
    rows = sample["candidates"][:WALK]
    return sorted(range(WALK), key=lambda index: (tuple(-value for value in key(rows[index])), index))


def order_route_alignment(sample: dict) -> List[int]:
    """Today's rule: closest to the announced route target, then unvisited, then nearest."""
    return _order_by(sample, lambda row: (row[6], 1.0 - row[4], -row[3]))


def order_unvisited(sample: dict) -> List[int]:
    """Pure exploration: least-visited cell, then nearest."""
    return _order_by(sample, lambda row: (1.0 - row[5], 1.0 - row[4], -row[3]))


def order_forward_only(sample: dict) -> List[int]:
    """Keep going where the announced target points; ignores everything else."""
    return _order_by(sample, lambda row: (row[6],))


def order_majority(sample: dict) -> List[int]:
    """The honest floor: a fixed compass order learned from nothing."""
    return [2, 3, 1, 4, 0, 5, 7, 6]


BASE_ORDERS: Dict[str, OrderFn] = {
    "rule_route_alignment": order_route_alignment,
    "rule_unvisited": order_unvisited,
    "rule_forward_only": order_forward_only,
    "majority_class": order_majority,
}


def model_orders(document: dict, samples: Sequence[dict]) -> List[List[int]]:
    orders = []
    for sample in samples:
        scores = js_forward(document, sample["state"], sample["candidates"])["preference"][:WALK]
        orders.append(sorted(range(WALK), key=lambda index: (-scores[index], index)))
    return orders


def model_hold(document: dict, samples: Sequence[dict]) -> List[float]:
    return [js_forward(document, sample["state"], sample["candidates"])["hold"] for sample in samples]


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def score_orders(samples: Sequence[dict], orders: Sequence[Sequence[int]]) -> dict:
    indices = [i for i, sample in enumerate(samples) if int(sample["direction"]) != 8]
    if not indices:
        return {"walk_samples": 0}
    hits = sum(1 for i in indices if orders[i][0] == int(samples[i]["direction"]))
    per_class = {}
    for bucket, name in enumerate(spec.DIRECTIONS[:WALK]):
        support = sum(1 for i in indices if int(samples[i]["direction"]) == bucket)
        if not support:
            continue
        correct = sum(1 for i in indices if int(samples[i]["direction"]) == bucket and orders[i][0] == bucket)
        per_class[name] = {"recall": round(correct / support, 4), "support": support}

    labelled = [i for i in indices if samples[i]["success_observed"]]
    failures = [i for i in labelled if not samples[i]["success"]]
    percentiles = []
    for i in failures:
        position = orders[i].index(int(samples[i]["direction"]))
        percentiles.append(position / (WALK - 1))
    matched = [i for i in failures if orders[i][0] == int(samples[i]["direction"])]
    # The fair failure comparison. `failed_step_share` divides by *this picker's*
    # agreement count, so a picker that agrees with the run twice as often is
    # punished twice as hard even when its agreements are safer. This
    # conditional rate divides only by the agreements themselves, and the base
    # rate below gives the "no information" reference.
    agreements = [i for i in labelled if orders[i][0] == int(samples[i]["direction"])]
    agreement_failures = [i for i in agreements if not samples[i]["success"]]
    return {
        "walk_samples": len(indices),
        "top1": round(hits / len(indices), 4),
        "receipts": len(labelled),
        "failures": len(failures),
        "agreement_with_run": round(len(agreements) / len(labelled), 4) if labelled else None,
        "failure_rate_given_agreement": round(len(agreement_failures) / len(agreements), 4) if agreements else None,
        "failure_base_rate": round(len(failures) / len(labelled), 4) if labelled else None,
        "failed_direction_percentile": round(sum(percentiles) / len(percentiles), 4) if percentiles else None,
        "failed_step_share": round(len(matched) / len(failures), 4) if failures else None,
        "per_class": per_class,
    }


def hold_metrics(samples: Sequence[dict], hold: Sequence[float]) -> dict:
    truth = [1.0 if int(sample["direction"]) == 8 else 0.0 for sample in samples]
    if not truth:
        return {}
    predicted = [1.0 if value >= 0.5 else 0.0 for value in hold]
    positives = sum(truth)
    negatives = len(truth) - positives
    pairs = sorted(zip(hold, truth))
    auc = None
    if positives and negatives:
        rank_sum = sum(rank for rank, (_, label) in enumerate(pairs, start=1) if label >= 0.5)
        auc = (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)
    return {
        "samples": len(truth),
        "accuracy": round(sum(1 for a, b in zip(predicted, truth) if a == b) / len(truth), 4),
        "stay_share_label": round(positives / len(truth), 4),
        "stay_share_predicted": round(sum(predicted) / len(predicted), 4),
        "auc": round(auc, 4) if auc is not None else None,
        "brier": round(sum((a - b) ** 2 for a, b in zip(hold, truth)) / len(truth), 4),
    }


def compare(document: dict, split_name: str, samples: Sequence[dict]) -> dict:
    if not samples:
        return {"split": split_name, "samples": 0}
    orders = {name: [fn(sample) for sample in samples] for name, fn in BASE_ORDERS.items()}
    orders["model"] = model_orders(document, samples)
    report = {
        "split": split_name,
        "samples": len(samples),
        "walk_samples": sum(1 for sample in samples if int(sample["direction"]) != 8),
        "stay_share_label": round(sum(1 for s in samples if int(s["direction"]) == 8) / len(samples), 4),
        "scores": {name: score_orders(samples, value) for name, value in orders.items()},
        "hold_head": hold_metrics(samples, model_hold(document, samples)),
    }
    rule = report["scores"]["rule_route_alignment"]
    learned = report["scores"]["model"]

    def delta(key):
        a, b = learned.get(key), rule.get(key)
        return round(a - b, 4) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None

    report["delta_vs_rule_route_alignment"] = {
        "top1": delta("top1"),
        "failed_direction_percentile": delta("failed_direction_percentile"),
        "failed_step_share": delta("failed_step_share"),
    }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the learned scorer against the rule baseline")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    document = json.loads(args.model.read_text(encoding="utf-8"))
    if document.get("format") != "mineastr-policy-scorer/1":
        raise SystemExit("unexpected model format")
    dataset = load_dataset(args.dataset)
    report = {
        "model": str(args.model),
        "dataset": str(dataset.path),
        "training_metrics": document.get("metrics") or {},
        "splits": {},
    }
    for name in ("val", "test"):
        report["splits"][name] = compare(document, name, dataset[name].samples)
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
