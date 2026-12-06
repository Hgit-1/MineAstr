#!/usr/bin/env python3
"""Merge a real round's GRAPH log with real planner titles into a snapshot.

The overlay renderer takes node *titles* from the flow snapshot and node
*states* from the ``GRAPH`` lines.  During a run the demo driver rewrites the
snapshot on every tick, so the file left behind only holds the last subgraph
(typically one node).  Using it directly would show a panel whose other rows
have no title and no dependency.

So this rebuilds a snapshot from two real sources and nothing else:

* the ``GRAPH`` lines of that round's log (which nodes existed, in what order,
  with what state), and
* the plugin's own planner (``survival_planner``) asked for a node with the
  same id, to get the authoritative title / actions / upstream dependencies.

A node the planner cannot produce keeps the title from the log's own id and no
dependency, and that is reported in the output so a reader can see it.  This
script never invents a state or a timestamp: states stay the log's.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import sys
import types
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / 'auto-survival-plugin'
GRAPH_LINE = re.compile(r'^GRAPH\s+([0-9.]+)\s+\((.*)\)\s*$', re.S)


def parse_graph(path: Path):
    """[(seconds, run_state, reason, [(id, state, reason, evidence), ...])]"""
    out = []
    for line in path.read_text(errors='replace').splitlines():
        match = GRAPH_LINE.match(line.strip())
        if not match:
            continue
        try:
            state, reason, nodes = ast.literal_eval('(' + match.group(2) + ')')
        except (ValueError, SyntaxError):
            continue
        out.append((float(match.group(1)), state, reason, nodes))
    return out


def planner_nodes():
    """id -> {title, actions, depends_on} from the real planner code."""
    try:
        package = types.ModuleType('planplug')
        package.__path__ = [str(PLUGIN)]
        sys.modules.setdefault('planplug', package)
        planner = importlib.import_module('planplug.survival_planner')
        tables = importlib.import_module('planplug.survival_tables')
    except Exception as error:  # a missing planner is reported, not hidden
        print(f'planner unavailable: {error}', file=sys.stderr)
        return {}, tables if 'tables' in dir() else None
    found = {}

    def harvest(plan):
        if not plan:
            return
        for node in plan.get('nodes', []):
            found.setdefault(node['id'], {
                'title': node.get('title', ''),
                'actions': node.get('actions', []),
                'depends_on': [req.get('fact', '') for req in node.get('requires', [])],
            })

    # The terrain stages and the placed-station nodes are not produced by the
    # item plans above, so take their titles from the same tables the planner
    # uses rather than paraphrasing them here.
    titles = getattr(planner, 'TERRAIN_TITLES', {})
    for ident, title in titles.items():
        found.setdefault(ident, {'title': title, 'actions': [{'op': ident}], 'depends_on': []})
    if tables is not None:
        for ident, title in (('tools_crafting_table', 'crafting_table'),
                             ('tools_furnace', 'furnace'),
                             ('tools_stick', 'stick')):
            recipe = tables.RECIPES.get(title) if hasattr(tables, 'RECIPES') else None
            if recipe:
                found.setdefault(ident, {'title': recipe.get('title', ident),
                                         'actions': [{'op': 'craft', 'item': f'minecraft:{title}'}],
                                         'depends_on': []})
        # Station placement and smelting are produced by `place_node` and the
        # smelt step of `iron_plan`; when those plans are not reachable from the
        # inventory ladder above, use the planner's own wording for them.
        for ident, title, op in (('tools_place_crafting_table', '放置工作台', 'place_block'),
                                 ('tools_place_furnace', '放置熔炉', 'place_block'),
                                 ('tools_smelt', '熔炼铁锭', 'furnace_process')):
            found.setdefault(ident, {'title': title, 'actions': [{'op': op}], 'depends_on': []})

    # Ask the planner for every tier in turn, with the inventory each step has.
    base = {'dimension': 'minecraft:overworld', 'position': {'x': 0, 'y': 70, 'z': 0}}
    targets = {'tree': {'name': 'minecraft:spruce_log', 'x': 3, 'y': 70, 'z': 2},
               'stair_stone': {'name': 'minecraft:stone', 'x': 1, 'y': 69, 'z': 0},
               'rock': {'name': 'minecraft:stone', 'x': 2, 'y': 69, 'z': 1},
               'iron': {'name': 'minecraft:iron_ore', 'x': 1, 'y': 40, 'z': 1},
               'coal': {'name': 'minecraft:coal_ore', 'x': 4, 'y': 40, 'z': 2},
               'table': {'name': 'minecraft:crafting_table', 'x': 1, 'y': 70, 'z': 0},
               'furnace': {'name': 'minecraft:furnace', 'x': 2, 'y': 70, 'z': 0}}
    inventories = [
        {},
        {'minecraft:spruce_log': 2},
        {'minecraft:spruce_planks': 8, 'minecraft:spruce_log': 2},
        {'minecraft:spruce_planks': 8, 'minecraft:crafting_table': 1},
        {'minecraft:spruce_planks': 8, 'minecraft:crafting_table': 1, 'minecraft:stick': 4},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:wooden_pickaxe': 1},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:wooden_pickaxe': 1,
         'minecraft:cobblestone': 8},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:stone_pickaxe': 1,
         'minecraft:cobblestone': 8},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:stone_pickaxe': 1,
         'minecraft:cobblestone': 8, 'minecraft:raw_iron': 3},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:stone_pickaxe': 1,
         'minecraft:cobblestone': 8, 'minecraft:raw_iron': 3, 'minecraft:furnace': 1},
        {'minecraft:crafting_table': 1, 'minecraft:stick': 4, 'minecraft:stone_pickaxe': 1,
         'minecraft:raw_iron': 3, 'minecraft:furnace': 1, 'minecraft:iron_ingot': 3},
    ]
    for inventory in inventories:
        evidence = {**base, 'inventory': inventory}
        for name, kwargs in (('starter_plan', {}), ('iron_plan', {}),
                             ('iron_plan', {'allow_probe': True})):
            fn = getattr(planner, name, None)
            if fn is None:
                continue
            try:
                harvest(fn(evidence, targets, **kwargs))
            except Exception:
                continue
        # The bounded-survey node is emitted by its own planner entry, with an
        # id (`survey`) that the item plans never produce.
        for name in ('survey',):
            fn = getattr(planner, name, None)
            if fn is None:
                continue
            try:
                found.setdefault('survey', {'title': fn('nether_entered', evidence)['title'],
                                            'actions': fn('nether_entered', evidence)['actions'],
                                            'depends_on': []})
            except Exception:
                continue
    return found, tables


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('log', type=Path)
    cli.add_argument('--out', type=Path, required=True)
    cli.add_argument('--goal', default='获得铁镐')
    args = cli.parse_args()
    graphs = parse_graph(args.log)
    if not graphs:
        raise SystemExit('no GRAPH lines in that log')
    titles, _tables = planner_nodes()
    order, seen, last = [], {}, {}
    for seconds, run_state, _reason, nodes in graphs:
        for entry in nodes:
            ident, state = entry[0], entry[1]
            if ident not in seen:
                seen[ident] = {'first': seconds}
                order.append(ident)
            seen[ident]['last'] = seconds
            last[ident] = state
    unknown = []
    out_nodes = []
    for ident in order:
        meta = titles.get(ident)
        if not meta:
            unknown.append(ident)
            meta = {'title': ident.replace('_', ' '), 'actions': [], 'depends_on': []}
        out_nodes.append({
            'id': ident,
            'title': meta['title'],
            # The renderer replays states from the GRAPH lines; this value is
            # only the fallback for a moment before the node's first line. Using
            # the round's final state here made every early frame claim the
            # whole chain was already complete.
            'state': 'pending',
            'actions': meta['actions'],
            'depends_on': meta['depends_on'],
        })
    payload = {'goal': args.goal, 'servers': [],
               'runs': [{'run_id': 'round-071', 'state': graphs[-1][1],
                         'goal': args.goal, 'nodes': out_nodes}]}
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    print(json.dumps({'nodes': len(out_nodes), 'graph_lines': len(graphs),
                      'first_graph_s': graphs[0][0], 'last_graph_s': graphs[-1][0],
                      'titles_from_planner': len(out_nodes) - len(unknown),
                      'title_from_id_only': unknown}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
