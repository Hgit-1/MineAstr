"""建筑材料缺口 -> 补采计划的插件侧桥（线 B）。

闭环位置：mod 工作树的 ``tools/wish_plan.py`` 算出建筑需要什么
（``projection.materials`` / ``plan_doc.materials``），本模块把其中的
材料缺口展开成插件 ``task_runner`` 能执行的任务图 JSON：缺口来自哪里、
背包差多少、差的能不能由合成/熔炼从低级材料转换、转换不出来时要去
挖哪块已观察方块补采。没有真实背包就不发明物品，没有已观察目标
就不引用坐标，展开不出来就返回 ``{"blocked": 原因}`` 而不是空图。

模块边界：

* ``material_gap`` 只读 ``survival_tables``（配方/熔炼/掉落表），是纯函数；
* ``gather_plan`` 复用 ``survival_planner`` 的 ``craft_node`` /
  ``dig_nodes`` / ``place_node`` / ``fact`` / ``block_fact`` /
  ``observed_key`` / ``ore_key`` / ``best_tool`` 生成节点，不复制它们的
  拼装逻辑（熔炼节点在 planner 里没有独立 helper，按 ``goal_chain_plan``
  的同款结构组装）。本模块不 import 客户端、服务器或 runner 状态。

目标引用只用 ``targets`` 里已有的键（``task_graph.bindings`` 的契约）；
节点动作只用补采白名单 ``dig_block`` / ``collect_items`` / ``craft`` /
``furnace_process`` / ``place_block``。狩猎（``hunt``）不在补采白名单内：
缺口若只能靠猎杀补齐，返回 blocked 说明原因，而不是偷偷发 hunt 节点。
"""
from __future__ import annotations

try:  # 插件包内运行：与 survival_planner 同级相对导入。
    from . import survival_tables as tables
    from .survival_planner import (best_tool, block_fact, craft_node, dig_nodes,
                                   fact, observed_key, ore_key, place_node)
    _PLANNER_OK = True
except ImportError:  # pragma: no cover - 顶层导入路径（独立脚本/测试直跑单文件时）
    try:
        import survival_tables as tables  # type: ignore
        from survival_planner import (best_tool, block_fact, craft_node, dig_nodes,
                                       fact, observed_key, ore_key, place_node)  # type: ignore
        _PLANNER_OK = True
    except ImportError:  # material_gap 只依赖 tables，仍可用；gather_plan 会明确报错
        import survival_tables as tables  # type: ignore
        best_tool = block_fact = craft_node = dig_nodes = None  # type: ignore
        fact = observed_key = ore_key = place_node = None  # type: ignore
        _PLANNER_OK = False

__all__ = ["material_gap", "gather_plan"]

# 与 task_graph 的编译上限对齐（不在此处反向 import task_graph，保持纯函数边界）。
# 细则若变化，改 task_graph 时同步改这里。
_MAX_NODES = 32          # task_graph.MAX_NODES
_MAX_OBJECTIVE_FACTS = 8  # all_of 子谓词上限（task_graph.predicate 的 list_of(..., 8)）
_MAX_BATCH = 16          # craft/furnace_process 动作 count 上限（task_graph.action）
_MAX_DEPTH = 6           # 转换链递归深度上限，防表里出现环时无限展开

# 补采白名单（本模块只发这些 op）。hunt/eat/survey 等不在内。
GATHER_ACTIONS = frozenset(
    {"dig_block", "collect_items", "craft", "furnace_process", "place_block"})

