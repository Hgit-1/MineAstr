#!/usr/bin/env python3
"""Historical human/bot demo recorder: one round of real play -> structured samples.

Scope, deliberately narrow: this tool is the **offline** entry point. It reads
data that already exists and never talks to a running game:

    runtime-state/rounds/round-NNN-route.jsonl   250 ms position + announced route
    runtime-state/logs/round-NNN.log             GRAPH / STATE / MILESTONE / SUMMARY
    <save>/data/mineastr/agent/tasks.json        per-dispatched-op record
    <save>/level.dat                             seed, spawn, end-of-round player NBT
    <save>/region/*.mca                          blocks (read-only, via region_blocks.py)

The live recorder is a separate component implemented inside the NeoForge mod
(``src/main/java/com/mineastr/record/``); this tool is the consumer that turns
both its future JSONL and today's logs into the same sample format. See
``docs/human-demo-format.md`` for the field table and the mapping between the two.

Usage::

    python3 tools/demo_recorder.py from-logs --rounds 90,107 \
        --out ../auto-survival-plugin/runtime-state/human-demos

    python3 tools/demo_recorder.py from-logs --rounds 90-116 --per-round-files

Why the sample carries a ``gaps`` list: the historical logs record positions and
server evidence, but *not* per-tick health, damage, inventory, yaw/pitch or
entities. Writing 0 for those would be a lie the trainer cannot detect, so they
are ``null`` and named in ``gaps`` instead.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import demo_format as fmt  # noqa: E402
import region_blocks  # noqa: E402

MOD_ROOT = TOOLS.parent
PLUGIN_ROOT = MOD_ROOT.parent / "auto-survival-plugin"
DEFAULT_RUNTIME = PLUGIN_ROOT / "runtime-state"
DEFAULT_GAME_DIR = MOD_ROOT / "run-main"

GRAPH_RE = re.compile(r"^GRAPH\s+([0-9.]+)\s+\((.*)\)\s*$", re.S)
STATE_RE = re.compile(r"^STATE\s+([0-9.]+)\s+(\S+)\s+(\S+)\s*(.*)$")
MILESTONE_RE = re.compile(
    r"^(\d\d:\d\d:\d\d)\s+EVIDENCE\s+MILESTONE\s+(\S+)\s+count=(\d+)\s+tick=(-?\d+)\s+t=([0-9.]+)s")
SUMMARY_RE = re.compile(r"SUMMARY verified=(\S+) duration=([0-9.]+)s")
WORLD_RE = re.compile(r"world=([0-9a-f-]{36})")
RUN_RE = re.compile(r"run_id=([0-9a-f]+)\s+world=([0-9a-f-]{36})")
INITIAL_RE = re.compile(r"initial tick=(-?\d+) deaths=(\d+) inventory=(\{.*\})")
RUNTIME_RE = re.compile(r"runtime=\{(\".*?\})\}")

#: Ops the agent dispatches; used only to bucket a task record whose ``task_type``
#: is missing. The vocabulary itself lives in ``ml/feature_spec.py``.
KNOWN_OPS = (
    "dig_block", "collect_items", "craft", "place_block", "soil_staircase",
    "mine_descent", "stair_exit", "survey_terrain", "cave_enter", "cave_inspect",
    "cave_exit", "explore", "furnace_process", "hunt", "goto", "follow_eye",
)


# ---------------------------------------------------------------------------
# Parsed round
# ---------------------------------------------------------------------------

@dataclass
class GraphSample:
    t: float
    state: str
    reason: str
    nodes: List[dict]


@dataclass
class Milestone:
    t: float
    item: str
    count: int
    tick: int


@dataclass
class Round:
    number: int
    log_path: Path
    route_path: Optional[Path]
    world_id: str = ""
    run_id: str = ""
    runtime: str = ""
    duration_s: Optional[float] = None
    initial_tick: Optional[int] = None
    initial_deaths: Optional[int] = None
    initial_inventory: Dict[str, int] = field(default_factory=dict)
    positions: List[Tuple[float, Tuple[float, float, float]]] = field(default_factory=list)
    routes: List[Tuple[float, List[Tuple[float, float, float]]]] = field(default_factory=list)
    graphs: List[GraphSample] = field(default_factory=list)
    states: List[Tuple[float, str, str, str]] = field(default_factory=list)
    milestones: List[Milestone] = field(default_factory=list)
    tasks: List[dict] = field(default_factory=list)
    save_dir: Optional[Path] = None
    clock_offset: float = 0.0
    #: Epoch ms of route t=0. Positions are stored relative to it, so this is the
    #: only bridge between the driver clock and the (epoch-ms) task records.
    route_start_ms: Optional[int] = None

    @property
    def start_ms(self) -> Optional[int]:
        return self.route_start_ms


def read_log(round_number: int, log_path: Path, route_path: Optional[Path]) -> Optional[Round]:
    if not log_path.is_file():
        return None
    text = log_path.read_text(encoding="utf-8", errors="replace")
    round_ = Round(number=round_number, log_path=log_path, route_path=route_path)

    match = RUNTIME_RE.search(text)
    if match:
        try:
            round_.runtime = str(json.loads("{" + match.group(1) + "}").get("runtime_dir") or "")
        except (ValueError, TypeError):
            round_.runtime = ""
    match = RUN_RE.search(text)
    if match:
        round_.run_id, round_.world_id = match.group(1), match.group(2)
    if not round_.world_id:
        match = WORLD_RE.search(text)
        if match:
            round_.world_id = match.group(1)
    match = INITIAL_RE.search(text)
    if match:
        round_.initial_tick = int(match.group(1))
        round_.initial_deaths = int(match.group(2))
        try:
            round_.initial_inventory = {str(k): int(v) for k, v in
                                        json.loads(match.group(3)).items()}
        except ValueError:
            round_.initial_inventory = {}
    match = SUMMARY_RE.search(text)
    if match:
        round_.duration_s = float(match.group(2))

    for line in text.splitlines():
        line = line.rstrip()
        if not line:
            continue
        if line.startswith("GRAPH "):
            match = GRAPH_RE.match(line)
            if not match:
                continue
            try:
                state, reason, nodes = _parse_graph_tail(match.group(2))
            except Exception:  # a torn last line of a killed round
                continue
            round_.graphs.append(GraphSample(float(match.group(1)), state, reason, nodes))
        elif line.startswith("STATE "):
            match = STATE_RE.match(line)
            if match:
                round_.states.append((float(match.group(1)), match.group(2), match.group(3),
                                      match.group(4).strip()))
        elif "MILESTONE" in line:
            match = MILESTONE_RE.search(line)
            if match:
                round_.milestones.append(Milestone(float(match.group(5)), match.group(2),
                                                   int(match.group(3)), int(match.group(4))))

    if route_path and route_path.is_file():
        positions, routes, first_ms = read_route(route_path)
        round_.positions = positions
        round_.routes = routes
        round_.route_start_ms = first_ms
    round_.graphs.sort(key=lambda g: g.t)
    round_.states.sort(key=lambda s: s[0])
    round_.milestones.sort(key=lambda m: m.t)
    return round_


def read_route(path: Path):
    """Positions and announced routes on a *relative* clock, plus the epoch anchor.

    Timestamps are returned relative to the first event so a sample's ``t_rel`` is
    readable, and the absolute first stamp is returned separately because the
    task records are epoch ms: without it the two clocks cannot be joined.
    """
    positions: List[Tuple[float, Tuple[float, float, float]]] = []
    routes: List[Tuple[float, List[Tuple[float, float, float]]]] = []
    first_ms: Optional[int] = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        stamp = event.get("time_ms")
        if not isinstance(stamp, int):
            continue
        if first_ms is None:
            first_ms = stamp
        t = (stamp - first_ms) / 1000.0
        if event.get("type") == "position":
            point = event.get("point")
            if isinstance(point, list) and len(point) == 3:
                positions.append((t, (float(point[0]), float(point[1]), float(point[2]))))
        elif event.get("type") == "route":
            points = event.get("points")
            if isinstance(points, list) and points:
                routes.append((t, [(float(p[0]), float(p[1]), float(p[2]))
                                   for p in points if isinstance(p, list) and len(p) == 3]))
    positions.sort(key=lambda item: item[0])
    routes.sort(key=lambda item: item[0])
    return positions, routes, first_ms


def _parse_graph_tail(raw: str) -> Tuple[str, str, List[dict]]:
    """Parse ``('running', 'reason', [(id, state, reason|None, evidence), ...])``.

    Same tolerant shape as ``ml/extract_dataset._parse_graph_tail`` so the two
    readers cannot disagree about a GRAPH line.
    """
    try:
        state, reason, nodes = ast.literal_eval("(" + raw + ")")
        out = []
        for node in nodes or []:
            if not isinstance(node, (list, tuple)) or len(node) < 2:
                continue
            out.append({
                "id": str(node[0]),
                "state": str(node[1]),
                "reason": "" if len(node) < 3 or node[2] is None else str(node[2]),
                "evidence": [] if len(node) < 4 or node[3] is None else node[3],
            })
        return str(state), str(reason or ""), out
    except (ValueError, SyntaxError):
        return "running", "", []


# ---------------------------------------------------------------------------
# Save directory discovery
# ---------------------------------------------------------------------------

def find_save(game_dir: Path, round_: Round) -> Optional[Path]:
    """Match a round to its save by the clock, never by the directory name.

    A round's ``tasks.json`` timestamps are epoch ms on the same clock as the
    route stream, so "every task of this save starts inside this round's route
    span" identifies the save for rounds that used a reused benchmark world
    (round 107 runs in ``Bench forest-v0 forest``, not ``Round 107``).
    """
    start = round_.start_ms
    if start is None:
        return None
    end = start + int(max((p[0] for p in round_.positions), default=0) * 1000)
    saves = game_dir / "saves"
    if not saves.is_dir():
        return None
    named = saves / f"Round {round_.number:03d}"
    exact: List[Path] = []
    loose: List[Tuple[int, Path]] = []
    for candidate in sorted(saves.iterdir()):
        tasks_path = candidate / "data" / "mineastr" / "agent" / "tasks.json"
        if not tasks_path.is_file():
            continue
        try:
            payload = json.loads(tasks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        stamps = [t.get("started_at_ms") for t in payload.get("recent_tasks") or []
                  if isinstance(t.get("started_at_ms"), int)]
        if not stamps:
            continue
        inside = sum(1 for stamp in stamps if start <= stamp <= end)
        if inside == len(stamps):
            exact.append(candidate)
        elif inside:
            loose.append((inside, candidate))
    if named in exact:
        return named
    if len(exact) == 1:
        return exact[0]
    if exact:
        # Several saves match; prefer the one whose name carries the round number.
        for candidate in exact:
            if str(round_.number) in candidate.name:
                return candidate
        return exact[0]
    if loose:
        loose.sort(key=lambda item: -item[0])
        return loose[0][1]
    return None


def load_tasks(save_dir: Optional[Path]) -> List[dict]:
    if save_dir is None:
        return []
    path = save_dir / "data" / "mineastr" / "agent" / "tasks.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tasks = [t for t in payload.get("recent_tasks") or [] if isinstance(t, dict)]
    tasks.sort(key=lambda t: (t.get("started_at_ms") or 0))
    return tasks


def read_level_dat(save_dir: Optional[Path]) -> dict:
    """Seed, spawn, and the end-of-round player snapshot (yaw/pitch/hp/inventory)."""
    if save_dir is None:
        return {}
    path = save_dir / "level.dat"
    if not path.is_file():
        return {}
    import gzip
    try:
        root = region_blocks.read_root(region_blocks.Reader(gzip.open(path, "rb").read()))
    except Exception as exc:  # a truncated level.dat is reported, not fatal
        return {"error": str(exc)[:120]}
    data = root.get("Data") or root
    player = data.get("Player") or {}
    rotation = player.get("Rotation") or []
    inventory: Dict[str, int] = {}
    for stack in player.get("Inventory") or []:
        if not isinstance(stack, dict):
            continue
        item_id = stack.get("id")
        count = stack.get("count") or 0
        if isinstance(item_id, str) and count:
            inventory[item_id] = inventory.get(item_id, 0) + int(count)
    return {
        "level_name": data.get("LevelName"),
        "seed": (data.get("WorldGenSettings") or {}).get("seed"),
        "spawn": [data.get("SpawnX"), data.get("SpawnY"), data.get("SpawnZ")],
        "day_time": data.get("DayTime"),
        "game_type": data.get("GameType"),
        "player": {
            "position": [fmt.rounded(v, 3) for v in (player.get("Pos") or [])],
            "yaw": fmt.rounded(rotation[0], 3) if len(rotation) > 0 else None,
            "pitch": fmt.rounded(rotation[1], 3) if len(rotation) > 1 else None,
            "health": fmt.rounded(player.get("Health"), 2),
            "food": player.get("foodLevel"),
            "xp_level": player.get("XpLevel"),
            "on_ground": bool(player.get("OnGround")) if "OnGround" in player else None,
            "selected_slot": player.get("SelectedItemSlot"),
            "inventory": dict(sorted(inventory.items())),
        },
        "had_player_tag": bool(player),
    }


# ---------------------------------------------------------------------------
# Clock calibration
# ---------------------------------------------------------------------------

def calibrate(round_: Round) -> float:
    """Offset that maps the driver clock (GRAPH/MILESTONE) onto the route clock.

    GRAPH and MILESTONE lines are stamped by the driver's ``elapsed`` counter,
    which starts a fraction of a second before the first route sample is written.
    The task records carry epoch ms on the route clock, so matching each GRAPH
    terminal transition to the nearest task finish gives a median offset. The
    value is reported in ``provenance.clock_offset_s``; a round with no tasks
    keeps 0.0 rather than a guess.
    """
    if not round_.tasks or not round_.graphs:
        return 0.0
    start = round_.start_ms
    if start is None:
        return 0.0
    finishes = [((t["finished_at_ms"] - start) / 1000.0) for t in round_.tasks
                if isinstance(t.get("finished_at_ms"), int)]
    if not finishes:
        return 0.0
    terminals: List[float] = []
    seen: Dict[str, str] = {}
    for graph in round_.graphs:
        for node in graph.nodes:
            if node["state"] in ("done", "blocked") and seen.get(node["id"]) != node["state"]:
                terminals.append(graph.t)
            seen[node["id"]] = node["state"]
    if not terminals:
        return 0.0
    deltas = []
    for stamp in terminals:
        nearest = min(finishes, key=lambda value: abs(value - stamp))
        deltas.append(stamp - nearest)
    deltas.sort()
    return float(deltas[len(deltas) // 2])


# ---------------------------------------------------------------------------
# State assembly per decision
# ---------------------------------------------------------------------------

def position_at(round_: Round, t: float) -> Optional[Tuple[float, float, float]]:
    index = fmt.nearest_index([p[0] for p in round_.positions], t)
    return round_.positions[index][1] if index is not None else None


def velocity_at(round_: Round, t: float, span: float = 0.5) -> Dict[str, Optional[float]]:
    """Finite-difference velocity from the 250 ms stream.

    Real and client-visible, which is why it is one of the few "state" fields the
    historical path can fill without a gap.
    """
    before = position_at(round_, max(0.0, t - span))
    after = position_at(round_, t + span)
    if before is None or after is None:
        return {"x": None, "y": None, "z": None, "speed": None}
    dt = 2 * span
    vx, vy, vz = ((after[0] - before[0]) / dt, (after[1] - before[1]) / dt,
                  (after[2] - before[2]) / dt)
    return {"x": fmt.rounded(vx, 3), "y": fmt.rounded(vy, 3), "z": fmt.rounded(vz, 3),
            "speed": fmt.rounded(math.sqrt(vx * vx + vy * vy + vz * vz), 3)}


def exposed_blocks(world: Optional[fmt.SaveWorld], position: Sequence[float],
                   limit: int = 48) -> List[dict]:
    """Solid cells in the census volume with at least one air neighbour.

    This is a **save-derived exposure proxy**, not the client's raycast. It says
    "this solid block has a face open to air nearby", which is the closest thing
    a save can say about visibility. It is labelled ``save_exposure_proxy`` in
    every block's ``source`` so nothing downstream mistakes it for a sightline.
    """
    if world is None:
        return []
    origin = fmt.voxel_origin(position)
    table = fmt.solidity_table()
    out: List[dict] = []
    for y in range(fmt.VOLUME):
        for z in range(fmt.VOLUME):
            for x in range(fmt.VOLUME):
                wx, wy, wz = origin["x"] + x, origin["y"] + y, origin["z"] + z
                name = world.block_at(wx, wy, wz)
                if fmt.classify_block(name, table) != fmt.SOLID:
                    continue
                open_face = False
                for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
                                   (0, 0, 1), (0, 0, -1)):
                    neighbour = world.block_at(wx + dx, wy + dy, wz + dz)
                    if neighbour is not None and fmt.classify_block(neighbour, table) == fmt.AIR:
                        open_face = True
                        break
                if not open_face:
                    continue
                out.append({"name": fmt.bare_name(name), "position": {"x": wx, "y": wy, "z": wz},
                            "source": "save_exposure_proxy"})
                if len(out) >= limit:
                    return out
    return out


def task_args(task: dict, node_actions: Dict[str, List[dict]]) -> Tuple[dict, str]:
    """Best available argument set for a dispatched op, plus where it came from.

    ``tasks.json`` does not persist an action's arguments. Two real sources do:
    the navigation checkpoint (target/position for a walk) and the run document's
    node declaration (item/count/seek for a craft or a dig). The provenance string
    says which one was used so a reader never assumes more precision than exists.
    """
    args: dict = {}
    sources = []
    checkpoint = task.get("navigation_checkpoint")
    if isinstance(checkpoint, dict):
        target = checkpoint.get("target")
        position = checkpoint.get("position")
        if isinstance(target, dict) and all(k in target for k in "xyz"):
            args.update({"x": fmt.rounded(target["x"], 3), "y": fmt.rounded(target["y"], 3),
                         "z": fmt.rounded(target["z"], 3)})
            sources.append("tasks.json:navigation_checkpoint.target")
        if isinstance(position, dict) and all(k in position for k in "xyz"):
            args["from"] = {"x": fmt.rounded(position["x"], 3),
                            "y": fmt.rounded(position["y"], 3),
                            "z": fmt.rounded(position["z"], 3)}
        if checkpoint.get("route_backend"):
            args["route_backend"] = checkpoint["route_backend"]
    declared = node_actions.get(str(task.get("node_id") or "")) or []
    for action in declared:
        for key in ("item", "item_id", "count", "seek", "target"):
            if key in action and key not in args:
                args[key] = action[key]
                sources.append("survival-runs.json:node.action")
                break
    if not args:
        sources.append("unavailable")
    return args, "+".join(dict.fromkeys(sources))


def node_actions_from_runs(path: Path) -> Dict[str, List[dict]]:
    """node id -> declared action list, from the plugin's run checkpoint."""
    if not path.is_file():
        return {}
    try:
        runs = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, List[dict]] = {}
    for run in runs if isinstance(runs, list) else []:
        for node in run.get("nodes") or []:
            ident = str(node.get("id") or "")
            actions = node.get("actions") or []
            if ident and actions:
                out.setdefault(ident, [a for a in actions if isinstance(a, dict)])
    return out


