#!/usr/bin/env python3
"""Can the degraded session craft the build materials at all? Answer offline.

Route A (fix crafting in the NeoForge-degraded session) is only worth doing if
the chain actually exists, and the command path it needs is short:

    JS ``craft`` -> ``requestServerAuthority('survival_craft')``
                 -> ``MineAstrSurvival.craft`` (lease + arg check)
                 -> ``MineAstrSurvivalCraft.craft`` (real vanilla recipe match
                    on the server, real inventory shrink, real output insert)

Reading the four files involved shows the chain is **already built**: the
server-side crafter resolves stock 1.21.1 recipes, rejects modded/custom
recipes, simulates the whole batch against the real inventory and commits the
result. The one thing the degraded session cannot do is read the client-side
recipe book — which is why ``capabilities.craft`` is ``false`` and why the old
client path refused. The server path does not use the client's recipe book.

So before spending a round of client time on it, this module answers the
questions that decide whether crafting is *materially* possible:

* which recipe would be used for each crafted cell of a build plan,
* how many of each raw input that requires (recursively, through planks/logs),
* whether the plan's own material list is sufficient.

The recipe graph is read from ``minecraft-data`` (the same 1.21.1 snapshot the
agent uses), so a recipe that exists in the game exists here too. Nothing in this
module starts a game or sends an action; it is the evidence for the decision
recorded in ``runtime-state/build-report.md``.

Usage:
    python3 tools/craft_plan.py --need oak_planks=16 oak_door=2 oak_slab=49
    python3 tools/craft_plan.py --task cottage-door-window --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'src/agent/node_modules/minecraft-data/minecraft-data/data/pc/1.21.1'

# Items a degraded session can obtain by digging/harvesting without a table,
# read from the survival drop/hand tables rather than guessed: logs by hand,
# cobblestone with a wooden pickaxe, dirt/sand/gravel by hand. Everything else
# in a build plan needs the crafting chain below.
RAW_SOURCES = {
    'oak_log', 'spruce_log', 'birch_log', 'jungle_log', 'acacia_log', 'dark_oak_log',
    'mangrove_log', 'cherry_log', 'cobblestone', 'stone', 'dirt', 'coarse_dirt',
    'sand', 'gravel', 'clay_ball', 'coal', 'charcoal', 'cobbled_deepslate', 'blackstone',
}

# A recipe whose result needs a 3x3 grid requires a crafting table. This mirrors
# `MineAstrSurvivalCraft`: `canCraftInDimensions(2, 2)` is the inventory-grid
# test, so a recipe up to 2x2 fits in the player grid and anything wider does not.
PLAYER_GRID = 2

# Smelting is not a crafting recipe. minecraft-data's ``recipes.json`` holds only
# crafting, so glass and glass_pane are modelled from the vanilla furnace recipe
# (one sand -> one glass) and the pane recipe is then the only crafting step.
SMELTING = {
    'glass': {'input': 'sand', 'count': 1, 'output': 1},
    'stone': {'input': 'cobblestone', 'count': 1, 'output': 1},
    'smooth_stone': {'input': 'stone', 'count': 1, 'output': 1},
    'charcoal': {'input': 'oak_log', 'count': 1, 'output': 1},
}


def load_registry():
    items = json.loads((DATA / 'items.json').read_text())
    blocks = {entry['name'] for entry in json.loads((DATA / 'blocks.json').read_text())}
    return items, blocks


def load_recipes(items):
    """``item name -> [ {inputs, output, grid, station} ]`` in minecraft-data order."""
    by_id = {entry['id']: entry['name'] for entry in items}
    raw = json.loads((DATA / 'recipes.json').read_text())
    recipes = {}
    for item in items:
        rows = raw.get(str(item['id'])) or []
        parsed = []
        for row in rows:
            shape = row.get('inShape')
            if shape:
                width = max(len(line) for line in shape)
                height = len(shape)
                inputs = [by_id.get(value) for line in shape for value in line
                          if value not in (None, 0, -1)]
                station = 'crafting_table' if (width > PLAYER_GRID or height > PLAYER_GRID) else None
            else:
                inputs = [by_id.get(value) for value in row.get('ingredients') or []]
                station = 'crafting_table' if len(inputs) > 4 else None
            inputs = [name for name in inputs if name]
            if not inputs:
                continue
            parsed.append({'inputs': inputs, 'output': int((row.get('result') or {}).get('count') or 1),
                           'station': station})
        if parsed:
            recipes[item['name']] = parsed
    return recipes


def choose_recipe(recipes, name, prefer=()):
    """The most input-efficient recipe for ``name``.

    Ranked by inputs per output item, then by how many inputs are already in
    ``prefer`` (materials this plan already needs), then total inputs. Two
    simplifications were wrong before: ranking by "fewest inputs" picked bamboo
    sticks (2 bamboo → 1) over planks sticks (2 planks → 4), and ranking purely
    by efficiency made a crafting table out of cherry planks in a plan that was
    already gathering oak, inventing a second wood type. ``prefer`` keeps one
    wood type per plan without hard-coding a species.

    Filtering by what is *currently* on hand made the plan depend on the order
    goals were visited — the door failed because an earlier goal had already
    consumed all the planks. Inputs are expanded recursively by :func:`expand`
    instead. A recipe that consumes its own output is skipped so recursion
    cannot loop.
    """
    candidates = [row for row in recipes.get(name, []) if name not in row['inputs']]
    if not candidates:
        return None
    # Raw, hand-obtainable inputs are cheaper than ones that need another craft:
    # a furnace from cobblestone must not be built from deepslate, which would
    # otherwise win the efficiency tie and add a mining requirement.
    def weight(item: str) -> int:
        return 0 if item in RAW_SOURCES else 1
    return min(candidates, key=lambda row: (
        sum(weight(item) for item in row['inputs']),
        len(row['inputs']) / max(1, row['output']),
        -sum(1 for item in set(row['inputs']) if item in prefer),
        len(row['inputs']), len(set(row['inputs']))))


def expand(recipes, wanted, stock, *, depth: int = 8):
    """Plan every craft needed to produce ``wanted`` from ``stock``.

    Returns ``{'ok', 'steps', 'gather', 'missing', 'needs_table'}``:

    ``gather``
        raw inputs the Bot must collect first (logs, cobblestone, …). These are
        obtainable without a table, so they are not a failure.
    ``missing``
        inputs that neither the stock, nor a registered recipe, nor a raw
        source can supply. A non-empty ``missing`` means route A is impossible.
    ``needs_table``
        whether any step requires a crafting table in reach, which the server
        authority checks with a real ray cast.
    """
    steps: list[dict] = []
    gather: dict[str, int] = {}
    missing: dict[str, int] = {}
    needs_table = False
    # One wood type per plan: seed the preference from the wood the goal list
    # already implies, so a table is not built from a second species. Sticks and
    # a table are ambiguous (any planks work), planks are not (oak_planks must
    # come from an oak log).
    prefer: set[str] = set()
    for name in list(wanted) + list(stock):
        if name.endswith('_planks'):
            wood = name.removesuffix('_planks')
            prefer.update({name, f'{wood}_log'})
        elif name.endswith('_log'):
            wood = name.removesuffix('_log')
            prefer.update({name, f'{wood}_planks'})

    def produce(name: str, amount: int, level: int, stack: tuple) -> bool:
        nonlocal needs_table
        available = stock.get(name, 0)
        if available >= amount:
            stock[name] = available - amount
            return True
        short = amount - available
        stock[name] = 0
        if name in RAW_SOURCES:
            gather[name] = gather.get(name, 0) + short
            return True  # obtainable by digging; not a crafting failure
        if level >= depth or name in stack:
            missing[name] = missing.get(name, 0) + short
            return False
        recipe = choose_recipe(recipes, name, prefer)
        if recipe is None:
            smelt = SMELTING.get(name)
            if smelt is None:
                missing[name] = missing.get(name, 0) + short
                return False
            # A furnace is needed for the smelt; the recipe table already knows
            # how to make one, so this is a normal recursive dependency.
            smelt_needs_table = True
            needs_table = True
            if not stock.get('furnace', 0) and not any(step['item'] == 'furnace' for step in steps):
                ok = produce('furnace', 1, level + 1, stack + (name,))
                if not ok:
                    missing[name] = missing.get(name, 0) + short
                    return False
            repeats = -(-short // smelt['output'])
            ok = produce(smelt['input'], repeats * smelt['count'], level + 1, stack + (name,))
            produced = repeats * smelt['output']
            steps.append({'item': name, 'count': repeats, 'output': produced,
                          'inputs': {smelt['input']: repeats * smelt['count']}, 'station': 'furnace'})
            stock[name] = stock.get(name, 0) + produced - amount
            return ok
        # Choosing a recipe extends the one-wood preference to every wood input
        # it commits to, so later ambiguous steps agree with it.
        for item in recipe['inputs']:
            if item.endswith('_planks') or item.endswith('_log'):
                prefer.add(item)
                prefer.add((item.removesuffix('_planks') + '_log') if item.endswith('_planks')
                           else (item.removesuffix('_log') + '_planks'))
        repeats = -(-short // recipe['output'])  # ceil
        counts: dict[str, int] = {}
        for item in recipe['inputs']:
            counts[item] = counts.get(item, 0) + repeats
        ok = True
        for item, count in counts.items():
            ok = produce(item, count, level + 1, stack + (name,)) and ok
        if recipe['station']:
            needs_table = True
            if not stock.get('crafting_table', 0) and not any(
                    step['item'] == 'crafting_table' for step in steps):
                ok = produce('crafting_table', 1, level + 1, stack + (name,)) and ok
        produced = repeats * recipe['output']
        steps.append({'item': name, 'count': repeats, 'output': produced,
                      'inputs': counts, 'station': recipe['station']})
        stock[name] = stock.get(name, 0) + produced - amount
        return ok

    for name, amount in wanted.items():
        produce(name, amount, 0, ())
    return {'ok': not missing, 'steps': steps, 'gather': gather,
            'missing': missing, 'needs_table': needs_table}


def task_needs(task: dict) -> dict[str, int]:
    """Materials a build task has to place, derived from its own cells."""
    wanted: dict[str, int] = {}
    for value in task['cells'].values():
        short = value.split(':')[-1]
        wanted[short] = wanted.get(short, 0) + 1
    return wanted


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--need', nargs='*', default=[], metavar='ITEM=N')
    cli.add_argument('--task', help='derive the materials from a build task name')
    cli.add_argument('--stock', nargs='*', default=['oak_log=64', 'cobblestone=64'],
                     metavar='ITEM=N', help='what the Bot can gather without a table')
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()

    if args.task:
        import build_tasks
        task = next((entry for entry in build_tasks.load_tasks() if entry['name'] == args.task), None)
        if task is None:
            raise SystemExit(f'未知任务：{args.task}')
        wanted = task_needs(task)
    else:
        wanted = {}
        for pair in args.need:
            name, _, count = pair.partition('=')
            wanted[name.strip()] = int(count or 1)

    stock = {}
    for pair in args.stock:
        name, _, count = pair.partition('=')
        stock[name.strip()] = int(count or 1)

    items, _ = load_registry()
    recipes = load_recipes(items)
    plan = expand(recipes, wanted, stock)
    client_ok = plan['ok']
    # Route A is reachable when every input is either in stock or obtainable by
    # digging, and every station can be supplied. The report records whether the
    # server-side crafter is the thing that would be exercised.
    report = {'wanted': wanted, 'stock_in': {k: v for k, v in stock.items() if v},
              **plan, 'route': 'A-server-craft' if client_ok else 'B-substitute'}
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({key: report[key] for key in ('ok', 'needs_table', 'gather', 'missing', 'route')},
                     ensure_ascii=False))
    for step in plan['steps']:
        station = '（工作台）' if step['station'] else ''
        print(f"  {step['count']}× {step['item']} <- {step['inputs']}{station}")
    return 0 if client_ok else 1


if __name__ == '__main__':
    sys.exit(main())
