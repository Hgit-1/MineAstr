# MineAstr 取铁 / 取钻技能库设计

本文是设计文档，不含源码改动。目标：把 MineAstr 现有的白名单 op、`task_graph` 声明式计划、`task_runner` 调度与 `survival-actions` 的执行回执，整理成一套**可复用、可切换、不写死**的技能库，并明确哪些部分可以由小模型接管、哪些必须留在规则里。

配套文档：`docs/odyssey-review.md`（Odyssey 核实与三栏对比）。本文术语与该文档及 `docs/learning-escalation-policy.md` 保持一致。

---

## 0. 现状基线（设计必须落在这上面）

| 层 | 位置 | 已有能力 |
|---|---|---|
| 动作白名单 | `task_graph.py` `ACTIONS` | **26 个 op**：10 个坐标动作（`goto/dig_block/place_block/furnace_process/build_portal/ignite_portal/enter_portal/insert_eye/fill_bucket/pour_water`）+ 16 个非坐标动作（`craft/collect_items/eat/equip_best/hunt/barter/follow_eye/dragon_fight/explore/survey_terrain/soil_staircase/stair_exit/cave_enter/cave_inspect/cave_exit/mine_descent`） |
| 计划表示 | `task_graph.py` | `{schema_version:1, objective, nodes[]}`；节点字段 `id/title/requires/produces/done_when/actions/budget`；`requires` 支持 `from` 与有序 `from_any`；编译时环检测；`MAX_NODES=32` |
| 证据 | `task_graph.predicate/evaluate` | `inventory_at_least` / `block_is` / `milestone` / `dimension_is` / `frame_filled`；由服务端 `evidence` 通道按 tick/epoch 新鲜度提供 |
| 执行 | `auto-survival-mod/src/agent/survival-actions.js` | `executeSurvivalAction(bot, type, args, options)`，18 个生存 op；每个 op 返回结构化回执（`position/target/stop_reason/can_continue/depth/stone_exposed/...`） |
| 健康闸门 | `survival-policy.js` | 进洞 16、停止开采 12、撤离 8、危急 6；`hazardStop()` 单点决策 |
| 预算 | `task_runner.py` | `MAX_REPLANS=160`、`MAX_UNPRODUCTIVE=10`、`MAX_SURVEYS=24`、`MAX_SITE_BLOCKS=2`、`MAX_RELOCATIONS=2`、`MAX_IRON_PROBES=8`；节点级 `budget{attempts 1..3, seconds 10..300}` |
| 打分器 | `src/agent/policy-scorer.js` + `ml/` | ~1.5 万参数 JSON MLP，只在 `explore()` 的 8 邻域候选上重排；默认关闭；6 种 `FALLBACK` |

**结论**：MineAstr 缺的不是动作，而是**动作之间的"技能"这一层**——现在配方、工具需求、方块↔掉落三件事散落在 `survival_planner.iron_plan()` 的 Python 分支里，加一种矿就要改代码。技能库要解决的就是这个。

---

## 1. 设计原则

1. **技能 = 白名单 op + 前置事实 + 产出事实 + 证据 + 预算 + 回退**。六个字段缺一不可；没有证据的技能不算技能（Odyssey 的 70/183 个 `chat + return` 就是反面教材，见 `odyssey-review.md` §4.1）。
2. **技能是数据，不是代码**。技能表用 JSON/常量表描述，调度器读表执行；模型永远只能引用表里的 id，不能新增 id，也不能写坐标。
3. **证据只有服务端算数**。技能自报"我做完了"一律无效；`inventory_at_least` / `block_is` 命中才算 `verified`。
4. **停止原因是结果，不是异常**。`low_health`、`depth_limit`、`no_safe_cut` 必须能被上层区分并路由到不同回退，不能统一当失败。
5. **可切换**：同一产出允许多个提供者，用 `from_any` 按顺序试；被排除的提供者记入 `unavailable`，不重试同一个。

---

## 2. 术语与现有对象的映射

| 本文术语 | 现有对象 | 说明 |
|---|---|---|
| 原子技能 | 一个白名单 op | 26 个，见 §3 |
| 组合技能 | 一张 `nodes[]` 子图 | 有 `objective`（`produces` 收敛到它） |
| 技能实例 | `nodes[i]` + 绑定的 `targets[id]` | 同一技能可实例化多次，id 不同 |
| 前置条件 | `requires[].fact` | 事实，不是"上一步是谁" |
| 产出 | `produces[]` | 事实；`from_any` 用它匹配 |
| 成功判定 | `done_when[]` | 与 `produces` 通常相同，但**可以更严** |
| 回执 | op 的返回值 | 地形类技能的唯一成功依据（见 §3.1 说明） |
| 回退 | `from_any` 的下一个候选 / 固定补偿技能 | 见 §3 的"回退"列 |

### 一条必须说清的规则

`task_runner` 在推进节点时对**地形节点和 survey 节点跳过 `done_when` 检查**（`if not (node.get("survey") or node.get("terrain"))`），它们靠 `_terrain_finished()` 把回执翻译成 `done/blocked`，产出再由服务端背包/方块证据二次核验。

