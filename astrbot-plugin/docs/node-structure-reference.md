# 参考图节点结构 → MineAstr 节点映射

本文只做结构对照，不改任何源码。所有 MineAstr 节点 id 均来自仓库现有代码（`survival_planner.py`、`task_runner.py`），
不是设计草案；草案部分集中在第 5 节「新增节点清单」并单独标注。

---

## 1. 图像获取与身份确认

| 项目 | 结果 |
|---|---|
| 目标 URL | `https://pic2.zhimg.com/v2-0c08f1ea9492a072778d854339d16879_1440w.jpg` |
| 第一次直接 `curl` | 返回 7,351 字节 **HTML 反盗链页**（`<!doctype html>`），不是图片 |
| 第二次带 `Referer: https://www.zhihu.com/` + 桌面 UA | 返回 **944×226 JPEG，30,357 字节**，保存为 `/tmp/mineastr-ref-graph.jpg` |
| 读取方式 | 已用 Read 工具查看整图，并放大左右两半、顶部虚线带、底部实线带、右侧末端四处局部 |
| 水印 | 「知乎 @毛航宇」 |
| 身份 | 与 SEIHAI 论文（arXiv [2111.08857](https://arxiv.org/abs/2111.08857)）Figure 1 **逐项一致**：13 个物品节点及其红字奖励 r=1,2,4,4,8,16,32,32,64,128,256,1024 全部对应；毛航宇即该论文第一作者。因此本文把它当作「item dependency / item hierarchy」示意图来解析，而不是当作某张工程架构图 |

> 说明：图像本身是一张论文插图，不含运行时代码语义。以下「结构要点」是对其**画法**的归纳，用于反向检查 MineAstr 的任务图表达力。

---

## 2. 图元语法（这张图怎么画）

1. **卡片 = 一个物品事实**，不是动作。卡片内只有两行：物品名（`Crafting_Table`、`Wooden_Pickaxe`…，下划线命名）与红字 `r=<int>`。
2. **红字 = 首次获得该物品时环境给的一次性奖励**，单调递增（Log 1 → Diamond 1024）。同一物品重复获得不再给分（论文 §2.2 明说）。这等价于 MineAstr 的 `produces` + 一次性 `milestone`，而不是每步 reward。
3. **彩色矩形框 = 子任务阶段**。按像素列扫描，边框竖线位于 x≈6/160、172/401、414/529、542/668，共 **4 个框**：
   - 红框：`Empty Inventory` + `Log`
   - 紫框：`Crafting_Table` + `Plank` + `Stick` + `Wooden_Pickaxe`
   - 绿框：`Cobblestone`
   - 青框：`Furnace` + `Stone_Pickaxe`
   - `Iron Ore` 之后**没有框**——对应论文第 5 个子任务（RandomSearch，稀有资源靠搜索），也对应图右侧那句注记 *"The Ore and Diamond are rare. They are randomly distributed underground."*
4. **实线箭头 = 消耗型物品依赖**（上游物品被消耗/转化为下游）。例：`Log → Plank → Stick`、`Stick → Stone_Pickaxe`、`Cobblestone → Furnace`、`Iron Ore → Iron Ingot`。
5. **虚线箭头 = 工作站（非消耗）依赖**。像素追踪确认三条虚线都从 `Crafting_Table` 出发，分别落到 `Wooden_Pickaxe`、`Stone_Pickaxe`、`Iron_Pickaxe`。语义是「合成该物品需要一个工作台在场」，工作台本身不被消耗。
6. **布局是左→右的 DAG 分列**：列位置 = 依赖深度，行位置 = 同层顺序；没有回边、没有分支合并节点（`Stick` 同时喂两个镐，属于扇出而非合并）。
7. **末端有一条继续向右的开口箭头**（`Diamond` 右下），语义未核实；从论文上下文推测表示「物品链在此之后不再展开」或「episode 结束」，此处不作为结构结论使用。
8. **没有画出来的东西**：没有动作节点、没有失败/重试、没有状态标记（pending/active/verified）、没有证据谓词、没有时长预算。也就是说这张图只表达**依赖拓扑**，不表达**执行状态机**——执行状态是 MineAstr 比它多出来的部分。

---

## 3. 节点清单（按图逐条读出）

r 为图中红字；入边/出边按第 2 节的实线/虚线规则读出。

| # | 节点 | r | 入边 | 出边 | 阶段框 |
|---|---|---|---|---|---|
| 1 | Empty Inventory | 0 | —（起点） | → Log | 红 |
| 2 | Log | 1 | ← Empty Inventory | → Plank | 红 |
| 3 | Plank | 2 | ← Log | → Stick, → Crafting_Table | 紫 |
| 4 | Stick | 4 | ← Plank | → Stone_Pickaxe, → Iron_Pickaxe（两条长实线，底部带） | 紫 |
| 5 | Crafting_Table | 4 | ← Plank | ⇢ Wooden_Pickaxe, ⇢ Stone_Pickaxe, ⇢ Iron_Pickaxe（虚线） | 紫 |
| 6 | Wooden_Pickaxe | 8 | ← Crafting_Table（虚） | → Cobblestone | 紫 |
| 7 | Cobblestone | 16 | ← Wooden_Pickaxe | → Furnace, → Stone_Pickaxe | 绿 |
| 8 | Furnace | 32 | ← Cobblestone | → Iron Ingot | 青 |
| 9 | Stone_Pickaxe | 32 | ← Cobblestone, ← Stick（实）, ← Crafting_Table（虚） | → Iron Ore | 青 |
| 10 | Iron Ore | 64 | ← Stone_Pickaxe | → Iron Ingot | 无框（第 5 阶段） |
| 11 | Iron Ingot | 128 | ← Iron Ore, ← Furnace | → Iron Pickaxe | 无框 |
| 12 | Iron Pickaxe | 256 | ← Iron Ingot, ← Stick（实）, ← Crafting_Table（虚） | → Diamond | 无框 |
| 13 | Diamond | 1024 | ← Iron Pickaxe | —（末端） | 无框 |

三条虚线在图上是**不可见依赖**：把它们删掉，图仍然连通，但执行会失败（没有工作台就合不出镐）。这是这张图最有价值的一点——它把「资源依赖」和「站点依赖」分成两种边型。

---

## 4. 映射表：参考图节点 → MineAstr 现有节点

判定口径：`已覆盖` = 现有代码里有节点产出该事实且带 `done_when`；`部分` = 有动作白名单但没有确定性节点；`缺失` = 无节点。

| 参考图节点 | MineAstr 现有节点 id | 覆盖度 | 产出的证据谓词 | 备注 |
|---|---|---|---|---|
| Empty Inventory | 无独立节点；由 `evidence.inventory` 为空 + `initial` 参与 `compile_graph` 判定 | 已覆盖（作为初值） | `evaluate(fact, initial)` | 不需要节点，`compile_graph` 的 `initial` 已经承担该角色 |
| Log | `starter_break_log`（挖方块）→ `starter_log`（拾取核验） | 已覆盖 | `block_is(target, minecraft:air)` → `inventory_at_least(minecraft:<wood>_log, 1)` | 拆成「挖」+「拾取」两节点，比参考图细一层（参考图一个节点=一个事实） |
| Plank | `starter_planks`；铁路线里复用 `tools_<wood>_planks` | 已覆盖 | `inventory_at_least(minecraft:<wood>_planks, 4)` | 参考图没有区分木材种类，MineAstr 有 8 种（`STARTER_WOODS`） |
| Stick | `tools_stick` | 已覆盖 | `inventory_at_least(minecraft:stick, 2)` | 只在 `iron_plan` 需要时生成 |
| Crafting_Table | 合成 `starter_table` / `tools_crafting_table`；放置 `tools_place_crafting_table` | 已覆盖，但**拆成两节点** | `inventory_at_least` + `block_is(target, minecraft:crafting_table)` | 参考图把「拥有工作台」和「站在工作台旁」合成一个节点；MineAstr 必须分开，因为证据不同（背包 vs 可见方块） |
| Wooden_Pickaxe | `tools_wooden_pickaxe` | 已覆盖 | `inventory_at_least(minecraft:wooden_pickaxe, 1)` | — |
| Cobblestone | `tools_break_cobblestone`（挖）→ `tools_cobblestone`（拾取） | 已覆盖 | `block_is` → `inventory_at_least(minecraft:cobblestone, 3)` | 参考图 r=16 对 MineAstr「3 个圆石」是最小量，不是奖励值 |
| Furnace | `tools_furnace`（合成）→ `tools_place_furnace`（放置）→ `tools_smelt`（使用） | 已覆盖，**三节点** | 背包 / `block_is(furnace)` / `inventory_at_least(iron_ingot)` | 参考图把熔炉当一个物品；MineAstr 把「有熔炉」和「熔炉在视野里能用」分开，因为 `furnace_process` 需要坐标 target |
| Stone_Pickaxe | `tools_stone_pickaxe` | 已覆盖 | `inventory_at_least(minecraft:stone_pickaxe, 1)` | 前置 `fact("stick", 2)` + 3 圆石 + 工作台方块，与参考图三条入边一致 |
| Iron Ore | **`tools_break_raw_iron` → `tools_raw_iron`** | 名称不同 | `block_is(target, iron_ore/deepslate_iron_ore → air)` → `inventory_at_least(minecraft:raw_iron, n)` | Minecraft 1.21 掉 `raw_iron` 而非 `iron_ore`。**不能照抄参考图的 `iron_ore` 物品名** |
| Iron Ingot | `tools_smelt` | 已覆盖 | `inventory_at_least(minecraft:iron_ingot, n)` | 入边 = 熔炉方块 + `raw_iron` + 燃料（煤/木炭/木板），比参考图多一条燃料边 |
| Iron Pickaxe | `tools_iron_pickaxe` | 已覆盖（合成节点），但**没有「用铁镐挖钻石」的下游节点** | `inventory_at_least(minecraft:iron_pickaxe, 1)` | 参考图的 `Iron Pickaxe → Diamond` 在 MineAstr 无对端 |
| Diamond | **无节点** | 缺失（且**不应该是目标**） | — | MineAstr 的终极目标是 `returned_home`（击败末影龙），钻石只是黑曜石/附魔材料。参考图的金字塔尖在 MineAstr 里被替换成另一条链（下界→要塞→末地） |

### 4.1 阶段框 → Milestones 映射

MineAstr 的里程碑是 6 个（`task_graph.py` 的 `MILESTONES`），参考图只有 4 个框 + 1 个无框尾段。两者**不是同一套切分**，不能 1:1 对应：

| 参考图阶段 | MineAstr 里程碑 | 关系 |
|---|---|---|
| 红框（空背包 + Log） | 无对应里程碑 | 属于「运行内开局」，不产生 `milestone` 事实 |
| 紫框（工作台/木板/木棍/木镐） | 无对应里程碑 | 同上 |
| 绿框（圆石）+ 青框（熔炉/石镐） | 无对应里程碑 | 同上 |
| 无框尾段（铁→钻石） | `nether_entered` → `nether_supplies` → `nether_returned` → `end_entered` → `dragon_defeated` → `returned_home` | MineAstr 的后半程比参考图长得多；铁器只是 `nether_entered` 的前置 |

结论：**参考图的阶段框适合做 UI 分组，不适合做里程碑。** 建议给节点加一个仅供展示与统计的 `stage` 字段（取值 `opening` / `tools` / `nether` / `end`），不要参与 `compile_graph` 的依赖解析——否则会和现有 6 个 `milestone` 谓词形成两套并行进度定义。

---

## 5. 新增节点清单（设计草案，未落码）

命名规范沿用现有前缀：`starter_*`（开局）、`tools_*`（工具链）、`nether_*`、`end_*`；地形技能保持动词短语（`soil_staircase` 等）。
所有草案节点都必须满足 `compile_graph` 的硬约束（见第 6 节），下面只写关键字段。

### 5.1 P0：把参考图里「有、MineAstr 没有」的节点补上

| 建议 id | title | produces / done_when | actions | budget | 说明 |
|---|---|---|---|---|---|
| `tools_station_reuse` | 复用附近工作台/熔炉，不重复合成 | `block_is(<target>, crafting_table\|furnace)` | 无（纯绑定节点）或 `goto` | 1 次 / 20 s | 参考图虚线边的显式化：`known()` 目前只在 4 格内找工作站，找不到就重新合成；把这个判断提成节点后，`from_any` 可以在「复用」与「新建」之间做有序备选 |
| `tools_iron_ore_face` | 确认矿面仍是铁矿再开采 | `block_is(<target>, iron_ore\|deepslate_iron_ore)` | `dig_block` | 2 次 / 90 s | 现有 `tools_break_raw_iron` 直接挖；补一个「先核对面」的前置，用于洞内贴壁矿（参考图的 Iron Ore 节点隐含「先找到矿」） |
| `tools_diamond` | 取得钻石（仅当需要黑曜石/附魔时） | `inventory_at_least(minecraft:diamond, 1)` | `dig_block` + `collect_items` | 2 次 / 120 s | 参考图末端节点。默认**不挂进主链**，只有当目标含 `enchant`/`obsidian` 时才由 planner 生成 |
| `tools_obsidian` | 取得黑曜石（下界门前置） | `inventory_at_least(minecraft:obsidian, 10)` | `fill_bucket` + `pour_water` + `dig_block` | 2 次 / 180 s | 通往 `nether_entered` 的必需材料，当前 `iron_plan` 到铁镐就结束了 |

### 5.2 P1：参考图完全没有、但 MineAstr 里程碑需要的节点族

这些动作在 `ACTIONS` 白名单里已经存在（`build_portal`、`ignite_portal`、`enter_portal`、`insert_eye`、`barter`、`follow_eye`、`dragon_fight`），但**没有任何确定性节点产生它们**——目前只能靠模型每次现场生成。建议补成确定性节点，让模型退化为「选择 + 填参」：

| 建议 id | 对应里程碑 | produces / done_when | actions |
|---|---|---|---|
| `nether_gather_blaze` | `nether_supplies` | `inventory_at_least(minecraft:blaze_rod, 7)` | `hunt(mob=blaze)` + `collect_items` |
| `nether_gather_pearl` | `nether_supplies` | `inventory_at_least(minecraft:ender_pearl, 16)` | `hunt(mob=enderman)` + `collect_items` |
| `nether_portal_build` | `nether_entered` | `block_is(<frame>, obsidian)` + `milestone(nether_entered)` | `build_portal` + `ignite_portal` + `enter_portal` |
| `nether_return` | `nether_returned` | `milestone(nether_returned)` | `enter_portal` |
| `end_stronghold_find` | `end_entered` | `block_is(<frame>, end_portal_frame)` | `follow_eye` + `insert_eye` |
| `end_portal_enter` | `end_entered` | `milestone(end_entered)` | `enter_portal` |
| `end_dragon_kill` | `dragon_defeated` | `milestone(dragon_defeated)` | `dragon_fight` |
| `end_return_home` | `returned_home` | `milestone(returned_home)` | `enter_portal` |

注意：`hunt` 的 `mob` 白名单 `QUARRY` 已含 `blaze`/`enderman`，但这两个 mob 只在特定维度出现；节点里应加 `dimension_is` 前置，否则 planner 会在主世界派发无效狩猎。

### 5.3 不建议新增的

- **不要**新增「探索」类节点。`validate_candidate` 明确拒绝无 `seek` 的 `survey_terrain` 与 `explore`，`terrain_plan` 用带条件的 `survey_terrain(seek=...)` 替代。参考图的第 5 阶段是「随机搜索」，但那是在像素环境里；MineAstr 的搜索必须是「带资源目标的有限观察」。
- **不要**把「挖掉方块」和「拾取物品」合成一个节点。参考图是一个物品一个节点，但 MineAstr 的证据是两套（`block_is` vs `inventory_at_least`），合并会导致无法判定「挖了但没捡到」——现有代码正是靠这个拆分把 `blocked` 原因区分开的。

---

## 6. 与 `compile_graph` 的兼容性检查

新增节点必须同时满足以下 6 条，否则 `PlanError`：

1. `id` 匹配 `[a-z][a-z0-9_-]{0,47}`，全图 ≤ 32 节点（`MAX_NODES`）。
2. `requires` ≤ 8 条，每条只能是 `{fact}` / `{fact, from}` / `{fact, from_any}`；`from` 与 `from_any` 互斥。
3. `produces` ≤ 8 条、`done_when` ≤ 8 条、`actions` ≤ 12 条，且**每个 `produces` 都必须被某个 `done_when` 蕴含**（`implies` 只支持同 item 且 count 更大）。
4. `budget.attempts` ∈ [1,3]，`budget.seconds` ∈ [10,300]。
5. 凡 `COORDINATE_ACTIONS`（`build_portal`、`ignite_portal`、`enter_portal`、`insert_eye`、`fill_bucket`、`pour_water`、`dig_block`、`place_block`、`furnace_process`、`goto`）一律必须带 `target`，且该 target 必须在本次 `observed_targets()` 里出现（`bindings` 会校验），否则整张计划被拒。
6. `done_when` 不能为空、`actions` 不能为空；地形技能节点（`terrain=True`）是唯一例外，它们走 `terrain_plan` 的另一条路径，不经过 `compile_graph`。

第 5 条是新增下界/末地节点的主要摩擦点：`build_portal` 需要玩家自己选坐标，而 `observed_targets` 只接受观察到的方块。可行做法是把「摆门位置」也做成一个可见目标（例如先 `place_block` 一个标记方块，再用该方块作为 `build_portal` 的 target），或者让 Mod 侧为 `build_portal` 提供「脚下前方空地」的合成 target。**这需要 Mod 侧配合，属于未核实项。**

---

## 7. 画法建议（对应 `views/task-graph/flow.js`）

现状：`layoutFlow` 按 `depends_on` 深度分列、同列顺序排布，卡片 190×68，状态符号 `▶ ✓ ○ ! Ⅱ ×`，长边（跨列 > 1）走顶部折线避让卡片。参考图可以直接借用的三点：

1. **阶段框**：给节点加可选 `stage`，在 `drawFlow` 里按同 stage 的节点外接矩形画一个圆角底框（参考图的 4 个彩框）。纯前端改动，不影响服务端 schema。
2. **边型区分**：`depends_on` 是「已解析的源节点」，不区分消耗型/站点型。若要复刻实线/虚线，需要 planner 在节点上多记一个 `edge_kind: "item" | "station"`（`from` / `from_any` 的选择处正好知道原因：requirement 的 fact 是 `inventory_at_least` 就是 item，是 `block_is` 就是 station）。这是**唯一需要改数据结构**的一处，建议放到下一轮。
3. **奖励标签**：参考图每张卡片有 `r=`。MineAstr 没有 per-node reward，只有 `budget`。若要做同类可视化，用 `budget.seconds` 或「该节点验证后推进的 milestone 序号」代替，不要引入假的 reward 数值。
