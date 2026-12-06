#!/usr/bin/env python3
"""Export the Agent's recorded rounds into a Rerun `.rrd` you can scrub.

One output model, three input shapes. Everything is normalised into a
`Recording` (one timeline + entity paths), then written through a thin adapter
that probes the *installed* Rerun SDK. That indirection is not gold-plating:
Rerun broke its Python API twice in the versions this machine has cached
(0.19 replaced `rr.log_scalar`/`set_time_seconds` with archetypes and
`rr.set_time`; 0.20 removed `set_time_sequence`), so the writer asks the SDK
what it can do instead of trusting a version string.

Sources
-------
``--source round N``
    ``rounds/round-NNN-route.jsonl`` (250 ms position trace + route points) and
    ``logs/round-NNN.log`` (``GRAPH``/``STATE`` lines carrying the live task
    graph). Merges the save's playerdata for the final inventory and the
    published mp4 as a synced picture-in-picture pane when they exist.

``--source tasks <tasks.json>``
    A round whose position trace is gone but whose per-dispatch records survive
    in ``<world>/data/mineastr/agent/tasks.json`` (this is how round 72 is
    reconstructed: 65 real dispatch records with millisecond timestamps).

``--source save <world>``
    Static 3D scene read straight from Anvil region files. No timeline.

``--source mod <jsonl>``
    The "Rerun-ready" JSONL the mod recorder emits. Also reads the recorder's
    own six record classes and maps them onto the same entity paths.

Entity paths (stable contract; see docs/rerun.md#entity-paths)
--------------------------------------------------------------
``world/blocks/<category>``  downsampled block point cloud, one point per cell
``bot/position``             pose (translation + yaw) of the Bot
``bot/position/marker``      the visible dot at the Bot's feet
``bot/position/heading``     unit arrow showing where the Bot faces
``bot/trail``                the whole walked path as one polyline
``events/<kind>``            3D markers: ore, mine, stuck, blocked, death
``plots/{y,speed,health,food,budget,graph_nodes}``
``text/{action,graph,events,inventory}``
``camera/video``             video frame on the same clock

Usage
-----
    python3 tools/record_to_rerun.py --source round 107 --out runtime-state/rerun/round107.rrd
    python3 tools/record_to_rerun.py --source round 107 --spawn --every 2
    python3 tools/record_to_rerun.py --source tasks "run/saves/New World (81)/data/mineastr/agent/tasks.json" \\
        --video run/publish/run72-iron-pickaxe-with-plan.mp4 --out runtime-state/rerun/round072.rrd
    python3 tools/record_to_rerun.py --source save "Bench forest-v0 forest" --radius 24 --out scene.rrd
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

MOD_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = MOD_ROOT.parent / 'auto-survival-plugin'

# Block categories drive both the point-cloud colour and the entity sub-path.
# Order matters: the first match wins, so ores precede the stone families that
# would otherwise swallow `deepslate_iron_ore` under `stone`.
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ('ore_iron', ('iron_ore', 'raw_iron_block')),
    ('ore_coal', ('coal_ore',)),
    ('ore_copper', ('copper_ore',)),
    ('ore_other', ('gold_ore', 'redstone_ore', 'lapis_ore', 'diamond_ore', 'emerald_ore')),
    ('water', ('water', 'bubble_column', 'kelp', 'seagrass')),
    ('lava', ('lava', 'magma_block')),
    ('built', ('crafting_table', 'furnace', 'chest', 'torch', 'planks', 'bricks', 'glass')),
    ('wood', ('log', 'wood', 'leaves', 'sapling', 'bamboo')),
    ('plant', ('grass_block', 'short_grass', 'tall_grass', 'fern', 'flower', 'dandelion',
               'poppy', 'bush', 'vine', 'moss', 'azalea', 'snow')),
    ('sand', ('sand', 'gravel', 'clay')),
    ('stone', ('stone', 'deepslate', 'andesite', 'diorite', 'granite',
               'tuff', 'calcite', 'basalt', 'blackstone', 'obsidian')),
    ('soil', ('dirt', 'mud', 'podzol', 'mycelium', 'farmland', 'rooted_dirt')),
]

CATEGORY_COLORS: dict[str, tuple[int, int, int]] = {
    'ore_iron': (255, 170, 60),
    'ore_coal': (70, 70, 70),
    'ore_copper': (230, 130, 90),
    'ore_other': (200, 90, 220),
    'water': (60, 120, 230),
    'lava': (240, 80, 30),
    'wood': (110, 80, 40),
    'plant': (80, 190, 90),
    'sand': (225, 210, 150),
    'stone': (140, 140, 145),
    'soil': (120, 90, 60),
    'built': (200, 200, 120),
    'unknown': (90, 90, 90),
}

EVENT_COLORS: dict[str, tuple[int, int, int]] = {
    'ore': (255, 140, 0),
    'mine': (255, 220, 0),
    'death': (240, 40, 40),
    'stuck': (250, 120, 0),
    'blocked': (220, 60, 120),
    'milestone': (80, 220, 255),
    'task': (150, 150, 255),
    'event': (200, 200, 200),
}

# Archetypes the writer needs. Missing any of these means the installed SDK is
# from a different API generation and the exporter must refuse rather than
# silently emit a broken recording.
REQUIRED_ARCHETYPES = (
    'Scalars', 'Points3D', 'LineStrips3D', 'TextDocument', 'Image',
    'Transform3D', 'RotationAxisAngle', 'ViewCoordinates', 'TextLog', 'Boxes3D', 'SeriesLines',
)

HUMAN_ACTIONS = {
    'block_break': ('Dig', (255, 160, 70)),
    'block_place': ('Place', (110, 240, 110)),
    'craft': ('Craft', (220, 155, 255)),
    'smelt': ('Smelt', (255, 230, 100)),
    'record_marker': ('Note', (200, 200, 200)),
}
BLOCK_ACTIONS = {'block_break', 'block_place'}
AIR_BLOCKS = {'minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'}


class RerunUnavailable(RuntimeError):
    """The exporter cannot talk to a usable Rerun SDK."""


# --------------------------------------------------------------------------- #
# timeline model
# --------------------------------------------------------------------------- #

@dataclass
class Sample:
    """One frame. `t` is seconds since the round started, always >= 0."""
    t: float
    values: dict[str, float] = field(default_factory=dict)
    text: dict[str, str] = field(default_factory=dict)
    dimension: str | None = None


@dataclass
class Event:
    t: float
    kind: str
    label: str
    position: tuple[float, float, float] | None = None
    count: int | None = None
    player_position: tuple[float, float, float] | None = None
    dimension: str | None = None


@dataclass
class PointCloud:
    """A static scene: category -> list of (x, y, z) cell centres."""
    categories: dict[str, list[tuple[float, float, float]]] = field(default_factory=dict)

    def total(self) -> int:
        return sum(len(v) for v in self.categories.values())


@dataclass
class Recording:
    name: str
    samples: list[Sample] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    scene: PointCloud | None = None
    video: Path | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    sites: list[dict[str, Any]] = field(default_factory=list)
    samples_dropped: int = 0
    warnings: list[str] = field(default_factory=list)
    ground: dict[tuple[str | None, tuple[float, float, float]], str] = field(default_factory=dict)
    player_frames: list[tuple[float, Path]] = field(default_factory=list)

    def duration(self) -> float:
        return max(max((s.t for s in self.samples), default=0.0),
                   max((e.t for e in self.events), default=0.0),
                   self.player_frames[-1][0] if self.player_frames else 0.0)

    def trail(self) -> list[tuple[float, tuple[float, float, float]]]:
        return [(s.t, (s.values['x'], s.values['y'], s.values['z']))
                for s in self.samples if {'x', 'y', 'z'} <= set(s.values)]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _float(value: Any, default: float | None = None) -> float | None:
    try:
        if value is None or value == '':
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _vec3(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, dict):
        value = (value.get('x'), value.get('y'), value.get('z'))
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return None
    out = [_float(part) for part in value[:3]]
    if any(part is None for part in out):
        return None
    return (out[0], out[1], out[2])


def category_of(block_id: str | None) -> str:
    if not block_id:
        return 'unknown'
    name = block_id.split(':')[-1]
    for category, needles in CATEGORY_RULES:
        if any(needle in name for needle in needles):
            return category
    return 'unknown'


def decimate(items: list[Any], every: int, max_items: int | None = None) -> tuple[list[Any], int]:
    """Keep every Nth item, then cap the total. Returns (kept, dropped).

    The cap coarsens the stride uniformly instead of truncating the tail:
    truncating would silently hide the end of a round, which is exactly the
    part people scrub to.
    """
    every = max(1, int(every))
    kept = items[::every]
    dropped = len(items) - len(kept)
    if max_items is not None and max_items > 0 and len(kept) > max_items:
        step = math.ceil(len(kept) / max_items)
        kept = kept[::step]
        dropped = len(items) - len(kept)
    return kept, dropped


def _read_playerdata(world: Path) -> dict[str, Any]:
    """Final player state straight out of the save. Read-only."""
    out: dict[str, Any] = {}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import region_blocks as rb
    except Exception:  # noqa: BLE001 - the exporter still works without it
        return out
    for path in sorted((world / 'playerdata').glob('*.dat')):
        try:
            raw = path.read_bytes()
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
            root = rb.read_root(rb.Reader(raw))
        except Exception:  # noqa: BLE001 - one corrupt player must not abort
            continue
        position = _vec3(root.get('Pos'))
        if position is None:
            continue
        inventory = []
        for item in root.get('Inventory') or []:
            if isinstance(item, dict) and item.get('id'):
                inventory.append({'id': item['id'],
                                  'count': item.get('count', item.get('Count', 1))})
        out[path.stem] = {
            'position': position,
            'health': _float(root.get('Health')),
            'food': _float(root.get('foodLevel')),
            'inventory': inventory,
        }
    return out


def inventory_text(inventory: Any) -> str:
    items: dict[str, int] = {}
    if isinstance(inventory, dict):
        for key, value in inventory.items():
            number = _float(value)
            if number:
                items[str(key).split(':')[-1]] = int(number)
    elif isinstance(inventory, list):
        for item in inventory:
            if isinstance(item, dict) and item.get('id'):
                name = str(item['id']).split(':')[-1]
                items[name] = items.get(name, 0) + int(item.get('count', 1))
    if not items:
        return '(空)'
    return '  '.join(f'{name}×{count}'
                     for name, count in sorted(items.items(), key=lambda kv: -kv[1])[:10])


def _round_files(round_id: int) -> tuple[Path, Path | None]:
    rounds = PLUGIN_ROOT / 'runtime-state' / 'rounds'
    logs = PLUGIN_ROOT / 'runtime-state' / 'logs'
    route = next((p for p in (rounds / f'round-{round_id:03d}-route.jsonl',
                             rounds / f'round-{round_id}-route.jsonl') if p.exists()),
                 rounds / f'round-{round_id:03d}-route.jsonl')
    log = next((p for p in (logs / f'round-{round_id:03d}.log',
                            logs / f'round-{round_id}.log') if p.exists()), None)
    return route, log


def _published_video(round_id: int) -> Path | None:
    candidates = [MOD_ROOT / 'run' / 'publish' / f'run{round_id}-iron-pickaxe-with-plan.mp4']
    candidates += sorted((MOD_ROOT / 'run' / 'publish').glob(f'run{round_id}-*.mp4'))
    candidates += [PLUGIN_ROOT / 'runtime-state' / 'recordings' / f'round-{round_id:03d}-original.mp4']
    return next((p for p in candidates if p.exists()), None)


def video_duration(path: Path) -> float | None:
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', str(path)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        return _float(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def heading_from(dx: float, dz: float) -> float | None:
    """Yaw in Minecraft convention: facing = (-sin yaw, 0, cos yaw)."""
    if abs(dx) < 1e-6 and abs(dz) < 1e-6:
        return None
    return math.degrees(math.atan2(-dx, dz))


# --------------------------------------------------------------------------- #
# parser: round (route jsonl + driver log)
# --------------------------------------------------------------------------- #

_GRAPH_RE = re.compile(r"^GRAPH ([\d.]+) \('([^']*)', '([^']*)', \[(.*)\]\)\s*$")
_STATE_RE = re.compile(r"^STATE ([\d.]+) (\S+) (\S+) ?(.*)$")
_NODE_RE = re.compile(r"\('([^']*)', '([^']*)', (?:None|'([^']*)'), \[")
_INFO_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}) INFO (.+)$")


def parse_round_log(path: Path) -> tuple[list[Sample], list[Event], dict[str, Any]]:
    """Extract the task-graph timeline from a driver log.

    Only `GRAPH`/`STATE` lines carry a round-relative timestamp. The `INFO`
    lines only have wall-clock `HH:MM:SS`, so they contribute metadata and
    milestone events but never timeline samples - mixing the two clocks is
    what makes a viewer look "off by five minutes" when you scrub.
    """
    samples: list[Sample] = []
    events: list[Event] = []
    meta: dict[str, Any] = {}
    node_titles: dict[str, str] = {}
    last_reason = ''

    for raw in path.read_text(errors='replace').splitlines():
        line = raw.strip()
        graph = _GRAPH_RE.match(line)
        if graph:
            t = float(graph.group(1))
            state, reason, body = graph.group(2), graph.group(3), graph.group(4)
            nodes = _NODE_RE.findall(body)
            for node_id, _node_state, detail in nodes:
                if node_id and detail:
                    node_titles.setdefault(node_id, detail)
            active = [(n, s) for n, s, _ in nodes if s == 'active']
            if reason and reason != last_reason:
                last_reason = reason
                if state in ('blocked', 'failed'):
                    events.append(Event(t, 'blocked', reason[:120]))
            samples.append(Sample(
                t=t,
                values={'graph_nodes': len(nodes)},
                text={
                    'action': reason or state,
                    'graph': (f'{active[0][0]} [{active[0][1]}]' if active
                              else f'{len(nodes)} 个节点  ({state})'),
                    'graph_detail': ' · '.join(f'{n}={s}' for n, s, _ in nodes[:10]),
                },
            ))
            continue
        state_line = _STATE_RE.match(line)
        if state_line:
            t = float(state_line.group(1))
            node_id, node_state = state_line.group(2), state_line.group(3)
            detail = state_line.group(4).strip()
            if detail:
                node_titles.setdefault(node_id, detail)
            samples.append(Sample(t=t, text={'graph': f'{node_id} [{node_state}]'}))
            continue
        info = _INFO_RE.match(line)
        if info:
            message = info.group(4)
            if message.startswith('initial '):
                match = re.search(r'tick=(\d+).*?deaths=(\d+)', message)
                if match:
                    meta['initial_tick'] = int(match.group(1))
                    meta['initial_deaths'] = int(match.group(2))
                inv = re.search(r'inventory=(\{.*\})', message)
                if inv:
                    try:
                        meta['initial_inventory'] = json.loads(inv.group(1))
                    except json.JSONDecodeError:
                        pass
            if message.startswith('SUMMARY'):
                meta['summary'] = message
                match = re.search(r'duration=([\d.]+)s', message)
                if match:
                    meta['duration_s'] = float(match.group(1))
                verified = re.search(r'verified=(\w+)', message)
                if verified:
                    meta['verified'] = verified.group(1).lower() == 'true'
            if 'world=' in message and 'world_id' not in meta:
                match = re.search(r'world=(\S+)', message)
                if match:
                    meta['world_id'] = match.group(1)
        match = re.search(r'BLOCKED 运行在 ([\d.]+)s', line)
        if match:
            events.append(Event(float(match.group(1)), 'blocked', line[-160:]))
        if 'Agent 在游戏中死亡' in line:
            events.append(Event(_float(meta.get('duration_s'), 0.0) or 0.0, 'death', 'Bot 死亡'))
    meta['node_titles'] = node_titles
    return samples, events, meta


def parse_route_jsonl(path: Path) -> dict[str, Any]:
    """Read the 250 ms position trace and the route snapshots.

    Times are absolute epoch milliseconds; everything is rebased to the first
    position because that is when the round effectively started.
    """
    positions: list[tuple[float, tuple[float, float, float]]] = []
    routes: list[tuple[float, list[tuple[float, float, float]]]] = []
    for raw in path.read_text(errors='replace').splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        stamp = _float(row.get('time_ms'))
        if stamp is None:
            continue
        kind = row.get('type')
        if kind == 'position':
            point = _vec3(row.get('point') or row.get('position'))
            if point:
                positions.append((stamp, point))
        elif kind == 'route':
            points = [p for p in (_vec3(item) for item in row.get('points') or []) if p]
            if points:
                routes.append((stamp, points))
    positions.sort(key=lambda item: item[0])
    routes.sort(key=lambda item: item[0])
    start = positions[0][0] if positions else (routes[0][0] if routes else 0.0)
    return {
        'positions': [((ms - start) / 1000.0, point) for ms, point in positions],
        'routes': [((ms - start) / 1000.0, points) for ms, points in routes],
        'start_ms': start,
    }


def find_world_for_round(round_id: int, run_id: str | None = None) -> Path | None:
    """Locate the save a round ran in.

    Newer rounds either name the save directory `Round NNN` or write
    `ServerLevel[...]` into the log. Older rounds (round 72) only carry the
    run id inside their tasks.json, so that is the last resort.
    """
    saves = MOD_ROOT / 'run-main' / 'saves'
    exact = saves / f'Round {round_id:03d}'
    if exact.exists():
        return exact
    log = PLUGIN_ROOT / 'runtime-state' / 'logs' / f'round-{round_id:03d}.log'
    if log.exists():
        match = re.search(r'ServerLevel\[([^\]]+)\]', log.read_text(errors='replace'))
        if match and (saves / match.group(1)).exists():
            return saves / match.group(1)
    if run_id:
        for world in sorted(saves.glob('*')):
            task = world / 'data' / 'mineastr' / 'agent' / 'tasks.json'
            try:
                if task.exists() and run_id in task.read_text(errors='replace'):
                    return world
            except OSError:
                continue
    return None


def annotate_stalls(recording: Recording, positions, *, threshold_s: float = 8.0,
                    box: float = 1.0) -> None:
    """Mark runs of >= threshold_s inside a `box` block cube as "stuck".

    Cheap, no claims about the Agent's intent, and it matches what actually
    makes a round slow. Kept out of the parser so it can be tested directly.
    """
    if len(positions) < 2:
        return
    anchor, anchor_t = positions[0][1], positions[0][0]
    stuck_start = None
    for t, point in positions[1:]:
        if math.dist(point, anchor) <= box:
            if stuck_start is None:
                stuck_start = anchor_t
            continue
        if stuck_start is not None and t - stuck_start >= threshold_s:
            recording.events.append(
                Event(stuck_start, 'stuck', f'卡住 {t - stuck_start:.0f}s', anchor))
        stuck_start = None
        anchor, anchor_t = point, t
    end_t = positions[-1][0]
    if stuck_start is not None and end_t - stuck_start >= threshold_s:
        recording.events.append(
            Event(stuck_start, 'stuck', f'卡住 {end_t - stuck_start:.0f}s', anchor))


def _midpoint_values(recording: Recording, final_inventory: Any, initial_inventory: Any,
                     final_player: dict[str, Any] | None) -> None:
    """Fill the text panes that are not per-frame (inventory, health snapshot)."""
    initial = inventory_text(initial_inventory)
    final = inventory_text(final_inventory)
    duration = recording.duration()
    for sample in recording.samples:
        sample.text.setdefault('inventory', initial if sample.t < duration * 0.5 else final)
    # The round logs carry no health/food series, only the save's final value.
    # Logging that single point is honest; inventing a flat line would not be.
    if final_player:
        health, food = final_player.get('health'), final_player.get('food')
        if health is not None and recording.samples:
            recording.samples[-1].values.setdefault('health', float(health))
        if food is not None and recording.samples:
            recording.samples[-1].values.setdefault('food', float(food))
        if health is not None or food is not None:
            recording.warnings.append(
                '血量/饥饿：本轮日志没有逐帧记录，只画出存档里的最终值（一个点）。'
                '要拿到完整曲线需接上 mod 记录器 / record_rerun。')
    recording.meta['inventory_initial_text'] = initial
    recording.meta['inventory_final_text'] = final


def build_round(round_id: int, *, every: int = 1, max_frames: int | None = None,
                radius: float = 16.0, want_scene: bool = True,
                want_video: bool = True) -> Recording:
    route_path, log_path = _round_files(round_id)
    if not route_path.exists() and log_path is None:
        raise FileNotFoundError(
            f'round {round_id} 没有 route jsonl，也没有 round-{round_id:03d}.log。'
            f'现有轮次见 {PLUGIN_ROOT / "runtime-state" / "rounds"}；'
            '如果这一轮只剩 tasks.json，请用 `--source tasks`。')

    recording = Recording(name=f'round-{round_id:03d}', meta={'round': round_id})
    positions: list[tuple[float, tuple[float, float, float]]] = []
    if route_path.exists():
        trace = parse_route_jsonl(route_path)
        positions = trace['positions']
        recording.meta['start_ms'] = trace['start_ms']
        recording.meta['route'] = str(route_path)
        for t, points in trace['routes']:
            recording.events.append(Event(t, 'milestone', f'路线 {len(points)} 点', points[-1]))
    else:
        recording.warnings.append(f'本轮没有 250ms 位置轨迹（{route_path} 不存在），3D 里不会有足迹。')

    log_samples: list[Sample] = []
    log_events: list[Event] = []
    log_meta: dict[str, Any] = {}
    if log_path is not None:
        log_samples, log_events, log_meta = parse_round_log(log_path)
        recording.meta['log'] = str(log_path)
    recording.meta['node_titles'] = log_meta.pop('node_titles', {})
    recording.meta.update(log_meta)
    recording.events.extend(log_events)

    merged: list[Sample] = []
    if positions:
        kept, dropped = decimate(positions, every, max_frames)
        recording.samples_dropped += dropped
        prev, prev_t = None, 0.0
        for t, point in kept:
            speed = 0.0
            if prev is not None and t > prev_t:
                speed = math.dist(prev, point) / (t - prev_t)
            merged.append(Sample(t=t, values={
                'x': point[0], 'y': point[1], 'z': point[2], 'speed': speed}))
            prev, prev_t = point, t
        annotate_stalls(recording, kept)
    else:
        kept, dropped = decimate(log_samples, every, max_frames)
        recording.samples_dropped += dropped
        merged = [Sample(t=s.t, values=dict(s.values), text=dict(s.text)) for s in kept]

    _merge_text_series(merged, sorted(log_samples, key=lambda s: s.t))
    recording.samples = merged

    world = find_world_for_round(round_id, recording.meta.get('world_id'))
    players = _read_playerdata(world) if world else {}
    final_player = None
    if players:
        final_player = max(players.values(),
                           key=lambda p: sum(i['count'] for i in p['inventory']))
        recording.meta['world'] = str(world)
    _midpoint_values(recording, (final_player or {}).get('inventory', []),
                     recording.meta.get('initial_inventory') or {}, final_player)

    if want_scene:
        anchor = positions[0][1] if positions else (final_player or {}).get('position')
        if world is not None:
            recording.scene = read_scene(world, anchor=anchor, radius=radius)
        else:
            recording.warnings.append('没找到这一轮的存档，跳过 3D 方块点云。')
    if want_video:
        video = _published_video(round_id)
        if video is not None:
            recording.video = video
            recording.meta['video_duration_s'] = video_duration(video)
        else:
            recording.warnings.append('这一轮没有发布录像，跳过画中画。')
    return recording


def _merge_text_series(merged: list[Sample], text_samples: list[Sample]) -> None:
    """Carry each text pane forward onto the position samples.

    Text arrives on the GRAPH cadence (roughly 2 Hz) while positions arrive at
    4 Hz. Replaying text on its own stream is fine, but then a pane can be
    empty for half a second while you scrub; carrying it forward keeps every
    frame readable.
    """
    if not merged or not text_samples:
        return
    cursor = 0
    current: dict[str, str] = {}
    for sample in merged:
        while cursor < len(text_samples) and text_samples[cursor].t <= sample.t:
            current.update(text_samples[cursor].text)
            cursor += 1
        merged_text = dict(current)
        merged_text.update(sample.text)
        sample.text = merged_text


# --------------------------------------------------------------------------- #
# parser: tasks.json (round 72)
# --------------------------------------------------------------------------- #

def _parse_client_time(stamp: str) -> float | None:
    """`[0112月2026 02:24:46.719]` -> epoch seconds (local wall clock)."""
    import datetime
    match = re.match(r'\[(\d{2})(\d{2})月(\d{4}) (\d{2}):(\d{2}):(\d{2})\.(\d{3})\]', stamp)
    if not match:
        return None
    day, month, year, hh, mm, ss, ms = match.groups()
    try:
        moment = datetime.datetime(int(year), int(month), int(day),
                                   int(hh), int(mm), int(ss), int(ms) * 1000)
    except ValueError:
        return None
    return moment.timestamp()


def build_tasks(tasks_path: Path, *, video: Path | None = None, label: str | None = None,
                every: int = 1, max_frames: int | None = None, radius: float = 16.0,
                want_scene: bool = True) -> Recording:
    """Reconstruct a round from its per-dispatch records.

    This is the round-72 path: its 250 ms trace was never persisted, but every
    dispatched task carries `started_at_ms`/`finished_at_ms`, which is enough
    for a real timeline and a real 3D scene from the save.
    """
    data = json.loads(tasks_path.read_text(errors='replace'))
    tasks = [t for t in data.get('recent_tasks') or [] if t.get('started_at_ms')]
    if not tasks:
        raise ValueError(f'{tasks_path} 里没有带 started_at_ms 的任务记录。')
    tasks.sort(key=lambda t: t['started_at_ms'])
    tasks, dropped = decimate(tasks, every, max_frames)

    start_ms = tasks[0]['started_at_ms']
    recording = Recording(name=label or tasks_path.parent.parent.parent.name,
                          meta={'source': str(tasks_path)})
    recording.samples_dropped = dropped

    world = tasks_path.parents[3]
    players = _read_playerdata(world)
    final_player = None
    if players:
        final_player = max(players.values(),
                           key=lambda p: sum(i['count'] for i in p['inventory']))
        recording.meta['world'] = str(world)

    # One sample per task boundary: the timeline is the dispatch log, which is
    # the finest clock this round still has.
    for task in tasks:
        t0 = (task['started_at_ms'] - start_ms) / 1000.0
        t1 = ((task.get('finished_at_ms') or task['started_at_ms']) - start_ms) / 1000.0
        kind = str(task.get('task_type') or 'task')
        state = str(task.get('state') or '?')
        message = str(task.get('message') or '')
        recording.samples.append(Sample(
            t=t0,
            text={
                'action': f'{kind}  →  {state}' + (f'  ({message[:60]})' if message else ''),
                'graph': f'{task.get("run_id", "?")} / {kind} [{state}]',
            },
        ))
        recording.samples.append(Sample(t=max(t0, t1), text={
            'action': f'{kind}  {"完成" if state == "completed" else state}'
                      + (f'  ({message[:60]})' if message else ''),
        }))
        if kind in ('mine_descent', 'dig_block', 'soil_staircase'):
            recording.events.append(Event(t0, 'mine', f'{kind} 开始'))
        if kind == 'cave_enter':
            recording.events.append(Event(t0, 'mine', '寻找洞口'))
        if state in ('failed', 'blocked'):
            recording.events.append(Event(t0, 'blocked', f'{kind}: {message[:60]}'))

    recording.samples.sort(key=lambda s: s.t)
    # De-duplicate identical consecutive timestamps so the viewer steps cleanly.
    deduped: list[Sample] = []
    for sample in recording.samples:
        if deduped and abs(deduped[-1].t - sample.t) < 1e-6:
            deduped[-1].text.update(sample.text)
        else:
            deduped.append(sample)
    recording.samples = deduped

    _midpoint_values(recording, (final_player or {}).get('inventory', []), {}, final_player)
    if final_player:
        # A single anchor is all this round offers for a position: the last
        # known player position in the save. The trail is absent, not invented.
        last_t = recording.duration()
        recording.samples.append(Sample(t=last_t, values={
            'x': final_player['position'][0], 'y': final_player['position'][1],
            'z': final_player['position'][2], 'speed': 0.0,
        }, text={'inventory': recording.meta['inventory_final_text']}))
        recording.warnings.append(
            '这一轮只剩派发级时间线：3D 里是一个静态场景加最后已知位置，没有足迹。'
            ' 逐帧位置轨迹在 round 072 没有被持久化（rounds/ 从 077 开始才有）。')

    if want_scene:
        anchor = (final_player or {}).get('position')
        recording.scene = read_scene(world, anchor=anchor, radius=radius)
    if video is not None and video.exists():
        recording.video = video
        recording.meta['video_duration_s'] = video_duration(video)
    return recording


# --------------------------------------------------------------------------- #
# parser: static save scene
# --------------------------------------------------------------------------- #

def read_scene(world: Path, *, anchor: tuple[float, float, float] | None = None,
               radius: float = 16.0, step: int = 1) -> PointCloud:
    """Downsample a save to one point per block cell inside `radius`.

    Only region files overlapping the box are opened, and only the palette
    entries that box actually touches are unpacked. Reading a whole region into
    Python dicts costs tens of megabytes per chunk and is the difference
    between a 2-second export and a 2-minute one.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import region_blocks as rb

    if anchor is None:
        anchor = (0.0, 64.0, 0.0)
        players = _read_playerdata(world)
        if players:
            anchor = max(players.values(),
                         key=lambda p: sum(i['count'] for i in p['inventory']))['position']
    ax, ay, az = anchor
    span = int(math.ceil(radius))
    x0, x1 = int(ax) - span, int(ax) + span
    z0, z1 = int(az) - span, int(az) + span
    # Vertical window around the anchor instead of the full -64..320 build
    # height: a surface round never needs the deep sections.
    y0, y1 = int(ay) - span, int(ay) + span

    cloud = PointCloud()
    chunks: dict[tuple[int, int], dict | None] = {}
    region_dir = world / 'region'
    for cx in range(x0 >> 4, (x1 >> 4) + 1):
        for cz in range(z0 >> 4, (z1 >> 4) + 1):
            region_path = region_dir / f'r.{cx >> 5}.{cz >> 5}.mca'
            if not region_path.exists():
                continue
            key = (cx, cz)
            if key not in chunks:
                try:
                    payload = rb.chunk_payload(str(region_path), cx, cz)
                    chunks[key] = rb.read_root(rb.Reader(payload)) if payload else None
                except Exception:  # noqa: BLE001 - one bad chunk must not abort
                    chunks[key] = None
            chunk = chunks[key]
            if chunk is None:
                continue
            for section_y, palette, data in rb.section_blocks(chunk):
                section_y = int(section_y)
                if section_y * 16 + 15 < y0 or section_y * 16 > y1:
                    continue
                names = [entry.get('Name', 'minecraft:air') if isinstance(entry, dict) else str(entry)
                         for entry in palette]
                if not names:
                    continue
                if not data:
                    values: Iterable[int] = [0] * 4096
                else:
                    values = rb.unpack(data, rb.bits_for(len(palette)), 4096)
                base_x, base_y, base_z = cx * 16, section_y * 16, cz * 16
                for index, palette_index in enumerate(values):
                    if palette_index >= len(names):
                        continue
                    name = names[palette_index]
                    if name.endswith('air'):
                        continue
                    lx, ly, lz = index & 15, index >> 8, (index >> 4) & 15
                    wx, wy, wz = base_x + lx, base_y + ly, base_z + lz
                    if not (x0 <= wx <= x1 and y0 <= wy <= y1 and z0 <= wz <= z1):
                        continue
                    if step > 1 and (wx % step or wy % step or wz % step):
                        continue
                    cloud.categories.setdefault(category_of(name), []).append(
                        (wx + 0.5, wy + 0.5, wz + 0.5))
    return cloud