所以：

- **地形类技能（`soil_staircase/mine_descent/stair_exit/cave_enter/cave_inspect/cave_exit/survey_terrain`）的 `done_when` 为空**，成功 = `state == "completed"` 且回执字段自洽；
- **物品类技能（`craft/dig_block/collect_items/place_block/furnace_process`）必须有 `done_when`**，成功 = 服务端证据命中。

这是现有实现的事实约束，设计不得违反。

---

## 3. 原子技能表

### 3.1 地形 / 生存类（18 个，走 `executeSurvivalAction`）

失败分类缩写：

| 代号 | 含义 | 典型 `stop_reason` |
|---|---|---|
| `HAZ` | 危险，必须离开 | `low_health`、`liquid_ahead`、`steep_drop`、`lava_near`、`water_near`、`hostile_near`、`evacuate` |
| `SITE` | 该点作废，可换点 | `depth_limit`、`sand_below`、`no_safe_cut` |
| `PRE` | 前置不满足 | 缺镐、缺路线、血量不足进洞、已有未退出路线 |
| `TGT` | 目标消失/改变 | 目标已离开视野、方块已变、洞口改变 |
| `BUD` | 预算耗尽 | 步数/秒数到上限 |
| `NAV` | 移动失败 | `walk_failed`、未抵达落脚点 |

| # | 技能 id | 实现 | 前置条件 | 参数 | 成功判定（回执/证据） | 失败分类 | 回退 |
|---|---|---|---|---|---|---|---|
| 1 | `survey_terrain` | `executeSurvivalAction('survey_terrain')` | 在地面；主世界 | `seek ∈ {wood, stone, iron_ore, coal_ore}` | **弱定义**：动作返回即算"完成"（没有可核验产出），新目标/`cave_entrance` 由回执带入 `targets`；无论完成或失败都会 `surveys+1` | `BUD`/`NAV`/`TGT` | `surveys` 达 `MAX_SURVEYS=24` → `stop` |
| 2 | `explore` | `executeSurvivalAction('explore')` | 同上；`seek` 必填 | `seek` | 同 1，但允许更长行程 | `BUD`/`NAV`/`HAZ` | 回 `survey_terrain` 或 `stop` |
| 3 | `soil_staircase` | `executeSurvivalAction('soil_staircase')` | `digSoil`；`onGround`；主世界；无在用台阶路线；同点 5 格内未挖过；无已持久化路线 | 无 | 回执 `position/target/stone_block/depth/stone_exposed`；`depth ≤ 4` | `SITE`(`depth_limit`/`sand_below`/`no_safe_cut`)、`HAZ`、`PRE` | `SITE` → `site_blocks+1`、`terrain_surface_retry=True`、回 `survey_terrain(seek=stone)`；`HAZ` → `stair_exit` |
| 4 | `mine_descent` | `executeSurvivalAction('mine_descent')` | `digSoil`；`onGround`；主世界；有石镐；已有台阶路线或允许新建 | 无 | 回执 `position/target/can_continue/stop_reason`；`points ≤ 24` | `SITE`、`HAZ`、`NAV`、`PRE` | `HAZ` → `stair_exit`；`SITE` → `stair_exit` + `relocations+1`；`can_continue=false` → 不再续挖 |
| 5 | `stair_exit` | `executeSurvivalAction('stair_exit')` | 有台阶回程路线；或在地表可见天光（可直接判定已返回） | 无 | 回执 `stop_reason == 'surface_reached'`，或 `recovered == true` | `PRE`(无路线且无锚点)、`NAV`、`HAZ` | 无路线 → 持久化锚点 → `emergencyAscent`（≤24 级）；全部失败 → `stop` 并如实报"没有可用的原路返回记录" |
| 6 | `cave_enter` | `executeSurvivalAction('cave_enter')` | 血量 ≥ 16；`onGround`；无在用洞内路线 | 无 | 回执 `position`（洞内落脚点）+ `entrance` | `PRE`(血量/已有路线)、`TGT`、`NAV` | 换洞口（`explored_caves` 去重，32 个上限）；全部失败 → `survey_terrain` |
| 7 | `cave_inspect` | `executeSurvivalAction('cave_inspect')` | 已进入且有洞内路线 | 无 | 回执 `target`（贴壁矿坐标）或 `can_continue`；`inspectionSteps` 计步 | `HAZ`、`BUD`（8 步/24 步）、`PRE`(无路线) | `target` 有值 → 交 `dig_block`；`can_continue=true` → 再 `cave_inspect`；否则 `cave_exit` |
| 8 | `cave_exit` | `executeSurvivalAction('cave_exit')` | 有洞内路线 | 无 | `stop_reason == 'surface_reached'` | `PRE`、`NAV`、`HAZ` | 允许换出口（登记为新锚点）；全部失败 → `stop` |
| 9 | `hunt` | `executeSurvivalAction('hunt')` | 有可见目标；有武器（否则 `equip_best`） | `mob ∈ QUARRY`（cow/pig/chicken/sheep/rabbit/blaze/enderman/skeleton/spider） | 掉落物经 `collect_items` 进背包 | `TGT`、`HAZ`、`PRE` | 放弃并 `survey_terrain`；洞内不主动开战 |
| 10 | `barter` | `executeSurvivalAction('barter')` | 可见猪灵；≥1 金锭 | 无 | 8.5 s 后 `collect_items` 拾取 | `TGT`、`PRE` | 放弃 |
| 11 | `follow_eye` | `executeSurvivalAction('follow_eye')` | 有末影之眼 | 无 | 到达要塞（`milestone` 或 `block_is`） | `TGT`、`BUD` | 再投眼；眼不足 → `craft` |
| 12 | `dragon_fight` | `executeSurvivalAction('dragon_fight')` | 在末地；有装备 | 无 | `milestone: dragon_defeated` | `HAZ`、`PRE` | 撤离并重试，受 `budget.attempts` 限 |
| 13 | `build_portal` | `executeSurvivalAction('build_portal')` | ≥10 黑曜石；有框架位置 | `target`（base 坐标） | `frame_filled` / `block_is` | `PRE`、`TGT` | 放弃并回 `craft`/`dig_block` |
| 14 | `ignite_portal` | `executeSurvivalAction('ignite_portal')` | 目标是黑曜石；有打火石 | `target` | 传送门方块出现（`block_is`） | `PRE`、`TGT` | 重放一次；再失败 `stop` |
| 15 | `enter_portal` | `executeSurvivalAction('enter_portal')` | 传送门已激活 | `target` | `dimension_is` 变化 | `PRE`、`NAV` | 重试 1 次 |
| 16 | `insert_eye` | `executeSurvivalAction('insert_eye')` | 目标是空 `end_portal_frame` | `target` | `frame_filled` 含该 target | `TGT`、`PRE` | 逐槽重试；缺眼 → `craft` |
| 17 | `fill_bucket` | `executeSurvivalAction('fill_bucket')` | 目标是水；有桶 | `target` | `inventory_at_least(water_bucket,1)` | `TGT`、`PRE` | 放弃 |
| 18 | `pour_water` | `executeSurvivalAction('pour_water')` | 目标上方是空气、非禁地、非下界 | `target` | `block_is(target, water)` | `PRE`、`TGT` | 放弃 |

