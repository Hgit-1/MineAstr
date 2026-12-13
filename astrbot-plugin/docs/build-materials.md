# 生存材料获取 → 建设闭环（线 B）：插件侧材料缺口桥

本文档描述插件侧 `build_materials.py` 的闭环位置、API 签名、极限钩子语义，
以及与 mod 工作树 `tools/wish_plan.py` 的字段约定。本任务只做插件侧的
「材料缺口 → 补采计划」桥，不修改 mod 工作树文件，调用方（主代理/runner）
负责在 wish_plan 输出与本模块之间做字段搬运（见 §5）。

## 1. 闭环流程

```
wish_plan.plan()                       （mod 侧，不在本任务改动内）
  └─ projection.materials（{block: count}）+ scaffold 材料
        │  调用方搬运：need = projection.materials + scaffold.materials
        ▼
build_materials.material_gap(blueprint_cells, inventory)
  └─ {missing: [{item, need, have}], convertible: [...]}
        │  背包有变化时以当前 evidence 为准重新核算（见 gather_plan）
        ▼
build_materials.gather_plan(gap, evidence, targets, hardcore=False)
  ├─ 成功：{"schema_version": 1, "objective": 谓词, "nodes": [...]}
  │    └─ task_graph.compile_graph({"schema_version": 1, "nodes": nodes},
  │         initial, objective)  （initial 的拼法与 validate_candidate 一致）
  ├─ 空缺口：{"schema_version": 1, "objective": None, "nodes": []}
  └─ 展开不出：{"blocked": 原因}（不是空图，调用方据此换区/等待/上报缺口）
```

补采完成后由 runner 正常重观察，下一轮再算 gap，直到 `missing` 为空，
再回到 wish 的放置序列走建设部分；本模块不负责放置建筑方块本身
（`place_block` 在本图里仅用于放置工作台/熔炉等站点）。

## 2. material_gap 签名与语义

```python
material_gap(blueprint_cells, inventory) -> dict
```

- `blueprint_cells` 接受四种口径（归一化后 item 均为去 `minecraft:` 前缀的小写 id）：
  - 聚合表 `[{"block": "oak_planks", "count": 10}]`（`item` 同义，计数缺省 1）；
  - wish 逐格 cells `[{"block": "oak_log", "offset": [0, 0, 0]}, ...]`（每行 1 格）；
  - 映射 `{block: count}` 或 `{坐标: {block, ...}}`；
  - 单键包裹 `{"materials": {...}}` / `{"need": {...}}` / `{"blocks"|"cells": [...]}`。
- `inventory` 为 `{itemId: count}`，`minecraft:` 前缀有无都可，重复键求和；
  也接受 `{"inventory": {...}}` 包裹。数量必须是整数（bool 不算），负数报错。
- 返回 `{"missing": [{"item", "need", "have"}], "convertible": [...]}`：
  - `missing` 只列 `need > have` 的物品，顺序为蓝图首次出现顺序；
  - `convertible` 是 `missing` 的子集：配方（`RECIPES`）合成标 `via="craft"`，
    熔炼（`SMELT`）标 `via="smelt"`，并给出 `batches`、`output_per_batch`、
    `station`、覆盖 short 所需的源材料 `sources`（`[{"item", "count"}]`，
    按整批上取整，如原木→木板 1 根 4 块）。火把的煤/木炭 alternatives 按
    背包有哪种先认哪种；熔炼另带 `fuels` 列表。
  - 直接挖取类（`BLOCK_SOURCES` 掉落、`HAND_DIGGABLE` 徒手方块）只进
    `missing`，不进 `convertible`，由 `gather_plan` 直接展开挖掘节点。

## 3. gather_plan 签名与语义

```python
gather_plan(gap, evidence, targets, *, hardcore=False) -> dict
```

- `gap`：`material_gap` 输出（只读其 `missing`；真正是否仍缺以当前
  `evidence` 的背包重新核算为准），也接受裸 missing 列表或 `{item: need}`；
  若 gap 本身是 `{"blocked": 原因}`，原样返回。
