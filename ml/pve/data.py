"""Data loading shared by training and evaluation (no torch import here).

The dataset file stores per-sample ``features`` (40 values) and ``mask`` (40
bits).  ``vector()`` concatenates them into the frozen 80-dim model input.

Two curricula exist because the sources answer different questions:

* ``synthetic`` -- the training signal.  Labels come from the simulator's stated
  cost function, so the network learns an objective, not the old rule.
* ``real``      -- evaluation only, never training.  Labels are what the running
  agent actually did, and 62% of the observable feature slots are masked.  A
  model fit on it would just relearn the rule from 12 features.

``load()`` also returns the rule baseline's prediction per sample so the
evaluation script never has to re-derive it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import spec

DATA_DIR = Path(__file__).resolve().parent / "data"


def vector(sample: dict) -> List[float]:
    return list(sample["features"]) + list(sample["mask"])


def load(path: Optional[Path] = None) -> dict:
    path = path or (DATA_DIR / "dataset.json")
    return json.loads(Path(path).read_text(encoding="utf-8"))


def subset(dataset: dict, source: str, split: str) -> List[dict]:
    return [s for s in dataset[source]["samples"] if s["split"] == split]


def tensors(samples: List[dict]) -> Tuple[List[List[float]], List[int], List[float], List[int]]:
    """Plain Python lists so this module never imports torch."""
    inputs = [vector(sample) for sample in samples]
    labels = [spec.ACTION_INDEX[sample["action"]] for sample in samples]
    damage = [float(sample.get("expected_damage") or 0.0) for sample in samples]
    damage_known = [int(sample.get("expected_damage_known") or 0) for sample in samples]
    return inputs, labels, damage, damage_known


def by_source_split(dataset: dict) -> Dict[str, Dict[str, List[dict]]]:
    return {
        source: {split: subset(dataset, source, split) for split in ("train", "val", "test")}
        for source in ("real", "synthetic")
    }
