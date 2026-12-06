#!/usr/bin/env python3
"""Shared sample format for the MineAstr human-demo recorders.

This module is the *single* definition of the downstream sample format. Both
the historical replayer (``demo_recorder.py``), the trainer bridge
(``demo_export.py``) and the statistics tool (``demo_stats.py``) import it, so
the three can never drift into three slightly different shapes.

Two sample kinds share one envelope:

``decision``
    One real action attempt: state at the moment before it, the action and its
    arguments, the recorded result, and the key outcomes in the following
    ``OUTCOME_WINDOW_S`` seconds. This is the only kind that may carry
    position/feature data.

``video_weak``
    One row of a human video's hand-written timeline. It has a macro tactic label
    and a time span and *nothing else* — no coordinates, no voxel bitmap, no
    inventory. ``weak_label`` is ``true`` and ``precision`` is ``macro``; the
    statistics tool keeps it out of every precision-sensitive number.

Field provenance is explicit. Every state-ish field is a ``{"value", "source"}``
pair? No — that would double the file size for no gain. Instead each sample
carries one ``sources`` map (field -> short source id) and one ``gaps`` list of
fields that are *known not to be observable* in this sample. A reader can
therefore tell "0 because it is zero" from "0 because we could not see it".

Voxel bitmap encoding is byte-identical to ``src/agent/observation-channel.js``:
16x16x16 cells from ``origin``, one occupancy bit per cell and two classification
bits per cell, both base64, order "x fastest, then z, then y". ``encode_voxel``
and ``decode_voxel`` below are checked against the JavaScript implementation by
``test_demo_recorder.VoxelEncodingParityTest``.
"""

from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
SAMPLE_KINDS = ("decision", "video_weak")

#: How far past the action the outcome block looks.
OUTCOME_WINDOW_S = 3.0

#: The decision window used for the ``direction`` label. Same value as
#: ``ml/extract_dataset.py`` so the two label streams are comparable.
DECISION_WINDOW_S = 2.5