# --------------------------------------------------------------------------- #
# parser: mod JSONL ("Rerun-ready")
# --------------------------------------------------------------------------- #

def parse_mod_jsonl(path: Path, *, every: int = 1, max_frames: int | None = None,
                    capture_start_ms: float | None = None, capture_duration: float | None = None,
                    want_player_video: bool = True) -> Recording:
    """Read the mod recorder's Rerun-ready stream.

    Canonical rows (what the Java recorder writes, one object per line)::

        {"t": 12.5, "entity": "plots/health", "kind": "scalar", "payload": 19.0}
        {"t": 12.5, "entity": "text/action",   "kind": "text",   "payload": "dig_block"}
        {"t": 12.5, "entity": "events/mine",   "kind": "point",  "payload": [1,2,3]}
        {"kind": "video", "payload": "/abs/path.mp4"}          # header line

    The recorder's own six classes (`position`/`inventory`/`input`/`world`/
    `interaction`/`agent`) are also accepted and mapped here, so the Java side
    never has to duplicate this table.
    """
    paths = sorted(p for p in path.glob('*.jsonl') if p.stem.isdecimal()) if path.is_dir() else [path]
    if not paths:
        raise ValueError(f'录制目录没有 JSONL 分片：{path}')
    rows: list[dict[str, Any]] = []
    invalid = 0
    for segment in paths:
        with segment.open(encoding='utf-8', errors='replace') as stream:
            for raw in stream:
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    invalid += 1
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    # Establish time zero before decimation so image sync does not depend on sampling.
    start = (capture_start_ms if capture_start_ms is not None
             else min((t for row in rows if (t := _row_time(row)) is not None), default=0.0))
    recording = Recording(name=path.stem, meta={'source': str(path), 'mod_recording': True})
    if want_player_video and capture_start_ms is None and path.is_dir() and start > 1e6:
        stop = max((_float(row.get('t_ms'), start) for row in rows
                    if row.get('kind') == 'session_stop'), default=None)
        for frame in sorted((path / 'player-video').glob('*.jpg')):
            if not frame.stem.isascii() or not frame.stem.isdecimal() or len(frame.stem) != 13:
                continue
            stamp = int(frame.stem)
            if stamp >= start and (stop is None or stamp <= stop):
                recording.player_frames.append(((stamp - start) / 1000.0, frame))
    rows, dropped = decimate(rows, every, max_frames)
    if invalid:
        recording.warnings.append(f'跳过 {invalid} 行无法解析的 JSONL。')
    recording.samples_dropped = dropped
    stamped = [(row, _float(row.get('t_ms')) if capture_start_ms is not None else _row_time(row))
               for row in rows]

    pending: dict[float, Sample] = {}
    for row, stamp in stamped:
        if stamp is None:
            continue
        if capture_start_ms is not None:
            t = (stamp - capture_start_ms) / 1000.0
            if t < 0 or (capture_duration is not None and t > capture_duration):
                continue
        else:
            t = (stamp - start) / 1000.0 if abs(stamp) > 1e6 else float(stamp)
        entity = str(row.get('entity') or '')
        kind = str(row.get('kind') or row.get('type') or '')
        payload = row.get('payload', row.get('value'))
        if kind == 'video' or entity == 'camera/video':
            value = payload if isinstance(payload, str) else row.get('path')
            if isinstance(value, str) and Path(value).exists():
                recording.video = Path(value)
            continue
        if 't_ms' in row and row.get('v') == 1 and 'session' in row:
            key = round(max(0.0, t if capture_start_ms is not None else (stamp - start) / 1000.0), 4)
            dimension = row.get('dimension')
            if kind in ('record_overflow', 'segment_pruned'):
                recording.warnings.append(f'{kind} at {key:.3f}s: recording has gaps.')
            elif kind in ('player_state', 'input_movement', 'inventory_snapshot'):
                sample = pending.setdefault(key, Sample(t=key))
                point = _vec3(row.get('pos'))
                # Inventory checkpoints can be ordered between poses, but are not
                # another source of movement samples.
                if point is not None and kind != 'inventory_snapshot':
                    sample.values.update(zip(('x', 'y', 'z'), point))
                    sample.dimension = dimension
                if kind == 'player_state' and row.get('on_ground') is True:
                    cell = _vec3(row.get('block_pos'))
                    block = row.get('feet_block')
                    if cell and isinstance(block, str) and block not in AIR_BLOCKS:
                        x, y, z = cell
                        recording.ground.setdefault((dimension, (x, y - 1, z)), block)
                for field in ('yaw', 'health', 'food'):
                    value = _float(row.get(field))
                    if value is not None:
                        sample.values[field] = value
                if kind == 'input_movement':
                    keys = ('forward', 'strafe', 'jumping', 'sneak_key', 'sprint_key', 'attack', 'use', 'hotbar', 'yaw', 'pitch')
                    sample.text['input'] = json.dumps({field: row[field] for field in keys if field in row})
                elif kind == 'inventory_snapshot':
                    items = [item for field in ('slots', 'armor', 'off_hand') for item in row.get(field, [])]
                    sample.text['inventory'] = inventory_text(items)
            elif kind in ('block_break', 'block_place', 'craft', 'smelt', 'record_marker', 'input_interaction'):
                label = (row.get('item') or row.get('label') or row.get('action')
                         or row.get('previous' if kind == 'block_break' else 'current'))
                point = _vec3(row.get('pos'))
                count = row.get('count')
                actor = _vec3(row.get('player_pos')) if kind in BLOCK_ACTIONS else point
                recording.events.append(Event(key, kind, str(label or kind), point,
                                              count if type(count) is int else None, actor, dimension))
            continue
        if not entity:
            entity, kind, payload = _map_mod_record(row, kind, payload)
            if entity is None:
                continue
        key = round(t, 4)
        sample = pending.get(key)
        if sample is None:
            sample = pending[key] = Sample(t=max(0.0, t))
        if entity.startswith('plots/'):
            value = _scalar(payload)
            if value is not None:
                sample.values[entity.split('/', 1)[1]] = value
        elif entity.startswith('bot/'):
            point = _vec3(payload)
            if point:
                sample.values.update({'x': point[0], 'y': point[1], 'z': point[2]})
        elif entity.startswith('text/'):
            sample.text[entity.split('/', 1)[1]] = str(payload)
        elif entity.startswith('events/'):
            point = _vec3(payload) if isinstance(payload, (list, tuple, dict)) else None
            recording.events.append(
                Event(max(0.0, t), entity.split('/', 1)[1], str(row.get('label') or kind), point))

    recording.samples = sorted(pending.values(), key=lambda s: s.t)
    _fill_speed(recording)
    if recording.video is not None:
        recording.meta['video_duration_s'] = video_duration(recording.video)
    return recording