# ---------------------------------------------------------------------------
# 极限模式安全钩子（hardcore）。
#
# 只留接口与判断，不扩大行为面；以下数值的细则待后续议，改动前先改这里并
# 同步 docs/build-materials.md：
#
# * 血量阈值 16 与 task_runner 的 CAVE_ENTER_HEALTH 对齐（独立成常量是为
#   了不反向依赖 runner 的加载状态）；血量未知（evidence 无 health 或不是
#   数值）时不触发——是否改 fail-closed 待后续议。
# * "洞穴/采矿类"补采的判定：目标显式 zone/area 标记为 cave/mine/
#   underground，或掉落来自 BLOCK_SOURCES 的矿物/石料（stone/deepslate/
#   各类 ore，经镐类工具开采）；surface 类指徒手可挖方块（原木、泥土、
#   沙、砾石、草方块，即 tables.HAND_DIGGABLE）。地表石面在现判定下归
#   mine 类（保守），按地表石面放行需要 targets 给出显式 zone 字段。
# * 夜间（evidence.time_of_day == "night"，大小写不敏感）只影响 hunt 类
#   缺口：降级为等待（blocked 原因写明夜间等待），白天以外的露天补采暂不
#   一并拒绝——是否更严待后续议。
# * 预算收紧：attempts 上限 1、seconds 上限 60。只影响本图，不改 tables。
# ---------------------------------------------------------------------------
HARDCORE_HEALTH_FLOOR = 16
HARDCORE_MAX_ATTEMPTS = 1
HARDCORE_MAX_SECONDS = 60
_MINE_ZONES = frozenset({"cave", "mine", "underground"})


class _Blocked(Exception):
    """展开失败的内部信号；gather_plan 捕获后转成 {"blocked": 原因}。"""


# ---------------------------------------------------------------------------
# 归一化：同一个 id 在两侧写法是 "oak_planks" 与 "minecraft:oak_planks"，
# 背包、蓝图、目标名三处都只认去前缀的小写形式。
# ---------------------------------------------------------------------------

def _norm(item) -> str:
    return str(item).removeprefix("minecraft:").strip().lower()


def _norm_inventory(inventory) -> dict[str, int]:
    """{itemId: count} -> {short_id: count}；前缀有无都可，重复键求和。"""
    if inventory is None:
        return {}
    if isinstance(inventory, dict) and isinstance(inventory.get("inventory"), dict) \
            and len(inventory) == 1:
        inventory = inventory["inventory"]  # 容忍 {inventory: {...}} 包裹
    if not isinstance(inventory, dict):
        raise ValueError("inventory 必须是 {itemId: count} 映射")
    out: dict[str, int] = {}
    for key, value in inventory.items():
        item = _norm(key)
        if not item:
            continue
        if type(value) is bool or not isinstance(value, (int, float)):
            raise ValueError(f"背包数量必须是整数：{key!r}={value!r}")
        if isinstance(value, float) and not float(value).is_integer():
            raise ValueError(f"背包数量必须是整数：{key!r}={value!r}")
        count = int(value)
        if count < 0:
            raise ValueError(f"背包数量不能为负：{key!r}={value!r}")
        if count:
            out[item] = out.get(item, 0) + count
    return out


def _cell_block(cell) -> str:
    """一格蓝图里取方块/物品名：block > item > name > material。"""
    if not isinstance(cell, dict):
        raise ValueError(f"蓝图格必须是对象：{cell!r}")
    for key in ("block", "item", "name", "material"):
        value = cell.get(key)
        if isinstance(value, str) and _norm(value):
            return _norm(value)
    raise ValueError(f"蓝图格缺少 block/item/name：{cell!r}")