VOLUME = 16
XZ_OFFSET = -(VOLUME // 2)
Y_OFFSET = -4

AIR, SOLID, LIQUID, OTHER = 0, 1, 2, 3
CLASSIFICATION_NAMES = ("air", "solid", "liquid", "other")
AIR_NAMES = frozenset({"air", "cave_air", "void_air"})
LIQUID_PATTERN = re.compile(r"water|lava")


# ---------------------------------------------------------------------------
# Block classification (must match observation-channel.js exactly)
# ---------------------------------------------------------------------------

_DATA_DIR = Path(__file__).resolve().parent / "data"
_SOLIDITY_CACHE: Optional[Dict[str, str]] = None


def solidity_table(path: Optional[Path] = None) -> Dict[str, str]:
    """name (no namespace) -> bounding-box class (``block`` / ``empty`` / ...).

    The table is generated from ``minecraft-data`` for 1.21.1 by
    ``tools/data/README.md``'s one-liner; it is committed so the recorder never
    needs a Node runtime. A block missing from the table is treated as ``empty``
    which makes it OTHER, never silently solid.
    """
    global _SOLIDITY_CACHE
    if path is not None:
        return json.loads(Path(path).read_text(encoding="utf-8"))["raw"]
    if _SOLIDITY_CACHE is None:
        payload = json.loads((_DATA_DIR / "block-solidity-1.21.1.json").read_text(encoding="utf-8"))
        _SOLIDITY_CACHE = payload["raw"]
    return _SOLIDITY_CACHE


def bare_name(name: Optional[str]) -> str:
    text = str(name or "").strip()
    return text[len("minecraft:"):] if text.startswith("minecraft:") else text


def classify_block(name: Optional[str], table: Optional[Dict[str, str]] = None) -> int:
    """0 air / 1 solid / 2 liquid / 3 other, identical to the JS classifier."""
    short = bare_name(name)
    if not short or short in AIR_NAMES:
        return AIR
    if LIQUID_PATTERN.search(short):
        return LIQUID
    table = solidity_table() if table is None else table
    if table.get(short) == "block":
        return SOLID
    return OTHER


# ---------------------------------------------------------------------------
# Voxel bitmap (byte-compatible with observation-channel.js)
# ---------------------------------------------------------------------------

def cell_index(x: int, y: int, z: int) -> int:
    return (y * VOLUME + z) * VOLUME + x


def encode_voxel(blocks: Sequence[Optional[str]], origin: Dict[str, int],
                 table: Optional[Dict[str, str]] = None) -> dict:
    """Encode ``VOLUME**3`` block names into the observation-channel bitmap.

    ``blocks`` is ordered x-fastest, then z, then y — the same order the JS
    writer fills its buffers in. A ``None`` entry means "chunk not loaded" and is
    classified as air, exactly like ``bot.blockAt`` returning null.
    """
    total = VOLUME * VOLUME * VOLUME
    if len(blocks) != total:
        raise ValueError(f"voxel needs {total} cells, got {len(blocks)}")
    occupancy = bytearray((total + 7) // 8)
    classification = bytearray((total + 3) // 4)
    counts = {name: 0 for name in CLASSIFICATION_NAMES}
    names: Dict[str, int] = {}
    for index, raw in enumerate(blocks):
        code = classify_block(raw, table)
        counts[CLASSIFICATION_NAMES[code]] += 1
        if code != AIR:
            occupancy[index >> 3] |= 1 << (index & 7)
            short = bare_name(raw) or "unknown"
            names[short] = names.get(short, 0) + 1
        classification[index >> 2] |= (code & 3) << ((index & 3) * 2)
    return {
        "origin": {"x": int(origin["x"]), "y": int(origin["y"]), "z": int(origin["z"])},
        "size": {"x": VOLUME, "y": VOLUME, "z": VOLUME},
        "encoding": {"occupancy": "1bit", "classification": "2bit",
                     "order": "x-fastest,then-z,then-y"},
        "occupancy": base64.b64encode(bytes(occupancy)).decode("ascii"),
        "classification": base64.b64encode(bytes(classification)).decode("ascii"),
        "counts": counts,
        "block_counts": dict(sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[:24]),
    }


def decode_voxel(bitmap: dict) -> List[dict]:
    """Inverse of :func:`encode_voxel`; same order as the JS ``decodeVoxelBitmap``."""
    occupancy = base64.b64decode(bitmap["occupancy"])
    classification = base64.b64decode(bitmap["classification"])
    origin = bitmap["origin"]
    cells = []
    for y in range(VOLUME):
        for z in range(VOLUME):
            for x in range(VOLUME):
                index = cell_index(x, y, z)
                cells.append({
                    "x": origin["x"] + x,
                    "y": origin["y"] + y,
                    "z": origin["z"] + z,
                    "occupied": bool((occupancy[index >> 3] >> (index & 7)) & 1),
                    "classification": CLASSIFICATION_NAMES[
                        (classification[index >> 2] >> ((index & 3) * 2)) & 3],
                })
    return cells


def voxel_origin(position: Sequence[float]) -> Dict[str, int]:
    """Origin the observation channel would pick for a bot at ``position``."""
    return {"x": math.floor(position[0]) + XZ_OFFSET,
            "y": math.floor(position[1]) + Y_OFFSET,
            "z": math.floor(position[2]) + XZ_OFFSET}


# ---------------------------------------------------------------------------
# Read-only world access from an Anvil save
# ---------------------------------------------------------------------------

class SaveWorld:
    """Minimal read-only view of one save directory.

    Wraps ``region_blocks.py`` (already in this repo) and adds the three things a
    rich observation needs beyond a single block probe: a bulk column read, the
    per-column surface heightmap and the biome palette. Everything is cached per
    chunk, so a 16**3 census costs one chunk decode, not 4096.
    """

    def __init__(self, save_dir: Path, region_blocks=None):
        self.save_dir = Path(save_dir)
        self.region_dir = self.save_dir / "region"
        self.region_blocks = region_blocks or _default_region_blocks()
        self._chunks: Dict[Tuple[int, int], object] = {}
        self._grids: Dict[Tuple[int, int], Dict[Tuple[int, int, int], str]] = {}
        self._heights: Dict[Tuple[int, int], List[int]] = {}
        self._biomes: Dict[Tuple[int, int], Dict[int, List[str]]] = {}
        self._surfaces: Dict[Tuple[int, int], Optional[float]] = {}
        self._solidity = solidity_table()

    # -- chunks ----------------------------------------------------------
    def chunk(self, cx: int, cz: int):
        key = (cx, cz)
        if key in self._chunks:
            return self._chunks[key]
        chunk = None
        # Region files are named by *region* coordinates (32x32 chunks each), while
        # ``chunk_payload`` wants the chunk coordinates inside that region. Mixing
        # the two silently reads the wrong file for every chunk outside r.0.0.
        path = self.region_dir / f"r.{cx >> 5}.{cz >> 5}.mca"
        if path.is_file():
            rb = self.region_blocks
            raw = rb.chunk_payload(str(path), cx, cz)
            if raw:
                chunk = rb.read_root(rb.Reader(raw))
        self._chunks[key] = chunk
        return chunk

    def _grid(self, cx: int, cz: int) -> Dict[Tuple[int, int, int], str]:
        key = (cx, cz)
        if key in self._grids:
            return self._grids[key]
        chunk = self.chunk(cx, cz)
        grid: Dict[Tuple[int, int, int], str] = {}
        if chunk is not None:
            for section_y, palette, data in self.region_blocks.section_blocks(chunk):
                names = [entry.get("Name", "minecraft:air") for entry in palette]
                if not names:
                    continue
                base = section_y * 16
                if not data:
                    value = names[0]
                    for ly in range(16):
                        for lz in range(16):
                            for lx in range(16):
                                grid[(lx, base + ly, lz)] = value
                    continue
                bits = self.region_blocks.bits_for(len(names))
                values = self.region_blocks.unpack(data, bits, 4096)
                for ly in range(16):
                    row = ly * 256
                    for lz in range(16):
                        col = row + lz * 16
                        for lx in range(16):
                            v = values[col + lx]
                            grid[(lx, base + ly, lz)] = names[v] if v < len(names) else "minecraft:air"
        self._grids[key] = grid
        return grid

    # -- blocks ----------------------------------------------------------
    def block_at(self, x: int, y: int, z: int) -> Optional[str]:
        """Block name, or None when that chunk has never been saved."""
        if self.chunk(x >> 4, z >> 4) is None:
            return None
        return self._grid(x >> 4, z >> 4).get((x & 15, y, z & 15))

    def voxel(self, position: Sequence[float]) -> dict:
        """16**3 bitmap centred the way observation-channel.js centres it."""
        origin = voxel_origin(position)
        table = solidity_table()
        blocks: List[Optional[str]] = []
        for y in range(VOLUME):
            for z in range(VOLUME):
                for x in range(VOLUME):
                    blocks.append(self.block_at(origin["x"] + x, origin["y"] + y, origin["z"] + z))
        return encode_voxel(blocks, origin, table)

    # -- surface ---------------------------------------------------------
    def surface_y_at(self, x: int, z: int, ceiling: int = 200) -> Optional[float]:
        """Topmost non-air block in that column, or None when the chunk is absent.

        The save also carries a ``MOTION_BLOCKING_NO_LEAVES`` heightmap, but it is
        written when the chunk is generated and goes stale the moment a tree grows
        or a block is placed; measured against the block grid it disagreed by up
        to 4 blocks on round 090's columns. The block grid is the ground truth the
        save actually contains, so the surface is read from it instead.
        """
        key = (x, z)
        if key in self._surfaces:
            return self._surfaces[key]
        if self.chunk(x >> 4, z >> 4) is None:
            self._surfaces[key] = None
            return None
        found: Optional[float] = None
        for y in range(ceiling, -65, -1):
            name = self.block_at(x, y, z)
            if name is not None and classify_block(name, self._solidity) != AIR:
                found = float(y)
                break
        self._surfaces[key] = found
        return found

    # -- biomes ----------------------------------------------------------
    def biome_at(self, x: int, y: int, z: int) -> Optional[str]:
        key = (x >> 4, z >> 4)
        if key not in self._biomes:
            chunk = self.chunk(*key)
            found: Dict[int, List[str]] = {}
            if chunk is not None:
                for section in chunk.get("sections") or []:
                    palette = ((section.get("biomes") or {}).get("palette")) or []
                    if palette:
                        found[int(section.get("Y", 0))] = [str(p) for p in palette]
            self._biomes[key] = found
        palette = self._biomes[key].get(y >> 4)
        return palette[0] if palette else None


def _decode_heightmap(longs: Sequence[int], bits: int = 9) -> List[int]:
    """Decode a 1.18+ heightmap long array (9 bits, one value per column).

    Kept for auditing: the recorder deliberately reads the block grid instead
    (see ``SaveWorld.surface_y_at``), and a test asserts the two agree only where
    the heightmap has not gone stale.
    """
    per = 64 // bits
    mask = (1 << bits) - 1
    out = []
    for index in range(256):
        word = longs[index // per] & ((1 << 64) - 1)
        out.append((word >> ((index % per) * bits)) & mask)
    return out


def _default_region_blocks():
    import sys
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import region_blocks  # noqa: WPS433 - local import keeps module import cheap
    return region_blocks


# ---------------------------------------------------------------------------
# ml/ bridge (read-only import of the frozen feature spec)
# ---------------------------------------------------------------------------

def ml_dir(explicit: Optional[Path] = None) -> Path:
    """Locate the plugin worktree's ``ml`` package without writing to it."""
    import os
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("MINEASTR_ML_DIR")
    if env:
        candidates.append(Path(env))
    here = Path(__file__).resolve().parent
    candidates.append(here.parents[1] / "auto-survival-plugin" / "ml")
    candidates.append(here.parents[0].parent / "auto-survival-plugin" / "ml")
    for candidate in candidates:
        if (candidate / "feature_spec.py").is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "找不到 ml/feature_spec.py；用 --ml-dir 或 MINEASTR_ML_DIR 指向 auto-survival-plugin/ml")


def load_ml(explicit: Optional[Path] = None):
    """Import ``feature_spec`` and ``extract_dataset`` from the plugin worktree.

    Importing ``extract_dataset`` is what guarantees the exported vectors are
    built by the *same* code that builds the shipping dataset: the recorder never
    re-implements ``build_state``/``build_candidates``.
    """
    import sys
    root = ml_dir(explicit)
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import feature_spec  # noqa: WPS433
    import extract_dataset  # noqa: WPS433
    return feature_spec, extract_dataset


# ---------------------------------------------------------------------------
# Sample validation
# ---------------------------------------------------------------------------

REQUIRED_DECISION_FIELDS = (
    "schema_version", "kind", "run", "round", "world_id", "session_id", "split_key",
    "t_rel", "position", "orientation", "velocity", "vitals", "held_item",
    "inventory", "voxel", "visible_blocks", "entities", "dropped_items",
    "action", "result", "outcome", "provenance", "gaps", "weak_label", "precision",
)

REQUIRED_VIDEO_FIELDS = (
    "schema_version", "kind", "session_id", "split_key", "t_start", "t_end",
    "action_text", "tactic", "weak_label", "precision", "provenance", "gaps",
)

REQUIRED_ACTION_FIELDS = ("op", "args")
REQUIRED_RESULT_FIELDS = ("success", "observed", "reason", "state")
REQUIRED_OUTCOME_FIELDS = ("item_gained", "damage", "died", "milestone", "window_s")
REQUIRED_POSITION_FIELDS = ("x", "y", "z")
REQUIRED_VOXEL_FIELDS = ("origin", "size", "encoding", "occupancy", "classification", "counts")


def validate_sample(sample: dict, feature_spec=None, feature_spec_path: Optional[Path] = None) -> List[str]:
    """Return human-readable problems; an empty list means the sample is valid."""
    problems: List[str] = []
    kind = sample.get("kind")
    if kind not in SAMPLE_KINDS:
        return [f"kind 必须是 {SAMPLE_KINDS} 之一，实际 {kind!r}"]
    required = REQUIRED_DECISION_FIELDS if kind == "decision" else REQUIRED_VIDEO_FIELDS
    for field_name in required:
        if field_name not in sample:
            problems.append(f"缺少字段 {field_name}")
    if problems:
        return problems
    if sample["schema_version"] != SCHEMA_VERSION:
        problems.append(f"schema_version 应为 {SCHEMA_VERSION}")
    # weak-label contract: a video row may never claim precision it does not have.
    if kind == "video_weak":
        if sample["weak_label"] is not True:
            problems.append("video_weak 必须 weak_label=true")
        if sample["precision"] != "macro":
            problems.append("video_weak 必须 precision=macro")
        for forbidden in ("position", "voxel", "visible_blocks", "entities", "state"):
            if sample.get(forbidden) is not None:
                problems.append(f"video_weak 不得携带 {forbidden}")
        if not isinstance(sample["t_start"], (int, float)) or sample["t_end"] < sample["t_start"]:
            problems.append("video_weak 的 t_end 必须 >= t_start")
        return problems

    if sample["weak_label"] is not False:
        problems.append("decision 必须 weak_label=false")
    if not isinstance(sample["t_rel"], (int, float)) or sample["t_rel"] < 0:
        problems.append("t_rel 必须是非负数")
    position = sample["position"]
    missing = [key for key in REQUIRED_POSITION_FIELDS if not isinstance(position.get(key), (int, float))]
    if missing:
        problems.append(f"position 缺少数值字段 {missing}")
    voxel = sample["voxel"]
    if voxel is not None:
        absent = [key for key in REQUIRED_VOXEL_FIELDS if key not in voxel]
        if absent:
            problems.append(f"voxel 缺少 {absent}")
        else:
            expected = VOLUME ** 3
            if len(base64.b64decode(voxel["occupancy"])) * 8 < expected:
                problems.append("voxel.occupancy 位数不足")
    action = sample["action"]
    absent = [key for key in REQUIRED_ACTION_FIELDS if key not in action]
    if absent:
        problems.append(f"action 缺少 {absent}")
    result = sample["result"]
    absent = [key for key in REQUIRED_RESULT_FIELDS if key not in result]
    if absent:
        problems.append(f"result 缺少 {absent}")
    outcome = sample["outcome"]
    absent = [key for key in REQUIRED_OUTCOME_FIELDS if key not in outcome]
    if absent:
        problems.append(f"outcome 缺少 {absent}")
    if isinstance(result.get("success"), bool) is False and result.get("success") is not None:
        problems.append("result.success 必须是 bool 或 null")
    # Optional label block, validated only when present so the raw sample and the
    # exported sample share one validator.
    if sample.get("state") is not None:
        spec = feature_spec
        if spec is None and feature_spec_path is not None:
            spec = json.loads(Path(feature_spec_path).read_text(encoding="utf-8"))
        if spec is not None:
            dim = spec["state_dim"] if isinstance(spec, dict) else spec.STATE_DIM
            if len(sample["state"]) != dim:
                problems.append(f"state 长度应为 {dim}，实际 {len(sample['state'])}")
    if sample.get("tactic") is not None:
        tactics = None
        if feature_spec is not None and not isinstance(feature_spec, dict):
            tactics = feature_spec.TACTICS
        elif isinstance(feature_spec, dict):
            tactics = feature_spec.get("tactics")
        if tactics and sample["tactic"] not in tactics:
            problems.append(f"tactic {sample['tactic']!r} 不在 {tactics}")
    if sample.get("direction") is not None and not (0 <= int(sample["direction"]) <= 8):
        problems.append("direction 必须在 0..8")
    return problems


def write_jsonl(path: Path, samples: Iterable[dict]) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with open(path, "w", encoding="utf-8") as handle:
        for sample in samples:
            handle.write(json.dumps(sample, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
            written += 1
    return written


def read_jsonl(path: Path) -> Iterator[dict]:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


# ---------------------------------------------------------------------------
# Small clock helpers
# ---------------------------------------------------------------------------

def nearest_index(times: Sequence[float], t: float) -> Optional[int]:
    import bisect
    if not times:
        return None
    index = bisect.bisect_left(times, t)
    choices = [i for i in (index - 1, index) if 0 <= i < len(times)]
    if not choices:
        return None
    return min(choices, key=lambda i: abs(times[i] - t))


def rounded(value, digits: int = 4):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    scale = 10 ** digits
    return round(number * scale) / scale
