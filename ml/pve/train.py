"""Train one PVE policy seed, on CPU, deterministically.

Usage (one seed):
    OMP_NUM_THREADS=2 ml/.venv/bin/python ml/pve/train.py --seed 1 --out ml/pve/runs

Parallelism is real, not simulated:

* ``ml/pve/run_parallel.py`` launches one OS process per seed (default 4).
* Inside each process ``DataLoader(num_workers=N)`` fans batch loading out to N
  extra PIDs.  The worker PIDs are recorded in ``metrics.json`` so the claim is
  checkable after the fact.

Determinism: every seed sets ``torch.manual_seed``, ``numpy``/``random`` (where
used) and sorts the sample list by a stable key before shuffling, so a rerun on
the same dataset produces the same metrics.

Losses:

* action  -- class-weighted cross-entropy.  Weights are clipped so the rare
  ``attack`` class cannot dominate and drive the model to always retreat.
* damage  -- masked MSE on the regression head.  Real samples have no damage
  number (the log never records it), so they contribute only to the class loss.

Model selection uses the **val** split only; the test split is reported and never
consulted while training.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset, get_worker_info

import data as pvedata
import spec
from model import PveNet


class SampleDataset(Dataset):
    """Map-style dataset; DataLoader workers load batches in separate PIDs."""

    def __init__(self, inputs: List[List[float]], labels: List[int],
                 damage: List[float], known: List[int], seed: int, shuffle: bool):
        self.inputs = inputs
        self.labels = labels
        self.damage = damage
        self.known = known
        order = list(range(len(inputs)))
        if shuffle:
            random.Random(seed).shuffle(order)
        self.order = order

    def __len__(self) -> int:
        return len(self.order)

    def __getitem__(self, index: int):
        position = self.order[index]
        return (
            torch.tensor(self.inputs[position], dtype=torch.float32),
            torch.tensor(self.labels[position], dtype=torch.long),
            torch.tensor(self.damage[position], dtype=torch.float32),
            torch.tensor(self.known[position], dtype=torch.float32),
        )


def class_weights(labels: List[int]) -> torch.Tensor:
    counts = [0] * spec.ACTION_DIM
    for label in labels:
        counts[label] += 1
    total = max(1, sum(counts))
    weights = []
    for count in counts:
        raw = total / (max(1, count) * spec.ACTION_DIM)
        weights.append(min(3.0, max(0.35, raw)))
    return torch.tensor(weights, dtype=torch.float32)


@torch.no_grad()
def evaluate(model: PveNet, loader: DataLoader, criterion: nn.Module) -> dict:
    model.eval()
    correct = 0
    total = 0
    loss_sum = 0.0
    confusion = [[0] * spec.ACTION_DIM for _ in range(spec.ACTION_DIM)]
    for inputs, labels, damage, known in loader:
        output = model(inputs)
        loss = criterion(output["logits"], labels)
        loss_sum += float(loss) * len(labels)
        predictions = output["logits"].argmax(dim=1)
        correct += int((predictions == labels).sum())
        total += len(labels)
        for truth, guess in zip(labels.tolist(), predictions.tolist()):
            confusion[truth][guess] += 1
    model.train()
    return {
        "accuracy": correct / max(1, total),
        "loss": loss_sum / max(1, total),
        "confusion": confusion,
        "samples": total,
    }


def worker_pids() -> List[int]:
    pid = os.getpid()
    try:
        with open(f"/proc/{pid}/task/{pid}/children") as handle:
            return [int(value) for value in handle.read().split()]
    except OSError:
        return []


def train(args) -> dict:
    started = time.time()
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True, warn_only=True)

    dataset = pvedata.load()
    synthetic = {split: pvedata.subset(dataset, "synthetic", split)
                 for split in ("train", "val", "test")}
    # A model trained purely on simulated states is the honest comparison: the
    # real set is evaluation-only.  ``--include-real`` exists for the ablation in
    # the report, not for the shipped checkpoint.
    train_samples = list(synthetic["train"])
    if args.include_real:
        train_samples += pvedata.subset(dataset, "real", "train")

    inputs, labels, damage, known = pvedata.tensors(train_samples)
    val_inputs, val_labels, val_damage, val_known = pvedata.tensors(synthetic["val"])

    train_set = SampleDataset(inputs, labels, damage, known, args.seed, shuffle=True)
    val_set = SampleDataset(val_inputs, val_labels, val_damage, val_known, args.seed, shuffle=False)

    generator = torch.Generator()
    generator.manual_seed(args.seed)
    train_loader = DataLoader(
        train_set, batch_size=args.batch_size, shuffle=False, drop_last=False,
        num_workers=args.workers, generator=generator,
        persistent_workers=args.workers > 0,
    )
    val_loader = DataLoader(val_set, batch_size=512, shuffle=False, num_workers=0)

    model = PveNet(hidden=args.hidden)
    parameters = model.num_parameters()
    if parameters > 50_000:
        raise SystemExit(f"model has {parameters} parameters, over the 50k budget")

    weights = class_weights(labels)
    action_loss = nn.CrossEntropyLoss(weight=weights)
    damage_loss = nn.MSELoss(reduction="none")
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs)

    best = {"accuracy": -1.0, "epoch": -1, "state": None}
    history = []
    for epoch in range(args.epochs):
        model.train()
        running = 0.0
        seen = 0
        for batch_inputs, batch_labels, batch_damage, batch_known in train_loader:
            optimizer.zero_grad()
            output = model(batch_inputs)
            loss = action_loss(output["logits"], batch_labels)
            if float(batch_known.sum()) > 0:
                raw = damage_loss(output["damage"], batch_damage)
                loss = loss + args.damage_weight * (raw * batch_known).sum() / batch_known.sum().clamp(min=1.0)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            running += float(loss) * len(batch_labels)
            seen += len(batch_labels)
        scheduler.step()
        metrics = evaluate(model, val_loader, action_loss)
        history.append({"epoch": epoch, "train_loss": running / max(1, seen),
                        "val_accuracy": metrics["accuracy"], "val_loss": metrics["loss"]})
        if metrics["accuracy"] > best["accuracy"]:
            best = {
                "accuracy": metrics["accuracy"],
                "epoch": epoch,
                "state": {key: value.detach().clone() for key, value in model.state_dict().items()},
            }

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    val_metrics = evaluate(model, val_loader, action_loss)
    test_inputs, test_labels, test_damage, test_known = pvedata.tensors(synthetic["test"])
    test_loader = DataLoader(SampleDataset(test_inputs, test_labels, test_damage, test_known,
                                           args.seed, shuffle=False),
                             batch_size=512, shuffle=False)
    test_metrics = evaluate(model, test_loader, action_loss)

    out = Path(args.out) / f"seed{args.seed}"
    out.mkdir(parents=True, exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "hidden": args.hidden, "seed": args.seed},
               out / "model.pt")

    info = get_worker_info()
    result = {
        "seed": args.seed,
        "parameters": parameters,
        "hidden": args.hidden,
        "epochs": args.epochs,
        "threads": args.threads,
        "workers": args.workers,
        "batch_size": args.batch_size,
        "include_real": bool(args.include_real),
        "train_samples": len(train_samples),
        "val_samples": len(val_samples := val_inputs),
        "test_samples": len(test_inputs),
        "class_weights": [round(float(value), 4) for value in weights],
        "best_epoch": best["epoch"],
        "val": {"accuracy": val_metrics["accuracy"], "loss": val_metrics["loss"],
                "confusion": val_metrics["confusion"]},
        "test": {"accuracy": test_metrics["accuracy"], "loss": test_metrics["loss"],
                 "confusion": test_metrics["confusion"]},
        "history": history,
        "pid": os.getpid(),
        "dataloader_worker_pids": worker_pids(),
        "worker_info_pid": info.id if info else None,
        "elapsed_seconds": round(time.time() - started, 2),
    }
    (out / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "train.log").write_text(
        "\n".join(json.dumps(entry) for entry in history) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--hidden", type=int, default=96)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=3e-3)
    parser.add_argument("--damage-weight", type=float, default=0.5)
    parser.add_argument("--include-real", action="store_true")
    parser.add_argument("--out", default="ml/pve/runs")
    args = parser.parse_args()
    result = train(args)
    print(json.dumps({
        "seed": result["seed"], "parameters": result["parameters"],
        "val_accuracy": result["val"]["accuracy"], "test_accuracy": result["test"]["accuracy"],
        "best_epoch": result["best_epoch"], "elapsed_seconds": result["elapsed_seconds"],
        "dataloader_worker_pids": result["dataloader_worker_pids"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