- `evidence`：插件 evidence 形状 `{"inventory": {...}, "health": ..., "time_of_day": ...}`
  或直接的背包计数映射（键带不带 `minecraft:` 都可）。
- `targets`：`task_graph.observed_targets(...)` 的输出
  `{"block_0": {"name": "oak_log", "x": .., "y": .., "z": .., ...}}`。
  节点目标引用只用这些键，未观察的目标不会被引用。
- 节点只用补采白名单动作：`dig_block` / `collect_items` / `craft` /
  `furnace_process` / `place_block`；`requires`/`produces` 为现有谓词
  （`inventory_at_least`、`block_is`）。节点拼装复用 `survival_planner`
  的 `craft_node` / `dig_nodes` / `place_node` / `fact` / `block_fact` /
  `observed_key` / `ore_key` / `best_tool`，熔炼节点沿用
  `goal_chain_plan` 的同款结构（planner 没有独立 helper）。
  多块同类方块逐块规划、产量链式衔接（第 n 次拾取证明 `count+n`），
  同一已观察方块只挖一次；工具要求用 `best_tool` 选实际持有或更好的镐。
- 批量约束与 `task_graph` 编译上限对齐：合成/熔炼单节点 count ≤ 16
  （熔炼固体燃料单批 ≤ 8、木板燃料单件、粗铁 ≤ 3，与 `action()` 的
  燃料规则一致），转换链深度 ≤ 6，总节点 ≤ 32，缺口物品种类 ≤ 8
  （all_of 子谓词上限）。
- 空缺口返回 `{"schema_version": 1, "objective": None, "nodes": []}`，
  调用方见 `nodes` 为空即无需补采，不要送 `compile_graph`。
- 展开不出（来源未登记、可见方块不足、缺工具、缺站点或净空、hunt 类
  缺口不在白名单内等）返回 `{"blocked": 原因}`，绝不返回空节点成功图。

站点处理与 planner 一致：已观察到站点方块直接用；背包里有则在已观察
`air` 净空上 `place_block`；都没有则 blocked（不臆造站点）。

## 4. 极限模式安全钩子（hardcore）语义

`hardcore=False`（默认）时钩子完全不触发。`hardcore=True` 时在展开与
后处理阶段收紧，只留接口与判断，细则如下（标「待后续议」处后续改动前
先改 `build_materials.py` 中 `HARDCORE_*` 常量与注释并同步本文档）：

| 规则 | 当前语义 | 细则状态 |
| --- | --- | --- |
| 低血量禁洞采 | `evidence.health < 16` 时判定为 mine/cave 类的目标被拒绝（整图 blocked，原因写明血量与阈值）；地表 collect 类（徒手方块：原木/泥/沙/砾石/草方块）仍放行 | 阈值 16 与 runner 的 `CAVE_ENTER_HEALTH` 对齐但独立成常量；血量未知时不触发（fail-open），是否 fail-closed 待后续议 |
| mine/cave 判定 | target 显式 `zone`/`area` ∈ {cave, mine, underground} 以显式字段为准（`surface: true` 可覆盖默认判定）；否则按产出分类：徒手方块为 surface，矿物/石料掉落（经镐开采）为 mine。地表石面在现判定下归 mine —— 要按地表石面放行需在 targets 给显式 zone | 细则待后续议 |
| 夜间禁猎采 | `evidence.time_of_day == "night"`（大小写不敏
...[truncated 1790 chars]| 夜间禁猎采 | `evidence.time_of_day == "night"`（大小写不敏感）时 hunt 类缺口降级为等待（blocked 原因写明夜间等待）；其余露天补采暂不一并拒绝 | 夜间露天长途补采是否更严，细则待后续议 |
| 预算收紧 | 全部补采节点 attempts 上限 1、seconds 上限 60 | 上限数值细则待后续议 |