> 补充一：`survey_terrain` 在 `validate_candidate` 里**必须带 `seek`**（`seek ∈ {wood, stone, iron_ore, coal_ore}`），否则计划被判非法。理由是防止"无限转圈"，这也是 `MAX_SURVEYS` 之外的第二个闸门。
>
> 补充二：`explore` 与 `survey_terrain` 的权限不同：**模型候选计划里出现 `explore` 会被直接拒绝**（`if any(step["op"] == "explore" ...)` → `PlanError`），它只由本地兜底节点 `survey(mark, evidence, seek)` 使用。设计上应把 `explore` 视为"内部技能"，不进模型可选的技能表。

### 3.2 物品 / 移动类（8 个，由 agent 侧 op 处理）

| # | 技能 id | 实现 | 前置条件 | 参数 | 成功判定（证据） | 失败分类 | 回退 |
|---|---|---|---|---|---|---|---|
| 19 | `dig_block` | `human-actions` 的 `dig_block`，经 `navigationAllowDigging` 校验 | `target` 是本轮观察到的方块 id；同位未被拒过；有支撑、有视线、非保护方块 | `target`，可选 `probe: true` | `block_is(target, air)` | `TGT`（方块已变）、`PRE`（保护/无支撑/无视线）、`BUD` | 记入 `rejected_sites`，回 `collect_items` 或 `survey_terrain` |
| 20 | `collect_items` | 原版拾取 + 掉落物观察 | 掉落物在 8 格内；背包有余量 | `item`, `count ≤ 16`, `radius=8` | `inventory_at_least(item, n)` | `TGT`（掉落物消失）、`BUD` | 再 `dig_block` 补一个；连续 2 次失败 → `survey_terrain` |
| 21 | `craft` | 原版合成（含 2×2） | 材料齐；需要工作台的配方须有可见工作台 | `item`, `count ≤ 16` | `inventory_at_least(item, n)` | `PRE`（材料/工作台）、`BUD` | 回提供材料的 `craft`/`dig_block` |
| 22 | `place_block` | 原版放置 | 背包有该方块；`target` 是空气且有相邻参考方块 | `target`, `item` | `block_is(target, item)` | `PRE`、`TGT` | 换站点（`findSuitablePosition` 语义）后重试 1 次 |
| 23 | `furnace_process` | 熔炉开窗 + 投料 + 等产出 | 目标是可见熔炉；有输入物；有燃料（煤/炭 ≤8 或 1 块木板） | `target`, `item`, `count ≤ 16`, 可选 `fuel` | `inventory_at_least(产出, n)` | `PRE`（无燃料/非有效输入）、`TGT`（熔炉消失）、`BUD` | 补燃料（`wood`）后重试；仍失败 → `stop` 并报"熔炼未完成" |
| 24 | `goto` | 寻路 | 目标可达；目标在本轮观察内 | `target` | 到达半径内（回执 `position`） | `NAV`、`TGT` | 重试 1 次；失败回 `survey_terrain` |
| 25 | `eat` | 进食 | 背包有食物；饥饿 < 20 | 无 | `food` 上升（evidence 字段） | `PRE` | `hunt` 补食物 |
| 26 | `equip_best` | 装备最优工具/护甲 | 背包有对应物品 | 无 | 手持/护甲变化（回执） | `PRE` | `craft` 补工具 |