def _trail_sections(recording: Recording) -> list[list[tuple[float, tuple[float, float, float]]]]:
    lookup = {sample.t: sample.dimension for sample in recording.samples}
    sections = []
    for t, point in recording.trail():
        if not sections or (t - sections[-1][-1][0] > 2.5
                            or lookup[t] != lookup[sections[-1][-1][0]]):
            sections.append([])
        sections[-1].append((t, point))
    return sections


def _fill_speed(recording: Recording) -> None:
    lookup = {sample.t: sample for sample in recording.samples}
    for section in _trail_sections(recording):
        anchor = 0
        for i, (t, point) in enumerate(section):
            # Client and server positions may land only milliseconds apart.
            # Measure over roughly 200 ms rather than dividing by that jitter.
            while anchor + 1 < i and section[anchor + 1][0] <= t - 0.2:
                anchor += 1
            dt = t - section[anchor][0]
            if dt >= 0.1:
                lookup[t].values.setdefault('speed', math.dist(section[anchor][1], point) / dt)
            elif i == 0:
                lookup[t].values.setdefault('speed', 0.0)


def _row_time(row: dict[str, Any]) -> float | None:
    for key in ('t_ms', 't', 'time_ms', 'timestamp_ms', 'ts'):
        value = _float(row.get(key))
        if value is not None:
            return value
    return None