def _blueprint_needs(blueprint_cells) -> dict[str, int]:
    """蓝图 -> {item: need}（按首次出现顺序）。

    接受三种 wish 侧口径（见 docs/build-materials.md 的字段约定）：
    聚合表 ``[{block, count}]``；逐格列表 ``[{block, offset}]``（每行 1 格）；
    映射 ``{block: count}`` 或 ``{坐标: {block, ...}}``；以及包裹
    ``{materials/needs: {...}}`` / ``{blocks/cells: [...]}``。
    """
    if blueprint_cells is None:
        return {}
    if isinstance(blueprint_cells, dict):
        for wrapper in ("materials", "need"):
            if isinstance(blueprint_cells.get(wrapper), dict) and len(blueprint_cells) == 1:
                return _blueprint_needs(blueprint_cells[wrapper])
        for wrapper in ("blocks", "cells"):
            if isinstance(blueprint_cells.get(wrapper), list) and len(blueprint_cells) == 1:
                return _blueprint_needs(blueprint_cells[wrapper])
        if blueprint_cells and all(isinstance(v, dict) for v in blueprint_cells.values()):
            return _blueprint_needs(list(blueprint_cells.values()))
        needs: dict[str, int] = {}
        for key, value in blueprint_cells.items():
            if type(value) is bool or not isinstance(value, (int, float)) \
                    or (isinstance(value, float) and not value.is_integer()) or value < 0:
                raise ValueError(f"蓝图数量必须是 非负整数：{key!r}={value!r}")
            if int(value):
                needs[_norm(key)] = needs.get(_norm(key), 0) + int(value)
        return needs
    if not isinstance(blueprint_cells, (list, tuple)):
        raise ValueError("blueprint_cells 必须是列表或 {block: count} 映射")
    needs = {}
    for cell in blueprint_cells:
        item = _cell_block(cell)
        count = cell.get("count", 1)
        if type(count) is bool or not isinstance(count, (int, float)) \
                or (isinstance(count, float) and not count.is_integer()) or count < 0:
            raise ValueError(f"蓝图格 count 必须是非负整数：{cell!r}")
        if int(count):
            needs[item] = needs.get(item, 0) + int(count)
    return needs


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


# ---------------------------------------------------------------------------
# material_gap：蓝图需求 vs 背包，标出可由合成/熔炼转换的缺口。
# ---------------------------------------------------------------------------

def _plank_species(stock: dict[str, int]) -> str:
    """通用 "planks" 落到哪个树种：先看背包木板，再看背包原木，最后 oak。"""
    for wood in tables.STARTER_WOODS:
        if stock.get(f"{wood}_planks"):
            return wood
    for wood in tables.STARTER_WOODS:
        if stock.get(f"{wood}_log"):
            return wood
    return tables.STARTER_WOODS[0]


def _convertible_row(item: str, need: int, have: int, stock: dict[str, int]):
    """一步转换注解：配方合成优先，其次熔炼；直接挖取类不算 convertible。"""
    short = need - have
    recipe = tables.RECIPES.get(item)
    if recipe is not None:
        per_batch = recipe["output"]
        batches = _ceil_div(short, per_batch)
        sources = []
        for material, per in recipe["materials"]:
            if material == "planks":
                material = f"{_plank_species(stock)}_planks"
            sources.append({"item": material, "count": per * batches})
        for branch in recipe.get("alternatives") or ():
            # 火把的「煤或木炭」：背包有哪种先认哪种，都没有时认煤（首选分支）。
            chosen = next((name for name, _amt in branch if stock.get(name)), branch[0][0])
            amount = next(amt for name, amt in branch if name == chosen)
            sources.append({"item": chosen, "count": amount * batches})
        return {"item": item, "need": need, "have": have, "short": short,
                "via": "craft", "batches": batches, "output_per_batch": per_batch,
                "station": recipe.get("station"), "sources": sources}
    smelt = tables.SMELT.get(item)
    if smelt is not None:
        chosen = next((name for name in smelt.get("inputs", ()) if stock.get(name)),
                      smelt["input"])
        return {"item": item, "need": need, "have": have, "short": short,
                "via": "smelt", "batches": short, "output_per_batch": 1,
                "station": "furnace",
                "sources": [{"item": chosen, "count": short}],
                "fuels": list(smelt.get("solid_fuels", ()))}
    return None