**26 个原子技能 = 18 生存 + 8 物品/移动**，与 `task_graph.ACTIONS` 一一对应。这是"原子"的唯一定义：**不在 `ACTIONS` 里的东西不是技能**。

### 3.3 agent 内部动作（不是技能，不进计划）

`sleep`、`pickup_item`、`inspect_entity`、`consume`、导航子步骤——它们在 `index.js` 里可派发，但**不在 `ACTIONS` 白名单**，模型不能引用。技能库不为其建条目，避免计划层出现无法静态校验的 id。

---

## 4. 组合技能

### 4.1 例 1：`cobble_to_stone_pickaxe` —— 取 3 圆石并合成石镐

现状对应：`survival_planner.iron_plan()` 里 `stone_plan()` + `craft("stone_pickaxe", ...)`，节点 id 为 `tools_break_cobblestone` / `tools_cobblestone` / `tools_crafting_table` / `tools_stick` / `tools_stone_pickaxe`。

```
objective: inventory_at_least(minecraft:stone_pickaxe, 1)
nodes:
  tools_break_cobblestone   [terrain? no]  requires: block_is(<stone target>, stone|cobblestone)
                                            actions: dig_block(target=<stone target>)
                                            done_when: block_is(<stone target>, air)
  tools_cobblestone         requires: [{fact: block_is(<stone target>, air)}]
                            actions: collect_items(minecraft:cobblestone, 1)
                            done_when: inventory_at_least(minecraft:cobblestone, 3)
  tools_stick               requires: inventory_at_least(<plank>, 2)
                            actions: craft(minecraft:stick, 1)        # 1 次合成出 4 根
                            done_when: inventory_at_least(minecraft:stick, 2)
  tools_crafting_table      requires: inventory_at_least(<plank>, 4)
                            actions: craft(minecraft:crafting_table, 1)
                            done_when: inventory_at_least(minecraft:crafting_table, 1)
  tools_place_crafting_table requires: [{fact: inventory_at_least(crafting_table,1)},
                                        {fact: block_is(<air target>, air)}]
                            actions: place_block(target=<air target>, item=minecraft:crafting_table)
                            done_when: block_is(<air target>, crafting_table)
  tools_stone_pickaxe       requires: [{fact: block_is(<air target>, crafting_table)},
                                       {fact: inventory_at_least(stick, 2)},
                                       {fact: inventory_at_least(cobblestone, 3)}]
                            actions: craft(minecraft:stone_pickaxe, 1)
                            done_when: inventory_at_least(minecraft:stone_pickaxe, 1)
```

三个"不写死"的要点：

- `<stone target>` 与 `<air target>` 都是**本轮观察到的 target id**，不是坐标常量；换世界、换出生点不需要改计划。
- 圆石数量用 `inventory_at_least(...,3)` 表达，**允许一次采集拿够 3 个**，也允许分 3 次；计划不关心分几步。
- 木板来源用 `from_any` 列出所有可接受树种（`oak/birch/spruce/dark_oak/acacia/jungle/mangrove/cherry`），当前实现 `STARTER_WOODS` 就是这个列表的硬编码版——技能库应把它变成表。

### 4.2 例 2：`cave_iron_to_ingot` —— 洞穴取 3 粗铁并熔炼成锭

现状对应：`_terrain_route()` 的 `cave` 分支 + `iron_plan()` 的 `tools_smelt`。

```mermaid
graph TD
  S["survey_terrain seek=iron_ore"] -->|"cave_entrance 命中"| E["cave_enter"]
  S -->|"无洞口, 血量>=16"| S2["survey_terrain 换区"]
  S2 -->|"MAX_SURVEYS 内仍无"| M["mine_descent 干挖"]
  E --> I["cave_inspect"]
  I -->|"回执 target"| D1["dig_block 贴壁粗铁"]
  I -->|"can_continue"| I
  I -->|"can_continue=false 或 8/24 步耗尽"| X["cave_exit"]
  D1 --> C1["collect_items raw_iron"]
  C1 -->|"3 个未满"| I
  C1 -->|"3 个已满"| X
  X --> F{"有熔炉?"}
  F -->|"否"| FC["craft furnace"]
  F -->|"是"| FP["furnace_process"]
  FC --> FP
  FP -->|"inventory_at_least iron_ingot 3"| DONE["objective 达成"]
  M --> D1
  X -.->|"HAZ"| STOP["停止并报告"]
```

文本版依赖（可直接对照 `nodes[].requires`）：