def _scalar(value: Any) -> float | None:
    if isinstance(value, dict):
        for key in ('value', 'amount', 'count', 'y'):
            if key in value:
                return _float(value[key])
        return None
    return _float(value)


def _map_mod_record(row: dict[str, Any], kind: str, payload: Any) -> tuple[str | None, str, Any]:
    """Map the recorder's six record classes onto entity paths."""
    if kind in ('position', 'pose') or 'position' in row:
        point = _vec3(row.get('position') or row.get('point') or payload)
        return (('bot/position', 'point', list(point)) if point else (None, kind, payload))
    if kind == 'inventory':
        return 'text/inventory', 'text', inventory_text(row.get('inventory', payload))
    if kind in ('agent', 'status', 'decision'):
        text = row.get('action') or row.get('decision') or row.get('reason') or payload
        return 'text/action', 'text', json.dumps(text, ensure_ascii=False) if isinstance(text, (dict, list)) else str(text)
    if kind in ('interaction', 'world', 'input', 'event'):
        point = _vec3(row.get('position') or payload)
        label = row.get('event') or row.get('action') or kind
        return f'events/{kind}', 'point', {'position': point, 'label': label}
    return None, kind, payload


# --------------------------------------------------------------------------- #
# Rerun writer (version-probing adapter)
# --------------------------------------------------------------------------- #

