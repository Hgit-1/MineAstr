"""Offline evaluation: learned PVE policy vs the deterministic rule.

Both sides face the same samples and emit one of three actions.  Four metric
families, each defined precisely because "accuracy" alone hides the failure that
matters (letting the bot die while it keeps mining).

1. **accuracy** -- agreement with the label.
   * synthetic: the label is the simulator's stated cost minimum.
   * real: the label is what the running agent actually did.  It is a behaviour
     target, not an outcome target, and is reported separately for that reason.

2. **missed retreat rate** (漏报) -- of the samples where retreating is the only
   action that avoids a death or heavy damage, how often did the policy not
   retreat?  Concretely, a sample counts as "retreat required" when, in the
   counterfactual rollouts, ``retreat`` loses less than ``DEATH_MARGIN`` hit
   points while at least one other action loses >= ``HEAVY_DAMAGE`` or kills the
   bot.  Only the simulator can answer this, so it is undefined on real data --
   and it says so rather than printing a fake 0.

3. **false alarm rate** (误报) -- of the samples where nothing bad happens under
   any action (every action loses < ``SAFE_DAMAGE``), how often did the policy
   retreat anyway?  A retreat there is pure lost progress.

4. **expected damage MAE** on the regression head, synthetic only.

Every table is emitted per split and per source.  Real and synthetic numbers are
never combined.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import data as pvedata
import spec
from export_model import js_forward

# Thresholds for the counterfactual metrics, in hit points over the 3 s window.
DEATH_MARGIN = 0.5      # retreat loses less than this -> "retreat is free of harm"
HEAVY_DAMAGE = 5.0      # another action losing this much is "a real beating"
SAFE_DAMAGE = 0.5       # every action losing less than this -> "nothing happens"

# combat.js: minimumHealth default.
RULE_MIN_HEALTH = 10.0


def rule_decision(sample: dict) -> str:
    features = dict(zip(spec.FEATURE_NAMES, sample["features"]))
    known = set(sample.get("known_features") or [])
    audit = sample.get("audit") or {}

    if audit:
        # Simulator ground truth: exactly the rule's own view of the world.
        mobs = audit.get("mobs") or []
        for mob in mobs:
            if mob["name"] in spec.RETREAT_ON_SIGHT and mob["distance"] <= 8.0:
                return "retreat"
        attackable = [mob for mob in mobs if not spec.is_never_engage(mob["name"])]
        if not any(mob["distance"] <= 6.0 for mob in attackable):
            return "keep_working"
        health = audit.get("health")
        if health is not None and health <= RULE_MIN_HEALTH:
            return "retreat"
        return "attack"

    # Real samples: only observable proxies, and honestly incomplete.
    if features.get("target_never_engage", 0.0) > 0.5:
        return "retreat"
    if "threat_closeness" not in known or features.get("threat_closeness", 0.0) <= 0.0:
        return "keep_working"
    if features.get("health_low", 0.0) > 0.5:
        return "retreat"
    return "attack"


def classify(sample: dict) -> str:
    """Counterfactual bucket for one synthetic sample.

    ``floor`` comes first: at health <= 10, or with a creeper inside 5 blocks, the
    runtime retreats before the model is consulted.  Counting those as "safe but
    retreated" would manufacture false alarms the model is not responsible for.
    """
    if sample.get("floor"):
        return "floor"
    damage = sample.get("damage_by_action") or {}
    if not damage:
        return "unknown"
    kills = {name: sample.get("audit", {}).get("health", 20) - value <= 0 for name, value in damage.items()}
    retreat_damage = damage.get("retreat", 0.0)
    others = [name for name in damage if name != "retreat"]
    dangerous = any(kills[name] or damage[name] >= HEAVY_DAMAGE for name in others)
    if dangerous and retreat_damage < DEATH_MARGIN:
        return "retreat_required"
    if all(value < SAFE_DAMAGE for value in damage.values()):
        return "safe"
    return "mixed"


def majority_baseline(samples: List[dict]) -> str:
    """The most frequent label in the split -- the floor any claim must beat."""
    counts: Dict[str, int] = {}
    for sample in samples:
        counts[sample["action"]] = counts.get(sample["action"], 0) + 1
    if not counts:
        return "keep_working"
    return max(counts, key=lambda name: (counts[name], -spec.ACTIONS.index(name)))


def evaluate_policy(name: str, samples: List[dict], predict) -> dict:
    confusion = {truth: {guess: 0 for guess in spec.ACTIONS} for truth in spec.ACTIONS}
    correct = 0
    buckets = {"retreat_required": [0, 0], "safe": [0, 0], "mixed": [0, 0],
               "floor": [0, 0], "unknown": [0, 0]}
    damage_error = 0.0
    damage_count = 0

    for sample in samples:
        truth = sample["action"]
        guess = predict(sample)
        confusion[truth][guess] = confusion[truth].get(guess, 0) + 1
        correct += 1 if guess == truth else 0
        bucket = classify(sample)
        entry = buckets[bucket]
        entry[0] += 1
        entry[1] += 1 if guess == truth else 0

    # Missed retreat / false alarm are computed over the counterfactual buckets,
    # not over "disagreement with the label": a policy can disagree with the
    # label on a mixed sample and still be fine.
    retreat_required = [s for s in samples if classify(s) == "retreat_required"]
    safe = [s for s in samples if classify(s) == "safe"]
    missed = [s for s in retreat_required if predict(s) != "retreat"]
    false_alarm = [s for s in safe if predict(s) == "retreat"]

    for sample in samples:
        vector = list(sample["features"]) + list(sample["mask"])
        if _DAMAGE_MODEL is not None and sample.get("expected_damage_known"):
            damage_error += abs(js_forward(_DAMAGE_MODEL, vector)["damage"] - sample["expected_damage"])
            damage_count += 1

    return {
        "policy": name,
        "samples": len(samples),
        "accuracy": round(correct / max(1, len(samples)), 4),
        "confusion": confusion,
        "retreat_required": len(retreat_required),
        "missed_retreat": len(missed),
        "missed_retreat_rate": round(len(missed) / len(retreat_required), 4) if retreat_required else None,
        "safe": len(safe),
        "false_alarms": len(false_alarm),
        "false_alarm_rate": round(len(false_alarm) / len(safe), 4) if safe else None,
        "damage_mae": round(damage_error / damage_count, 4) if damage_count else None,
        "bucket_accuracy": {key: (round(value[1] / value[0], 4) if value[0] else None)
                            for key, value in buckets.items()},
    }


_DAMAGE_MODEL = None


def load_model(path: Path) -> dict:
    model = json.loads(Path(path).read_text(encoding="utf-8"))
    if model.get("format") != "mineastr-pve-combat/1":
        raise SystemExit(f"unexpected model format: {model.get('format')}")
    return model


def evaluate_real(policy_name: str, samples: List[dict], predict) -> dict:
    """Real data has no counterfactuals, so only behaviour agreement + deaths."""
    confusion = {truth: {guess: 0 for guess in spec.ACTIONS} for truth in spec.ACTIONS}
    correct = 0
    deaths = 0
    death_disagreements = 0
    for sample in samples:
        truth = sample["action"]
        guess = predict(sample)
        confusion[truth][guess] += 1
        correct += 1 if guess == truth else 0
        if sample.get("outcome") == "death":
            deaths += 1
            death_disagreements += 1 if guess != "retreat" else 0
    return {
        "policy": policy_name,
        "samples": len(samples),
        "accuracy": round(correct / max(1, len(samples)), 4),
        "confusion": confusion,
        "death_samples": deaths,
        "death_samples_not_retreated": death_disagreements,
        "missed_retreat_rate": round(death_disagreements / deaths, 4) if deaths else None,
        "false_alarm_rate": None,  # cannot be measured without a counterfactual
        "note": "real labels are observed behaviour, not outcomes; no counterfactual exists",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="../auto-survival-mod/src/agent/models/pve-combat.json")
    parser.add_argument("--data", default="ml/pve/data/dataset.json")
    parser.add_argument("--out", default="ml/pve/runs/final/evaluation.json")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent.parent
    model_path = Path(args.model) if Path(args.model).is_absolute() else root / args.model
    data_path = Path(args.data) if Path(args.data).is_absolute() else root / args.data
    out_path = Path(args.out) if Path(args.out).is_absolute() else root / args.out

    global _DAMAGE_MODEL
    _DAMAGE_MODEL = load_model(model_path)
    dataset = pvedata.load(data_path)

    def model_policy(sample: dict) -> str:
        return js_forward(_DAMAGE_MODEL, list(sample["features"]) + list(sample["mask"]))["action"]

    report = {
        "model": str(model_path),
        "parameters": _DAMAGE_MODEL.get("parameters"),
        "thresholds": {
            "death_margin": DEATH_MARGIN,
            "heavy_damage": HEAVY_DAMAGE,
            "safe_damage": SAFE_DAMAGE,
        },
        "synthetic": {},
        "real": {},
    }

    for split in ("val", "test"):
        samples = pvedata.subset(dataset, "synthetic", split)
        majority = majority_baseline(samples)
        # Rule and model both evaluated on the full split.
        report["synthetic"][split] = {
            "model": evaluate_policy("model", samples, model_policy),
            "rule": evaluate_policy("rule(isRetreatThreat+hp<=10)", samples, rule_decision),
            "majority": evaluate_policy(f"majority({majority})", samples, lambda _s: majority),
            "majority_label": majority,
        }
        # The floor band is excluded from the head-to-head because the runtime
        # never consults the model there.
        band = [sample for sample in samples if not sample.get("floor")]
        report["synthetic"][split]["non_floor"] = {
            "samples": len(band),
            "model": evaluate_policy("model", band, model_policy),
            "rule": evaluate_policy("rule(isRetreatThreat+hp<=10)", band, rule_decision),
            "majority": evaluate_policy(f"majority({majority})", band, lambda _s: majority),
        }

    for split in ("val", "test"):
        samples = pvedata.subset(dataset, "real", split)
        if not samples:
            report["real"][split] = {"samples": 0}
            continue
        majority = majority_baseline(samples)
        report["real"][split] = {
            "model": evaluate_real("model", samples, model_policy),
            "rule": evaluate_real("rule(isRetreatThreat+hp<=10)", samples, rule_decision),
            "majority": evaluate_real(f"majority({majority})", samples, lambda _s: majority),
            "majority_label": majority,
        }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- console table ---------------------------------------------------
    def row(label, metrics):
        def fmt(value, digits=3):
            return "  n/a" if value is None else f"{value:.{digits}f}"
        return (f"{label:<34} {metrics['samples']:>6} {fmt(metrics['accuracy']):>8} "
                f"{fmt(metrics['missed_retreat_rate']):>9} {fmt(metrics['false_alarm_rate']):>8} "
                f"{fmt(metrics['damage_mae'], 4):>9}")

    header = f"{'policy':<34} {'n':>6} {'acc':>8} {'missed':>9} {'false':>8} {'dmg mae':>9}"
    for split in ("val", "test"):
        print(f"\n[synthetic/{split}]")
        print(header)
        print(row("  model", report["synthetic"][split]["model"]))
        print(row("  rule", report["synthetic"][split]["rule"]))
        print(row("  majority", report["synthetic"][split]["majority"]))
        band = report["synthetic"][split]["non_floor"]
        print(f"  -- non-floor ({band['samples']} samples) --")
        print(row("  model", band["model"]))
        print(row("  rule", band["rule"]))
        print(row("  majority", band["majority"]))
    for split in ("val", "test"):
        entry = report["real"][split]
        if not entry.get("model"):
            continue
        print(f"\n[real/{split}] behaviour agreement only")
        for key in ("model", "rule", "majority"):
            item = entry[key]
            print(f"  {key:<9} acc={item['accuracy']:.3f} "
                  f"deaths_not_retreated={item['death_samples_not_retreated']}/"
                  f"{item['death_samples']}")
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
