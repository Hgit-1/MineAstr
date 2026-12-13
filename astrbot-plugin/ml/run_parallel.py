"""Launch several training seeds as real OS processes, then pick the best.

Parallelism is honest here: each seed is a separate ``python ml/train.py`` child
process with its own torch thread pool, and each of those in turn uses
``DataLoader(num_workers>0)`` worker processes.  Nothing is simulated.

The launcher caps itself at ``--jobs`` (default 4) so a client that is mid-run
keeps its CPU.  It prints one progress line per finished seed and writes
``ml/runs/<timestamp>/leaderboard.json`` plus the exported winner.

Usage:
    OMP_NUM_THREADS=2 ml/.venv/bin/python ml/run_parallel.py --seeds 4 --epochs 60
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Sequence

HERE = Path(__file__).resolve().parent
MAX_JOBS = 4  # never starve the Minecraft client


def default_python() -> str:
    venv = HERE / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def parse_seeds(value: str) -> List[int]:
    text = str(value).strip()
    if "," in text:
        return [int(part) for part in text.split(",") if part.strip()]
    count = int(text)
    return list(range(1, count + 1))


def run_seed(seed: int, root: Path, python: str, threads: int, workers: int, epochs: int,
             hidden: int, timeout: float) -> dict:
    out = root / f"seed{seed}"
    out.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "OMP_NUM_THREADS": str(threads),
        "MKL_NUM_THREADS": str(threads),
        "MINEASTR_ML_WORKERS": str(workers),
        "PYTHONUNBUFFERED": "1",
    }
    command = [
        python, str(HERE / "train.py"),
        "--seed", str(seed), "--epochs", str(epochs), "--hidden", str(hidden),
        "--workers", str(workers), "--threads", str(threads), "--out", str(out),
        "--tag", f"seed{seed}",
    ]
    started = time.time()
    log_path = out / "train.log"
    with open(log_path, "w", encoding="utf-8") as log:
        log.write("$ " + " ".join(shlex.quote(part) for part in command) + "\n")
        log.flush()
        try:
            completed = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       timeout=timeout, check=False)
            code = completed.returncode
        except subprocess.TimeoutExpired:
            code = 124
    elapsed = round(time.time() - started, 2)
    metrics_path = out / "metrics.json"
    metrics = {}
    if metrics_path.exists():
        try:
            metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            metrics = {}
    return {
        "seed": seed,
        "exit_code": code,
        "seconds": elapsed,
        "out": str(out),
        "log": str(log_path),
        "val_direction_top1": (metrics.get("val") or {}).get("direction_top1"),
        "val_direction_top1_rule": (metrics.get("val") or {}).get("direction_top1_rule"),
        "val_tactic_top1": (metrics.get("val") or {}).get("tactic_top1"),
        "test_direction_top1": (metrics.get("test") or {}).get("direction_top1"),
        "test_tactic_top1": (metrics.get("test") or {}).get("tactic_top1"),
        "best_epoch": metrics.get("best_epoch"),
        "dataloader_workers": metrics.get("dataloader_workers"),
        "torch_threads": metrics.get("torch_threads"),
        "parameters": metrics.get("parameters"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train several MineAstr scorer seeds in parallel")
    parser.add_argument("--seeds", default="4", help="count (4 -> 1..4) or a comma list")
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--hidden", type=int, default=64)
    parser.add_argument("--jobs", type=int, default=4, help=f"max concurrent seed processes (cap {MAX_JOBS})")
    parser.add_argument("--threads", type=int, default=int(os.environ.get("OMP_NUM_THREADS", "2")))
    parser.add_argument("--workers", type=int, default=2, help="DataLoader worker processes per seed")
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--python", default=default_python())
    parser.add_argument("--out", type=Path, default=None, help="run root, default ml/runs/<timestamp>")
    parser.add_argument("--export-to", type=Path, default=None,
                        help="where to copy the winning model (default src/agent/models/policy-scorer.json)")
    parser.add_argument("--export-seeds", type=Path, default=None,
                        help="directory to export every usable seed for the EBC ensemble "
                             "(writes policy-scorer.seed<N>.json; default src/agent/models/seeds)")
    args = parser.parse_args(argv)

    seeds = parse_seeds(args.seeds)
    jobs = max(1, min(args.jobs, MAX_JOBS, len(seeds)))
    root = args.out or HERE / "runs" / time.strftime("%Y%m%dT%H%M%S")
    root.mkdir(parents=True, exist_ok=True)

    print(json.dumps({"event": "launch", "root": str(root), "seeds": seeds, "jobs": jobs,
                      "threads_per_seed": args.threads, "dataloader_workers_per_seed": args.workers,
                      "max_cpu_threads": jobs * (args.threads + args.workers),
                      "epochs": args.epochs, "hidden": args.hidden}, ensure_ascii=False), flush=True)

    results = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_seed, seed, root, args.python, args.threads, args.workers,
                               args.epochs, args.hidden, args.timeout): seed for seed in seeds}
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            print(json.dumps({"event": "seed_done", **result}, ensure_ascii=False), flush=True)

    results.sort(key=lambda item: item["seed"])
    usable = [item for item in results if item["exit_code"] == 0 and item["val_direction_top1"] is not None]

    def score(item):
        return (item["val_direction_top1"] or 0.0) + (item["val_tactic_top1"] or 0.0)

    winner = max(usable, key=score) if usable else None
    leaderboard = {
        "root": str(root),
        "launched": len(seeds),
        "jobs": jobs,
        "threads_per_seed": args.threads,
        "dataloader_workers_per_seed": args.workers,
        "parallel_processes": jobs,
        "total_cpu_threads_requested": jobs * (args.threads + args.workers),
        "results": results,
        "means": {
            "val_direction_top1": round(statistics.mean([r["val_direction_top1"] for r in usable]), 4) if usable else None,
            "val_tactic_top1": round(statistics.mean([r["val_tactic_top1"] for r in usable]), 4) if usable else None,
            "test_direction_top1": round(statistics.mean([r["test_direction_top1"] for r in usable]), 4) if usable else None,
            "test_tactic_top1": round(statistics.mean([r["test_tactic_top1"] for r in usable]), 4) if usable else None,
        },
        "stdev": {
            "val_direction_top1": round(statistics.pstdev([r["val_direction_top1"] for r in usable]), 4) if len(usable) > 1 else None,
            "val_tactic_top1": round(statistics.pstdev([r["val_tactic_top1"] for r in usable]), 4) if len(usable) > 1 else None,
        },
        "winner": winner,
    }
    (root / "leaderboard.json").write_text(json.dumps(leaderboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if winner is None:
        print(json.dumps({"event": "no_winner", "results": results}, ensure_ascii=False), flush=True)
        return 1

    export_to = args.export_to or (HERE.parent / "src" / "agent" / "models" / "policy-scorer.json")
    checkpoint = Path(winner["out"]) / "model.pt"
    export = subprocess.run(
        [args.python, str(HERE / "export_model.py"), "--checkpoint", str(checkpoint),
         "--metrics", str(Path(winner["out"]) / "metrics.json"), "--out", str(export_to),
         "--seed", str(winner["seed"])],
        capture_output=True, text=True, check=False)
    export_result = {"returncode": export.returncode, "stdout": export.stdout.strip()[-2000:],
                     "stderr": export.stderr.strip()[-2000:]}
    leaderboard["export"] = {"to": str(export_to), **export_result}

    # EBC ensemble: export every usable seed so the JS scorer can fuse rankings
    # instead of trusting the single val-best checkpoint (docs/ml-strategy-review.md §5.4).
    seeds_dir = args.export_seeds or (HERE.parent / "src" / "agent" / "models" / "seeds")
    seed_exports = []
    for item in usable:
        target = seeds_dir / f"policy-scorer.seed{item['seed']}.json"
        done = subprocess.run(
            [args.python, str(HERE / "export_model.py"), "--checkpoint", str(Path(item["out"]) / "model.pt"),
             "--metrics", str(Path(item["out"]) / "metrics.json"), "--out", str(target),
             "--seed", str(item["seed"])],
            capture_output=True, text=True, check=False)
        seed_exports.append({"seed": item["seed"], "to": str(target), "returncode": done.returncode})
    leaderboard["seed_exports"] = {"to": str(seeds_dir), "results": seed_exports}

    (root / "leaderboard.json").write_text(json.dumps(leaderboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"event": "winner", "seed": winner["seed"], "means": leaderboard["means"],
                      "export": export_result["returncode"],
                      "seed_exports": [item["returncode"] for item in seed_exports]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