def load_rerun():
    """Import Rerun, refusing versions whose API this exporter cannot target."""
    try:
        import rerun as rr
    except ImportError as exc:
        raise RerunUnavailable(
            '没有安装 rerun-sdk。安装：`pip install --user rerun-sdk`（约 180 MB，'
            '还需要 pyarrow>=18）。若只想验证解析，加 `--dry-run`。') from exc
    version = getattr(rr, '__version__', 'unknown')
    if not hasattr(rr, 'init') or not hasattr(rr, 'log') or not hasattr(rr, 'save'):
        raise RerunUnavailable(f'rerun {version} 缺少 init/log/save，不是受支持的 API。')
    if not hasattr(rr, 'set_time'):
        raise RerunUnavailable(
            f'rerun {version} 没有 rr.set_time（0.19 之前的老 API）。'
            ' 本脚本只维护 0.19+ 的写法，请升级 SDK。')
    missing = [name for name in REQUIRED_ARCHETYPES if not hasattr(rr, name)]
    if missing:
        raise RerunUnavailable(
            f'rerun {version} 缺少 {missing}。这个版本的数据原语与脚本预期不同；'
            ' 请把版本号回报后再适配，脚本不会静默写出坏文件。')
    return rr, version


def playback_views(timeline: str):
    import rerun.blueprint as bp

    scene = ['+ /bot/position/**', '+ /world/**']
    history = bp.VisibleTimeRanges(
        timeline=timeline, start=bp.TimeRangeBoundary.cursor_relative(seconds=-10),
        end=bp.TimeRangeBoundary.cursor_relative(),
    )
    return (
        bp.Horizontal(
            bp.Tabs(
                bp.Spatial3DView(name='3D - Full trail', contents=[*scene, '+ /bot/trail']),
                bp.Spatial3DView(name='3D - Last 10 seconds', contents=[*scene, '+ /bot/recent_trail'],
                                 overrides={'/bot/recent_trail': history}),
                active_tab=0,
            ),
            bp.Vertical(
                bp.TimeSeriesView(name='Speed (blocks/s)', contents=['+ /plots/speed'],
                                  axis_x=bp.TimeAxis(link='LinkToGlobal')),
                bp.TimeSeriesView(name='Height (Y)', contents=['+ /plots/y'],
                                  axis_x=bp.TimeAxis(link='LinkToGlobal')),
            ),
            column_shares=[2, 1],
        ),
        bp.TextLogView(name='Actions - click a timestamp', origin='/timeline',
                       contents=['+ /timeline/actions'],
                       columns=bp.TextLogColumns(timeline_columns=[timeline], text_log_columns=['body'])),
    )