def material_gap(blueprint_cells, inventory) -> dict:
    """建筑材料缺口：蓝图需求减背包，并标注可转换的缺口。

    参数：
      blueprint_cells: ``[{block, count}]``、wish 逐格 cells
        ``[{block, offset}]``、``{block: count}`` 映射均可（见模块文档）；
      inventory: ``{itemId: count}``，``minecraft:`` 前缀有无都可。

    返回 ``{"missing": [{"item", "need", "have"}], "convertible": [...]}``：
      missing 只列 need > have 的物品（item 为去前缀 id）；
      convertible 是 missing 的子集，每项含 ``via``（craft/smelt）、
      ``batches``、``station`` 与覆盖 short 所需的源材料 ``sources``
      （[{item, count}]，按整批上取整）。直接挖取类（BLOCK_SOURCES /
      徒手方块）只进 missing，由 gather_plan 直接展开成挖掘节点。
    """
    need_map = _blueprint_needs(blueprint_cells)
    stock = _norm_inventory(inventory)
    missing = []
    convertible = []
    for item, need in need_map.items():
        have = stock.get(item, 0)
        if have >= need:
            continue
        missing.append({"item": item, "need": need, "have": have})
        row = _convertible_row(item, need, have, stock)
        if row is not None:
            convertible.append(row)
    return {"missing": missing, "convertible": convertible}


# ---------------------------------------------------------------------------
# gather_plan：把缺口展开成可执行任务图，或给出 blocked 原因。
# ---------------------------------------------------------------------------

def _evidence_inventory(evidence) -> dict[str, int]:
    """从 evidence 取背包：标准形状 {inventory: {...}}，或直接的计数映射。"""
    if evidence is None:
        return {}
    if not isinstance(evidence, dict):
        raise ValueError("evidence 必须是对象或 {itemId: count} 背包映射")
    inv = evidence.get("inventory")
    if isinstance(inv, dict):
        return _norm_inventory(inv)
    if evidence and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                         for v in evidence.values()):
        return _norm_inventory(evidence)
    return {}


def _gap_missing(gap) -> list[dict]:
    """归一化 gap 输入：material_gap 的输出，或裸 missing 列表/映射。"""
    if gap is None:
        return []
    if isinstance(gap, dict) and "missing" in gap:
        raw = gap["missing"]
    elif isinstance(gap, (list, tuple)):
        raw = list(gap)
    elif isinstance(gap, dict):
        raw = [{"item": k, "need": v} for k, v in gap.items()]
    else:
        raise ValueError("gap 必须是 material_gap 输出、missing 列表或 {item: need} 映射")
    out = []
    seen: dict[str, dict] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError(f"gap 条目必须是对象：{entry!r}")
        item = _norm(entry.get("item") or entry.get("block") or "")
        if not item:
            raise ValueError(f"gap 条目缺少 item：{entry!r}")
        need = entry.get("need", entry.get("count", 0))
        if isinstance(need, bool) or not isinstance(need, (int, float)) \
                or (isinstance(need, float) and not need.is_integer()) or need < 0:
            raise ValueError(f"gap 条目 need 必须是非负整数：{entry!r}")
        if item in seen:  # 同一物品多次出现按 need 取最大（都是总量口径）
            seen[item]["need"] = max(seen[item]["need"], int(need))
        else:
            seen[item] = {"item": item, "need": int(need)}
            out.append(seen[item])
    return out


