"""Declarative Minecraft task plans. Model output is data, never executable code."""
import json
import math
import re
from collections.abc import Iterable
from typing import Any

try:  # Package import (plugin runtime); the standalone tests import this file directly.
    from . import survival_tables as tables
except ImportError:  # pragma: no cover - top-level import path
    import survival_tables as tables

ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
RESOURCE = re.compile(r"minecraft:[a-z0-9_./-]{1,100}\Z")
DIMENSIONS = {"minecraft:overworld", "minecraft:the_nether", "minecraft:the_end"}
COORDINATE_ACTIONS = {"goto", "dig_block", "place_block", "furnace_process", "build_portal",
                      "ignite_portal", "enter_portal", "insert_eye", "fill_bucket", "pour_water"}
ACTIONS = COORDINATE_ACTIONS | {"craft", "collect_items", "eat", "equip_best", "hunt",
                                "barter", "follow_eye", "dragon_fight", "explore", "survey_terrain",
                                "soil_staircase", "stair_exit", "cave_enter", "cave_inspect", "cave_exit", "mine_descent",
                                "run_code"}
SURVEY_SEEKS = tables.SURVEY_SEEKS
QUARRY = {"cow", "pig", "chicken", "sheep", "rabbit", "blaze", "enderman", "skeleton", "spider"}
MILESTONES = {
    "nether_entered": "通过传送门进入下界",
    "nether_supplies": "在下界取得烈焰棒和末影珍珠",
    "nether_returned": "携材料通过传送门返回主世界",
    "end_entered": "通过要塞传送门进入末地",
    "dragon_defeated": "击败本次运行的末影龙并激活返回传送门",
    "returned_home": "经末地返回传送门回到主世界",
}
MAX_NODES = 32


class PlanError(ValueError):
    pass


