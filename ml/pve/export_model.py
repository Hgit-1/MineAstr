"""Export a trained PVE checkpoint to the pure-JS JSON format.

The Node agent has no native ML runtime, so the shipped artifact is plain JSON
weights plus a hand-written forward pass in ``src/agent/policy-combat.js``.

The export also asserts numerical parity against a reference implementation
written here, and emits ``parity.json`` -- a handful of inputs and the exact
reference outputs.  ``test/policy-combat.test.js`` re-runs those inputs through
the JS path, so a silent divergence between Python and JS fails a test instead of
quietly mis-ranking fights in production.

Usage:
    ml/.venv/bin/python ml/pve/export_model.py \
        --run ml/pve/runs/final/seed2 --out ../auto-survival-mod/src/agent/models/pve-combat.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch

import spec
from model import PveNet

FORMAT = "mineastr-pve-combat/1"


def _linear(module: torch.nn.Linear, name: str) -> dict:
    return {
        "name": name,
        "type": "linear",
        "in": int(module.in_features),
        "out": int(module.out_features),
        "weight": [[round(float(value), 7) for value in row] for row in module.weight.detach().tolist()],
        "bias": [round(float(value), 7) for value in module.bias.detach().tolist()],
    }


def architecture(model: PveNet) -> list:
    layers = []
    for index, module in enumerate(model.trunk):
        if isinstance(module, torch.nn.Linear):
            layers.append(_linear(module, f"trunk{index}"))
    layers.append(_linear(model.action_head, "action_head"))
    layers.append(_linear(model.damage_head, "damage_head"))
    return layers


def js_forward(model_json: dict, vector: list) -> dict:
    """Reference forward pass.  Mirrors policy-combat.js operation for operation."""
    layers = model_json["architecture"]
    hidden = list(vector)
    for layer in layers[:3]:
        hidden = _apply(layer, hidden)
    logits = _apply(layers[3], hidden)
    damage = _sigmoid(_apply(layers[4], hidden)[0])
    probabilities = _softmax(logits)
    return {
        "probabilities": probabilities,
        "logits": logits,
        "damage": damage,
        "action": spec.ACTIONS[max(range(len(probabilities)), key=lambda i: (probabilities[i], -i))],
    }


def _apply(layer: dict, vector: list) -> list:
    out = list(layer["bias"])
    for column, value in enumerate(vector):
        if value == 0.0:
            continue
        for row in range(layer["out"]):
            out[row] += layer["weight"][row][column] * value
    return [max(0.0, value) for value in out] if layer["name"].startswith("trunk") else out


def _softmax(values: list) -> list:
    top = max(values)
    exps = [pow(2.718281828459045, value - top) for value in values]
    total = sum(exps)
    return [value / total for value in exps]


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + pow(2.718281828459045, -value))
    factor = pow(2.718281828459045, value)
    return factor / (1.0 + factor)


def parity_fixtures(dataset: dict, count: int = 8) -> list:
    fixtures = []
    samples = [sample for sample in dataset["synthetic"]["samples"] if sample["split"] == "val"]
    step = max(1, len(samples) // count)
    for sample in samples[::step][:count]:
        vector = list(sample["features"]) + list(sample["mask"])
        fixtures.append({
            "features": sample["features"],
            "mask": sample["mask"],
            "expected_action": sample["action"],
        })
    return fixtures


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="ml/pve/runs/final/seed2")
    parser.add_argument("--out", default="../auto-survival-mod/src/agent/models/pve-combat.json")
    parser.add_argument("--parity-out", default="../auto-survival-mod/src/agent/models/pve-combat.parity.json")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent.parent

    run_dir = Path(args.run) if Path(args.run).is_absolute() else root / args.run
    checkpoint = torch.load(run_dir / "model.pt", map_location="cpu", weights_only=False)
    model = PveNet(hidden=int(checkpoint.get("hidden", 96)))
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()

    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    exported = {
        "format": FORMAT,
        "spec": spec.spec_dict(),
        "architecture": architecture(model),
        "parameters": model.num_parameters(),
        "metrics": {
            "val_accuracy": metrics["val"]["accuracy"],
            "test_accuracy": metrics["test"]["accuracy"],
            "seed": metrics["seed"],
            "trained_on": "synthetic" + ("+real" if metrics.get("include_real") else ""),
        },
        # Never used for a decision; kept so an operator can see provenance.
        "provenance": {
            "trainer": "ml/pve/train.py",
            "exports": "ml/pve/export_model.py",
            "note": "advisory only; all safety floors live in combat.js",
        },
    }

    out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")

    # --- parity ---------------------------------------------------------
    dataset_path = Path(__file__).resolve().parent / "data" / "dataset.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    fixtures = []
    max_delta = 0.0
    for fixture in parity_fixtures(dataset):
        vector = list(fixture["features"]) + list(fixture["mask"])
        reference = js_forward(exported, vector)
        with torch.no_grad():
            tensor = torch.tensor([vector], dtype=torch.float32)
            torch_out = model(tensor)
            torch_probs = torch.softmax(torch_out["logits"], dim=1)[0].tolist()
            torch_damage = float(torch_out["damage"])
        delta = max(abs(a - b) for a, b in zip(torch_probs, reference["probabilities"]))
        delta = max(delta, abs(torch_damage - reference["damage"]))
        max_delta = max(max_delta, delta)
        if delta > 2e-4:
            raise SystemExit(f"post-export parity failed: max delta {delta:.6f}")
        fixtures.append({
            **fixture,
            "reference": {
                "probabilities": [round(value, 7) for value in reference["probabilities"]],
                "damage": round(reference["damage"], 7),
                "action": reference["action"],
            },
        })

    parity = {
        "format": FORMAT,
        "model": out.name,
        "max_delta_python_vs_exported": round(max_delta, 8),
        "tolerance": 2e-4,
        "fixtures": fixtures,
    }
    parity_out = Path(args.parity_out) if Path(args.parity_out).is_absolute() else root / args.parity_out
    parity_out.write_text(json.dumps(parity, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({
        "model": str(out),
        "parameters": exported["parameters"],
        "bytes": out.stat().st_size,
        "parity_max_delta": parity["max_delta_python_vs_exported"],
        "fixtures": len(fixtures),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