```
cave_enter            requires: [inventory_at_least(stone_pickaxe,1)]  (血量由闸门保证, 不是 fact)
cave_inspect          requires: [<cave_enter 的 done/回执>]            # 实际用 depends_on/route, 不是 fact
dig_block(raw_iron)   requires: [block_is(<ore target>, iron_ore|deepslate_iron_ore)]
collect_items(raw_iron) requires: [block_is(<ore target>, air)]
craft(furnace)        requires: [inventory_at_least(cobblestone,8), block_is(<table target>,crafting_table)]
furnace_process       requires: [block_is(<furnace target>,furnace), inventory_at_least(raw_iron,3),
                                 from_any: [inventory_at_least(coal,1), inventory_at_least(charcoal,1),
                                            inventory_at_least(<plank>,1)]]
```

关键设计点：

- **洞穴链的"边"不是 fact 而是路线**。`cave_inspect` 依赖 `cave_enter` 建立的 `cave_route`，`cave_exit` 依赖同一条路线。现有实现用 `TERRAIN_ROUTE_INPUT/OUTPUT` + `active_route` 表达，技能库里应保留为**独立的边类型**（`route_dependency`），不要硬塞进 `requires` 的 fact 里——事实是"背包里有 3 个粗铁"，路线是"我进来的那条路"，两者语义不同。
- **熔炼的燃料是 `from_any`**：煤 → 木炭 → 木板，按优先级；`furnace_process` 的 `fuel` 参数只允许这三类（`task_graph.action()` 有硬校验）。
- **3 个粗铁不写成 3 次 `dig_block`**。一次 `collect_items(count=3)` 是否够，由服务端背包证据决定；不够就回到 `cave_inspect` 继续找，而不是原地重挖。
- **`mine_descent` 是备选而不是主路**：只有 `CAVE_SEARCHES_BEFORE_TUNNEL=2` 次换区、且 `relocations ≥ MAX_RELOCATIONS` 时才允许一次干挖。

### 4.3 例 3：`log_to_crafting_table` —— 开局最小链（用于对齐 `starter_*` id）

现状对应：`starter_plan()` 的四个节点，`iron_plan()` 在缺工作台时直接调用它。

```
starter_break_log    requires: block_is(<log target>, <wood>_log)
                     actions: dig_block(target=<log target>)
                     done_when: block_is(<log target>, air)
starter_log          requires: [block_is(<log target>, air)]
                     actions: collect_items(minecraft:<wood>_log, 1)
                     done_when: inventory_at_least(<wood>_log, 1)
starter_planks       requires: [inventory_at_least(<wood>_log, 1)]
                     actions: craft(minecraft:<wood>_planks, 1)      # 1 原木 → 4 木板
                     done_when: inventory_at_least(<wood>_planks, 4)
starter_table        requires: [inventory_at_least(<wood>_planks, 4)]
                     actions: craft(minecraft:crafting_table, 1)
                     done_when: inventory_at_least(crafting_table, 1)
```

`<wood> ∈ STARTER_WOODS`（8 种），由 `starter_break_log` 观察到的方块名决定——**树的种类不写死**，这是现有实现已经做对的部分。

### 4.4 例 4：`diamond_chain` —— 取钻（目标链，未实现）

```
objective: inventory_at_least(minecraft:diamond, 1)
前置链: stone_pickaxe → iron_pickaxe(3 ingot + 2 stick) → 找 diamond_ore/deepslate_diamond_ore
```

按 Odyssey 的 `map_name` 思路，钻石与铁的唯一差别是**三张表的三行**：

| 表 | 铁 | 钻石 |
|---|---|---|
| 矿方块 | `iron_ore` / `deepslate_iron_ore` | `diamond_ore` / `deepslate_diamond_ore` |
| 所需镐 | `stone_pickaxe` | `iron_pickaxe` |
| 产出物 | `raw_iron`（需熔炼） | `diamond`（直接掉落） |

所以 `diamond_chain` 不是新代码，而是 **`cave_iron_to_ingot` 换三行表项 + 去掉熔炼节点**。这正是"技能库不写死"的验收标准：加钻石不应改调度代码。

> 现状提醒：MineAstr 的 `EXPOSED_ROCK` 正则与 `IRON_FACES` 集合把铁写死在 JS 里，`MINERAL_SURVEYS` 也只有 `stone/iron_ore/coal_ore`。取钻链需要在**表**里扩三种矿，而不是加 `if`。

---

## 5. 调度

### 5.1 主循环（现有语义，保持不变）

```
每 tick（evidence 新鲜度校验通过后）：
  1. 若 GOAL 达成 → completed
  2. 若 inflight 非空 → reconcile(inflight)，返回（一次只有一个在飞）
  3. 死亡/证据过期 → needs_replan
  4. 遍历 nodes（按顺序）：
     a. 非 terrain/survey 节点：done_when 全命中 → verified
     b. requires 的 fact 不再成立 → needs_replan（资源被消耗/丢失）
     c. step 越界 或 超 budget.seconds → needs_replan
     d. 否则 dispatch(node.actions[step])
  5. 全部 verified → needs_replan（规划下一张子图）
  6. 无可运行节点 → blocked
```

### 5.2 串行 / 并行