def playback_blueprint(timeline: str, *, player_video: bool = False):
    import rerun.blueprint as bp

    views = playback_views(timeline)
    if player_video:
        views = (bp.Spatial2DView(name='Player video', origin='/camera/video'), *views)
    return bp.Blueprint(
        bp.Vertical(*views, row_shares=[3, 2.4, 1] if player_video else [2.4, 1]),
        bp.BlueprintPanel(state='hidden'), bp.SelectionPanel(state='hidden'),
        bp.TimePanel(state='expanded', timeline=timeline), auto_layout=False, auto_views=False,
    )


class RerunWriter:
    """All Rerun calls live here so the render loop has no version branches."""

    def __init__(self, rr, name: str, timeline: str = 'round_time', *, mod_playback: bool = False):
        self.rr = rr
        self.name = name
        self.timeline = timeline
        self.mod_playback = mod_playback
        self.frames = 0
        self.images = 0

    def start(self, *, out: Path | None = None, spawn: bool = False, player_video: bool = False):
        self.rr.init(self.name)
        blueprint = playback_blueprint(self.timeline, player_video=player_video) if self.mod_playback else None
        if spawn:
            self.rr.spawn(default_blueprint=blueprint)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            self.rr.save(str(out), default_blueprint=blueprint)
        self.initialize_scene()

    def initialize_scene(self):
        # Minecraft positions are already (X, Y, Z); tell the viewer that
        # height is +Y so its ground grid lies on XZ without remapping data.
        self.rr.log('/', self.rr.ViewCoordinates.RIGHT_HAND_Y_UP, static=True)
        if self.mod_playback:
            self.rr.log('/plots/speed', self.rr.SeriesLines(names='Speed (blocks/s)', colors=(255, 181, 90)), static=True)
            self.rr.log('/plots/y', self.rr.SeriesLines(names='Height (Y)', colors=(100, 210, 255)), static=True)

    def set_time(self, t: float):
        elapsed = float(max(0.0, t))
        if self.mod_playback:
            self.rr.set_time(self.timeline, duration=elapsed)
        else:
            self.rr.set_time(self.timeline, timestamp=elapsed)

    def scalar(self, entity: str, value: float):
        self.rr.log(entity, self.rr.Scalars(float(value)))

    def text(self, entity: str, value: str):
        self.rr.log(entity, self.rr.TextDocument(str(value)))

    def points(self, entity: str, points: list[tuple[float, float, float]],
               color: tuple[int, int, int] | None = None, radius: float | None = None,
               static: bool = False):
        if not points:
            return
        self.rr.log(entity, self.rr.Points3D(points, colors=color, radii=radius), static=static)

    def strip(self, entity: str, points: list[tuple[float, float, float]],
              color: tuple[int, int, int] | None = None, static: bool = False):
        if len(points) < 2:
            return
        rr = self.rr
        self.rr.log(entity, rr.LineStrips3D([points], colors=[color] if color else None),
                    static=static)

    def pose(self, entity: str, position: tuple[float, float, float], yaw: float | None):
        rr = self.rr
        rotation = None
        if yaw is not None:
            # Minecraft yaw -> Y-axis rotation that maps local -Z onto the
            # facing vector (-sin yaw, 0, cos yaw).
            rotation = rr.RotationAxisAngle([0.0, 1.0, 0.0], math.radians(180.0 - yaw))
        self.rr.log(entity, rr.Transform3D(translation=list(position), rotation=rotation))

    def image(self, entity: str, path: Path):
        self.rr.log(entity, self.rr.Image(str(path)))
        self.images += 1

    # -- structural helpers ---------------------------------------------- #
    def emit_scene(self, cloud: PointCloud):
        for category, cells in cloud.categories.items():
            self.points(f'world/blocks/{category}', cells,
                        color=CATEGORY_COLORS.get(category, CATEGORY_COLORS['unknown']),
                        radius=0.35, static=True)

    def emit_ground(self, recording: Recording):
        affected = {(e.dimension, e.position) for e in recording.events if e.kind in BLOCK_ACTIONS}
        cells = [(cell, block) for key, block in recording.ground.items()
                 if key not in affected for cell in (key[1],)]
        if cells:
            self.rr.log('/world/sampled_ground', self.rr.Boxes3D(
                mins=[cell for cell, _ in cells], sizes=[0.98, 0.98, 0.98],
                colors=[CATEGORY_COLORS[category_of(block)] for _, block in cells],
                fill_mode='Solid',
            ), static=True)

    def emit_bot(self, position: tuple[float, float, float], yaw: float | None):
        self.pose('bot/position', position, yaw)
        self.points('bot/position/marker', [(0.0, 0.0, 0.0)], color=(0, 220, 255),
                    radius=0.25 if self.mod_playback else 0.85)
        self.strip('bot/position/heading', [(0.0, 0.1, 0.0), (0.0, 0.1, -1.8)],
                   color=(0, 220, 255))

    def emit_events(self, events: list[Event]):
        for event in events:
            self.set_time(event.t)
            if event.position is not None:
                self.points(f'events/{event.kind}', [event.position],
                            color=EVENT_COLORS.get(event.kind, EVENT_COLORS['event']),
                            radius=1.2)
            self.text(f'text/event_{event.kind}', f'{event.t:6.1f}s  {event.label}')

    def emit_playback_events(self, events: list[Event], samples: list[Sample], duration: float):
        rr = self.rr
        blocks = iter(e for e in events if e.kind in BLOCK_ACTIONS and e.position is not None)
        upcoming_block = next(blocks, None)
        poses = iter(s for s in samples if {'x', 'y', 'z'} <= s.values.keys())
        upcoming_pose = next(poses, None)
        last_pose = None
        for event in events:
            self.set_time(event.t)
            if event.kind == 'input_interaction':
                rr.log('/timeline/input', rr.TextLog(event.label))
                continue
            while upcoming_pose is not None and upcoming_pose.t <= event.t:
                last_pose = upcoming_pose
                upcoming_pose = next(poses, None)
            label, color = HUMAN_ACTIONS.get(event.kind, (event.kind, EVENT_COLORS['event']))
            message = f'{label}: {event.label}'
            if event.count is not None:
                message += f' x{event.count}'
            if event is upcoming_block:
                message += ' | block ' + ', '.join(f'{v:g}' for v in event.position)
                rr.log('/world/affected_block', rr.Boxes3D(mins=[event.position], sizes=[1, 1, 1],
                                                          colors=color, fill_mode='MajorWireframe'))
                upcoming_block = next(blocks, None)
            actor = event.player_position
            if actor is not None and (last_pose is None or last_pose.t < event.t):
                yaw = last_pose.values.get('yaw') if last_pose is not None else None
                self.emit_bot(actor, yaw)
            if actor is None and last_pose is not None and event.t - last_pose.t <= 2.5:
                actor = tuple(last_pose.values[k] for k in ('x', 'y', 'z'))
            if actor is not None:
                message += ' | player ' + ', '.join(f'{v:.2f}' for v in actor)
            rr.log('/timeline/actions', rr.TextLog(message, level=label))
            # Keep the block highlight briefly without replacing a later block action.
            if event.kind in BLOCK_ACTIONS and event.position is not None:
                end = event.t + 2.0
                if end <= duration and (upcoming_block is None or end < upcoming_block.t):
                    self.set_time(end)
                    rr.log('/world/affected_block', rr.Clear())

    def emit_player_frames(self, frames: list[tuple[float, Path]]) -> int:
        previous = None
        for time_s, path in frames:
            if previous is not None and time_s - previous > .35:
                self.set_time(previous + .25)
                self.rr.log('/camera/video', self.rr.Clear())
            self.set_time(time_s)
            self.rr.log('/camera/video', self.rr.EncodedImage(path=path, media_type='image/jpeg'), strict=True)
            previous = time_s
        return len(frames)

    def emit_video(self, video: Path, durations: float | None, tempdir: Path,
                   fps: float) -> int:
        """Pull one frame per 1/fps seconds with ffmpeg into a temp dir.

        Frames land on disk one at a time; a 300 s 854x480 clip is ~4.5 GB if
        you decode it into memory, which is what the naive version does.
        """
        ffmpeg = shutil.which('ffmpeg')
        if ffmpeg is None:
            return 0
        out_dir = tempdir / 'frames'
        out_dir.mkdir(parents=True, exist_ok=True)
        pattern = out_dir / 'f_%05d.jpg'
        try:
            subprocess.run([ffmpeg, '-y', '-loglevel', 'error', '-i', str(video),
                            '-vf', f'fps={fps}', '-q:v', '4', str(pattern)],
                           capture_output=True, timeout=900, check=False)
        except (OSError, subprocess.SubprocessError):
            return 0
        count = 0
        for path in sorted(out_dir.glob('f_*.jpg')):
            t = count / fps
            if durations is not None and t > durations + 1:
                break
            self.set_time(t)
            self.image('camera/video', path)
            count += 1
        return count

    def emit_trail(self, sections: list[list[tuple[float, tuple[float, float, float]]]]):
        # Log the full trail once; the recent view queries individual samples.
        strips = [[point for _, point in section] for section in sections if len(section) > 1]
        if strips:
            self.rr.log('/bot/trail', self.rr.LineStrips3D(strips, colors=(0, 190, 255)), static=True)

    def emit_frame(self, sample: Sample, events_so_far: list[str]):
        self.set_time(sample.t)
        values = sample.values
        if {'x', 'y', 'z'} <= set(values):
            yaw = sample.values.get('yaw')
            position = (values['x'], values['y'], values['z'])
            self.emit_bot(position, None if yaw is None else float(yaw))
            if self.mod_playback:
                self.points('/bot/recent_trail', [position], color=(0, 190, 255), radius=0.10)
        for key in ('y', 'speed', 'health', 'food', 'budget', 'graph_nodes'):
            if values.get(key) is not None:
                self.scalar(f'plots/{key}', float(values[key]))
        for key in ('action', 'graph', 'graph_detail', 'inventory', 'input'):
            if sample.text.get(key):
                self.text(f'text/{key}', sample.text[key])
        if events_so_far:
            self.text('text/events', '\n'.join(events_so_far[-5:]))
        self.frames += 1


