"""Shared dataset loading for the MineAstr survival scorer.

Deterministic and dependency-free (no torch import) so the evaluator, the
exporters and the tests can all read the same arrays.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import feature_spec as spec

HERE = Path(__file__).resolve().parent
DEFAULT_DATASET = HERE / "dataset" / "dataset.json"


class Split:
    def __init__(self, name: str, samples: Sequence[dict]):
        self.name = name
        self.samples = list(samples)

    def __len__(self) -> int:
        return len(self.samples)

    @property
    def states(self) -> List[List[float]]:
        return [sample["state"] for sample in self.samples]

    @property
    def candidates(self) -> List[List[List[float]]]:
        return [sample["candidates"] for sample in self.samples]

    @property
    def direction(self) -> List[int]:
        return [int(sample["direction"]) for sample in self.samples]

    @property
    def tactic(self) -> List[int]:
        return [spec.TACTIC_TO_INDEX[sample["tactic"]] for sample in self.samples]

    @property
    def success(self) -> List[float]:
        return [float(sample["success"]) for sample in self.samples]

    @property
    def observed(self) -> List[int]:
        return [int(sample["success_observed"]) for sample in self.samples]

    @property
    def displacement(self) -> List[float]:
        return [float(sample.get("displacement", 0.0)) for sample in self.samples]

    @property
    def hold(self) -> List[float]:
        """1.0 when the run did not move in the decision window."""
        return [1.0 if int(sample["direction"]) == 8 else 0.0 for sample in self.samples]


class Dataset:
    def __init__(self, payload: dict, path: Path | None = None):
        self.payload = payload
        self.path = path
        spec_payload = payload["feature_spec"]
        if spec_payload["state_dim"] != spec.STATE_DIM:
            raise ValueError(f"dataset state_dim {spec_payload['state_dim']} != code {spec.STATE_DIM}")
        if spec_payload["candidate_dim"] != spec.CANDIDATE_DIM:
            raise ValueError("candidate feature order changed; re-extract the dataset")
        self.splits: Dict[str, Split] = {}
        for name in ("train", "val", "test"):
            samples = [
                sample
                for run in payload["runs"] if run["split"] == name
                for sample in run["samples"]
            ]
            self.splits[name] = Split(name, samples)
        self.video = list(payload.get("video_samples") or [])

    def __getitem__(self, name: str) -> Split:
        return self.splits[name]

    @property
    def worlds(self) -> Dict[str, str]:
        return dict(self.payload.get("splits") or {})

    @property
    def summary(self) -> dict:
        return dict(self.payload.get("summary") or {})

    def tactic_only(self, name: str = "train") -> Tuple[List[List[float]], List[int]]:
        """Video weak labels carry a tactic but no position, so they train the
        macro head only."""
        rows = [(sample["state"], spec.TACTIC_TO_INDEX[sample["tactic"]])
                for sample in self.splits[name].samples]
        return [r[0] for r in rows], [r[1] for r in rows]


def load_dataset(path: Path | None = None) -> Dataset:
    target = Path(path) if path else DEFAULT_DATASET
    with open(target, encoding="utf-8") as handle:
        return Dataset(json.load(handle), target)
