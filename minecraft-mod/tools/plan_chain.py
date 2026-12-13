#!/usr/bin/env python3
"""Timeline reconstruction and rendering for the survival plan chain.

Two read-only inputs describe the same run:

* ``/tmp/mineastr-live-flow-state.json`` -- the latest snapshot: the goal plus
  ``runs[0].nodes[]`` with ``id`` / ``title`` / ``state`` / ``depends_on`` /
  ``actions``.  This is what the session looked like when the snapshot was
  taken, so it is used for node metadata and as the fallback state.
* ``/tmp/mineastr-loop-NNN.log`` -- ``GRAPH <seconds> (<state>, '<reason>',
  [(id, state, reason, evidence), ...])`` lines.  ``seconds`` are already
  capture-relative, so these lines replay how the chain changed over the video.

This module never invents states: when a node only appears in the static
snapshot, its state is the snapshot's state for the whole recording, and that
fact is reported through :func:`build_timeline`'s ``coverage`` field.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

GRAPH_LINE = re.compile(r"^GRAPH\s+([0-9.]+)\s+\((.*)\)\s*$")

STATES = ("pending", "active", "done", "blocked", "verified", "held", "canceled")
STATE_LABELS = {
    "pending": "等待", "active": "执行中", "done": "完成", "verified": "已核验",
    "blocked": "阻塞", "held": "挂起", "canceled": "取消",
}
DONE_STATES = {"done", "verified"}
FAILED_STATES = {"blocked", "held", "canceled"}


@dataclass
class Node:
    id: str
    title: str
    state: str = "pending"
    depends_on: list[str] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    reason: str = ""


@dataclass
class GraphSnapshot:
    t: float
    run_state: str = "running"
    reason: str = ""
    states: dict[str, str] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)


@dataclass
class Timeline:
    goal: str = ""
    run_id: str = ""
    nodes: list[Node] = field(default_factory=list)
    snapshots: list[GraphSnapshot] = field(default_factory=list)
    coverage: dict = field(default_factory=dict)

    def nodes_at(self, seconds: float) -> list[Node]:
        """Node list with the state each node had at ``seconds``.

        A ``GRAPH`` line only lists the *current* subgraph, so a node that was
        verified earlier disappears from every later line. Re-reading only the
        latest line therefore reverted completed work to the snapshot fallback
        (round 71 showed "0/26 完成" for the whole video). The state at a given
        second is the one from the latest line *that mentions the node*, which
        is what the log actually recorded at that moment. A node that a later
        line explicitly sets back to ``pending`` (a replanned subgraph) still
        follows the log - absence is carried forward, an explicit state is not.
        """
        latest = None
        for snapshot in self.snapshots:
            if snapshot.t <= seconds + 1e-6:
                latest = snapshot
        seen: dict[str, tuple[str, str]] = {}
        for snapshot in self.snapshots:
            if snapshot.t > seconds + 1e-6:
                break
            for ident, state in snapshot.states.items():
                seen[ident] = (state, snapshot.reasons.get(ident, ""))
        replay = []
        for node in self.nodes:
            state = node.state
            reason = node.reason
            if node.id in seen:
                state, seen_reason = seen[node.id]
                if seen_reason:
                    reason = seen_reason
                elif latest is not None and latest.reason and state in FAILED_STATES:
                    reason = latest.reason
            replay.append(Node(node.id, node.title, state, list(node.depends_on),
                              list(node.actions), reason))
        # Nodes that only show up in a later GRAPH line are appended once seen.
        known = {node.id for node in replay}
        for ident, (state, reason) in seen.items():
            if ident in known:
                continue
            replay.append(Node(ident, ident, state, [], [], reason))
        return replay

    def run_state_at(self, seconds: float) -> GraphSnapshot | None:
        latest = None
        for snapshot in self.snapshots:
            if snapshot.t <= seconds + 1e-6:
                latest = snapshot
        return latest


def _truthy_nodes(payload) -> list[dict]:
    if isinstance(payload, dict):
        for key in ("nodes", "graph"):
            if isinstance(payload.get(key), list):
                return payload[key]
        return []
    return payload if isinstance(payload, list) else []


def parse_flow_state(path: str | Path) -> dict:
    """Read the live snapshot; tolerate a missing or half-written file."""
    path = Path(path)
    if not path.exists():
        return {"goal": "", "nodes": [], "run_id": "", "run_state": ""}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"goal": "", "nodes": [], "run_id": "", "run_state": ""}
    runs = payload.get("runs") if isinstance(payload, dict) else None
    run = runs[0] if isinstance(runs, list) and runs and isinstance(runs[0], dict) else payload
    run = run if isinstance(run, dict) else {}
    nodes = []
    for raw in _truthy_nodes(run):
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        nodes.append({
            "id": str(raw["id"]),
            "title": str(raw.get("title") or raw["id"]),
            "state": str(raw.get("state") or "pending"),
            "depends_on": [str(dep) for dep in raw.get("depends_on") or [] if isinstance(dep, str)],
            "actions": [step for step in raw.get("actions") or [] if isinstance(step, dict)],
            "reason": str(raw.get("reason") or ""),
        })
    goal = payload.get("goal") if isinstance(payload, dict) else None
    return {
        "goal": str(goal or run.get("goal") or ""),
        "nodes": nodes,
        "run_id": str(run.get("run_id") or ""),
        "run_state": str(run.get("state") or ""),
    }


def parse_graph_log(path: str | Path) -> list[GraphSnapshot]:
    """Parse ``GRAPH`` lines.  Timestamps are capture-relative seconds."""
    path = Path(path)
    if not path.exists():
        return []
    snapshots = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = GRAPH_LINE.match(line.strip())
        if not match:
            continue
        seconds = float(match.group(1))
        if seconds > 1e9:  # occasionally written as epoch milliseconds
            continue
        try:
            run_state, run_reason, nodes = ast.literal_eval(f'({match.group(2)})')
        except (SyntaxError, ValueError, TypeError):
            continue
        if not isinstance(run_state, str) or not isinstance(run_reason, str) or not isinstance(nodes, list):
            continue
        states, reasons = {}, {}
        for node in nodes:
            if not isinstance(node, tuple) or len(node) != 4:
                continue
            ident, state, reason, _ = node
            if not isinstance(ident, str) or state not in STATES:
                continue
            states[ident] = state
            if isinstance(reason, str) and reason:
                reasons[ident] = reason
        if not states:
            continue
        snapshots.append(GraphSnapshot(
            t=seconds,
            run_state=run_state,
            reason=run_reason,
            states=states, reasons=reasons,
        ))
    snapshots.sort(key=lambda snapshot: snapshot.t)
    return snapshots


def build_timeline(flow_state: dict, snapshots: list[GraphSnapshot]) -> Timeline:
    nodes = [Node(**node) for node in flow_state.get("nodes", [])]
    by_id = {node.id: node for node in nodes}
    for snapshot in snapshots:
        for ident, state in snapshot.states.items():
            if ident not in by_id:
                node = Node(ident, ident, state)
                by_id[ident] = node
                nodes.append(node)
    # Keep the declaration order from the snapshot; later-only nodes go last.
    return Timeline(
        goal=flow_state.get("goal", ""),
        run_id=flow_state.get("run_id", ""),
        nodes=nodes,
        snapshots=snapshots,
        coverage={
            "snapshot_nodes": len(flow_state.get("nodes", [])),
            "graph_lines": len(snapshots),
            "graph_nodes": sorted({ident for snap in snapshots for ident in snap.states}),
            "first_graph_s": snapshots[0].t if snapshots else None,
            "last_graph_s": snapshots[-1].t if snapshots else None,
        },
    )


def action_label(step: dict) -> str:
    """Short Chinese description of one plan action."""
    op = str(step.get("op") or "?")
    names = {
        "goto": "移动", "dig_block": "挖掘", "place_block": "放置", "craft": "合成",
        "collect_items": "拾取", "furnace_process": "熔炼", "equip_best": "装备",
        "eat": "进食", "hunt": "狩猎", "explore": "探索", "survey_terrain": "观察地形",
        "soil_staircase": "挖回程台阶", "stair_exit": "沿台阶返回", "cave_enter": "进洞",
        "cave_inspect": "查看洞内", "cave_exit": "出洞", "mine_descent": "开凿下行",
        "build_portal": "搭建传送门", "ignite_portal": "点燃传送门",
        "enter_portal": "进入传送门", "insert_eye": "嵌入末影之眼",
        "fill_bucket": "装水", "pour_water": "倒水", "barter": "交易",
        "follow_eye": "跟随末影之眼", "dragon_fight": "攻击末影龙",
    }
    label = names.get(op, op)
    detail = step.get("target") or step.get("item") or step.get("mark") or step.get("seek")
    return f"{label} {detail}" if detail else label


def describe_node(node: Node, by_id: dict[str, Node]) -> str:
    upstream = [by_id[dep].title if dep in by_id else dep for dep in node.depends_on]
    return "、".join(upstream) if upstream else "无上游依赖"


def load(trace_log: str | Path | None, flow_state: str | Path | None) -> Timeline:
    return build_timeline(parse_flow_state(flow_state) if flow_state else
                          {"goal": "", "nodes": [], "run_id": "", "run_state": ""},
                          parse_graph_log(trace_log) if trace_log else [])