def fields(value: Any, expected: set[str], required: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or set(value) - expected or not (required if required is not None else expected) <= set(value):
        raise PlanError("字段缺失或包含未允许的字段")
    return value


def integer(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise PlanError(f"数值必须是 {low}–{high} 的整数")
    return value


def identifier(value: Any, pattern: re.Pattern = ID) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise PlanError("标识符格式不合法")
    return value


def list_of(value: Any, maximum: int) -> list:
    if not isinstance(value, list) or len(value) > maximum:
        raise PlanError(f"列表最多允许 {maximum} 项")
    return value


def predicate(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise PlanError("证据条件必须是对象")
    if raw.get("kind") == "inventory_at_least":
        fields(raw, {"kind", "item", "count"})
        identifier(raw["item"], RESOURCE)
        integer(raw["count"], 1, 256)
    elif raw.get("kind") == "all_of":
        # 多物品里程碑（铁制工具包）的验收：每个子事实都必须成立。
        # 没有它，`compile_graph` 只能保留最后一个产出物的祖先，同一次
        # 规划里的其它合成节点会被当成「与目标无关」丢掉。
        fields(raw, {"kind", "facts"})
        facts = list_of(raw["facts"], 8)
        if not facts:
            raise PlanError("all_of 至少需要一个子条件")
        raw = {"kind": "all_of", "facts": [predicate(fact) for fact in facts]}
    elif raw.get("kind") == "dimension_is":
        fields(raw, {"kind", "dimension"})
        if raw["dimension"] not in tuple(DIMENSIONS):
            raise PlanError("未知维度")
    elif raw.get("kind") == "milestone":
        fields(raw, {"kind", "mark"})
        if not isinstance(raw["mark"], str) or raw["mark"] not in MILESTONES:
            raise PlanError("未知里程碑")
    elif raw.get("kind") in ("block_is", "frame_filled"):
        keys = {"kind", "target", "block"} if raw["kind"] == "block_is" else {"kind", "target"}
        fields(raw, keys)
        identifier(raw["target"])
        if "block" in raw:
            identifier(raw["block"], RESOURCE)
    elif raw.get("kind") in ("food_at_least", "health_at_least"):
        # Self-care nodes (eat / equip_best) settle on the server evidence
        # fields the bot already reports every tick; the thresholds are
        # evidence-derived, never model-claimed results.
        fields(raw, {"kind", "count"})
        integer(raw["count"], 1, 20)
    else:
        raise PlanError("未知证据条件")
    return dict(raw)


def evaluate(rule: dict, evidence: dict) -> bool:
    if rule["kind"] == "inventory_at_least":
        inventory = evidence.get("inventory")
        count = inventory.get(rule["item"]) if isinstance(inventory, dict) else None
        return type(count) is int and count >= rule["count"]
    if rule["kind"] == "all_of":
        return all(evaluate(fact, evidence) for fact in rule["facts"])
    if rule["kind"] == "milestone":
        return rule["mark"] in evidence.get("milestones", {})
    if rule["kind"] == "frame_filled":
        return rule["target"] in evidence.get("filled_frames", [])
    if rule["kind"] == "block_is":
        return evidence.get("blocks", {}).get(rule["target"]) == rule["block"]
    if rule["kind"] == "food_at_least":
        food = evidence.get("food")
        return type(food) is int and food >= rule["count"]
    if rule["kind"] == "health_at_least":
        health = evidence.get("health")
        return type(health) is int and health >= rule["count"]
    return evidence.get("dimension") == rule["dimension"]


def implies(produced: dict, required: dict) -> bool:
    if produced == required:
        return True
    if required["kind"] == "all_of":
        return all(implies(produced, fact) for fact in required["facts"])
    if produced["kind"] == "all_of":
        return any(implies(fact, required) for fact in produced["facts"])
    return (
        produced["kind"] == required["kind"] == "inventory_at_least"
        and produced["item"] == required["item"] and produced["count"] >= required["count"]
    ) or (
        produced["kind"] == required["kind"] in ("food_at_least", "health_at_least")
        and produced["count"] >= required["count"]
    )


def action(raw: Any) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("op"), str) or raw["op"] not in ACTIONS:
        raise PlanError("动作不在白名单")
    op = raw["op"]
    keys = {"op"}
    if op in COORDINATE_ACTIONS:
        keys.add("target")
    if op in {"craft", "place_block", "furnace_process", "collect_items"}:
        keys.add("item")
    if op in {"craft", "furnace_process", "collect_items"}:
        keys.add("count")
    if op == "hunt":
        keys.add("mob")
    if op == "run_code":
        keys.update({"language", "code", "timeout_seconds", "expected"})
    optional = {"furnace_process": {"fuel"}, "explore": {"seek"}, "survey_terrain": {"seek"},
                "dig_block": {"probe"}}.get(op, set())
    fields(raw, keys | optional, keys)
    if "probe" in raw and raw["probe"] is not True:
        raise PlanError("探挖标记必须为 true")
    if "seek" in raw and raw["seek"] not in SURVEY_SEEKS:
        raise PlanError("探索只能指定已登记的矿产类别")
    if "fuel" in raw:
        fuel, count = raw["fuel"], integer(raw["count"], 1, 16)
        if not isinstance(fuel, str) or not (
                (fuel in ("minecraft:coal", "minecraft:charcoal") and count <= 8)
                or (fuel in tuple(f"minecraft:{wood}_planks" for wood in
                                    ("oak", "birch", "spruce", "dark_oak", "acacia", "jungle", "mangrove", "cherry"))
                    and (count == 1 or (raw["item"] == "minecraft:raw_iron" and count <= 3)))):
            raise PlanError("指定燃料只允许煤炭、木炭或原版木板；木板只可熔炼单件物品或最多三块粗铁")
    if "mob" in raw and (not isinstance(raw["mob"], str) or raw["mob"] not in QUARRY):
        raise PlanError("不能主动攻击该生物")
    if "item" in raw:
        identifier(raw["item"], RESOURCE)
    if "target" in raw:
        identifier(raw["target"])
    if "count" in raw:
        integer(raw["count"], 1, 16)
    if op == "run_code":
        if raw["language"] not in ("javascript", "python"):
            raise PlanError("run_code language 只能是 javascript 或 python")
        if not isinstance(raw["code"], str) or not raw["code"].strip() or len(raw["code"]) > 16384:
            raise PlanError("run_code code 必须是非空且不超过 16384 字符的字符串")
        integer(raw["timeout_seconds"], 5, 120)
        expected = list_of(raw["expected"], 8)
        if not expected:
            raise PlanError("run_code expected 至少需要一条谓词")
        raw = {**raw, "expected": [predicate(item) for item in expected]}
    return dict(raw)


def goal_facts(goal: dict) -> list[dict]:
    """The facts a goal is proven by.

    A single-item goal is one fact. A multi-item milestone (``all_of``) is
    proven collectively: each item may be produced by a different node, so the
    goal set is the union of the nodes proving any of the facts.
    """
    return list(goal["facts"]) if goal.get("kind") == "all_of" else [goal]


def compile_graph(raw: Any, initial: dict, goal: dict, *,
                  unavailable: Iterable[str] | None = None) -> list[dict]:
    """Compile the goal subgraph, choosing the first non-excluded `from_any` provider.

    `unavailable` supplies node IDs to exclude; IDs absent from this plan are ignored.
    Exclusions do not make an ambiguous implicit requirement unique, and `from`
    never falls back. Explicit requirements are not satisfied by initial evidence.
    `provider_options`, when present, records each `from_any` requirement's index,
    ordered options (including exclusions), and selected provider. `depends_on`
    contains only resolved edges. Selected cycles are errors, not fallback triggers.
    """
    excluded = set(unavailable) if unavailable is not None else set()
    fields(raw, {"schema_version", "nodes"})
    integer(raw["schema_version"], 1, 1)
    nodes: dict[str, dict] = {}
    for entry in list_of(raw["nodes"], MAX_NODES):
        fields(entry, {"id", "title", "requires", "produces", "actions", "done_when", "budget"})
        peer = identifier(entry["id"])
        title = entry["title"]
        if peer in nodes or not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
            raise PlanError("节点重复或标题无效")
        dependencies = []
        for requirement in list_of(entry["requires"], 8):
            fields(requirement, {"fact", "from", "from_any"}, {"fact"})
            item = {"fact": predicate(requirement["fact"])}
            if "from" in requirement:
                if "from_any" in requirement:
                    raise PlanError("依赖不能同时指定 from 和 from_any")
                item["from"] = identifier(requirement["from"])
            if "from_any" in requirement:
                options = [identifier(source) for source in list_of(requirement["from_any"], MAX_NODES - 1)]
                if not options or len(options) != len(set(options)):
                    raise PlanError("from_any 必须指定非空且不重复的来源列表")
                item["from_any"] = options
            dependencies.append(item)
        verified = [predicate(p) for p in list_of(entry["done_when"], 8)]
        produces = [predicate(p) for p in list_of(entry["produces"], 8)]
        actions = [action(step) for step in list_of(entry["actions"], 12)]
        if not verified or not actions:
            raise PlanError("节点必须有可执行动作，且产出必须由完成条件证明")
        # run_code-only nodes: produces may be empty (evidence is the contract).
        # Other nodes keep produces⊆done_when implication unchanged.
        _run_code_only = all(step["op"] == "run_code" for step in actions)
        if not (_run_code_only and not produces):
            if not produces or not all(any(implies(check, output) for check in verified) for output in produces):
                raise PlanError("节点必须有可执行动作，且产出必须由完成条件证明")
        budget = fields(entry["budget"], {"attempts", "seconds"})
        nodes[peer] = {
            "id": peer, "title": title.strip(), "requires": dependencies,
            "produces": produces, "done_when": verified, "actions": actions,
            "budget": {"attempts": integer(budget["attempts"], 1, 3), "seconds": integer(budget["seconds"], 10, 300)},
            "depends_on": [], "state": "pending", "step": 0, "attempts": 0,
        }
    goals = {peer for peer, node in nodes.items()
             if any(implies(output, requirement) for output in node["produces"]
                    for requirement in goal_facts(goal))
             or (node["actions"] and all(s["op"] == "run_code" for s in node["actions"])
                 and any(implies(done, requirement) for done in node["done_when"]
                         for requirement in goal_facts(goal)))}
    if not goals:
        raise PlanError("任务图没有能证明指定目标的节点")
    # Resolve fact candidates only after all executable nodes are registered.
    # A provider also becomes unavailable if its own prerequisite has no
    # available producer; the consumer may then select a different branch.
    sources = {peer: {} for peer in nodes}
    for peer, node in nodes.items():
        for index, requirement in enumerate(node["requires"]):
            fact = requirement["fact"]
            explicit = "from" in requirement or "from_any" in requirement
            if "from" in requirement:
                options = [requirement["from"]]
            elif "from_any" in requirement:
                options = requirement["from_any"]
            else:
                if evaluate(fact, initial):
                    continue
                options = [ident for ident, provider in nodes.items() if ident != peer
                           and any(implies(output, fact) for output in provider["produces"])]
                if len(options) != 1:
                    raise PlanError(f"节点 {peer} 的依赖缺失或来源不唯一")
            if explicit:
                for source in options:
                    if (source == peer or source not in nodes
                            or not any(implies(output, fact) for output in nodes[source]["produces"])):
                        raise PlanError(f"节点 {peer} 的依赖来源 {source} 不存在、自引用或不能证明所需事实")
            sources[peer][index] = options
    while True:
        blocked = {peer for peer, requirements in sources.items() if peer not in excluded
                   and any(all(source in excluded for source in options) for options in requirements.values())}
        if not blocked:
            break
        excluded.update(blocked)
    active = {peer: node for peer, node in nodes.items() if peer not in excluded}
    for peer, node in active.items():
        for index, options in sources[peer].items():
            selected = next(source for source in options if source not in excluded)
            node["depends_on"].append(selected)
            if "from_any" in node["requires"][index]:
                node.setdefault("provider_options", []).append({
                    "requirement_index": index, "options": list(options), "selected": selected,
                })
        node["depends_on"] = sorted(set(node["depends_on"]))
    ordered = []
    visited = set()
    while len(visited) < len(active):
        ready = [peer for peer, node in active.items() if peer not in visited and set(node["depends_on"]) <= visited]
        if not ready:
            raise PlanError("任务图存在循环依赖")
        for peer in ready:
            ordered.append(active[peer])
            visited.add(peer)
    ancestors = goals - excluded
    if not ancestors:
        raise PlanError("任务图没有可用的节点证明指定目标")
    for node in reversed(ordered):
        if node["id"] in ancestors:
            ancestors.update(node["depends_on"])
    return [node for node in ordered if node["id"] in ancestors]


def predicates(nodes):
    for node in nodes:
        yield from node["done_when"]
        yield from node["produces"]
        yield from (requirement["fact"] for requirement in node["requires"])


def bindings(nodes, targets):
    refs = {p["target"] for p in predicates(nodes) if p["kind"] in {"block_is", "frame_filled"}}
    refs.update(step["target"] for n in nodes for step in n["actions"] if "target" in step)
    if not refs <= targets.keys():
        raise PlanError("模型引用了本次观察之外的目标")
    return {ref: targets[ref] for ref in sorted(refs)}


def observed_targets(observation: dict, *, reachable_only: bool = False) -> dict:
    dimension = observation.get("dimension")
    if dimension not in tuple(DIMENSIONS):
        return {}
    blocks = observation.get("visible_blocks")
    if not isinstance(blocks, list):
        blocks = []
    targets = {}
    for block in [observation.get("target_block"), *blocks[:47]]:
        if reachable_only and isinstance(block, dict) and block.get("dig_reachable") is False:
            continue
        point = block.get("position") if isinstance(block, dict) else None
        if not isinstance(point, dict) or not all(type(point.get(k)) in (int, float) and abs(point[k]) <= 30_000_000 for k in "xyz"):
            continue
        target = {**{k: math.floor(point[k]) for k in "xyz"}, "dimension": dimension,
                  "name": str(block.get("name") or "")[:100]}
        if observation.get("backend") == "baritone" and block.get("station_site") is True:
            target["station_site"] = True
        if block.get("probe") is True and target["name"] in {"dirt", "grass_block"}:
            target["probe"] = True
        existing = next((key for key, found in targets.items()
                         if all(found[k] == target[k] for k in ("x", "y", "z", "dimension", "name"))), None)
        if existing is None:
            targets[f"block_{len(targets)}"] = target
        else:
            for flag in ("probe", "station_site"):
                if target.get(flag):
                    targets[existing][flag] = True
    return targets


def parse_plan(text: str) -> dict:
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    if len(text) > 48_000:
        raise PlanError("计划超过长度限制")
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise PlanError("模型未返回有效 JSON 计划") from exc