def gather_plan(gap, evidence, targets, *, hardcore: bool = False) -> dict:
    """把材料缺口展开成任务图 JSON（objective + nodes[]），或 blocked。

    参数：
      gap: ``material_gap`` 的输出（只读其 missing，以当前 evidence 的
        背包为准重新核算是否仍缺）；也接受裸 missing 列表/{item: need}。
        若 gap 本身是 ``{"blocked": 原因}``，原样返回。
      evidence: 插件 evidence 形状 ``{inventory, health, time_of_day, ...}``
        或直接的背包计数映射；``inventory`` 键带不带 ``minecraft:`` 都可。
      targets: ``task_graph.observed_targets`` 的输出
        ``{key: {name, x, y, z, ...}}``；节点引用只用这些键。
      hardcore: 极限模式开关，语义见模块级 HARDCORE_* 注释与文档。

    返回三类：
      成功 ``{"schema_version": 1, "objective": 谓词, "nodes": [...]}``，
        可直接送 ``task_graph.compile_graph({"schema_version": 1,
        "nodes": nodes}, initial, objective)``（initial 为 evidence 加
        targets 的 blocks 映射，与 ``validate_candidate`` 的拼法一致）；
      空缺口 ``{"schema_version": 1, "objective": None, "nodes": []}``，
        调用方见 nodes 为空即无需补采，不要送 compile_graph；
      展开不出 ``{"blocked": 原因}``，原因指明缺哪种材料/工具/站点/
        可见方块，或极限钩子拒绝的理由。绝不返回没有节点的成功图。
    """
    if not _PLANNER_OK:  # pragma: no cover - 包内运行恒为 True
        raise ImportError("gather_plan 需要 survival_planner（包内相对导入）；"
                          "独立顶层加载 planner 时请走插件包路径")
    if isinstance(gap, dict) and gap.get("blocked"):
        return {"blocked": str(gap["blocked"])}
    if targets is None:
        targets = {}
    if not isinstance(targets, dict):
        raise ValueError("targets 必须是 {key: {name, ...}} 映射")
    missing = _gap_missing(gap)
    stock = _evidence_inventory(evidence)
    initial_stock = dict(stock)
    if not missing or all(stock.get(row["item"], 0) >= row["need"] for row in missing):
        return {"schema_version": 1, "objective": None, "nodes": []}
    if len(missing) > _MAX_OBJECTIVE_FACTS:
        return _blocked(f"缺口物品有 {len(missing)} 种，超过 all_of 目标上限 "
                        f"{_MAX_OBJECTIVE_FACTS} 种，请分批补采（细则待后续议）")

    evidence = evidence if isinstance(evidence, dict) else {}
    initial_evidence = {"inventory": {f"minecraft:{k}": v for k, v in initial_stock.items()}}
    health = evidence.get("health") if isinstance(evidence.get("health"), (int, float)) \
        and not isinstance(evidence.get("health"), bool) else None
    low_health = bool(hardcore and health is not None and health < HARDCORE_HEALTH_FLOOR)
    night = str(evidence.get("time_of_day") or "").strip().lower() == "night"

    nodes: list[dict] = []
    used_targets: set[str] = set()
    used_sites: set[str] = set()
    produced_by: dict[str, str] = {}       # item -> 最近生产节点 id
    station_by: dict[str, tuple] = {}      # 站点名 -> (放置键, 放置节点 id)
    counters: dict[str, int] = {}

    def _next_id(kind: str, item: str) -> str:
        key = f"{kind}_{item}"
        counters[key] = counters.get(key, 0) + 1
        return f"bm_{kind}_{item}_{counters[key]}"

    def _rename(new_nodes, new_ids):
        mapping = dict(zip((n["id"] for n in new_nodes), new_ids))
        for node in new_nodes:
            node["id"] = mapping[node["id"]]
            for req in node["requires"]:
                if req.get("from") in mapping:
                    req["from"] = mapping[req["from"]]
                if "from_any" in req:
                    req["from_any"] = [mapping.get(src, src) for src in req["from_any"]]
        nodes.extend(new_nodes)
        return new_nodes

    def _require(item: str, amount: int) -> dict:
        """材料需求：不够靠初始背包时显式 from 最近的生产节点。"""
        req = {"fact": fact(item, amount)}
        if amount > initial_stock.get(item, 0) and item in produced_by:
            req["from"] = produced_by[item]
        return req

    def _target_name(key) -> str:
        value = targets.get(key)
        return _norm(value.get("name")) if isinstance(value, dict) else ""

    def _visible_keys(names) -> list[str]:
        return [key for key in targets
                if key not in used_targets and _target_name(key) in names]

    def _dig_is_mine(item: str, key) -> bool:
        target = targets.get(key) if isinstance(targets.get(key), dict) else {}
        zone = str(target.get("zone") or target.get("area") or "").strip().lower()
        if zone in _MINE_ZONES:
            return True
        if target.get("surface") is True:
            return False
        if item in tables.HAND_DIGGABLE or _target_name(key) in tables.HAND_DIGGABLE:
            return False
        return True

    def _station(name: str):
        """站点键与（本图放置时的）来源节点；没有可用站点就 blocked。"""
        if name in station_by:
            return station_by[name]
        key = observed_key(targets, name)
        if key is not None:
            return key, None
        if stock.get(name, 0) > 0:
            site = next((k for k in targets
                         if k not in used_sites and _target_name(k) == "air"), None)
            if site is None:
                raise _Blocked(f"背包有{name}但没有可放置它的净空（缺少已观察的 air 目标）")
            used_sites.add(site)
            placed = _rename([place_node(name, site, f"放置{name}", fact(name))],
                             [_next_id("place", name)])
            station_by[name] = (site, placed[0]["id"])
            return site, placed[0]["id"]
        raise _Blocked(f"需要{name}站点：未观察到{name}方块，背包里也没有可放置的{name}")

    def _station_req(name: str, key, producer) -> dict:
        req = {"fact": block_fact(key, name)}
        if producer:
            req["from"] = producer
        return req

    def _pick_plank_species(amount: int) -> str:
        for wood in tables.STARTER_WOODS:
            if stock.get(f"{wood}_planks", 0) >= amount:
                return wood
        for wood in tables.STARTER_WOODS:
            if stock.get(f"{wood}_planks", 0) > 0:
                return wood
        for wood in tables.STARTER_WOODS:
            if stock.get(f"{wood}_log", 0) > 0:
                return wood
        for wood in tables.STARTER_WOODS:
            if observed_key(targets, f"{wood}_log") is not None:
                return wood
        return tables.STARTER_WOODS[0]

    def _resolve_dig(item: str, need: int, blocks) -> None:
        tool = None
        if item in tables.BLOCK_SOURCES:
            tool = best_tool(stock, item)
            if tool is None:
                raise _Blocked(f"缺少开采{item}所需的{tables.mining_tool(item)}（或更好）")
        keys = _visible_keys(set(blocks))
        short = need - stock.get(item, 0)
        plan_keys = keys[:short]
        if len(plan_keys) < short:
            raise _Blocked(f"可见方块不足：需要补 {short} 个{item}，"
                           f"已观察到可产出它的方块（{', '.join(blocks)}）只有 "
                           f"{len(keys)} 处可挖")
        prev_collect = None
        for key in plan_keys:
            if low_health and _dig_is_mine(item, key):
                raise _Blocked(
                    f"极限模式拒绝洞穴/采矿补采：血量 {health:g} < {HARDCORE_HEALTH_FLOOR} "
                    f"时只允许地表 collect 类补采，{item}（目标 {key}）被判定为 mine/cave 类"
                    f"（判定细则待后续议）")
            requires = [fact(tool)] if tool else []
            pair = dig_nodes(item, key, targets, initial_evidence, *requires)
            if pair is None:  # dig_nodes 对 None 目标返回 None，上面的可见性已排除
                raise _Blocked(f"目标 {key} 无法生成开采节点")
            cumulative = stock.get(item, 0) + 1
            pair[1]["produces"] = [fact(item, cumulative)]
            pair[1]["done_when"] = [fact(item, cumulative)]
            break_id = _next_id("break", item)
            collect_id = _next_id("collect", item)
            pair[1]["requires"][0] = {"fact": pair[1]["requires"][0]["fact"], "from": break_id}
            if prev_collect is not None and cumulative > 1:
                pair[0]["requires"].append(
                    {"fact": fact(item, cumulative - 1), "from": prev_collect})
            _rename(pair, [break_id, collect_id])
            used_targets.add(key)
            produced_by[item] = collect_id
            prev_collect = collect_id
            stock[item] = cumulative

    def _resolve_craft(item: str, need: int, depth: int) -> None:
        row = tables.RECIPES[item]
        # alternatives（火把的煤/木炭）：有库存或可见矿面的分支优先，缺省首支。
        alt_branch = None
        for branch in row.get("alternatives") or ():
            picked = next((name for name, _amt in branch
                           if stock.get(name, 0) > 0
                           or (name in tables.BLOCK_SOURCES
                               and ore_key(targets, name) is not None)), None)
            if picked:
                alt_branch = (picked, next(amt for name, amt in branch if name == picked))
                break
        if alt_branch is None and row.get("alternatives"):
            branch0 = row["alternatives"][0]
            alt_branch = (branch0[0][0], branch0[0][1])
        done_batches = 0
        prev_craft = None
        while stock.get(item, 0) < need:
            short = need - stock.get(item, 0)
            batches = min(_ceil_div(short, row["output"]), _MAX_BATCH)
            chunk_materials = []
            for material, per in row["materials"]:
                amount = per * batches
                if material == "planks":
                    material = f"{_pick_plank_species(amount)}_planks"
                _resolve(material, amount, depth + 1)
                chunk_materials.append((material, amount))
            if alt_branch:
                alt_name, alt_per = alt_branch
                _resolve(alt_name, alt_per * batches, depth + 1)
            requires = [_require(mat, amt) for mat, amt in chunk_materials]
            if alt_branch:
                requires.append(_require(alt_branch[0], alt_branch[1] * batches))
            if row.get("station"):
                skey, sproducer = _station(row["station"])
                requires.append(_station_req(row["station"], skey, sproducer))
            if prev_craft is not None and stock.get(item, 0) >= 1:
                requires.append({"fact": fact(item, stock[item]), "from": prev_craft})
            produced_fact = fact(item, stock.get(item, 0) + batches * row["output"])
            node = craft_node(item, produced_fact, batches=batches)
            craft_id = _next_id("craft", item)
            node["requires"] = requires
            _rename([node], [craft_id])
            for material, amount in chunk_materials:
                stock[material] = stock.get(material, 0) - amount
            if alt_branch:
                stock[alt_branch[0]] = stock.get(alt_branch[0], 0) \
                    - alt_branch[1] * batches
            stock[item] = produced_fact["count"]
            produced_by[item] = craft_id
            prev_craft = craft_id
            done_batches += batches

    def _resolve_smelt(item: str, need: int, depth: int) -> None:
        row = tables.SMELT[item]
        source = next((name for name in row.get("inputs", ()) if stock.get(name, 0) > 0),
                      row["input"])
        fuel = next((name for name in row["solid_fuels"] if stock.get(name, 0) > 0), None)
        if fuel is None and row.get("plank_fuel"):
            fuel = next((f"{wood}_planks" for wood in tables.STARTER_WOODS
                         if stock.get(f"{wood}_planks", 0) > 0), None)
        if fuel is None:
            raise _Blocked(f"熔炼{item}缺少燃料：需要 {'/'.join(row['solid_fuels'])}"
                           f"{'或木板' if row.get('plank_fuel') else ''}，背包里没有")
        plank_fuel = fuel.endswith("_planks")
        prev_smelt = None
        while stock.get(item, 0) < need:
            remaining = need - stock.get(item, 0)
            # 燃料规则与 task_graph.action 一致：固体燃料单批 <=8；木板燃料
            # 只能熔 1 件（粗铁例外 <=3）。
            if plank_fuel:
                chunk = min(remaining, 3) if item == "raw_iron" else 1
                fuel_amount = chunk
            else:
                chunk = min(remaining, 8)
                fuel_amount = 1
            if stock.get(fuel, 0) < fuel_amount:
                raise _Blocked(f"熔炼{item}燃料不足：{fuel} 需要 {fuel_amount}，"
                               f"背包只有 {stock.get(fuel, 0)}")
            _resolve(source, chunk, depth + 1)
            fkey, fproducer = _station("furnace")
            requires = [_station_req("furnace", fkey, fproducer),
                        _require(source, chunk), _require(fuel, fuel_amount)]
            if prev_smelt is not None and stock.get(item, 0) >= 1:
                requires.append({"fact": fact(item, stock[item]), "from": prev_smelt})
            produced_fact = fact(item, stock.get(item, 0) + chunk)
            node = {"id": "tmp", "title": f"熔炼{item}", "requires": requires,
                    "produces": [produced_fact], "done_when": [produced_fact],
                    "actions": [{"op": "furnace_process", "target": fkey,
                                 "item": f"minecraft:{source}", "count": chunk,
                                 "fuel": f"minecraft:{fuel}"}],
                    "budget": {"attempts": 2, "seconds": 180}}
            smelt_id = _next_id("smelt", item)
            _rename([node], [smelt_id])
            stock[source] = stock.get(source, 0) - chunk
            stock[fuel] = stock.get(fuel, 0) - fuel_amount
            stock[item] = produced_fact["count"]
            produced_by[item] = smelt_id
            prev_smelt = smelt_id

    def _resolve(item: str, need: int, depth: int = 0) -> None:
        if stock.get(item, 0) >= need:
            return
        if depth > _MAX_DEPTH:
            raise _Blocked(f"转换链过深：展开 {item} 已超过 { _MAX_DEPTH} 层，停止展开")
        if item in tables.HUNT:
            if hardcore and night:
                raise _Blocked(
                    f"极限模式夜间等待：{item} 属于 hunt 类补采，夜间降级为等待，"
                    f"天亮后重试（夜间露天补采细则待后续议）")
            raise _Blocked(f"{item} 只能通过狩猎获得，hunt 动作不在补采白名单"
                           f"（dig_block/collect_items/craft/furnace_process/place_block）内")
        if item in tables.RECIPES:
            _resolve_craft(item, need, depth)
        elif item in tables.SMELT:
            _resolve_smelt(item, need, depth)
        elif item in tables.BLOCK_SOURCES:
            _resolve_dig(item, need, tables.BLOCK_SOURCES[item])
        elif item in tables.HAND_DIGGABLE:
            _resolve_dig(item, need, (item,))
        else:
            raise _Blocked(f"未登记的来源：{item} 不在配方表、熔炼表、掉落表或徒手方块表里")

    try:
        for row in missing:
            _resolve(row["item"], row["need"])
    except _Blocked as exc:
        return {"blocked": str(exc)}

    if not nodes:  # 展开到这里说明已满足（前面的空缺口检查之后无缺口）
        return {"schema_version": 1, "objective": None, "nodes": []}
    if len(nodes) > _MAX_NODES:
        return {"blocked": f"展开后有 {len(nodes)} 个节点，超过任务图上限 "
                            f"{_MAX_NODES}，请缩小缺口或补足背包后重试"}
    for node in nodes:
        for step in node["actions"]:
            if step["op"] not in GATHER_ACTIONS:  # 理论上不会发生，守住白名单契约
                return {"blocked": f"内部错误：节点动作 {step['op']} 不在补采白名单"}
    if hardcore:
        for node in nodes:
            node["budget"]["attempts"] = min(node["budget"]["attempts"],
                                               HARDCORE_MAX_ATTEMPTS)
            node["budget"]["seconds"] = min(node["budget"]["seconds"],
                                              HARDCORE_MAX_SECONDS)

    facts = [fact(row["item"], row["need"]) for row in missing]
    objective = facts[0] if len(facts) == 1 else {"kind": "all_of", "facts": facts}
    return {"schema_version": 1, "objective": objective, "nodes": nodes}


def _blocked(reason: str) -> dict:  # 供早期出口复用
    return {"blocked": reason}
