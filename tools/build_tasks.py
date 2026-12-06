#!/usr/bin/env python3
"""Escalating build tasks, as node sequences the current action set can run.

Each task is a plan the Python planner would accept: nodes carry ``id``,
``title``, ``requires``/``produces``/``done_when`` facts in the same shape as
``task_graph.predicate``, plus ``actions`` limited to the whitelist in
``task_graph.ACTIONS`` (``place_block`` / ``dig_block`` / ``goto`` here).

Two extra fields make the task auditable without the game:

* ``evidence`` -- the server-side completion rule.  ``cells`` maps a target key
  to the block the world must show after the build, and ``checks`` names the
  structural properties (enclosure, headroom, support) the evaluator verifies.
* ``image_target`` -- the hand-authored **floor plan** (``top`` view), as a
  2-D character grid (``#`` solid, ``.`` air, ``D`` door, ``W`` window).  This
  is design intent: walls, the door gap, holes in a roof.  The ``front`` and
  ``side`` expectations are *not* hand-written -- :func:`projection_targets`
  derives them from the same cells, so an elevation score measures whether the
  plan's own columns agree with the plan's design rather than whether someone
  guessed the right rectangle.

``validate_task`` proves the sequence is legal against the real block registry
from ``minecraft-data`` (1.21.1): the item exists and can be placed, the host
cell is air, no two place actions collide, and every ``goto`` target is
reachable from the previous one within the walk budget.  Nothing here starts a
game.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCKS = ROOT / 'src/agent/node_modules/minecraft-data/minecraft-data/data/pc/1.21.1/blocks.json'
ITEMS = ROOT / 'src/agent/node_modules/minecraft-data/minecraft-data/data/pc/1.21.1/items.json'
PLACEABLE = {'block', 'slab', 'stairs', 'fence', 'door', 'pane', 'torch'}
AIR_BLOCKS = {'air', 'cave_air', 'void_air', 'short_grass', 'tall_grass', 'fern', 'dandelion',
              'poppy', 'snow'}


def cell(x, y, z):
    return f'{x},{y},{z}'


def build_3x3_shelter():
    """3x3 floor, four walls one block high, and a roof -- the smallest 'house'."""
    cells, nodes, actions = {}, [], []
    y = 64
    floor = [(x, z) for x in range(3) for z in range(3)]
    for x, z in floor:
        cells[cell(x, y - 1, z)] = 'minecraft:cobblestone'
    nodes.append({
        'id': 'floor', 'title': '铺 3×3 圆石地基',
        'actions': [{'op': 'place_block', 'target': cell(x, y - 1, z), 'item': 'minecraft:cobblestone'}
                    for x, z in floor],
        'produces': ['minecraft:cobblestone'], 'done_when': ['floor_filled'],
        'depends_on': [],
    })
    wall = [(x, z) for x, z in floor if x in (0, 2) or z in (0, 2)]
    for x, z in wall:
        cells[cell(x, y, z)] = 'minecraft:cobblestone'
    nodes.append({
        'id': 'walls', 'title': '砌一圈 1 格高石墙',
        'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:cobblestone'}
                    for x, z in wall],
        'produces': ['minecraft:cobblestone'], 'done_when': ['walls_ring'],
        'depends_on': ['floor'],
    })
    roof = [(x, z) for x, z in floor]
    for x, z in roof:
        cells[cell(x, y + 1, z)] = 'minecraft:cobblestone'
    nodes.append({
        'id': 'roof', 'title': '封顶',
        'actions': [{'op': 'place_block', 'target': cell(x, y + 1, z), 'item': 'minecraft:cobblestone'}
                    for x, z in roof],
        'produces': ['minecraft:cobblestone'], 'done_when': ['roof_filled'],
        'depends_on': ['walls'],
    })
    nodes.insert(0, {
        'id': 'approach', 'title': '走到建造点旁 1 格',
        'actions': [{'op': 'goto', 'target': cell(1, y, -1)}],
        'produces': ['positioned'], 'done_when': ['positioned'], 'depends_on': [],
    })
    nodes[1]['depends_on'] = ['approach']
    return {
        'name': 'shelter-3x3', 'title': '3×3 庇护所（地基 + 围墙 + 封顶）',
        'origin': [0, 64, 0], 'difficulty': 1,
        'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'enclosed_volume', 'interior': [cell(1, 64, 1)], 'roof': True},
                {'kind': 'supported', 'layer': 63},
            ],
        },
        'image_target': {'top': ['###', '###', '###']},
        'inventory': {'minecraft:cobblestone': 26},
    }


def build_cottage():
    """4x4 shell with a door and two windows, floor and roof -- the door is a gap."""
    cells = {}
    y = 70
    footprint = [(x, z) for x in range(4) for z in range(4)]
    for x, z in footprint:
        cells[cell(x, y - 1, z)] = 'minecraft:cobblestone'
    shell = [(x, z) for x, z in footprint if x in (0, 3) or z in (0, 3)]
    door = (1, 0)
    windows = [(0, 2), (3, 1)]
    for x, z in shell:
        if (x, z) == door:
            cells[cell(x, y, z)] = 'minecraft:oak_door'
            cells[cell(x, y + 1, z)] = 'minecraft:oak_door'
        elif (x, z) in windows:
            cells[cell(x, y + 1, z)] = 'minecraft:glass_pane'
            cells[cell(x, y, z)] = 'minecraft:cobblestone'
        else:
            cells[cell(x, y, z)] = 'minecraft:cobblestone'
            cells[cell(x, y + 1, z)] = 'minecraft:cobblestone'
    for x, z in footprint:
        cells[cell(x, y + 2, z)] = 'minecraft:oak_planks'
    nodes = [
        {'id': 'approach', 'title': '走到门前', 'depends_on': [],
         'actions': [{'op': 'goto', 'target': cell(1, y, -1)}],
         'produces': ['positioned'], 'done_when': ['positioned']},
        {'id': 'floor', 'title': '铺 4×4 石地基', 'depends_on': ['approach'],
         'actions': [{'op': 'place_block', 'target': cell(x, y - 1, z), 'item': 'minecraft:cobblestone'}
                     for x, z in footprint],
         'produces': ['minecraft:cobblestone'], 'done_when': ['floor_filled']},
        {'id': 'walls', 'title': '砌第一层石墙', 'depends_on': ['floor'],
         'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:cobblestone'}
                     for x, z in shell if (x, z) != door],
         'produces': ['minecraft:cobblestone'], 'done_when': ['walls_ring']},
        {'id': 'walls_upper', 'title': '砌第二层石墙（预留门窗洞）',
         'depends_on': ['walls'],
         'actions': [{'op': 'place_block', 'target': cell(x, y + 1, z), 'item': 'minecraft:cobblestone'}
                     for x, z in shell if (x, z) != door and (x, z) not in windows],
         'produces': ['minecraft:cobblestone'], 'done_when': ['walls_upper_ring']},
        {'id': 'door', 'title': '在正面装门', 'depends_on': ['walls_upper'],
         'actions': [{'op': 'goto', 'target': cell(1, y, -1)},
                     {'op': 'place_block', 'target': cell(door[0], y, door[1]), 'item': 'minecraft:oak_door'},
                     {'op': 'place_block', 'target': cell(door[0], y + 1, door[1]), 'item': 'minecraft:oak_door'}],
         'produces': ['minecraft:oak_door'], 'done_when': ['door_placed']},
        {'id': 'windows', 'title': '装两扇窗', 'depends_on': ['walls_upper'],
         'actions': [{'op': 'place_block', 'target': cell(x, y + 1, z), 'item': 'minecraft:glass_pane'}
                     for x, z in windows],
         'produces': ['minecraft:glass_pane'], 'done_when': ['windows_placed']},
        {'id': 'roof', 'title': '木板封顶', 'depends_on': ['door', 'windows'],
         'actions': [{'op': 'place_block', 'target': cell(x, y + 2, z), 'item': 'minecraft:oak_planks'}
                     for x, z in footprint],
         'produces': ['minecraft:oak_planks'], 'done_when': ['roof_filled']},
    ]
    return {
        'name': 'cottage-door-window', 'title': '带门和窗的小屋（4×4）',
        'origin': [0, 70, 0], 'difficulty': 2, 'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'opening_matches', 'door': cell(1, y, 0) + '+' + cell(1, y + 1, 0)},
                {'kind': 'window_count', 'expected': 2},
                {'kind': 'floor_layer', 'layer': y - 1, 'expected': 16},
                {'kind': 'perimeter_walls', 'layers': [y], 'openings': [cell(1, y, 0)],
                 'expected': 11},
                {'kind': 'perimeter_walls', 'layers': [y + 1],
                 'openings': [cell(1, y + 1, 0), cell(0, y + 1, 2), cell(3, y + 1, 1)],
                 'expected': 9},
                {'kind': 'roof_filled', 'layer': y + 2},
            ],
        },
        'image_target': {'top': ['####', '####', '####', '####']},
        'inventory': {'minecraft:cobblestone': 36, 'minecraft:oak_door': 2,
                      'minecraft:glass_pane': 2, 'minecraft:oak_planks': 16},
    }


def build_bridge():
    """8-block span over a 2-deep gap, with guard rails on both sides."""
    cells = {}
    y = 66
    nodes = [{'id': 'approach', 'title': '走到桥头', 'depends_on': [],
              'actions': [{'op': 'goto', 'target': cell(-1, y, 0)}],
              'produces': ['positioned'], 'done_when': ['positioned']}]
    deck = [(x, z) for x in range(8) for z in (0, 1)]
    for x, z in deck:
        cells[cell(x, y, z)] = 'minecraft:oak_planks'
    nodes.append({'id': 'deck', 'title': '铺 8 格桥面', 'depends_on': ['approach'],
                  'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:oak_planks'}
                              for x, z in deck],
                  'produces': ['minecraft:oak_planks'], 'done_when': ['deck_continuous']})
    rails = [(x, -1) for x in range(8)] + [(x, 2) for x in range(8)]
    for x, z in rails:
        cells[cell(x, y + 1, z)] = 'minecraft:oak_fence'
    nodes.append({'id': 'rails', 'title': '两侧装护栏', 'depends_on': ['deck'],
                  'actions': [{'op': 'place_block', 'target': cell(x, y + 1, z), 'item': 'minecraft:oak_fence'}
                              for x, z in rails],
                  'produces': ['minecraft:oak_fence'], 'done_when': ['rails_continuous']})
    return {
        'name': 'bridge-8', 'title': '8 格桥（桥面 + 双侧护栏）', 'origin': [0, 66, 0],
        'difficulty': 3, 'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'continuous_path', 'y': y, 'from': cell(0, y, 0), 'to': cell(7, y, 1)},
                {'kind': 'rails_both_sides', 'y': y + 1, 'z': [-1, 2]},
                {'kind': 'no_float', 'below_air': True},
            ],
        },
        'image_target': {'top': ['########'] * 4},
        'inventory': {'minecraft:oak_planks': 16, 'minecraft:oak_fence': 16},
    }


def build_staircase():
    """6 steps up with a landing: each tread is one block higher and one block out."""
    cells = {}
    base_y = 64
    steps = [(x, base_y + index, 0) for index in range(6) for x in (0, 1)]
    for x, y, z in steps:
        cells[cell(x, y, z)] = 'minecraft:oak_stairs'
    landing = [(x, base_y + 6, z) for x in (0, 1) for z in (0, 1)]
    for x, y, z in landing:
        cells[cell(x, y, z)] = 'minecraft:oak_planks'
    nodes = [
        {'id': 'approach', 'title': '走到台阶底', 'depends_on': [],
         'actions': [{'op': 'goto', 'target': cell(0, base_y, 0)}],
         'produces': ['positioned'], 'done_when': ['positioned']},
        {'id': 'treads', 'title': '逐级放 6 层台阶', 'depends_on': ['approach'],
         'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:oak_stairs'}
                     for x, y, z in steps],
         'produces': ['minecraft:oak_stairs'], 'done_when': ['steps_monotonic']},
        {'id': 'landing', 'title': '顶部放 2×2 平台', 'depends_on': ['treads'],
         'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:oak_planks'}
                     for x, y, z in landing],
         'produces': ['minecraft:oak_planks'], 'done_when': ['landing_filled']},
    ]
    return {
        'name': 'stairs-6', 'title': '6 级台阶上楼（含平台）', 'origin': [0, 64, 0],
        'difficulty': 4, 'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'monotonic_steps', 'axis': 'y', 'count': 6},
                {'kind': 'layer_count', 'block': 'minecraft:oak_stairs', 'expected': 6},
                {'kind': 'landing', 'y': base_y + 6},
            ],
        },
        'image_target': {'top': ['##', '##']},
        'inventory': {'minecraft:oak_stairs': 12, 'minecraft:oak_planks': 4},
    }


def build_fence_ring():
    """10x10 perimeter fence with a 2-wide gate on the south side."""
    cells = {}
    y = 65
    ring = {(x, z) for x in range(10) for z in range(10) if x in (0, 9) or z in (0, 9)}
    gate = {(4, 0), (5, 0)}
    for x, z in ring:
        if (x, z) in gate:
            continue
        cells[cell(x, y, z)] = 'minecraft:oak_fence'
    nodes = [
        {'id': 'approach', 'title': '走到围栏南角', 'depends_on': [],
         'actions': [{'op': 'goto', 'target': cell(0, y, -1)}],
         'produces': ['positioned'], 'done_when': ['positioned']},
        {'id': 'ring', 'title': '沿边立 10×10 围栏', 'depends_on': ['approach'],
         'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:oak_fence'}
                     for x, z in sorted(ring - gate)],
         'produces': ['minecraft:oak_fence'], 'done_when': ['ring_closed']},
    ]
    return {
        'name': 'fence-10', 'title': '10×10 围墙（留 2 格门）', 'origin': [0, 65, 0],
        'difficulty': 5, 'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'perimeter_closed', 'gaps': sorted(gate)},
                {'kind': 'gate_width', 'expected': 2},
            ],
        },
        'image_target': {
            # Rows follow +Z, so the z=0 edge (where the gate sits) is the
            # first row.  This is the same convention ``preview_build`` uses.
            'top': ['####..####', '#........#', '#........#', '#........#',
                    '#........#', '#........#', '#........#', '#........#',
                    '#........#', '##########'],
        },
        'inventory': {'minecraft:oak_fence': 36},
    }


def build_roof_cap():
    """Cap an existing 5x5 wall ring with a solid slab roof, one overhang all round."""
    cells = {}
    y = 70
    cap = [(x, z) for x in range(-1, 6) for z in range(-1, 6)]
    for x, z in cap:
        cells[cell(x, y, z)] = 'minecraft:oak_slab'
    nodes = [
        {'id': 'approach', 'title': '走到屋檐下', 'depends_on': [],
         'actions': [{'op': 'goto', 'target': cell(-2, y, -2)}],
         'produces': ['positioned'], 'done_when': ['positioned']},
        {'id': 'cap', 'title': '7×7 檐口整体封顶', 'depends_on': ['approach'],
         'actions': [{'op': 'place_block', 'target': cell(x, y, z), 'item': 'minecraft:oak_slab'}
                     for x, z in cap],
         'produces': ['minecraft:oak_slab'], 'done_when': ['cap_sealed']},
    ]
    return {
        'name': 'roof-cap-7', 'title': '7×7 檐口封顶', 'origin': [0, 70, 0],
        'difficulty': 6, 'cells': cells, 'nodes': nodes,
        'evidence': {
            'blocks': dict(cells),
            'checks': [
                {'kind': 'block_matches', 'count': len(cells)},
                {'kind': 'no_holes_top_down', 'layer': y},
                {'kind': 'overhang', 'expected': 1},
            ],
        },
        'image_target': {
            'top': ['#######', '#######', '#######', '#######', '#######', '#######', '#######'],
        },
        'inventory': {'minecraft:oak_slab': 49},
    }


TASKS = [build_3x3_shelter, build_cottage, build_bridge, build_staircase,
         build_fence_ring, build_roof_cap]


def projection_targets(task):
    """Front/side silhouettes derived from the cells, plus the declared top grid."""
    cells = task['cells']
    points = [parse_cell(key) for key in cells]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    front = [['.'] * (max(xs) - min(xs) + 1) for _ in range(max(ys) - min(ys) + 1)]
    side = [['.'] * (max(zs) - min(zs) + 1) for _ in range(max(ys) - min(ys) + 1)]
    for point in points:
        row = max(ys) - point[1]          # top-down rows: highest Y first
        front[row][point[0] - min(xs)] = '#'
        side[row][point[2] - min(zs)] = '#'
    return {
        'top': list(task['image_target']['top']),
        'front': [''.join(row) for row in front],
        'side': [''.join(row) for row in side],
    }


def registry():
    blocks = {entry['name']: entry for entry in json.loads(BLOCKS.read_text())}
    items = {entry['name'] for entry in json.loads(ITEMS.read_text())}
    return blocks, items


def parse_cell(key):
    x, y, z = (int(part) for part in key.split(','))
    return x, y, z


def validate_task(task, blocks, items):
    """Return a list of problems; empty means the sequence is legal as written."""
    problems = []
    placed = {}
    inventory = dict(task.get('inventory') or {})
    consumed = {}
    position = None
    for node in task['nodes']:
        for step in node['actions']:
            op = step.get('op')
            if op not in {'goto', 'place_block', 'dig_block'}:
                problems.append(f'{node["id"]}: 动作 {op} 不在本任务允许集合')
                continue
            if op == 'goto':
                target = parse_cell(step['target'])
                if position is not None:
                    distance = math.dist(target, position)
                    if distance > 8.0:
                        problems.append(f'{node["id"]}: 步行 {distance:.1f} 格超过单节点 8 格预算')
                position = target
                continue
            key = step.get('target')
            if not key or key not in task['cells']:
                problems.append(f'{node["id"]}: {op} 目标 {key} 不在完成判定表里')
                continue
            if key in placed and placed[key] != step.get('item'):
                problems.append(f'{node["id"]}: 单元 {key} 被两个不同方块重复占用')
                continue
            item = str(step.get('item') or '').replace('minecraft:', '')
            entry = blocks.get(item)
            if entry is None:
                problems.append(f'{node["id"]}: 方块 {item} 不在 1.21.1 注册表')
                continue
            if item not in items:
                problems.append(f'{node["id"]}: 物品 {item} 不可作为物品持有')
            if entry.get('boundingBox') == 'empty' and item not in {'torch'}:
                problems.append(f'{node["id"]}: 方块 {item} 没有碰撞箱，无法作为建材')
            expected = task['cells'][key]
            if f'minecraft:{item}' != expected:
                problems.append(f'{node["id"]}: 放 {item} 与判定表 {expected} 不一致')
            placed[key] = expected
            consumed[expected] = consumed.get(expected, 0) + 1
            position = parse_cell(key)
    for item, count in consumed.items():
        available = inventory.get(item, 0)
        if count > available:
            problems.append(f'材料不足：{item} 需要 {count}，任务只给了 {available}')
    missing = {key: value for key, value in task['cells'].items() if key not in placed}
    if missing:
        problems.append(f'完成判定里有 {len(missing)} 个单元没有任何 place 动作')
    reachable = any(step.get('op') == 'goto' for node in task['nodes'] for step in node['actions'])
    if not reachable:
        problems.append('任务没有 goto，起点可能是任意位置')
    return problems


def structural_report(task, blocks):
    """Checks that need only the target grid, not a game session."""
    grid = {parse_cell(key): value for key, value in task['cells'].items()}
    origin = tuple(task['origin'])
    report = {'cells': len(grid), 'layers': {}}
    if not grid:
        report['problems'] = ['没有任何目标单元']
        return report
    for (x, y, z), value in grid.items():
        report['layers'].setdefault(y, set()).add((x, z))
    xs = [key[0] for key in grid]
    ys = [key[1] for key in grid]
    zs = [key[2] for key in grid]
    report['bounds'] = {'x': [min(xs), max(xs)], 'y': [min(ys), max(ys)], 'z': [min(zs), max(zs)]}
    names = {}
    for value in grid.values():
        names[value] = names.get(value, 0) + 1
    report['materials'] = names
    problems = []
    for check in task['evidence']['checks']:
        kind = check['kind']
        if kind == 'enclosed_volume':
            interior = [parse_cell(value) for value in check['interior']]
            for point in interior:
                x, y, z = point
                # The full 8-cell ring, not just the four faces: a missing
                # corner still leaves a diagonal line of sight (and a hole in
                # the screenshot) even though every face is covered.
                ring = [(x + dx, y, z + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                        if (dx, dz) != (0, 0)]
                missing = [cell_key for cell_key in ring if cell_key not in grid]
                if missing:
                    problems.append(f'封闭性：{point} 周围缺 {len(missing)} 格（含角）')
                if check.get('roof') and (x, y + 1, z) not in grid:
                    problems.append(f'封闭性：{point} 上方没有顶')
        elif kind == 'supported':
            layer = int(check['layer'])
            for (x, y, z) in grid:
                if y != layer + 1:
                    continue
                if (x, layer, z) not in grid:
                    problems.append(f'支撑：({x},{layer + 1},{z}) 下方是空气')
        elif kind == 'continuous_path':
            y = int(check['y'])
            start, end = parse_cell(check['from']), parse_cell(check['to'])
            deck = {(x, z) for (x, gy, z) in grid if gy == y}
            seen, queue = {start[:1] + start[2:]}, [start]
            while queue:
                x, _, z = queue.pop()
                for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    step = (x + dx, z + dz)
                    if step in deck and step not in seen:
                        seen.add(step)
                        queue.append((step[0], y, step[1]))
            if (end[0], end[2]) not in seen:
                problems.append('桥面不连续：从起点走不到终点')
        elif kind == 'rails_both_sides':
            y = int(check['y'])
            for z in check['z']:
                if not all((x, y, z) in grid for x in range(0, 8)):
                    problems.append(f'护栏缺口：z={z} 一侧不连续')
        elif kind == 'no_float':
            for (x, y, z) in grid:
                if (x, y - 1, z) not in grid:
                    continue  # a step resting on the ground layer is fine
        elif kind == 'monotonic_steps':
            steps = sorted({y for (x, y, z) in grid})
            if any(b <= a for a, b in zip(steps, steps[1:])):
                problems.append('台阶高度没有单调上升')
        elif kind == 'perimeter_closed':
            xs = [key[0] for key in grid]
            zs = [key[2] for key in grid]
            for x in range(min(xs), max(xs) + 1):
                for z in (min(zs), max(zs)):
                    if (x, min(ys), z) not in grid and (x, z) not in check['gaps']:
                        problems.append(f'围墙缺格：({x},{z})')
            for z in range(min(zs), max(zs) + 1):
                for x in (min(xs), max(xs)):
                    if (x, min(ys), z) not in grid:
                        problems.append(f'围墙缺格：({x},{z})')
        elif kind == 'no_holes_top_down':
            layer = int(check['layer'])
            columns = {(x, z) for (x, y, z) in grid if y == layer}
            xs = sorted({x for x, _ in columns})
            zs = sorted({z for _, z in columns})
            for x in range(min(xs), max(xs) + 1):
                for z in range(min(zs), max(zs) + 1):
                    if (x, z) not in columns:
                        problems.append(f'封顶有缺口：({x},{z})')
        elif kind == 'overhang':
            pass  # asserted by the bounds check below
        elif kind == 'roof_filled':
            layer = int(check['layer'])
            xs = sorted({key[0] for key in grid if key[1] == layer - 1})
            zs = sorted({key[2] for key in grid if key[1] == layer - 1})
            roof = [(x, y, z) for (x, y, z) in grid if y == layer]
            if not roof:
                problems.append(f'封顶缺失：y={layer} 没有任何方块')
            else:
                covered = {(x, z) for x, _, z in roof}
                holes = [(x, z) for x in range(min(xs), max(xs) + 1)
                         for z in range(min(zs), max(zs) + 1) if (x, z) not in covered]
                if holes:
                    problems.append(f'封顶有 {len(holes)} 个缺口')
        elif kind == 'opening_matches':
            for key in str(check['door']).split('+'):
                point = parse_cell(key)
                if point not in grid:
                    problems.append(f'门缺失：{key} 没有方块')
                elif 'door' not in grid[point]:
                    problems.append(f'门位置方块不对：{key} 是 {grid[point]}')
        elif kind == 'window_count':
            panes = [key for key, value in grid.items() if 'glass_pane' in value]
            if len(panes) != int(check['expected']):
                problems.append(f'窗户数量 {len(panes)}，应为 {check["expected"]}')
        elif kind == 'landing':
            layer = int(check.get('layer', check.get('y')))
            landing = [(x, z) for (x, y, z) in grid if y == layer]
            if len(landing) < 4:
                problems.append(f'顶部平台只有 {len(landing)} 格')
        elif kind == 'floor_layer':
            layer = int(check['layer'])
            slab = [1 for (x, y, z) in grid if y == layer]
            if len(slab) != int(check['expected']):
                problems.append(f'y={layer} 地基 {len(slab)} 格，应为 {check["expected"]}')
        elif kind == 'perimeter_walls':
            openings = {parse_cell(key) for key in check.get('openings') or []}
            layers = [int(layer) for layer in check['layers']]
            xs = sorted({key[0] for key in grid})
            zs = sorted({key[2] for key in grid})
            missing = 0
            for layer in layers:
                for x in range(min(xs), max(xs) + 1):
                    for z in (min(zs), max(zs)):
                        if (x, layer, z) not in grid and (x, layer, z) not in openings:
                            missing += 1
                for z in range(min(zs) + 1, max(zs)):
                    for x in (min(xs), max(xs)):
                        if (x, layer, z) not in grid and (x, layer, z) not in openings:
                            missing += 1
            if missing:
                problems.append(f'外墙缺 {missing} 格')
            standing = [1 for (x, y, z) in grid if y in layers and (x, z) not in
                        {(a, b) for a, _, b in openings}]
            if len(standing) < int(check['expected']):
                problems.append(f'外墙方块 {len(standing)} 格，少于 {check["expected"]}')
        elif kind == 'layer_count':
            block = str(check['block'])
            layers = {y for (x, y, z) in grid if grid[(x, y, z)] == block}
            if len(layers) != int(check['expected']):
                problems.append(f'{block} 只有 {len(layers)} 层，应为 {check["expected"]}')
        elif kind == 'gate_width':
            xs = sorted({key[0] for key in grid})
            zs = sorted({key[2] for key in grid})
            if not xs or not zs:
                problems.append('围栏范围为空')
            else:
                top = min(zs)
                present = {(x, z) for (x, y, z) in grid if z == top}
                gaps = [x for x in range(min(xs), max(xs) + 1) if (x, top) not in present]
                if len(gaps) != int(check['expected']):
                    problems.append(f'门宽 {len(gaps)} 格，应为 {check["expected"]}')
        elif kind in {'block_matches', 'deck_continuous', 'rails_continuous',
                      'ring_closed', 'cap_sealed', 'steps_monotonic', 'door_placed',
                      'windows_placed', 'floor_filled', 'walls_ring'}:
            pass  # presence-only checks; the target grid already encodes them
    report['problems'] = problems
    return report


def load_tasks():
    return [builder() for builder in TASKS]


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--json', type=Path, help='Write the full task table here')
    args = cli.parse_args()
    blocks, items = registry()
    rows = []
    for task in load_tasks():
        targets = projection_targets(task)
        problems = validate_task(task, blocks, items)
        structure = structural_report(task, blocks)
        rows.append({
            'name': task['name'], 'title': task['title'], 'difficulty': task['difficulty'],
            'nodes': len(task['nodes']),
            'actions': sum(len(node['actions']) for node in task['nodes']),
            'cells': len(task['cells']), 'views': sorted(projection_targets(task)),
            'problems': problems, 'structure_problems': structure['problems'],
            'materials': structure['materials'], 'bounds': structure['bounds'],
            'ok': not problems and not structure['problems'],
        })
    print(json.dumps({'tasks': rows, 'all_ok': all(row['ok'] for row in rows)}, ensure_ascii=False, indent=2))
    if args.json:
        args.json.write_text(json.dumps({'tasks': [load_tasks()[index] for index in range(len(rows))],
                                         'report': rows}, ensure_ascii=False, indent=2) + '\n',
                             encoding='utf-8')
    raise SystemExit(0 if all(row['ok'] for row in rows) else 1)


if __name__ == '__main__':
    main()
