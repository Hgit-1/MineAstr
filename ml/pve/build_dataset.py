"""Build the reproducible PVE dataset and the world-level splits.

Output (``ml/pve/data/``):

* ``real.json``      -- already extracted by ``extract_real.py``
* ``synthetic.json`` -- deterministic simulator corpus, marked ``source: synthetic``
* ``dataset.json``   -- both, plus splits and a manifest with checksums
* ``manifest.json``  -- sizes, sample counts, split assignment, sha256 of inputs

Split policy: **by world, never by sample.**  A synthetic world is
``sim-<seed>``; a real world is one client log.  Assignment is a sha256 sort with
a fixed salt, so it is identical on every machine and adding a world does not
reshuffle the existing ones (the salt is in the key, not in the iteration order).

The two sources are kept in separate top-level records.  Metrics are computed
per source and never pooled -- a synthetic number is never presented as if it
were measured on the robot.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import spec  # noqa: E402
import sim  # noqa: E402

SPLIT_SALT = "mineastr-pve-v1"
VAL_FRACTION = 0.2
TEST_FRACTION = 0.2


def split_for(world_id: str) -> str:
    digest = hashlib.sha256(f"{SPLIT_SALT}:{world_id}".encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    if bucket < TEST_FRACTION:
        return "test"
    if bucket < TEST_FRACTION + VAL_FRACTION:
        return "val"
    return "train"


def assign(samples: List[dict]) -> Dict[str, str]:
    return {world: split_for(world) for world in sorted({s["world_id"] for s in samples})}


def tag(samples: List[dict], splits: Dict[str, str]) -> List[dict]:
    return [{**sample, "split": splits[sample["world_id"]]} for sample in samples]


def rule_baseline(sample: dict) -> str:
    """The deterministic rule from ``src/agent/combat.js``, evaluated offline.

    This is the comparison target, not the label source.  It reproduces
    ``createCombatController.tick`` order exactly:

    1. any ``RETREAT_ON_SIGHT`` mob inside 8 blocks  -> retreat
    2. no attackable hostile inside 6 blocks         -> keep working
    3. health <= 10                                  -> retreat
    4. otherwise                                      -> attack
    """
    known = set(sample.get("known_features") or [])
    features = dict(zip(spec.FEATURE_NAMES, sample["features"]))
    audit = sample.get("audit") or {}

    # The audit block is the simulator's ground truth; it may only be used to
    # *evaluate* the rule offline.  A real sample has no audit, so the rule reads
    # its observable proxies instead (explosive flag + distance).
    if audit:
        mobs = audit.get("mobs") or []
        health = audit.get("health")
        for mob in mobs:
            if mob["name"] in spec.RETREAT_ON_SIGHT and mob["distance"] <= 8.0:
                return "retreat"
        attackable = [mob for mob in mobs if not spec.is_never_engage(mob["name"])]
        if not any(mob["distance"] <= 6.0 for mob in attackable):
            return "keep_working"
        if health is not None and health <= spec.FLOOR_HEALTH:
            return "retreat"
        return "attack"

    if features.get("target_is_explosive", 0) > 0.5 and features.get("target_distance", 0) > 1 - 8 / 6:
        # target_distance is 1-clip(d/6); a creeper inside 8 always satisfies this
        # only for d<=6, which is stricter than the rule.  Note the difference.
        return "retreat"
    if features.get("target_never_engage", 0) > 0.5:
        return "retreat"
    if "threat_closeness" not in known:
        return "keep_working"
    if features.get("threat_closeness", 0) <= 0:
        return "keep_working"
    if features.get("health_low", 0) > 0.5:
        return "retreat"
    return "attack"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summarise(samples: List[dict]) -> dict:
    counts: Dict[str, int] = {}
    floor = 0
    for sample in samples:
        counts[sample["action"]] = counts.get(sample["action"], 0) + 1
        floor += 1 if sample.get("floor") else 0
    return {
        "samples": len(samples),
        "by_action": counts,
        "floor_samples": floor,
        "worlds": len({s["world_id"] for s in samples}),
    }


def build(real_path: Path, out_dir: Path, worlds: int, per_world: int) -> dict:
    if real_path.exists():
        real = json.loads(real_path.read_text(encoding="utf-8"))
    else:
        real = {"samples": [], "summary": {"samples": 0}}
    synthetic = sim.generate(worlds=worlds, samples_per_world=per_world)

    real_splits = assign(real.get("samples") or [])
    synthetic_splits = assign(synthetic["samples"])
    real_samples = tag(real.get("samples") or [], real_splits)
    synthetic_samples = tag(synthetic["samples"], synthetic_splits)

    split_counts = {}
    for name, samples in (("real", real_samples), ("synthetic", synthetic_samples)):
        split_counts[name] = {}
        for split in ("train", "val", "test"):
            subset = [s for s in samples if s["split"] == split]
            split_counts[name][split] = summarise(subset)

    dataset = {
        "version": spec.DATASET_VERSION,
        "spec": spec.spec_dict(),
        "splits": {
            "salt": SPLIT_SALT,
            "val_fraction": VAL_FRACTION,
            "test_fraction": TEST_FRACTION,
            "real": real_splits,
            "synthetic": synthetic_splits,
        },
        "real": {
            "source": "real",
            "logs_scanned": real.get("logs_scanned", 0),
            "logs_with_combat": real.get("logs_with_combat", 0),
            "samples": real_samples,
            "summary": summarise(real_samples),
        },
        "synthetic": {
            "source": "synthetic",
            "generator": synthetic["generator"],
            "generator_version": synthetic["generator_version"],
            "base_seed": synthetic["base_seed"],
            "samples_per_world": per_world,
            "samples": synthetic_samples,
            "summary": summarise(synthetic_samples),
        },
        "split_counts": split_counts,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    synthetic_path = out_dir / "synthetic.json"
    synthetic_path.write_text(
        json.dumps({**synthetic, "samples": synthetic_samples}, ensure_ascii=False), encoding="utf-8")
    dataset_path = out_dir / "dataset.json"
    dataset_path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")

    manifest = {
        "dataset": "ml/pve/data/dataset.json",
        "spec_version": spec.FEATURE_SPEC_VERSION,
        "feature_count": spec.FEATURE_COUNT,
        "state_dim": spec.STATE_DIM,
        "actions": spec.ACTIONS,
        "sources": {
            "real": {"path": str(real_path), "exists": real_path.exists(),
                     "samples": len(real_samples)},
            "synthetic": {"path": "ml/pve/data/synthetic.json",
                          "samples": len(synthetic_samples)},
        },
        "split_counts": split_counts,
        "checksums": {},
    }
    for path in (real_path, synthetic_path, dataset_path):
        if path.exists():
            manifest["checksums"][path.name] = sha256_of(path)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", default="ml/pve/data/real.json")
    parser.add_argument("--out", default="ml/pve/data")
    parser.add_argument("--worlds", type=int, default=48)
    parser.add_argument("--per-world", type=int, default=320)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent.parent
    real_path = Path(args.real) if Path(args.real).is_absolute() else root / args.real
    out_dir = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    manifest = build(real_path, out_dir, args.worlds, args.per_world)
    print(json.dumps(manifest["split_counts"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
