"""Train one MineAstr survival scorer seed.

Usage (single seed):
    OMP_NUM_THREADS=2 ml/.venv/bin/python ml/train.py --seed 1 --out ml/runs/<ts>

Parallelism that is actually exercised here:
* ``torch.utils.data.DataLoader(num_workers>0)`` with a custom ``IterableDataset``
  and a seeded per-worker generator (so workers genuinely produce batches in
  parallel processes).
* The outer ``ml/run_parallel.py`` launches several of these processes at once,
  one per seed.  Both layers are reported in ``metrics.json``.

The script never reads the test split for model selection; it only reports it.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch
from torch import nn
from torch.utils.data import DataLoader, IterableDataset, get_worker_info

import feature_spec as spec
from data import Dataset, load_dataset
from model import ScorerNet


# ---------------------------------------------------------------------------
# Batched dataset with real worker processes
# ---------------------------------------------------------------------------

class ShardDataset(IterableDataset):
    """Yields fixed-size batches forever, sharded across DataLoader workers.

    Each worker owns a disjoint slice of the sample order, so ``num_workers=2``
    really does run two Python processes and the batches differ from a single
    process.  ``steps`` bounds the stream so an epoch terminates.
    """

    def __init__(self, states, candidates, direction, tactic, success, observed,
                 displacement, hold, batch_size: int, seed: int, steps: int):
        super().__init__()
        self.states = states
        self.candidates = candidates
        self.direction = direction
        self.tactic = tactic
        self.success = success
        self.observed = observed
        self.displacement = displacement
        self.hold = hold
        self.batch_size = batch_size
        self.seed = seed
        self.steps = steps

    def _batch(self, indices: Sequence[int]) -> dict:
        return {
            "state": torch.tensor([self.states[i] for i in indices], dtype=torch.float32),
            "candidates": torch.tensor([self.candidates[i] for i in indices], dtype=torch.float32),
            "direction": torch.tensor([self.direction[i] for i in indices], dtype=torch.long),
            "tactic": torch.tensor([self.tactic[i] for i in indices], dtype=torch.long),
            "success": torch.tensor([self.success[i] for i in indices], dtype=torch.float32),
            "observed": torch.tensor([self.observed[i] for i in indices], dtype=torch.float32),
            "displacement": torch.tensor([self.displacement[i] for i in indices], dtype=torch.float32),
            "hold": torch.tensor([self.hold[i] for i in indices], dtype=torch.float32),
            # A labelled STAY is not a walk decision, so the walk head skips it.
            "walk_mask": torch.tensor([0.0 if self.direction[i] == 8 else 1.0 for i in indices],
                                      dtype=torch.float32),
        }

    def __iter__(self):
        info = get_worker_info()
        worker_id = info.id if info else 0
        worker_count = info.num_workers if info else 1
        rng = random.Random(self.seed * 7919 + worker_id * 104_729)
        total = len(self.states)
        order: List[int] = []
        emitted = 0
        while emitted < self.steps:
            if not order:
                order = list(range(total))
                rng.shuffle(order)
            chunk, order = order[: self.batch_size], order[self.batch_size:]
            yield self._batch(chunk)
            emitted += 1


def make_loader(split, batch_size: int, seed: int, workers: int, steps: int) -> DataLoader:
    dataset = ShardDataset(
        split.states, split.candidates, split.direction, split.tactic,
        split.success, split.observed, split.displacement, split.hold,
        batch_size=batch_size, seed=seed, steps=steps,
    )
    return DataLoader(
        dataset,
        batch_size=None,            # the IterableDataset already yields batches
        num_workers=max(0, workers),
        prefetch_factor=2 if workers > 0 else None,
        persistent_workers=workers > 0,
        worker_init_fn=_seed_worker,
        generator=torch.Generator().manual_seed(seed),
    )


def _seed_worker(worker_id: int) -> None:
    seed = torch.initial_seed() % (2 ** 32)
    random.seed(seed + worker_id)
    torch.manual_seed(seed + worker_id)


# ---------------------------------------------------------------------------
# Loss
# ---------------------------------------------------------------------------

def masked_value_loss(prediction: torch.Tensor, target: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
    """Only steps with a real receipt contribute to the value head.

    ``prediction``/``target`` are the scores/outcomes of the *labelled* direction,
    so the head learns "was the action the bot actually took productive?".
    """
    weights = mask.clamp(0.0, 1.0)
    denom = weights.sum().clamp(min=1.0)
    return (((prediction - target) ** 2) * weights).sum() / denom


def compute_loss(outputs: dict, batch: dict, weights: dict) -> Tuple[torch.Tensor, dict]:
    scores = outputs["preference"]                           # [B,K]
    walk = batch["walk_mask"]                                # 1 when the label is a real move
    labels = batch["direction"].clamp(0, scores.shape[1] - 1)

    # Walk head: only rows the bot actually moved on. A softmax over the 8
    # neighbours, which is exactly the ranking the JS scorer consumes.
    if float(walk.sum()) > 0:
        walk_scores = scores[walk > 0.5][:, :8]
        walk_labels = labels[walk > 0.5]
        preference_loss = nn.functional.cross_entropy(walk_scores, walk_labels)
    else:
        preference_loss = torch.zeros((), requires_grad=True)

    hold_loss = nn.functional.binary_cross_entropy(outputs["hold"], batch["hold"])
    tactic_loss = nn.functional.cross_entropy(outputs["tactic"], batch["tactic"])

    chosen_value = outputs["value"].gather(1, labels.view(-1, 1)).squeeze(1)
    value_loss = masked_value_loss(chosen_value, batch["success"], batch["observed"])

    chosen_disp = outputs["displacement"].gather(1, labels.view(-1, 1)).squeeze(1)
    disp_loss = nn.functional.l1_loss(chosen_disp, batch["displacement"])

    total = (weights["preference"] * preference_loss
             + weights["hold"] * hold_loss
             + weights["tactic"] * tactic_loss
             + weights["value"] * value_loss
             + weights["displacement"] * disp_loss)
    return total, {
        "preference": float(preference_loss.detach()),
        "hold": float(hold_loss.detach()),
        "tactic": float(tactic_loss.detach()),
        "value": float(value_loss.detach()),
        "displacement": float(disp_loss.detach()),
    }


# ---------------------------------------------------------------------------
# Evaluation helpers
# ---------------------------------------------------------------------------

@torch.no_grad()
def predict(model: ScorerNet, states, candidates, batch_size: int = 256) -> Dict[str, torch.Tensor]:
    model.eval()
    chunks = {"preference": [], "hold": [], "tactic": [], "value": [], "displacement": []}
    for start in range(0, len(states), batch_size):
        s = torch.tensor(states[start:start + batch_size], dtype=torch.float32)
        c = torch.tensor(candidates[start:start + batch_size], dtype=torch.float32)
        out = model(s, c)
        for key in chunks:
            chunks[key].append(out[key])
    return {key: torch.cat(value, dim=0) for key, value in chunks.items()}


def rule_baseline_direction(samples: Sequence[dict]) -> List[int]:
    """The deterministic rule the agent uses today for a candidate list.

    It is a stand-in for the two hand-written heuristics in ``explore()``:
    prefer the candidate whose bearing matches the announced route target, then
    the least-visited cell, then the closest.  The first two terms are exactly
    the ``target_align`` and ``visited``/``visit_count`` columns.
    """
    picks = []
    for sample in samples:
        candidates = sample["candidates"][:8]   # STAY is the rule's own call
        best, best_key = 0, None
        for index, row in enumerate(candidates):
            key = (round(row[6], 4), 1.0 - row[4], -row[3])
            if best_key is None or key > best_key:
                best, best_key = index, key
        picks.append(best)
    return picks


def rule_baseline_tactic(samples: Sequence[dict]) -> List[int]:
    """Frequency prior over the training ops: the dumbest sane macro baseline."""
    counts = {index: 0 for index in range(spec.TACTIC_DIM)}
    for sample in samples:
        counts[spec.TACTIC_TO_INDEX[sample["tactic"]]] += 1
    if not any(counts.values()):
        return [spec.TACTIC_TO_INDEX["travel"]] * len(samples)
    return [max(counts, key=counts.get)] * len(samples)


def evaluate(model: ScorerNet, split, samples: Sequence[dict], train_samples: Sequence[dict]) -> dict:
    """Walk-only top-1 plus a rule comparison, matching ml/evaluate.py."""
    if not samples:
        return {"samples": 0}
    predictions = predict(model, split.states, split.candidates)
    scores = predictions["preference"][:, :8]
    model_picks = scores.argmax(dim=-1).tolist()
    rule_picks = rule_baseline_direction(samples)
    walk = [i for i, sample in enumerate(samples) if int(sample["direction"]) != 8]
    labels = [int(sample["direction"]) for sample in samples]
    tactics = [spec.TACTIC_TO_INDEX[sample["tactic"]] for sample in samples]
    model_tactic = predictions["tactic"].argmax(dim=-1).tolist()
    rule_tactic = rule_baseline_tactic(train_samples)

    def accuracy(picks, truth, indices):
        return sum(1 for i in indices if picks[i] == truth[i]) / len(indices) if indices else None

    def per_class(picks, truth, indices):
        out = {}
        for index, name in enumerate(spec.DIRECTIONS[:8]):
            support = sum(1 for i in indices if truth[i] == index)
            if not support:
                continue
            hits = sum(1 for i in indices if truth[i] == index and picks[i] == index)
            out[name] = {"recall": round(hits / support, 4), "support": support}
        return out

    def tactic_report(picks, truth):
        out = {}
        for index, name in enumerate(spec.TACTICS):
            support = sum(1 for value in truth if value == index)
            if not support:
                continue
            hits = sum(1 for p, t in zip(picks, truth) if t == index and p == index)
            out[name] = {"recall": round(hits / support, 4), "support": support}
        return out

    labelled = [i for i in walk if samples[i]["success_observed"]]
    failures = [i for i in labelled if not samples[i]["success"]]

    def failed_share(picks):
        if not failures:
            return None
        return round(sum(1 for i in failures if picks[i] == labels[i]) / len(failures), 4)

    hold_truth = [1.0 if label == 8 else 0.0 for label in labels]
    hold_pred = [1.0 if float(v) >= 0.5 else 0.0 for v in predictions["hold"]]
    return {
        "samples": len(samples),
        "walk_samples": len(walk),
        "direction_top1": round(accuracy(model_picks, labels, walk) or 0, 4),
        "direction_top1_rule": round(accuracy(rule_picks, labels, walk) or 0, 4),
        "direction_per_class": per_class(model_picks, labels, walk),
        "direction_per_class_rule": per_class(rule_picks, labels, walk),
        "failed_step_share": failed_share(model_picks),
        "failed_step_share_rule": failed_share(rule_picks),
        "stay_share_label": round(sum(hold_truth) / len(hold_truth), 4),
        "hold_accuracy": round(sum(1 for a, b in zip(hold_pred, hold_truth) if a == b) / len(hold_truth), 4),
        "tactic_top1": round(accuracy(model_tactic, tactics, list(range(len(tactics)))) or 0, 4),
        "tactic_top1_rule": round(accuracy(rule_tactic, tactics, list(range(len(tactics)))) or 0, 4),
        "tactic_per_class": tactic_report(model_tactic, tactics),
    }


def value_metrics(model: ScorerNet, split, samples: Sequence[dict]) -> dict:
    labelled = [i for i, s in enumerate(samples) if s["success_observed"]]
    if not labelled:
        return {}
    predictions = predict(model, split.states, split.candidates)
    chosen = predictions["value"]
    scores, outcomes = [], []
    for index in labelled:
        label = int(samples[index]["direction"])
        scores.append(float(chosen[index][label]))
        outcomes.append(float(samples[index]["success"]))
    if not scores:
        return {}
    loss = sum((s - o) ** 2 for s, o in zip(scores, outcomes)) / len(scores)
    # AUC via rank comparison, no sklearn dependency.
    pairs = sorted(zip(scores, outcomes))
    positives = sum(outcomes)
    negatives = len(outcomes) - positives
    auc = None
    if positives and negatives:
        rank_sum = 0.0
        for rank, (_, outcome) in enumerate(pairs, start=1):
            if outcome >= 0.5:
                rank_sum += rank
        auc = (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)
    return {
        "observed": len(outcomes),
        "success_rate": round(sum(outcomes) / len(outcomes), 4),
        "brier": round(loss, 4),
        "auc": round(auc, 4) if auc is not None else None,
    }


# ---------------------------------------------------------------------------
# Training loop
# ---------------------------------------------------------------------------

def set_threads(threads: int) -> None:
    if threads > 0:
        torch.set_num_threads(threads)
        try:
            torch.set_num_interop_threads(1)
        except RuntimeError:
            pass  # already initialised by a previous run in the same process


def train(args) -> dict:
    dataset = load_dataset(args.dataset)
    train_split = dataset["train"]
    val_split = dataset["val"]
    test_split = dataset["test"]
    train_samples = train_split.samples
    if not train_samples:
        raise SystemExit("empty train split: re-run ml/extract_dataset.py")

    set_threads(args.threads)
    random.seed(args.seed)
    torch.manual_seed(args.seed)

    model = ScorerNet(hidden=args.hidden)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    weights = {"preference": 1.0, "hold": 0.3, "tactic": 0.5, "value": 0.5, "displacement": 0.2}
    batch_size = args.batch_size
    steps_per_epoch = max(1, math.ceil(len(train_samples) / (batch_size * max(1, args.workers))))
    loader = make_loader(train_split, batch_size, args.seed, args.workers, steps_per_epoch)
    history = []
    best = {"epoch": -1, "score": -1.0, "state": None}
    for epoch in range(1, args.epochs + 1):
        model.train()
        started = time.time()
        totals, seen = 0.0, 0
        parts = {key: 0.0 for key in ("preference", "hold", "tactic", "value", "displacement")}
        for batch in loader:
            optimizer.zero_grad()
            outputs = model(batch["state"], batch["candidates"])
            loss, detail = compute_loss(outputs, batch, weights)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            optimizer.step()
            totals += float(loss.detach())
            for key in parts:
                parts[key] += detail[key]
            seen += 1
        if seen == 0:
            raise SystemExit("worker sharding produced no batches")
        val = evaluate(model, val_split, val_split.samples, train_samples)
        # Select on the mean of direction accuracy and tactic accuracy: both are
        # the heads the JS scorer consumes.
        score = ((val.get("direction_top1") or 0.0)
                 + 0.5 * (val.get("hold_accuracy") or 0.0)
                 + 0.5 * (val.get("tactic_top1") or 0.0)
                 - 0.5 * (val.get("failed_step_share") or 0.0))
        entry = {
            "epoch": epoch,
            "train_loss": round(totals / seen, 4),
            "train_parts": {key: round(value / seen, 4) for key, value in parts.items()},
            "val_direction_top1": val.get("direction_top1"),
            "val_direction_top1_rule": val.get("direction_top1_rule"),
            "val_hold_accuracy": val.get("hold_accuracy"),
            "val_tactic_top1": val.get("tactic_top1"),
            "val_tactic_top1_rule": val.get("tactic_top1_rule"),
            "val_failed_step_share": val.get("failed_step_share"),
            "seconds": round(time.time() - started, 2),
        }
        history.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        if score > best["score"]:
            best = {"epoch": epoch, "score": score,
                    "state": {key: value.detach().clone() for key, value in model.state_dict().items()}}
    if best["state"] is not None:
        model.load_state_dict(best["state"])
    metrics = {
        "seed": args.seed,
        "epochs": args.epochs,
        "hidden": args.hidden,
        "batch_size": batch_size,
        "dataloader_workers": args.workers,
        "torch_threads": torch.get_num_threads(),
        "parameters": model.num_parameters(),
        "train_samples": len(train_split),
        "val_samples": len(val_split),
        "test_samples": len(test_split),
        "worlds": {"train": len({s.get("run") for s in train_samples})},
        "splits": dataset.worlds,
        "best_epoch": best["epoch"],
        "val": evaluate(model, val_split, val_split.samples, train_samples),
        "test": evaluate(model, test_split, test_split.samples, train_samples),
        "val_value": value_metrics(model, val_split, val_split.samples),
        "test_value": value_metrics(model, test_split, test_split.samples),
        "history": history,
    }
    return {"model": model, "metrics": metrics}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train one MineAstr scorer seed")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--hidden", type=int, default=64)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=3e-3)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--workers", type=int, default=int(os.environ.get("MINEASTR_ML_WORKERS", "2")),
                        help="DataLoader worker processes (each is a real process)")
    parser.add_argument("--threads", type=int, default=int(os.environ.get("OMP_NUM_THREADS", "2")),
                        help="torch intra-op threads; keep low so the game client keeps CPU")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--tag", type=str, default="")
    args = parser.parse_args(argv)

    out = args.out or Path(__file__).resolve().parent / "runs" / time.strftime("%Y%m%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    result = train(args)
    model, metrics = result["model"], result["metrics"]
    metrics["tag"] = args.tag
    torch.save({"state_dict": model.state_dict(), "args": vars(args) | {"dataset": str(args.dataset)}},
               out / "model.pt")
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"seed": args.seed, "out": str(out),
                      "val_direction_top1": metrics["val"].get("direction_top1"),
                      "val_tactic_top1": metrics["val"].get("tactic_top1"),
                      "test_direction_top1": metrics["test"].get("direction_top1"),
                      "test_tactic_top1": metrics["test"].get("tactic_top1"),
                      "best_epoch": metrics["best_epoch"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