- **技能之间串行**。一次只有一个 `inflight`，`asyncio.Lock` 保护派发。
- **允许并行的只有"观察与规划"**：`observe`/`evidence` 查询可以在同一 tick 内多次发出，但不产生游戏内并发动作。
- **地形链天然串行**：`cave_enter → cave_inspect → dig_block → collect_items → cave_inspect ... → cave_exit` 共用一条 `cave_route`，任何一步越序都会导致路线失配（现有 `liveRoute()` 会直接抛"尚未进入有记录的矿洞"）。

### 5.3 技能实例化规则

同一技能在一个计划里可多次出现，**id 必须不同**（`ID` 正则：小写字母开头，48 字符内）。建议命名：

```
<技能>_<序号或目标>      例：tools_break_raw_iron、tools_break_raw_iron_2
```

现有 `iron_plan()` 用 `tools_break_{item}` 一个名字配一个新计划，靠"每次只规划一张子图"避免重名。技能库若要在单张图里放多次同技能，必须显式编号。

### 5.4 提供者切换（`from_any`）

```
requires: [{fact: inventory_at_least(cobblestone,3),
            from_any: ["tools_mine_cobblestone", "tools_probe_soil"]}]
```

编译时：按顺序选第一个不在 `unavailable` 里的提供者，写入 `provider_options`；运行中该提供者连续失败（`budget.attempts` 用尽）→ 加入 `provider_excluded` → 重新编译选下一个。`task_runner._switch_provider()` 已实现这套语义。

**不要用 `from`**（硬依赖）除非确实不可替代——`from` 不会回退，选错就整张图作废。

---

## 6. 终止条件

分四层，任何一层触发都必须留下**可读原因**。

### 6.1 技能级（每次执行）

| 技能 | 时间 | 步数/次数 | 其他 |
|---|---|---|---|
| `soil_staircase` | `budget.seconds`（默认 60） | 硬上限 **4 格**（`STAIR_DEPTH_LIMIT`） | 见石即停；见铁矿即停；见沙/砾石即停 |
| `mine_descent` | 60 | **4 格**（`DRY_DESCENT_LIMIT`）；路点 **24** | 见铁矿即停；`can_continue=false` 不续 |
| `cave_inspect`（Mineflayer） | 规划器 150 s；动作在 120 s 主动交回控制 | 默认 **128 个实际到达的新格/轮**；单条路线累计上限 1,024 个新格，回走和受阻不计新格 | 行走时分批扫视，见到可触及的裸露铁矿即报告；有安全岔路就续轮，血量不足、来路改变或返程时间不足则停止深入 |
| `stair_exit` | **180** | — | 必须 `surface_reached` 或 `recovered=true`；已在地表见天光时直接报 `surface_reached` |
| `emergency ascent` | — | **24** 级 | 只在无路线时 |
| `dig_block` | 20（探挖）/90（常规） | `budget.attempts ≤ 3` | 同位被拒 2 次即换点 |
| `collect_items` | 节点预算 | 半径 8、`count ≤ 16` | 掉落物消失即失败 |
| `furnace_process` | **180 s**（`timeout_seconds` 默认 180，夹在 5–900） | `count ≤ 16`；`wait_mode="all"` | 无燃料/非有效输入即失败；超时抛"等待熔炉产物超时" |

### 6.2 组合级（每张子图）

- 节点 `budget.attempts`（1–3）用尽 → `blocked` + 换提供者或换点；
- `MAX_SITE_BLOCKS=2`：同一站点连续受阻 2 次 → `terrain_surface_retry=True`；
- 一条链连续 3 个不同采集点失败 → 强制换区（`iron_mining_failures ≥ 3`）。

### 6.3 运行级（每个 run）

| 计数器 | 上限 | 触发后 |
|---|---|---|
| `replans` | 160 | `PlanError("自动重规划次数已达上限")` |
| `unproductive` | 10 | `PlanError("多次规划未取得可核验进展")` |
| `surveys` | 24 | `blocked("已用完换区观察次数，未发现可采材料")` |
| `relocations` + `terrain_mine_tried` | 2 + 1 | `blocked("换区两次并已干挖一次，仍未找到可采铁矿")` |
| `iron_probe_sites` | 8 | 停止探挖 |
| **服务端动作预算** `remaining` | **1,200 次派发**（`MineAstrSurvivalProgress.ACTION_LIMIT`） | 插件侧 `if evidence.get("remaining", 0) <= 0` → 停止并报预算耗尽 |
| **服务端运行墙钟** `deadline` | **8 小时**（`RUN_LIMIT_MS`） | `expired()` 后 `charge()` 直接抛"服务端生存运行预算已耗尽" |

> 服务端预算由 Mod 持有、按 `run_id` 绑定、跨重连保留（`SavedData`），**不可由模型或客户端重置**。这是 MineAstr 相对 Odyssey（`inference_sub_goal` 里 24,000 ticks 的进程内计时）更强的一条：Odyssey 的计时在重启后归零。

### 6.4 健康级（优先级最高，可抢占一切）

```
血量 <  6  → critical : 结束本轮目标，回血/回地面
血量 <  8  → evacuate : 立刻沿记录路线出洞
血量 < 12  → retreat  : 停止开采，只走路
血量 < 16  → cautious : 不进新洞，只在地表换区
血量 读不到 → 按最坏情况（不当满血）
```

