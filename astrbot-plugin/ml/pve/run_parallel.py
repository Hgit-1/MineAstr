"""Launch four PVE training seeds as real OS processes, then pick a winner.

Parallelism is honest:

* This launcher starts one ``python ml/pve/train.py`` child per seed.  ``--jobs``
  is capped at 4 (``MAX_JOBS``) so a client that is mid-run keeps its CPU.
* Each child in turn runs ``DataLoader(num_workers=2)``, which forks its own
  loader processes.  ``metrics.json`` records those PIDs.

Selection uses **val** accuracy only.  The test split is computed by every seed
and reported, but it never influences which checkpoint is exported.

Usage:
    OMP_NUM_THREADS=2 ml/.venv/bin/python ml/pve/run_parallel.py \
        --seeds 1,2,3,4 --epochs 40 --jobs 4 --out ml/pve/runs/final
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List

HERE = Path(__file__).resolve().parent
MAX_JOBS = 4  # never starve the Minecraft client


def default_python() -> str:
    venv = HERE.parent / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def parse_seeds(value: str) -> List[int]:
    if "," in value:
        return [int(part) for part in value.split(",") if part.strip()]
    return list(range(1, int(value) + 1))


def run_seed(seed: int, out_root: Path, python: str, args, index: int) -> dict:
    target = out_root / f"seed{seed}"
    target.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "OMP_NUM_THREADS": str(args.threads),
        "MKL_NUM_THREADS": str(args.threads),
        "PYTHONHASHSEED": str(seed),
        "PYTHONUNBUFFERED": "1",
    }
    command = [
        python, str(HERE / "train.py"),
        "--seed", str(seed), "--epochs", str(args.epochs), "--hidden", str(args.hidden),
        "--workers", str(args.workers), "--threads", str(args.threads),
        "--batch-size", str(args.batch_size), "--lr", str(args.lr),
        "--out", str(out_root),
    ]
    if args.include_real:
        command.append("--include-real")
    started = time.time()
    completed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=args.timeout)
    (target / "stdout.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
    if completed.returncode != 0:
        return {"seed": seed, "ok": False, "error": completed.stderr[-400:], "slot": index}
    metrics = json.loads((target / "metrics.json").read_text(encoding="utf-8"))
    return {"seed": seed, "ok": True, "metrics": metrics, "slot": index,
            "wall_seconds": round(time.time() - started, 2)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", default="1,2,3,4")
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--hidden", type=int, default=96)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=3e-3)
    parser.add_argument("--include-real", action="store_true")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--out", default="ml/pve/runs/final")
    args = parser.parse_args()

    seeds = parse_seeds(args.seeds)
    jobs = max(1, min(args.jobs, MAX_JOBS, len(seeds)))
    root = Path(args.out)
    if not root.is_absolute():
        root = HERE.parent.parent / root
    root.mkdir(parents=True, exist_ok=True)

    python = default_python()
    print(f"training {len(seeds)} seeds with {jobs} concurrent processes "
          f"({args.threads} torch threads + {args.workers} loader workers each)")

    results = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_seed, seed, root, python, args, index): seed
                   for index, seed in enumerate(seeds)}
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            if result["ok"]:
                metrics = result["metrics"]
                print(f"  seed{result['seed']}: val={metrics['val']['accuracy']:.4f} "
                      f"test={metrics['test']['accuracy']:.4f} "
                      f"params={metrics['parameters']} "
                      f"loader_pids={metrics['dataloader_worker_pids']}")
            else:
                print(f"  seed{result['seed']}: FAILED {result['error'][:160]}")

    good = [entry for entry in results if entry["ok"]]
    if not good:
        raise SystemExit("every seed failed")
    good.sort(key=lambda entry: entry["seed"])
    val_accuracies = [entry["metrics"]["val"]["accuracy"] for entry in good]
    test_accuracies = [entry["metrics"]["test"]["accuracy"] for entry in good]
    winner = max(good, key=lambda entry: (entry["metrics"]["val"]["accuracy"], -entry["seed"]))

    leaderboard = {
        "seeds": [
            {
                "seed": entry["seed"],
                "val_accuracy": entry["metrics"]["val"]["accuracy"],
                "test_accuracy": entry["metrics"]["test"]["accuracy"],
                "best_epoch": entry["metrics"]["best_epoch"],
                "parameters": entry["metrics"]["parameters"],
                "pid": entry["metrics"]["pid"],
                "dataloader_worker_pids": entry["metrics"]["dataloader_worker_pids"],
                "elapsed_seconds": entry["metrics"]["elapsed_seconds"],
                "wall_seconds": entry.get("wall_seconds"),
            }
            for entry in good
        ],
        "val_mean": statistics.mean(val_accuracies),
        "val_stdev": statistics.pstdev(val_accuracies) if len(val_accuracies) > 1 else 0.0,
        "test_mean": statistics.mean(test_accuracies),
        "test_stdev": statistics.pstdev(test_accuracies) if len(test_accuracies) > 1 else 0.0,
        "winner": winner["seed"],
        "config": {
            "jobs": jobs,
            "max_jobs_cap": MAX_JOBS,
            "threads_per_seed": args.threads,
            "dataloader_workers": args.workers,
            "epochs": args.epochs,
            "hidden": args.hidden,
            "batch_size": args.batch_size,
            "lr": args.lr,
            "include_real": bool(args.include_real),
            "device": "cpu",
        },
    }
    (root / "leaderboard.json").write_text(json.dumps(leaderboard, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({key: leaderboard[key] for key in ("val_mean", "val_stdev", "test_mean", "test_stdev", "winner")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