def node_id_for_task(task: dict, round_: Round) -> Optional[str]:
    """Pick the GRAPH node a dispatched task belongs to.

    A task's ``task_type`` is the op (``dig_block``); the node id is usually the
    op itself or a ``tools_*`` wrapper. The mapping is taken from the GRAPH line
    whose terminal transition for that node is nearest the task's finish, so the
    answer comes from the log rather than from a naming guess.
    """
    op = str(task.get("task_type") or "")
    finish = task.get("finished_at_ms")
    start = round_.start_ms
    if not op or not isinstance(finish, int) or start is None:
        return None
    t_finish = (finish - start) / 1000.0 + round_.clock_offset
    best: Optional[Tuple[float, str]] = None
    seen: Dict[str, str] = {}
    for graph in round_.graphs:
        for node in graph.nodes:
            previous = seen.get(node["id"])
            seen[node["id"]] = node["state"]
            if node["state"] not in ("done", "blocked", "canceled", "failed"):
                continue
            if previous == node["state"]:
                continue
            ident = node["id"]
            if not (ident == op or ident.endswith(op) or op in ident):
                continue
            distance = abs(graph.t - t_finish)
            if best is None or distance < best[0]:
                best = (distance, ident)
    return best[1] if best else None


def direction_label(round_: Round, t: float, window: float = fmt.DECISION_WINDOW_S) -> Tuple[int, float]:
    before = position_at(round_, t)
    after = position_at(round_, t + window)
    if before is None or after is None:
        return 8, 0.0
    dx, dz = after[0] - before[0], after[2] - before[2]
    distance = math.hypot(dx, dz)
    if distance < 0.4:
        return 8, 0.0
    return _direction_index(dx, dz), distance