def emit_recording_data(writer: RerunWriter, recording: Recording, *, duration: float | None = None):
    mod_playback = writer.mod_playback
    if recording.scene is not None:
        writer.emit_scene(recording.scene)
    if mod_playback:
        writer.emit_ground(recording)
    sections = _trail_sections(recording) if mod_playback else [recording.trail()]
    writer.emit_trail(sections)

    # Derive facing from nearby positions when the trace has no yaw.
    yaw_by_time: dict[float, float | None] = {}
    for section in sections:
        for index, (t, point) in enumerate(section):
            yaw = None
            for _, next_point in section[index + 1:index + 6]:
                yaw = heading_from(next_point[0] - point[0], next_point[2] - point[2])
                if yaw is not None:
                    break
            yaw_by_time[t] = yaw

    # Events are ordered so the "last five" pane can be maintained in one pass.
    ordered_events = sorted(recording.events, key=lambda e: e.t)
    event_index = 0
    recent: list[str] = []
    for sample in recording.samples:
        while not mod_playback and event_index < len(ordered_events) and ordered_events[event_index].t <= sample.t:
            event = ordered_events[event_index]
            recent.append(f'{event.t:6.1f}s {event.kind}: {event.label}')
            event_index += 1
        yaw = yaw_by_time.get(sample.t)
        if (yaw is not None) and ('yaw' not in sample.values):
            sample.values['yaw'] = yaw
        writer.emit_frame(sample, recent)

    if mod_playback:
        writer.emit_playback_events(ordered_events, recording.samples,
                                    recording.duration() if duration is None else duration)
    else:
        writer.emit_events(ordered_events)


def write_recording(rr, recording: Recording, *, out: Path | None, spawn: bool,
                    timeline: str = 'round_time', video_fps: float = 1.0) -> dict[str, Any]:
    writer = RerunWriter(rr, recording.name, timeline, mod_playback=recording.meta.get('mod_recording', False))
    writer.start(out=out, spawn=spawn, player_video=bool(recording.player_frames))
    emit_recording_data(writer, recording)
    video_frames = writer.emit_player_frames(recording.player_frames)
    if not video_frames and recording.video is not None:
        with tempfile.TemporaryDirectory(prefix='mineastr-rr-') as tmp:
            video_frames = writer.emit_video(recording.video,
                                             recording.meta.get('video_duration_s'),
                                             Path(tmp), video_fps)
    return {
        'frames': writer.frames,
        'video_frames': video_frames,
        'timeline': timeline,
        'duration': recording.duration(),
    }


# --------------------------------------------------------------------------- #
# offline preview (no Rerun required)
# --------------------------------------------------------------------------- #

