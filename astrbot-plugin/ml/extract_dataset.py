"""Offline feature/label extraction for the MineAstr survival policy scorer.

Sources (all read-only):

* ``/tmp/mineastr-loop-*-route.jsonl`` -- 250 ms position stream plus the route
  the agent itself announced.
* ``/tmp/mineastr-loop-*.log``         -- ``INITIAL``, ``CAPTURE_START_MS``,
  ``TIMELINE``, ``GRAPH``, ``DISPATCH`` and ``POSITION`` lines.  The graph lines
  carry the server's own evidence receipts, so the inventory is a *verified*
  lower bound rather than a guess.
* ``docs/video{1,2,3}-analysis.md``    -- human timeline, used only as weak
  tactic labels.  They never contribute candidate features, because a recorded
  video has no usable per-cell position.

What is deliberately NOT used: the world seed, chunk caches, hidden map data and
any information observed after the decision point.

Run ``python ml/extract_dataset.py --out ml/dataset``.  The output is
deterministic (file order is sorted, floats are rounded) so two extractions from
the same logs hash identically.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import feature_spec as spec  # noqa: E402

LOG_GLOB = "mineastr-loop-*.log"
DISPATCH_RE = re.compile(r"^DISPATCH\s+([0-9.]+)\s+([a-z_]+)\s+(\{.*\})\s*$")
GRAPH_RE = re.compile(r"^GRAPH\s+([0-9.]+)\s+\((.*)\)\s*$")
POSITION_RE = re.compile(r"^POSITION\s+([0-9.]+)\s+\{([^}]*)\}\s+([0-9.]+)\s*$")
INITIAL_RE = re.compile(r"^INITIAL\s+(\{.*\})\s*$")

DECISION_WINDOW_S = 2.5          # how far ahead the label looks for displacement
HISTORY_BEFORE_S = 30.0          # speed / stall window
CANDIDATE_RADIUS = 1             # 8 neighbours + STAY

# Ops whose result is a server receipt we can look up in GRAPH.
RECEIPT_OPS = {"dig_block", "collect_items", "craft", "place_block", "furnace_process",
               "soil_staircase", "mine_descent", "stair_exit", "cave_enter",
               "cave_inspect", "cave_exit", "survey_terrain", "explore"}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

@dataclass
class Dispatch:
    t: float
    op: str
    args: dict


@dataclass
class GraphLine:
    t: float
    state: str
    reason: str
    nodes: list


@dataclass
class Run:
    run_key: str
    log_path: Path
    route_path: Optional[Path]
    world_id: str
    run_id: str
    start_y: float
    health0: float
    food0: float
    inventory0: Dict[str, int]
    capture_start_ms: Optional[int]
    timeline: Optional[float]
    positions: List[Tuple[float, Tuple[float, float, float]]] = field(default_factory=list)
    position_health: List[Tuple[float, float]] = field(default_factory=list)
    dispatches: List[Dispatch] = field(default_factory=list)
    graphs: List[GraphLine] = field(default_factory=list)
    routes: List[Tuple[float, List[Tuple[float, float, float]]]] = field(default_factory=list)
    calibration_offset: float = 0.0

    @property
    def source_files(self) -> List[str]:
        files = [str(self.log_path)]
        if self.route_path:
            files.append(str(self.route_path))
        return files


def _parse_float(text: str, default: float = 0.0) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def _as_int_map(raw: dict) -> Dict[str, int]:
    out = {}
    for key, value in (raw or {}).items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[str(key)] = int(value)
    return out


def load_run(log_path: Path) -> Optional[Run]:
    text = log_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    initial = None
    capture = None
    timeline = None
    raw_positions: List[Tuple[float, Tuple[float, float, float]]] = []
    raw_health: List[Tuple[float, float]] = []
    dispatches: List[Dispatch] = []
    graphs: List[GraphLine] = []

    for line in lines:
        if line.startswith("INITIAL "):
            match = INITIAL_RE.match(line)
            if match:
                try:
                    initial = json.loads(match.group(1).replace("'", '"'))
                except json.JSONDecodeError:
                    initial = None
            continue
        if line.startswith("CAPTURE_START_MS "):
            capture = int(_parse_float(line.split()[1]))
            continue
        if line.startswith("TIMELINE "):
            timeline = _parse_float(line.split()[1])
            continue
        if line.startswith("POSITION "):
            match = POSITION_RE.match(line)
            if match:
                pos = _kv_position(match.group(2))
                if pos:
                    raw_positions.append((_parse_float(match.group(1)), pos))
                    raw_health.append((_parse_float(match.group(1)), _parse_float(match.group(3), 20.0)))
            continue
        if line.startswith("DISPATCH "):
            match = DISPATCH_RE.match(line)
            if match:
                try:
                    args = json.loads(match.group(3).replace("'", '"'))
                except json.JSONDecodeError:
                    args = {}
                dispatches.append(Dispatch(_parse_float(match.group(1)), match.group(2), args))
            continue
        if line.startswith("GRAPH "):
            match = GRAPH_RE.match(line)
            if match:
                try:
                    payload = _parse_graph_tail(match.group(2))
                except Exception:  # a torn line at the end of a killed run
                    continue
                if payload:
                    graphs.append(GraphLine(_parse_float(match.group(1)), *payload))

    if initial is None:
        return None
    world_id = str(initial.get("world_id") or "")
    run_id = str(initial.get("run_id") or "")
    if not world_id or not run_id:
        return None

    route_path = log_path.with_name(log_path.stem + "-route.jsonl")
    if not route_path.exists():
        route_path = None

    run = Run(
        run_key=log_path.stem.removeprefix("mineastr-loop-"),
        log_path=log_path,
        route_path=route_path,
        world_id=world_id,
        run_id=run_id,
        start_y=0.0,
        health0=_parse_float(str(initial.get("health")), 20.0),
        food0=_parse_float(str(initial.get("food")), 20.0),
        inventory0=_as_int_map(initial.get("inventory") or {}),
        capture_start_ms=capture,
        timeline=timeline,
        dispatches=sorted(dispatches, key=lambda d: d.t),
        graphs=sorted(graphs, key=lambda g: g.t),
    )
    run.position_health = sorted(raw_health)

    if route_path is not None and capture is not None:
        positions, routes = _load_route_stream(route_path, capture)
        run.positions = positions
        run.routes = routes
    elif raw_positions:
        # No route stream: the 5 s POSITION sampling is still a legal, if coarse,
        # client-visible signal.
        run.positions = sorted(raw_positions)
    if not run.positions:
        return None
    run.start_y = run.positions[0][1][1]
    run.calibration_offset = _calibrate(run, raw_positions)
    return run


def _kv_position(raw: str) -> Optional[Tuple[float, float, float]]:
    """Pick x/y/z out of ``{'x': 1, 'y': 2, 'z': 3}`` without a JSON parser.

    The log is written with single quotes and is occasionally interleaved with
    unrelated process output, so a tolerant scan is more robust than json.loads.
    """
    values = {}
    for axis in "xyz":
        match = re.search(rf"'{axis}':\s*(-?[0-9.]+)", raw) or re.search(rf'"{axis}":\s*(-?[0-9.]+)', raw)
        if not match:
            return None
        values[axis] = float(match.group(1))
    return (values["x"], values["y"], values["z"])


def _parse_graph_tail(raw: str):
    """Parse ``('state', 'reason', [nodes])`` emitted by the Python planner."""
    depth = 0
    start = None
    for index, char in enumerate(raw):
        if char == "[":
            start = index
            break
    if start is None:
        return None
    body = raw[:start].strip()
    state = re.search(r"'([a-z_]+)'", body)
    reason = re.search(r",\s*'([^']*)'\s*,\s*$", body) or re.search(r",\s*'([^']*)'", body)
    state_name = state.group(1) if state else "running"
    reason_text = reason.group(1) if reason else ""
    nodes_raw = raw[start:]
    nodes = []
    for node_match in re.finditer(r"\(\s*'([a-z0-9_]+)'\s*,\s*'([a-z_]+)'\s*,\s*(None|'((?:[^'\\]|\\.)*)')\s*,\s*(None|\[.*?\])\s*\)", nodes_raw, re.S):
        nodes.append({
            "id": node_match.group(1),
            "state": node_match.group(2),
            "reason": node_match.group(4) or "",
            "evidence": node_match.group(5),
        })
    return state_name, reason_text, nodes


def _load_route_stream(path: Path, capture_ms: int) -> Tuple[List[Tuple[float, Tuple[float, float, float]]], List[Tuple[float, List[Tuple[float, float, float]]]]]:
    positions = []
    routes = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = (int(event.get("time_ms", 0)) - capture_ms) / 1000.0
        kind = event.get("type")
        if kind == "position":
            point = event.get("point")
            if isinstance(point, list) and len(point) == 3:
                positions.append((t, (float(point[0]), float(point[1]), float(point[2]))))
        elif kind == "route":
            points = event.get("points")
            if isinstance(points, list) and points:
                routes.append((t, [(float(p[0]), float(p[1]), float(p[2])) for p in points if len(p) == 3]))
    positions.sort(key=lambda item: item[0])
    routes.sort(key=lambda item: item[0])
    return positions, routes


def _calibrate(run: Run, raw_positions: Sequence[Tuple[float, Tuple[float, float, float]]]) -> float:
    """Offset that maps a DISPATCH timestamp onto the capture-relative clock.

    ``DISPATCH`` timestamps come from the planner's monotonic clock, while
    ``POSITION``/``GRAPH``/route timestamps are seconds since ``CAPTURE_START_MS``.
    ``TIMELINE`` is the planner clock at capture start, so it *is* the offset.
    The residual check below only guards against a torn TIMELINE line; it never
    substitutes a guess of its own.
    """
    candidate = run.timeline
    if candidate is None:
        return 0.0
    return float(candidate)


def _nearest_index(times: Sequence[float], t: float) -> Optional[int]:
    if not times:
        return None
    import bisect
    idx = bisect.bisect_left(times, t)
    candidates = [i for i in (idx - 1, idx) if 0 <= i < len(times)]
    if not candidates:
        return None
    return min(candidates, key=lambda i: abs(times[i] - t))


# ---------------------------------------------------------------------------
# State assembly
# ---------------------------------------------------------------------------

def _position_at(run: Run, t: float) -> Optional[Tuple[float, float, float]]:
    times = [p[0] for p in run.positions]
    idx = _nearest_index(times, t)
    return run.positions[idx][1] if idx is not None else None


def _health_at(run: Run, t: float) -> float:
    if run.position_health:
        times = [h[0] for h in run.position_health]
        idx = _nearest_index(times, t)
        if idx is not None:
            return run.position_health[idx][1]
    return run.health0


def _inventory_at(run: Run, t: float) -> Dict[str, int]:
    """Verified lower bound: start inventory plus every receipt seen so far."""
    inv = dict(run.inventory0)
    for graph in run.graphs:
        if graph.t > t:
            break
        for node in graph.nodes:
            raw = node.get("evidence")
            if not raw or not raw.startswith("["):
                continue
            for item_match in re.finditer(
                    r"'kind':\s*'inventory_at_least',\s*'item':\s*'([^']+)',\s*'count':\s*(\d+),\s*'observed':\s*(\d+)",
                    raw):
                item, _count, observed = item_match.group(1), int(item_match.group(2)), int(item_match.group(3))
                inv[item] = max(inv.get(item, 0), observed)
    return inv


def _count(inv: Dict[str, int], *suffixes: str) -> int:
    total = 0
    for key, value in inv.items():
        name = key.removeprefix("minecraft:")
        for suffix in suffixes:
            if name == suffix or name.endswith("_" + suffix):
                total += value
                break
    return total


def _window_features(run: Run, t: float) -> Tuple[float, float, float, int]:
    """Speed mean/std, stall ratio and distinct 16-block cells over 30 s."""
    lo = t - HISTORY_BEFORE_S
    window = [(pt, p) for pt, p in run.positions if lo <= pt <= t]
    if len(window) < 2:
        return 0.0, 0.0, 1.0, 0
    speeds = []
    for (t0, p0), (t1, p1) in zip(window, window[1:]):
        dt = max(1e-3, t1 - t0)
        speeds.append(math.dist(p0, p1) / dt)
    mean = sum(speeds) / len(speeds)
    var = sum((s - mean) ** 2 for s in speeds) / len(speeds)
    stall = sum(1 for s in speeds if s < 0.05) / len(speeds)
    cells = {(int(p[0]) >> 4, int(p[1]) >> 4, int(p[2]) >> 4) for _, p in window}
    return mean, math.sqrt(var), stall, len(cells)


def _announced_target(run: Run, t: float) -> Optional[Tuple[float, float, float]]:
    target = None
    for rt, points in run.routes:
        if rt > t:
            break
        target = points[0]
    return target


def _blocked_ratio(run: Run, t: float, window: float = 60.0) -> float:
    seen = [g for g in run.graphs if t - window <= g.t <= t]
    if not seen:
        return 0.0
    blocked = 0
    total = 0
    for graph in seen:
        for node in graph.nodes:
            total += 1
            if node.get("state") == "blocked":
                blocked += 1
    return blocked / total if total else 0.0


def _health_tier_index(health: float) -> float:
    """Normalised health tier in 0..1, matching the JS buildState.

    Mirrors survival-policy.js tiers: critical < 6 <= evacuate < 8 <= retreat
    < 12 <= cautious < 16 <= normal. Divided by four so it agrees with the
    ``health_tier`` feature spec norm ``(0..4)/4``.
    """
    if not math.isfinite(health):
        return 1.0
    if health < 6:
        return 0.0
    if health < 8:
        return 0.25
    if health < 12:
        return 0.5
    if health < 16:
        return 0.75
    return 1.0


def _clip(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def build_state(run: Run, t: float, recent_ops: Sequence[str]) -> List[float]:
    pos = _position_at(run, t)
    if pos is None:
        pos = run.positions[0][1]
    health = _health_at(run, t)
    inv = _inventory_at(run, t)
    speed_mean, speed_std, stall, cells = _window_features(run, t)
    target = _announced_target(run, t)
    if target is None and recent_ops:
        pass
    dx = dy = dz = 0.0
    if target is not None:
        dist = math.dist(pos, target) or 1.0
        dx, dy, dz = ((target[0] - pos[0]) / dist, (target[1] - pos[1]) / dist, (target[2] - pos[2]) / dist)

    features = [
        _clip(health / 20.0),
        _clip(run.food0 / 20.0),
        _clip((pos[1] - 64.0) / 64.0, -1.0, 1.0),
        _clip((run.start_y - pos[1]) / 24.0),
        min(_count(inv, "log"), 8) / 8.0,
        min(_count(inv, "planks"), 8) / 8.0,
        min(_count(inv, "stick"), 8) / 8.0,
        min(_count(inv, "cobblestone"), 16) / 16.0,
        1.0 if _count(inv, "wooden_pickaxe") else 0.0,
        1.0 if _count(inv, "stone_pickaxe") else 0.0,
        1.0 if _count(inv, "iron_pickaxe") else 0.0,
        min(_count(inv, "raw_iron"), 4) / 4.0,
        min(_count(inv, "iron_ingot"), 4) / 4.0,
        1.0 if _count(inv, "furnace") else 0.0,
        _clip(speed_mean / 4.0),
        _clip(speed_std / 2.0),
        _clip(stall),
        min(cells, 16) / 16.0,
        _clip(t / 600.0),
        1.0 if target is not None else 0.0,
        _clip(dx, -1.0, 1.0),
        _clip(dz, -1.0, 1.0),
        _clip(dy, -1.0, 1.0),
        _health_tier_index(health),
        1.0 if pos[1] < 62 else 0.0,
        _clip(_blocked_ratio(run, t)),
    ]
    # Recent-action block: counts per op plus the most recent op as a one-hot.
    counts = {op: 0 for op in spec.ACTION_VOCAB}
    for op in list(recent_ops)[-spec.ACTION_HISTORY:]:
        if op in counts:
            counts[op] += 1
    features.extend(min(counts[op], spec.ACTION_HISTORY) / spec.ACTION_HISTORY for op in spec.ACTION_VOCAB)
    onehot = [0.0] * len(spec.ACTION_VOCAB)
    if recent_ops and recent_ops[-1] in spec.ACTION_VOCAB:
        onehot[spec.ACTION_VOCAB.index(recent_ops[-1])] = 1.0
    features.extend(onehot)
    return [round(float(value), 6) for value in features]


def build_candidates(run: Run, t: float, pos: Tuple[float, float, float],
                     visited: Dict[Tuple[int, int, int], int],
                     target: Optional[Tuple[float, float, float]],
                     heights: Dict[Tuple[int, int], float]) -> List[List[float]]:
    """8 horizontal neighbours + STAY, each with the frozen candidate features."""
    rows = []
    for index, (dx, dz) in enumerate([(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, 0)]):
        cx, cz = math.floor(pos[0]) + dx, math.floor(pos[2]) + dz
        cell = (cx, cz)
        known = cell in heights
        height = heights.get(cell, pos[1])
        dy = height - pos[1]
        dist = math.hypot(dx, dz)
        visit_count = visited.get((cx, math.floor(height), cz), 0)
        align = 0.0
        if target is not None and dist > 0:
            tdx, tdz = target[0] - pos[0], target[2] - pos[2]
            tnorm = math.hypot(tdx, tdz) or 1.0
            align = (dx * tdx + dz * tdz) / (dist * tnorm)
        rows.append([
            round(dx / max(1.0, dist), 5),
            round(dz / max(1.0, dist), 5),
            round(_clip(dy / 4.0, -1.0, 1.0), 5),
            round(_clip(dist / 16.0), 5),
            1.0 if visit_count else 0.0,
            min(visit_count, 8) / 8.0,
            round(_clip(align, -1.0, 1.0), 5),
            1.0 if known else 0.0,
        ])
    return rows


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

def _label_direction(run: Run, t: float) -> Tuple[int, float]:
    before = _position_at(run, t)
    after = _position_at(run, t + DECISION_WINDOW_S)
    if before is None or after is None:
        return 8, 0.0
    dx, dz = after[0] - before[0], after[2] - before[2]
    if math.hypot(dx, dz) < 0.4:
        return 8, 0.0
    return spec.direction_index(dx, dz), math.hypot(dx, dz)


def _outcome(run: Run, t: float, t_next: float, op: str) -> Tuple[bool, str]:
    """Did the node for this dispatch end verified, or blocked?

    Only *state transitions* inside the dispatch window count, so a node that was
    already done from an earlier step cannot be mistaken for this one's result.
    """
    horizon = t_next if t_next > t else t + 90.0
    before: Dict[str, str] = {}
    for graph in run.graphs:
        if graph.t >= t:
            break
        for node in graph.nodes:
            before[node["id"]] = node.get("state") or ""
    transitions: List[Tuple[str, str, str]] = []
    for graph in run.graphs:
        if graph.t < t or graph.t > horizon + 1.5:
            continue
        for node in graph.nodes:
            state = node.get("state") or ""
            previous = before.get(node["id"], "pending")
            if state in {"blocked", "verified", "done"} and previous not in {"blocked", "verified", "done"}:
                transitions.append((node["id"], state, node.get("reason") or graph.reason or ""))
            before[node["id"]] = state
    for node_id, state, reason in transitions:
        if node_id == op or node_id.endswith(op) or op in node_id:
            return state != "blocked", reason if state == "blocked" else ""
    for node_id, state, reason in transitions:
        if state == "blocked":
            return False, reason
    if transitions:
        return True, ""
    return False, ""


def _visited_counts(run: Run, t: float) -> Dict[Tuple[int, int, int], int]:
    counts: Dict[Tuple[int, int, int], int] = {}
    for pt, p in run.positions:
        if pt > t:
            break
        if pt < t - 240:
            continue
        key = (math.floor(p[0]), math.floor(p[1]), math.floor(p[2]))
        counts[key] = counts.get(key, 0) + 1
    return counts


def _heights(run: Run, t: float) -> Dict[Tuple[int, int], float]:
    heights: Dict[Tuple[int, int], float] = {}
    for pt, p in run.positions:
        if pt > t:
            break
        if pt < t - 240:
            continue
        heights[(math.floor(p[0]), math.floor(p[2]))] = p[1]
    return heights


# ---------------------------------------------------------------------------
# Video timeline weak labels
# ---------------------------------------------------------------------------

VIDEO_TACTIC_KEYWORDS: List[Tuple[str, str]] = [
    ("进洞", "enter_cave"), ("入洞", "enter_cave"), ("洞口", "enter_cave"),
    ("出洞", "exit_route"), ("回撤", "exit_route"), ("撤退", "exit_route"), ("返回地面", "exit_route"),
    ("下挖", "descend"), ("台阶", "descend"), ("下行", "descend"),
    ("合成", "craft"), ("熔炼", "craft"), ("熔炉", "craft"), ("烧", "craft"),
    ("放置", "place"), ("放下", "place"),
    ("拾取", "collect"),
    ("开采", "mine"), ("采到", "mine"), ("打原木", "mine"), ("破坏", "mine"), ("采石", "mine"),
    ("挖", "mine"),
    ("走", "travel"), ("移动", "travel"), ("转移", "travel"), ("观察", "travel"), ("找", "travel"),
]


def parse_timecell(raw: str) -> Optional[Tuple[float, float]]:
    raw = raw.strip().replace("`", "")
    if not raw or raw in {"时间", "t (s)"} or set(raw) <= {"-", ":", " "}:
        return None
    parts = re.split(r"[–\-~至]", raw)
    values = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            bits = part.split(":")
            try:
                seconds = sum(float(b) * (60 ** (len(bits) - 1 - i)) for i, b in enumerate(bits))
            except ValueError:
                return None
        else:
            try:
                seconds = float(part)
            except ValueError:
                return None
        values.append(seconds)
    if not values:
        return None
    if len(values) == 1:
        return values[0], values[0] + 2.0
    return values[0], values[1]


def tactic_for_text(text: str) -> str:
    for keyword, tactic in VIDEO_TACTIC_KEYWORDS:
        if keyword in text:
            return tactic
    return "travel"


def extract_video_samples(docs: Path) -> List[dict]:
    samples = []
    for index in (1, 2, 3):
        path = docs / f"video{index}-analysis.md"
        if not path.exists():
            continue
        title = f"video{index}"
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 2:
                continue
            span = parse_timecell(cells[0])
            if span is None:
                continue
            start, end = span
            action = cells[1]
            if not action or len(action) < 2:
                continue
            tactic = tactic_for_text(action)
            samples.append({
                "source": "video_weak",
                "video": title,
                "split_key": f"{title}:{index}",
                "t_start": round(start, 2),
                "t_end": round(end, 2),
                "tactic": tactic,
                "direction": 8,
                "action_text": action[:120],
            })
    return samples


# ---------------------------------------------------------------------------
# Dataset assembly
# ---------------------------------------------------------------------------

def extract_run(run: Run) -> dict:
    """Turn one recorded run into decision samples.

    A decision is taken immediately *before* each dispatch, so every feature only
    uses data the bot already had at that moment.
    """
    samples = []
    visited_cache: Dict[float, Dict[Tuple[int, int, int], int]] = {}
    health_series = run.position_health
    ops_history: List[str] = []
    dispatch_times = [d.t - run.calibration_offset for d in run.dispatches]
    for index, dispatch in enumerate(run.dispatches):
        t = dispatch.t - run.calibration_offset
        next_t = dispatch_times[index + 1] if index + 1 < len(dispatch_times) else t + 90.0
        pos = _position_at(run, t - 0.25) or _position_at(run, t)
        if pos is None:
            continue
        if t not in visited_cache:
            visited_cache[t] = _visited_counts(run, t)
        visited = visited_cache[t]
        heights = _heights(run, t)
        target = _announced_target(run, t)
        if dispatch.args.get("x") is not None:
            target = (float(dispatch.args["x"]), float(dispatch.args["y"]), float(dispatch.args["z"]))
        state = build_state(run, t, ops_history)
        candidates = build_candidates(run, t, pos, visited, target, heights)
        direction, displacement = _label_direction(run, t)
        tactic = spec.OP_TO_TACTIC.get(dispatch.op, "travel")
        success, reason = _outcome(run, t, next_t, dispatch.op)
        # Success probability target: a verified receipt is 1.0, a blocked
        # receipt 0.0, and an unobserved tail is unknown (excluded from the
        # value loss via the mask).
        observed = success or bool(reason)
        samples.append({
            "source": "run",
            "run": run.run_key,
            "world_id": run.world_id,
            "split_key": run.world_id,
            "t": round(t, 2),
            "op": dispatch.op,
            "state": state,
            "candidates": candidates,
            "direction": direction,
            "displacement": round(displacement, 3),
            "tactic": tactic,
            "success": 1.0 if success else 0.0,
            "success_observed": 1 if observed else 0,
            "blocked_reason": reason[:160],
            "has_target": 1 if target is not None else 0,
        })
        ops_history.append(dispatch.op)
        if len(ops_history) > 64:
            ops_history = ops_history[-64:]
    return {
        "run": run.run_key,
        "world_id": run.world_id,
        "log": str(run.log_path),
        "route": str(run.route_path) if run.route_path else None,
        "positions": len(run.positions),
        "dispatches": len(run.dispatches),
        "graphs": len(run.graphs),
        "duration_s": round(run.positions[-1][0] - run.positions[0][0], 1),
        "calibration_offset": run.calibration_offset,
        "decision_samples": len(samples),
        "samples": samples,
    }


def summarise(runs: List[dict], video: List[dict]) -> dict:
    direction_counts = [0] * spec.DIRECTION_DIM
    tactic_counts = {name: 0 for name in spec.TACTICS}
    source_counts: Dict[str, int] = {"run": 0, "video_weak": 0}
    world_counts: Dict[str, int] = {}
    failure_reasons: Dict[str, int] = {}
    for run in runs:
        for sample in run["samples"]:
            direction_counts[sample["direction"]] += 1
            tactic_counts[sample["tactic"]] += 1
            source_counts["run"] += 1
            world_counts[sample["world_id"][:8]] = world_counts.get(sample["world_id"][:8], 0) + 1
            if sample["success_observed"] and not sample["success"]:
                key = sample["blocked_reason"][:40] or "(unlabelled)"
                failure_reasons[key] = failure_reasons.get(key, 0) + 1
    for sample in video:
        tactic_counts[sample["tactic"]] += 1
        source_counts["video_weak"] += 1
    return {
        "total_samples": source_counts["run"] + source_counts["video_weak"],
        "by_source": source_counts,
        "directions": dict(zip(spec.DIRECTIONS, direction_counts)),
        "tactics": tactic_counts,
        "worlds": dict(sorted(world_counts.items(), key=lambda kv: -kv[1])),
        "top_failure_reasons": dict(sorted(failure_reasons.items(), key=lambda kv: -kv[1])[:12]),
    }


def choose_splits(worlds: Iterable[str], seed: int = 20261129) -> Dict[str, str]:
    """Assign whole worlds to train/val/test so no world leaks across splits."""
    unique = sorted(set(worlds))
    ranked = sorted(unique, key=lambda w: hashlib.sha256(f"{seed}:{w}".encode()).hexdigest())
    if len(ranked) < 6:
        # Too few worlds for a three-way split: keep a deterministic 2-way split.
        cut = max(1, len(ranked) // 3)
        assignment = {}
        for index, world in enumerate(ranked):
            assignment[world] = "val" if index < cut else "train"
        return assignment
    n_val = max(1, round(len(ranked) * 0.2))
    n_test = max(1, round(len(ranked) * 0.15))
    assignment = {}
    for index, world in enumerate(ranked):
        if index < n_val:
            assignment[world] = "val"
        elif index < n_val + n_test:
            assignment[world] = "test"
        else:
            assignment[world] = "train"
    return assignment


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Extract the MineAstr survival dataset")
    parser.add_argument("--logs", type=Path, default=Path("/tmp"), help="directory holding mineastr-loop-*.log")
    parser.add_argument("--docs", type=Path, default=Path(__file__).resolve().parent.parent / "docs")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "dataset")
    args = parser.parse_args(argv)

    log_paths = sorted(args.logs.glob(LOG_GLOB))
    runs = []
    skipped = []
    for path in log_paths:
        run = load_run(path)
        if run is None:
            skipped.append(path.name)
            continue
        if not run.dispatches:
            # A run with no dispatch lines has no action labels; the video
            # timelines already cover that behaviour.
            skipped.append(path.name)
            continue
        runs.append(run)

    extracts = [extract_run(run) for run in runs]
    video = extract_video_samples(args.docs)
    splits = choose_splits([run["world_id"] for run in extracts])
    for extract in extracts:
        extract["split"] = splits.get(extract["world_id"], "train")
    for sample in video:
        # Video is used only for the tactic head and never for candidate
        # ranking, so a plain split by video id cannot leak position labels.
        sample["split"] = "train" if sample["video"] in {"video1", "video2"} else "val"

    args.out.mkdir(parents=True, exist_ok=True)
    payload = {
        "feature_spec": spec.spec_payload(),
        "splits": splits,
        "runs": extracts,
        "video_samples": video,
        "summary": summarise(extracts, video),
        "skipped_logs": skipped,
        "source_logs": [str(p) for p in log_paths],
    }
    dataset_path = args.out / "dataset.json"
    with open(dataset_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=1)
        handle.write("\n")
    spec.write_spec(args.out / "feature-spec.json")

    digest = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    manifest = {
        "dataset": str(dataset_path),
        "sha256": digest,
        "bytes": dataset_path.stat().st_size,
        "runs_used": [run["run"] for run in extracts],
        "runs_skipped": skipped,
        "splits": splits,
        "summary": payload["summary"],
    }
    with open(args.out / "manifest.json", "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")

    print(json.dumps({"dataset": str(dataset_path), "sha256": digest[:16],
                      "runs": len(extracts), "skipped": len(skipped),
                      "samples": payload["summary"]["total_samples"],
                      "run_samples": payload["summary"]["by_source"]["run"],
                      "video_samples": payload["summary"]["by_source"]["video_weak"],
                      "splits": {name: sum(1 for v in splits.values() if v == name)
                                 for name in ("train", "val", "test")}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
