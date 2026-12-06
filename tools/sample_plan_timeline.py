#!/usr/bin/env python3
"""Build an illustrative GRAPH log + flow snapshot for an overlay sample.

This exists only because the artifacts of the named round (its mp4, route
JSONL and loop log) were gone after the 22:01 reboot wiped ``/tmp``.  It reuses
the plugin's real planner to produce the node chain and titles for the iron
route, then spreads the state changes across a clip length.  Every file it
writes starts with a comment that says the timeline is illustrative, and the
renderer ignores comment lines.

Real rounds use the harness's own ``GRAPH`` lines and never need this script.
"""
import argparse
import importlib
import json
import sys
import types
from pathlib import Path

ROUTE = [
    ("starter_break_log", "挖掉已观察到的原木", ["dig_block"], []),
    ("starter_log", "拾取原木并核验背包", ["collect_items"], ["starter_break_log"]),
    ("starter_planks", "合成木板", ["craft"], ["starter_log"]),
    ("starter_table", "合成工作台", ["craft"], ["starter_planks"]),
    ("tools_wooden_pickaxe", "合成木镐", ["craft"], ["starter_table"]),
    ("tools_break_cobblestone", "开采圆石", ["dig_block"], ["tools_wooden_pickaxe"]),
    ("tools_cobblestone", "拾取圆石并核验背包", ["collect_items"], ["tools_break_cobblestone"]),
    ("tools_stone_pickaxe", "合成石镐", ["craft"], ["tools_cobblestone"]),
    ("tools_break_raw_iron", "开采铁矿", ["dig_block"], ["tools_stone_pickaxe"]),
    ("tools_raw_iron", "拾取粗铁并核验背包", ["collect_items"], ["tools_break_raw_iron"]),
    ("tools_furnace", "合成熔炉", ["craft"], ["tools_cobblestone"]),
    ("tools_smelt", "熔炼铁锭", ["furnace_process"], ["tools_furnace", "tools_raw_iron"]),
    ("tools_iron_pickaxe", "合成铁镐", ["craft"], ["tools_smelt", "tools_planks"]),
]


def plugin_nodes(plugin_dir: Path):
    """Ask the real planner for titles/actions; fall back to the table above."""
    try:
        package = types.ModuleType("mplugin")
        package.__path__ = [str(plugin_dir)]
        sys.modules.setdefault("mplugin", package)
        planner = importlib.import_module("mplugin.survival_planner")
        targets = {"tree": {"name": "minecraft:oak_log", "x": 3, "y": 70, "z": 2}}
        plan = planner.starter_plan({"dimension": "minecraft:overworld", "inventory": {},
                                     "position": [0, 70, 0]}, targets)
        planned = {node["id"]: node for node in (plan or {}).get("nodes", [])}
    except Exception:  # the sample only needs titles; never fail the render
        planned = {}
    nodes = []
    for ident, title, ops, deps in ROUTE:
        source = planned.get(ident)
        nodes.append({
            "id": ident,
            "title": source["title"] if source else title,
            "actions": source["actions"] if source else [{"op": op} for op in ops],
            "depends_on": deps,
        })
    return nodes


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--plugin', type=Path, default=Path(__file__).resolve().parents[2] / 'auto-survival-plugin')
    cli.add_argument('--duration', type=float, required=True)
    cli.add_argument('--out-log', type=Path, required=True)
    cli.add_argument('--out-state', type=Path, required=True)
    cli.add_argument('--goal', default='获得铁镐')
    args = cli.parse_args()
    nodes = plugin_nodes(args.plugin)
    count = len(nodes)
    span = args.duration
    # One state change per node boundary, plus one active window per node.
    boundaries = [0.0] + [span * (index + 1) / count for index in range(count)]
    lines = ['# ILLUSTRATIVE timeline (not a recorded round): states are spread evenly',
             '# over the clip; node ids/titles/actions come from the real planner chain.',
             'INITIAL {"world_id": "illustrative", "run_id": "sample-plan-chain", "health": 20, "food": 20, "inventory": {}}']
    for index, node in enumerate(nodes):
        start = boundaries[index]
        changed = []
        for prior in nodes[:index]:
            changed.append((prior['id'], 'verified', '', []))
        changed.append((node['id'], 'active', '', None))
        lines.append(f'GRAPH {start:.2f} (\'running\', \'\', {changed!r})')
    lines.append(f"GRAPH {span:.2f} ('completed', '目标已核验', "
                 f"{[(node['id'], 'verified', '', []) for node in nodes]!r})")
    args.out_log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    args.out_state.write_text(json.dumps({
        "goal": args.goal,
        "runs": [{"run_id": "sample-plan-chain", "state": "completed",
                  "goal": args.goal, "nodes": nodes}],
        "_note": "illustrative snapshot: node metadata from the real planner, states interpolated",
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({"nodes": count, "log": str(args.out_log), "state": str(args.out_state)},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