def render_preview(recording: Recording, out: Path, title: str | None = None,
                   notes: str | None = None) -> bool:
    """Top-down point cloud + curves via matplotlib, as offline evidence."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        return False

    has_trail = bool(recording.trail())
    fig, axes = plt.subplots(1, 2, figsize=(14, 6.4), squeeze=False)
    ax = axes[0][0]
    if recording.scene is not None:
        for category, cells in recording.scene.categories.items():
            color = [c / 255 for c in CATEGORY_COLORS.get(category, CATEGORY_COLORS['unknown'])]
            order = sorted(range(len(cells)), key=lambda i: cells[i][1])
            ax.scatter([cells[i][0] for i in order], [cells[i][2] for i in order],
                       s=2.5, c=[color], label=category, alpha=0.8, linewidths=0)
    trail = recording.trail()
    if trail:
        ax.plot([p[0] for _, p in trail], [p[2] for _, p in trail],
                color='#00bcd4', linewidth=1.3, label='trail')
        ax.scatter([trail[0][1][0]], [trail[0][1][2]], marker='o', s=70,
                   c='#00e5ff', edgecolors='black', zorder=5, label='start')
        ax.scatter([trail[-1][1][0]], [trail[-1][1][2]], marker='X', s=80,
                   c='#ff4081', edgecolors='black', zorder=5, label='end')
    for event in recording.events:
        if event.position:
            ax.scatter([event.position[0]], [event.position[2]], marker='*', s=95,
                       c=[c / 255 for c in EVENT_COLORS.get(event.kind, EVENT_COLORS['event'])],
                       zorder=6)
    ax.set_title(f'{title or recording.name} — 方块点云俯视')
    ax.set_xlabel('x'); ax.set_ylabel('z')
    ax.set_aspect('equal', adjustable='datalim')
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(fontsize=7, loc='best', framealpha=0.85)

    bx = axes[0][1]
    ys = [(s.t, s.values['y']) for s in recording.samples if 'y' in s.values]
    if ys:
        bx.plot([t for t, _ in ys], [v for _, v in ys], color='#7e57c2',
                linewidth=1.4, label='Y 坐标（越深越小）')
    health = [(s.t, s.values['health']) for s in recording.samples if 'health' in s.values]
    if health:
        bx.scatter([t for t, _ in health], [v for _, v in health], color='#e53935',
                   s=26, zorder=4, label='血量（仅存档快照）')
    if not ys and not health:
        bx.text(0.5, 0.5, '本轮没有逐帧 Y / 血量序列', ha='center', va='center',
                transform=bx.transAxes, fontsize=11)
    bx.set_title('关键标量随轮次时间')
    bx.set_xlabel('round time (s)'); bx.grid(alpha=0.3)
    if ys or health:
        bx.legend(fontsize=8, loc='best')
    if notes:
        fig.text(0.01, 0.01, notes, fontsize=7, color='#555555')
    if not has_trail and recording.scene is None:
        ax.text(0.5, 0.5, '没有场景数据', ha='center', va='center',
                transform=ax.transAxes, fontsize=11)
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return True


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='把一轮记录导出成可拖动时间轴的 Rerun .rrd。',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--source', choices=['round', 'tasks', 'save', 'mod'], default='round')
    parser.add_argument('target', nargs='?', help='轮次号 / tasks.json / 存档名 / JSONL 路径')
    parser.add_argument('--round', type=int, help='显式轮次号（等价于 --source round N）')
    parser.add_argument('--tasks', type=Path, help='tasks.json 路径（--source tasks 时用）')
    parser.add_argument('--video', type=Path, help='画中画录像路径')
    parser.add_argument('--out', type=Path, help='输出 .rrd')
    parser.add_argument('--spawn', action='store_true', help='写完后直接打开查看器')
    parser.add_argument('--every', type=int, default=1, help='每 N 个采样保留 1 个')
    parser.add_argument('--max-frames', type=int, default=None, help='最多保留帧数')
    parser.add_argument('--radius', type=float, default=16.0, help='3D 场景半径（方块）')
    parser.add_argument('--video-fps', type=float, default=1.0, help='抽帧频率')
    parser.add_argument('--no-scene', action='store_true', help='不读方块点云')
    parser.add_argument('--no-video', action='store_true', help='不抽录像帧')
    parser.add_argument('--timeline', default='round_time')
    parser.add_argument('--preview', type=Path, help='另存一张 matplotlib 预览图')
    parser.add_argument('--dry-run', action='store_true', help='只解析统计，不需要 rerun-sdk')
    parser.add_argument('--json', action='store_true', help='以 JSON 打印统计')
    return parser


def load_source(args: argparse.Namespace) -> Recording:
    if args.source == 'round':
        raw = args.round if args.round is not None else args.target
        if raw is None:
            raise SystemExit('--source round 需要轮次号，例如 `--source round 107`。')
        try:
            round_id = int(raw)
        except (TypeError, ValueError):
            raise SystemExit(f'轮次号必须是整数，收到 {raw!r}。')
        return build_round(round_id, every=args.every, max_frames=args.max_frames,
                           radius=args.radius, want_scene=not args.no_scene,
                           want_video=not args.no_video)
    if args.source == 'tasks':
        path = args.tasks or (Path(args.target) if args.target else None)
        if path is None:
            raise SystemExit('--source tasks 需要 tasks.json 路径。')
        path = path if path.is_absolute() else MOD_ROOT / path
        if not path.exists():
            raise SystemExit(f'tasks.json 不存在：{path}')
        return build_tasks(path, video=args.video, every=args.every,
                          max_frames=args.max_frames, radius=args.radius,
                          want_scene=not args.no_scene,
                          label=f'tasks/{path.parents[3].name}')
    if args.source == 'save':
        if not args.target:
            raise SystemExit('--source save 需要存档名，例如 `--source save "Bench forest-v0 forest"`。')
        world = Path(args.target)
        if not world.is_absolute():
            world = MOD_ROOT / 'run-main' / 'saves' / args.target
        if not world.exists():
            raise SystemExit(f'存档不存在：{world}')
        recording = Recording(name=world.name, meta={'world': str(world)})
        recording.scene = read_scene(world, radius=args.radius)
        players = _read_playerdata(world)
        if players:
            best = max(players.values(), key=lambda p: sum(i['count'] for i in p['inventory']))
            recording.samples.append(Sample(0.0, values={
                'x': best['position'][0], 'y': best['position'][1], 'z': best['position'][2],
                'speed': 0.0}, text={'action': '静态存档', 'graph': '-',
                                     'inventory': inventory_text(best['inventory'])}))
            recording.meta['inventory_final'] = best
        return recording
    path = Path(args.target) if args.target else None
    if path is None:
        raise SystemExit('--source mod 需要 JSONL 路径。')
    if not path.is_absolute() and not path.exists():
        path = MOD_ROOT / path
    if not path.exists():
        raise SystemExit(f'JSONL 不存在：{path}')
    return parse_mod_jsonl(path, every=args.every, max_frames=args.max_frames,
                           want_player_video=not args.no_video)


def summarize(recording: Recording) -> dict[str, Any]:
    return {
        'name': recording.name,
        'samples': len(recording.samples),
        'events': len(recording.events),
        'duration_s': round(recording.duration(), 2),
        'dropped': recording.samples_dropped,
        'block_points': recording.scene.total() if recording.scene else 0,
        'categories': sorted(recording.scene.categories) if recording.scene else [],
        'video': str(recording.video) if recording.video else None,
        'player_video_frames': len(recording.player_frames),
        'warnings': recording.warnings,
        'meta': {k: v for k, v in recording.meta.items()
                 if k not in ('node_titles',) and not isinstance(v, Path)},
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        recording = load_source(args)
    except (FileNotFoundError, ValueError) as exc:
        print(f'错误：{exc}', file=sys.stderr)
        return 2

    stats = summarize(recording)
    if args.preview:
        notes = None
        if recording.warnings:
            notes = recording.warnings[0]
        if render_preview(recording, args.preview, notes=notes):
            stats['preview'] = str(args.preview)
        else:
            print('matplotlib 不可用，跳过预览图。', file=sys.stderr)

    if args.dry_run:
        _report(stats, args)
        return 0

    try:
        rr, version = load_rerun()
    except RerunUnavailable as exc:
        print(f'错误：{exc}', file=sys.stderr)
        if args.out:
            print(f'未写出 {args.out}（解析本身没有问题，加 --dry-run 可验证）。', file=sys.stderr)
        return 2

    try:
        written = write_recording(rr, recording, out=args.out, spawn=args.spawn,
                                  timeline=args.timeline, video_fps=args.video_fps)
    except Exception as exc:  # noqa: BLE001 - surface a clean CLI error
        print(f'Rerun 写入失败（rerun {version}）：{exc}', file=sys.stderr)
        return 1
    stats.update(written)
    stats['rerun_version'] = version
    if args.out and args.out.exists():
        stats['bytes'] = args.out.stat().st_size
    _report(stats, args)
    return 0


def _report(stats: dict[str, Any], args: argparse.Namespace) -> None:
    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return
    print(f"记录：{stats['name']}")
    print(f"  采样帧：{stats['samples']}（抽掉 {stats['dropped']}）")
    print(f"  时间跨度：{stats['duration_s']} s")
    print(f"  事件：{stats['events']}　方块点：{stats['block_points']}")
    if stats.get('categories'):
        print(f"  材料类别：{', '.join(stats['categories'])}")
    if stats.get('video'):
        print(f"  视频：{stats['video']}（{stats.get('video_frames', 0)} 帧）")
    if stats.get('bytes'):
        print(f"  输出：{args.out}（{stats['bytes'] / 1024 / 1024:.2f} MB）")
    if stats.get('rerun_version'):
        print(f"  rerun-sdk：{stats['rerun_version']}")
    for warning in stats.get('warnings') or []:
        print(f"  注意：{warning}")


if __name__ == '__main__':
    sys.exit(main())