注意语义边界：hunt 动作不在补采白名单内（见 §3），所以夜间钩子实际只改变
blocked 原因的措辞（“夜间等待”vs“不在白名单”）。等 hunt 补采进白名单时，
应改为把 hunt 节点降级为等待节点并同步修订本节。

## 5. 与 mod 侧 wish_plan 的对接字段约定

mod 侧 `tools/wish_plan.py`（auto-build/par-build 两工作树同名文件内容略有差异，
以下以 auto-build 版的 `plan()` 输出为准）算出的 plan_doc 关键字段：

- `plan_doc["projection"]["materials"]`：建筑材料聚合表 `{block: count}`；
- `plan_doc["projection"]["blocks"]`：逐格列表，每行含 `block` 与 `offset`；
- `plan_doc["materials"]`：`material_gap(need, inventory)` 的结果
  （`need`/`have`/`short`/`craftable`/`steps`/`gather`/`missing`/`needs_table`/`route`），
  其中 `need` 已把 scaffold 材料并入 `projection.materials`；
- `plan_doc["materials"]["tools"]`：`tool_requirements(need, inventory)`（工具/站点提示行）；
- `plan_doc["materials"]["scaffold"]` / `["scaffold_gap"]`：脚手架材料与缺口。

插件侧对接约定（调用方搬运，本模块不读 plan_doc 原样）：

| wish_plan 字段 | 插件侧入参 | 说明 |
| `projection.materials`（+ scaffold 材料） | `material_gap` 的 `blueprint_cells` | 映射口径直接接受；逐格口径传 `projection.blocks` 亦可 |
| 运行时背包 `{itemId: count}` | `material_gap` 的 `inventory` | 前缀有无都可，与 wish_plan 的 CLI 背包口径兼容 |
| `materials.short/gather/missing` | 仅作对照，不直接喂 `gather_plan` | 插件侧表（`survival_tables`）与 mod 侧 registry 是两套口径，`gather_plan` 以 `material_gap` 输出（或其 missing）为准重新核算 |
| `materials.tools[].item/requires` | 工具提示 | 插件侧工具门槛以 `MINING_TOOL` + `best_tool` 为准（能用更好档位），与 wish_plan 文本提示互补不代偿 |
| `plan_doc["targets"]`（坐标字符串键） | ❌ 不可直接作 `targets` | wish_plan 的 target 是 `"x,y,z"` 坐标串，插件图需要 `observed_targets` 的键（`block_0` 等）+ 名字/坐标结构；未观察到的格子不能引用，搬运时须按当轮观察重新绑定 |

命名归一化约定：两侧 id 一律归一到去 `minecraft:` 前缀的小写形式
（如 `oak_planks`）；方块名与物品名在建筑材料里同名同数，插件侧不作区分。

## 6. 未决问题

- plan_doc 的 `targets` 坐标串键与插件 `observed_targets` 键的绑定
  转换尚未实现（归调用方）：同一格 wish 侧按坐标、插件侧按 block_N，
  且插件侧只能引用当轮已观察目标，未观察格需重观察后再规划。
- `hardcore` 钩子细则待后续议（见 §4）：血量未知是否 fail-closed、
  地表石面 zone 口径、夜间露天补采更严的判定、预算上限数值。
- hunt 类缺口（`HUNT` 掉落）不在补采白名单内：需要猎杀补齐的材料
  目前只会 blocked；若要纳入，须先改白名单与夜间降级语义。
- 通用 "planks" 树种在蓝图里以具体树种命名（如 `oak_planks`）时，
  转换链严格按该树种（oak_log→oak_planks）；蓝图若只写 planks 类
  泛称需调用方先展开到具体树种。
- 两侧 gap 字段同名异义：wish_plan 的 `plan_doc["materials"]` 下还有
  `missing` 子字段（路线 A 的不可得输入），与本模块的 missing 不是同一口径，
  搬运时勿混用。