def _direction_index(dx: float, dz: float) -> int:
    """Same 8-sector bucketing as ``ml/feature_spec.direction_index``."""
    if dx == 0 and dz == 0:
        return 8
    angle = math.degrees(math.atan2(-dz, dx)) % 360.0
    sector = int((angle + 22.5) // 45.0) % 8
    return [2, 1, 0, 7, 6, 5, 4, 3][sector]


# ---------------------------------------------------------------------------
# Round -> samples
# ---------------------------------------------------------------------------

def build_samples(round_: Round, world: Optional[fmt.SaveWorld], level: dict,
                  runs_nodes: Dict[str, List[dict]], source_label: str) -> List[dict]:
    if not round_.tasks or not round_.positions:
        return []
    start = round_.start_ms
    if start is None:
        return []
    end_t = max(p[0] for p in round_.positions)
    player = level.get("player") or {}
    saved_inventory = player.get("inventory") or {}
    samples: List[dict] = []
    for index, task in enumerate(round_.tasks):
        started = task.get("started_at_ms")
        if not isinstance(started, int):
            continue
        t_start = (started - start) / 1000.0
        finished = task.get("finished_at_ms")
        t_end = (finished - start) / 1000.0 if isinstance(finished, int) else t_start
        if t_start < -1.0 or t_start > end_t + 5.0:
            continue
        position = position_at(round_, t_start)
        if position is None:
            continue
        node_id = node_id_for_task(task, round_)
        args, args_source = task_args(task, runs_nodes)
        op = str(task.get("task_type") or "")
        state = str(task.get("state") or "")
        message = str(task.get("message") or "")
        success = True if state == "completed" else False if state in ("failed", "canceled") else None
        observed = state in ("completed", "failed", "canceled")
        direction, displacement = direction_label(round_, t_start)
        gap_fields = ["vitals_at_action_time", "inventory_at_action_time",
                      "orientation_yaw_pitch_at_action_time", "damage_taken",
                      "did_die", "entities_and_dropped_items", "client_sightline"]
        vitals = {"health": None, "food": None, "source": None}
        # The save only knows the state at world save time; use it only when the
        # decision really is that late in the round, otherwise leave it null.
        if player.get("health") is not None and abs(t_end - end_t) <= 5.0:
            vitals = {"health": player.get("health"), "food": player.get("food"),
                      "source": "level.dat:Player (end of round)"}
            for name in ("vitals_at_action_time", "inventory_at_action_time"):
                if name in gap_fields:
                    gap_fields.remove(name)
        held = None
        if saved_inventory and abs(t_end - end_t) <= 5.0:
            slot = player.get("selected_slot")
            named = sorted(saved_inventory)
            if isinstance(slot, int) and 0 <= slot < len(named):
                held = named[slot]
        outcome = _outcome(round_, t_start, t_end, direction)
        sample = {
            "schema_version": fmt.SCHEMA_VERSION,
            "kind": "decision",
            "run": round_.number,
            "round": round_.number,
            "world_id": round_.world_id,
            "session_id": f"round-{round_.number:03d}",
            "split_key": round_.world_id or f"round-{round_.number:03d}",
            "t_rel": fmt.rounded(t_start, 3),
            "t_end_rel": fmt.rounded(t_end, 3),
            "position": {"x": fmt.rounded(position[0], 3), "y": fmt.rounded(position[1], 3),
                         "z": fmt.rounded(position[2], 3)},
            "orientation": {"yaw": None, "pitch": None,
                            "source": "unavailable" if player.get("yaw") is None else "level.dat:Player.end"},
            "velocity": velocity_at(round_, t_start),
            "vitals": vitals,
            "held_item": held,
            "inventory": dict(sorted(saved_inventory.items())) if held else {},
            "voxel": None,
            "visible_blocks": [],
            "entities": [],
            "dropped_items": [],
            "terrain": {},
            "action": {"op": op, "node_id": node_id, "args": args,
                       "args_source": args_source, "task_id": task.get("task_id")},
            "result": {"success": success, "observed": observed, "state": state,
                       "reason": message[:200], "duration_s":
                           fmt.rounded(max(0.0, t_end - t_start), 3)},
            "outcome": outcome,
            "labels": {"direction": direction, "displacement": fmt.rounded(displacement, 3)},
            "provenance": {
                "kind": "historical_log_replay",
                "source": source_label,
                "log": str(round_.log_path),
                "route": str(round_.route_path) if round_.route_path else None,
                "save": str(round_.save_dir) if round_.save_dir else None,
                "clock_offset_s": fmt.rounded(round_.clock_offset, 4),
                "runtime": round_.runtime or None,
                "run_id": round_.run_id or None,
                "task_record": "tasks.json",
            },
            "gaps": gap_fields,
            "weak_label": False,
            "precision": "exact",
        }
        if world is not None:
            try:
                sample["voxel"] = world.voxel(position)
                sample["visible_blocks"] = exposed_blocks(world, position)
                surface = world.surface_y_at(math.floor(position[0]), math.floor(position[2]))
                biome = world.biome_at(math.floor(position[0]), math.floor(position[1]),
                                       math.floor(position[2]))
                sample["terrain"] = {
                    "surface_y": fmt.rounded(surface, 1) if surface is not None else None,
                    "biome": biome,
                    "dimension": "minecraft:overworld",
                }
                for name in ("client_sightline",):
                    if name in sample["gaps"]:
                        sample["gaps"].remove(name)
                sample["gaps"].append("client_sightline(replaced by save_exposure_proxy)")
            except Exception as exc:  # a corrupt region degrades one field
                sample["gaps"].append(f"voxel_unavailable:{str(exc)[:60]}")
        else:
            sample["gaps"].append("voxel_unavailable(no save for this round)")
        samples.append(sample)
    return samples


def _outcome(round_: Round, t_start: float, t_end: float, direction: int) -> dict:
    """The next-3-seconds block: real evidence only."""
    window_end = max(t_end, t_start) + fmt.OUTCOME_WINDOW_S
    gained = [{"item": m.item, "count": m.count, "tick": m.tick, "t_rel": fmt.rounded(m.t, 3)}
              for m in round_.milestones if t_start <= m.t <= window_end]
    reached: List[dict] = []
    seen: Dict[str, str] = {}
    for graph in round_.graphs:
        if not (t_start <= graph.t <= window_end):
            continue
        for node in graph.nodes:
            previous = seen.get(node["id"])
            seen[node["id"]] = node["state"]
            if node["state"] == "done" and previous != "done":
                reached.append({"node": node["id"], "t_rel": fmt.rounded(graph.t, 3),
                                "reason": node["reason"][:120]})
    return {
        "window_s": fmt.OUTCOME_WINDOW_S,
        "item_gained": gained,
        "milestone": reached,
        "damage": None,
        "died": None,
        "direction_after": direction,
        "evidence": "log MILESTONE + GRAPH transitions",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_rounds(spec: str) -> List[int]:
    numbers: List[int] = []
    for chunk in str(spec).split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            low, high = chunk.split("-", 1)
            numbers.extend(range(int(low), int(high) + 1))
        else:
            numbers.append(int(chunk))
    return sorted(dict.fromkeys(numbers))


def collect_round(number: int, runtime: Path, game_dir: Path,
                  runs_nodes: Dict[str, List[dict]]) -> Optional[Round]:
    log_path = runtime / "logs" / f"round-{number:03d}.log"
    route_path = runtime / "rounds" / f"round-{number:03d}-route.jsonl"
    round_ = read_log(number, log_path, route_path if route_path.is_file() else None)
    if round_ is None or not round_.positions:
        return None
    round_.save_dir = find_save(game_dir, round_)
    round_.tasks = load_tasks(round_.save_dir)
    round_.clock_offset = calibrate(round_)
    return round_


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把已有轮次日志/轨迹重放成人机样本（历史数据唯一入口）",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    logs = sub.add_parser("from-logs", help="从 runtime-state 的 route + log 重放")
    logs.add_argument("--rounds", required=True,
                      help="轮次，如 90,107 或 89-116")
    logs.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME,
                      help="runtime-state 根目录")
    logs.add_argument("--game-dir", type=Path, default=DEFAULT_GAME_DIR,
                      help="含 saves/ 的游戏目录（用于方块/背包快照）")
    logs.add_argument("--out", type=Path,
                      default=DEFAULT_RUNTIME / "human-demos",
                      help="样本输出目录")
    logs.add_argument("--name", default=None,
                      help="汇总文件名（默认 logs-roundNNN-MMM.jsonl）")
    logs.add_argument("--per-round-files", action="store_true",
                      help="每轮一个文件，而不是合并成一个")
    logs.add_argument("--no-save", action="store_true",
                      help="完全不读存档（跳过体素与地形，样本只有 gap）")
    logs.add_argument("--summary", action="store_true",
                      help="额外写一份 <name>.summary.json")
    args = parser.parse_args(argv)

    if args.command != "from-logs":
        parser.error("unsupported command")
    numbers = parse_rounds(args.rounds)
    runs_nodes = node_actions_from_runs(args.runtime / "survival-runs.json")
    produced: List[Tuple[int, Path, int]] = []
    skipped: List[Tuple[int, str]] = []
    all_samples: List[dict] = []
    per_round: Dict[int, int] = {}

    for number in numbers:
        round_ = collect_round(number, args.runtime, args.game_dir, runs_nodes)
        if round_ is None:
            skipped.append((number, "缺少 log 或 route"))
            continue
        if not round_.tasks:
            skipped.append((number, "没有 tasks.json（无动作标签）"))
            continue
        level = {} if args.no_save else read_level_dat(round_.save_dir)
        world = None
        if not args.no_save and round_.save_dir is not None:
            world = fmt.SaveWorld(round_.save_dir, region_blocks)
        samples = build_samples(round_, world, level, runs_nodes, source_label="runtime-state")
        if not samples:
            skipped.append((number, "解析后 0 条样本"))
            continue
        problems = [p for sample in samples for p in fmt.validate_sample(sample)]
        if problems:
            skipped.append((number, f"格式校验失败：{problems[0]}"))
            continue
        per_round[number] = len(samples)
        all_samples.extend(samples)
        if args.per_round_files:
            path = args.out / f"logs-round{number:03d}.jsonl"
            fmt.write_jsonl(path, samples)
            produced.append((number, path, len(samples)))

    if not args.per_round_files and all_samples:
        name = args.name or f"logs-round{numbers[0]:03d}-{numbers[-1]:03d}.jsonl"
        path = args.out / name
        fmt.write_jsonl(path, all_samples)
        produced.append((numbers[0], path, len(all_samples)))

    summary = {
        "generated_by": "tools/demo_recorder.py from-logs",
        "rounds_requested": numbers,
        "rounds_used": sorted(per_round),
        "rounds_skipped": [{"round": n, "reason": r} for n, r in skipped],
        "samples": len(all_samples),
        "samples_per_round": per_round,
        "with_voxel": sum(1 for s in all_samples if s.get("voxel")),
        "with_args": sum(1 for s in all_samples if s["action"]["args"]),
        "files": [{"path": str(p), "samples": n} for _, p, n in produced],
        "gap_counts": _gap_counts(all_samples),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.summary and produced:
        summary_path = Path(str(produced[0][1]) + ".summary.json")
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    return 0 if all_samples else 2


def _gap_counts(samples: Sequence[dict]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for sample in samples:
        for gap in sample.get("gaps") or []:
            key = gap.split("(")[0]
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


if __name__ == "__main__":
    raise SystemExit(main())
