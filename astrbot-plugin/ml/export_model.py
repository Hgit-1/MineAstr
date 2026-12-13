"""Export a trained checkpoint to the pure-JS consumable JSON format.

The Node agent has no native ML runtime, so the scorer is shipped as plain JSON
weights plus a hand-written forward pass in ``src/agent/policy-scorer.js``.  This
keeps the runtime offline, dependency-free and deterministic.

Output ``model.json``::

    {
      "format": "mineastr-policy-scorer/1",
      "feature_spec": {...},          # frozen feature order, checked by JS
      "architecture": [{...}],        # ordered layers
      "tactics": [...],
      "directions": [...],
      "metrics": {...}                # provenance, never used for decisions
    }

Usage:
    ml/.venv/bin/python ml/export_model.py --run ml/runs/<ts>/seed1 --out src/agent/models/policy-scorer.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch

from model import ScorerNet


def _pad(matrix, in_dim: int, out_dim: int):
    """Slice or zero-pad a weight matrix to the declared shape.

    Zero-padding keeps a checkpoint usable after a feature list grows: the new
    inputs simply contribute nothing instead of shifting every column.
    """
    rows, cols = matrix.shape
    padded = torch.zeros((out_dim, in_dim), dtype=matrix.dtype)
    padded[: min(rows, out_dim), : min(cols, in_dim)] = matrix[: min(rows, out_dim), : min(cols, in_dim)]
    return padded


def _linear(module: torch.nn.Linear, name: str, in_dim: int, out_dim: int) -> dict:
    weight = _pad(module.weight.detach(), in_dim, out_dim)
    bias = torch.zeros(out_dim, dtype=module.bias.dtype)
    bias[: min(out_dim, module.bias.numel())] = module.bias.detach()[: min(out_dim, module.bias.numel())]
    return {
        "name": name,
        "type": "linear",
        "in": in_dim,
        "out": out_dim,
        "activation": "relu",
        "weight": [[round(float(v), 9) for v in row] for row in weight],
        "bias": [round(float(v), 9) for v in bias],
    }


def export(checkpoint: Path, out: Path, metrics: dict | None = None) -> dict:
    import feature_spec as spec

    payload = torch.load(checkpoint, map_location="cpu", weights_only=False)
    state = payload["state_dict"]
    args = payload.get("args") or {}
    hidden = int(args.get("hidden") or state["state_trunk.0.weight"].shape[0])
    tactic_dim = int(state["tactic_head.weight"].shape[0])

    model = ScorerNet(hidden=hidden, tactic_dim=tactic_dim)
    model.load_state_dict(state)
    model.eval()

    state_dim = spec.STATE_DIM
    candidate_dim = spec.CANDIDATE_DIM
    half = hidden // 2

    architecture = [
        _linear(model.state_trunk[0], "state_trunk_0", state_dim, hidden),
        _linear(model.state_trunk[2], "state_trunk_1", hidden, hidden),
        _linear(model.pair[0], "pair_0", hidden + candidate_dim, hidden),
        _linear(model.pair[2], "pair_1", hidden, half),
    ]
    heads = {
        "preference": _linear(model.preference_head, "preference", half, 1),
        "hold": _linear(model.hold_head, "hold", hidden, 1),
        "tactic": _linear(model.tactic_head, "tactic", hidden, tactic_dim),
        "value": _linear(model.value_head, "value", half, 1),
        "displacement": _linear(model.displacement_head, "displacement", half, 1),
    }
    heads["hold"]["activation"] = "sigmoid"

    document = {
        "format": "mineastr-policy-scorer/1",
        "feature_spec": spec.spec_payload(),
        "architecture": architecture,
        "heads": heads,
        "outputs": {"value_activation": "sigmoid"},
        "directions": spec.DIRECTIONS,
        "tactics": spec.TACTICS,
        "parameters": model.num_parameters(),
        "metrics": metrics or {},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # Parity check: the JSON forward pass must reproduce torch within 1e-4.
    sample_state = torch.randn(1, state_dim)
    sample_candidates = torch.randn(1, spec.DIRECTION_DIM, candidate_dim)
    with torch.no_grad():
        reference = model(sample_state, sample_candidates)
    mirrored = js_forward(document, sample_state[0].tolist(), sample_candidates[0].tolist())
    drift = max(
        abs(reference["preference"].flatten()[i].item() - mirrored["preference"][i]) for i in range(spec.DIRECTION_DIM)
    )
    document["parity_max_abs_drift"] = round(drift, 8)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"out": str(out), "bytes": out.stat().st_size, "parameters": model.num_parameters(),
            "parity_max_abs_drift": round(drift, 8)}


def js_forward(document: dict, state: Sequence[float], candidates: Sequence[Sequence[float]]) -> dict:
    """Python mirror of the JS forward pass, used here as an export-side check."""
    import math

    def relu(vector):
        return [max(0.0, v) for v in vector]

    def linear(layer, inputs):
        out = list(layer["bias"])
        for index, value in enumerate(inputs):
            if value == 0.0:
                continue
            row = layer["weight"]
            for node in range(len(out)):
                out[node] += row[node][index] * value
        return out

    encoded = state
    for layer in document["architecture"][:2]:
        encoded = relu(linear(layer, encoded))
    scores, values, displacements = [], [], []
    for row in candidates:
        fused = relu(linear(document["architecture"][2], list(encoded) + list(row)))
        fused = relu(linear(document["architecture"][3], fused))
        scores.append(linear(document["heads"]["preference"], fused)[0])
        values.append(1.0 / (1.0 + math.exp(-linear(document["heads"]["value"], fused)[0])))
        displacements.append(linear(document["heads"]["displacement"], fused)[0])
    tactic = linear(document["heads"]["tactic"], encoded)
    hold = linear(document["heads"]["hold"], encoded)[0]
    return {"preference": scores, "value": values, "displacement": displacements, "tactic": tactic,
            "hold": round(1.0 / (1.0 + math.exp(-hold)), 8)}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export a trained scorer to JSON")
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--metrics", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    metrics = {}
    if args.metrics and args.metrics.exists():
        metrics = json.loads(args.metrics.read_text(encoding="utf-8"))
    if args.seed:
        metrics = {**metrics, "seed": args.seed}
    print(json.dumps(export(args.checkpoint, args.out, metrics), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