`hazardStop()` 的判定顺序是**首命中即返回**：`low_health → lava_near → water_near → steep_drop → hostile_near`。这个顺序不能调换——低血优先于一切。

### 6.5 什么不算终止

- **"技能函数返回了"不算完成**。Odyssey 的 70 个静默 return 就是教训；MineAstr 必须是 `verified` 或 `blocked` 二选一。
- **"chat 里说了完成任务"不算证据**（聊天栏不是通道）。
- **"客户端视角看到方块没了"不算证据**，必须 `block_is(target, air)` 的服务端回执。

---

## 7. 如何做到"可复用、可切换、不写死"

| 要求 | 机制 | 落点 |
|---|---|---|
| **可复用** | 技能以"事实→事实"表达，与具体世界无关；同技能可实例化多次 | `produces` 用 `inventory_at_least`，不用坐标 |
| **可切换** | 同产出多提供者 + `from_any` 有序 + `unavailable` 排除 | `compile_graph(unavailable=...)` |
| **不写死配方** | 配方表外置（`item → [[材料, 数量]], 产出数, 需工作台)`） | 对齐 Odyssey `pre_item.json`（630 条）；现状是 `iron_plan()` 里的 Python 分支 |
| **不写死工具** | 工具表外置（`目标物 → 最低镐等级`） | 对齐 `pre_tool.json`（92 条）；现状是 `if iron: 石镐 / 钻石: 铁镐` 散在 JS+Python |
| **不写死掉落** | 方块↔掉落表外置（`产出 → [方块名...]`） | 对齐 `map_name.json`（22 条）；现状是 `EXPOSED_ROCK` 正则 + `IRON_FACES` |
| **不写死坐标** | `target` 只能来自本轮 `observe`；计划里出现的 target 必须能绑定到观察结果，否则 `PlanError` | `bindings()` + `_dispatch` 的 `visible` 校验 |
| **不写死树种** | `STARTER_WOODS` 8 种作为数据表 | 已实现 |
| **不写死矿种** | `MINERAL_SURVEYS` 目前 3 种（stone/iron_ore/coal_ore），应扩为表驱动 | 需改造，见 §10 |
| **不写死顺序** | `depends_on` 由 `requires` 解析自动生成；地形节点按"有依赖的排后"排序 | `terrain_plan()` 的 `sorted(..., key=lambda n: bool(n["depends_on"]))` |

一句话验收：**新增一种矿物或一种工具，只应改表，不改 `iron_plan()` 的分支，不改 JS 的 `switch`。**

---

## 8. 与小模型打分器的接口

现有 `policy-scorer.js` 只做一件事：`explore()` 内 8 邻域候选重排。技能库提供了第二个可打分的决策点，但要**分开建模**，不能共用一个输出头（否则 9 类塌缩，`ml/README.md` 已记录该问题）。

| 决策点 | 候选空间 | 建议输出 | 现状 |
|---|---|---|---|
| **往哪走** | 8 罗盘 + STAY | `preference`（8 类）+ `hold`（状态级） | 已实现，默认关闭 |
| **下一步做哪个技能** | 当前可执行的原子技能 id（通常 2–5 个） | 对候选技能打分排序，**只重排不增删** | 未实现；可复用同一 trunk |
| **这个技能会不会成功** | 单技能 | `value`（0–1） | 已有 `value` 头，仅作诊断 |

技能选择打分的输入特征建议（全部来自客户端可见 + 服务端回执，符合 `learning-escalation-policy.md`）：

- 当前 milestone、背包快照（`obs_*` 系列现有特征可直接复用）；
- 剩余预算（`replans/surveys/relocations` 的归一化值）；
- 最近 N 次派发的 op 与结果（`blocked/inflight/completed`）；
- 候选技能自身的静态属性（是否有前置满足、`budget.attempts` 剩余、是否地形类）。

**硬边界（不可协商）**：

1. 规则先算"哪些技能可执行"，模型只在可执行集合内排序；
2. 模型输出越界/NaN/缺模型 → 原顺序（`FALLBACK` 六种原因已有）；
3. 地形与健康闸门**不经模型**：`cave_enter` 的血量门槛、`stair_exit` 的强制撤离，都由 `survival-policy.js` 决定；
4. 模型不改 `budget`、不改 `done_when`、不产生新 target。

这与 `docs/learning-escalation-policy.md` 的"只做排序与打分，不接管安全底线"完全一致。

---

## 9. 现有 node id 与技能 id 的完整映射

| 现有 node id（`survival_planner` / `terrain_plan`） | 技能 id | 备注 |
|---|---|---|
| `starter_break_log`、`starter_log`、`starter_planks`、`starter_table` | `dig_block` + `collect_items` + `craft` ×2 | 四个节点共用 3 个技能 |
| `tools_break_{item}`（`cobblestone/raw_iron/coal/{wood}_log`） | `dig_block` | 一个技能，四种实例 |
| `tools_{item}`（拾取节点） | `collect_items` | `count` 由 `produces` 决定 |
| `tools_{item}`（合成节点） | `craft` | 同上 |
| `tools_place_{item}`（`crafting_table/furnace`） | `place_block` | target 是观察到的空气格 |
| `tools_probe_soil` | `dig_block`（`probe: true`） | 仅本地路线可选，模型不可生成 |
| `tools_smelt` | `furnace_process` | `fuel` 三选一 |
| `soil_staircase` | `soil_staircase` | 地形节点，id = op 名 |
| `mine_descent` | `mine_descent` | 同上 |
| `stair_exit` | `stair_exit` | 同上 |
| `cave_enter` | `cave_enter` | 同上 |
| `cave_inspect` | `cave_inspect` | 同上 |
| `cave_exit` | `cave_exit` | 同上 |
| `survey_terrain` | `survey_terrain` | 同上，`seek` 必填 |
| `survey`（备用观察节点） | `explore` | 模型未给出可执行子图时的兜底 |

**映射原则**：地形节点的 id 已经等于技能 id（`terrain_plan()` 直接用 op 名当 id），不需要重命名；物品节点的 id 是"技能 + 目标"的复合名，保留即可，因为 `id` 的语义是"这次实例"，不是"这个技能"。

---

## 10. 落地顺序与待定项

### 建议顺序（都不改现有调度语义）

1. **抽表**：把 `iron_plan()` 里的配方/工具/掉落分支抽成三张 JSON 表，保持函数签名与产出不变。验收：现有 `tests/test_survival.py` 全绿，且新增一个"铜矿"表项即可规划。
2. **补齐地形技能的回执契约文档**（本文 §3.1 即草案），让回执字段成为对外接口，而非实现细节。
3. **核对服务端预算口径**：`remaining=1200` 是**派发次数**（每次 `charge()` 减 1），不是秒数；它已经提供了比 Odyssey 的 24,000 ticks 更硬的全局上限。落地时应确认技能库新增的复合技能不会在一次"技能"里偷偷派发多次动作（否则技能粒度与预算粒度脱节），并把"一个技能最多几次派发"写成表字段。
4. **技能选择打分器**：在 `policy-scorer.js` 旁新增一个独立文件（同一权重格式，独立头部），先离线评估再决定是否启用。
5. **取钻链**：只加表项 + 一个 `iron_pickaxe` 前置节点，验证"加矿不改代码"。

### 待定（需要实跑数据才能定，本文不臆断）

- **`cave_inspect` 的 8 步/24 步是否足够**：三份录像里洞内单轮最长约 100 秒（video3 记录 6:09–6:42 等黑段），8 步是否对应人类节奏，**未核实**。
- **`mine_descent` 的 24 路点上限**与 `DRY_DESCENT_LIMIT=4` 是否冲突（4 格 × 每格 1 路点 = 4，远小于 24）：24 是给"多次调用累积"的路线长度，不是单次深度；需在实现里明确区分，否则日志会误导。
- **熔炼的"1 块木板烧 1 个"** 在 1.21.1 是否仍成立（燃料燃烧时长随版本变）：`task_graph.action()` 已按"单件熔炼用 1 块木板"校验，但**未在 1.21.1 实测**，标**未核实**。
- **难度影响**：Odyssey 的 Table 1 在 `peaceful` 下取得，MineAstr 是默认难度且多次记录溺水/被怪打（`SURVIVAL-ACCEPTANCE.md`）。任何与 Odyssey 的时长对比都必须注明这一差异，否则不可比。
- **`MAX_SURVEYS=24` 对取钻是否够**：取钻需要在 y<16 找矿，地表换区次数可能远超取铁；现有 24 是按取铁调的，取钻需重新标定，**未核实**。

---

## 11. 一页速查

```
原子技能 26 = 生存 18 + 物品/移动 8        （= task_graph.ACTIONS，唯一权威）
地形 8：survey_terrain explore soil_staircase mine_descent stair_exit
        cave_enter cave_inspect cave_exit
物品 5：dig_block collect_items craft place_block furnace_process
其余 13：goto eat equip_best hunt barter follow_eye dragon_fight
        + build_portal ignite_portal enter_portal insert_eye fill_bucket pour_water

每个技能六件套：op / 前置事实 / 参数 / 证据 / 预算 / 回退
地形技能靠回执判成功（done_when 为空）；物品技能靠 inventory_at_least / block_is

组合技能 = 一张 nodes[] 子图，objective 是 produces 的收敛点
边的两种类型：fact 依赖（requires.fact）与路线依赖（cave_route / stair_route）
备选用 from_any（有序、可排除），别用 from（不回退）

三层终止：技能预算（4 格 / 8 步 / 60 s）→ 组合预算（attempts 1..3）→ 运行上限
        （replans 160 / surveys 24 / relocations 2 / unproductive 10）
        + 服务端硬预算（1200 次派发 / 8 小时，跨重连保留，客户端不可重置）
健康闸门最高优先：16 进洞 / 12 停采 / 8 撤离 / 6 收尾

不写死 = 三张表（配方 630 / 工具 92 / 掉落 22）+ target 只能来自本轮观察
加钻石 = 改三行表 + 少一个熔炼节点，不改调度代码
```
