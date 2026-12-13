# 铁镐之后的里程碑（表驱动）

本文说明「铁镐之后做什么」这条线怎么落进数据表，以及新增一个里程碑要改哪里。
实现分别在 `survival_tables.py`（数据）、`survival_planner.py`（实例化）、
`task_runner.py`（派发）和 `views/task-graph/`（显示）。

跑通铁镐是 round 72 的成绩（295.94 s，空背包到铁镐），但铁镐之后的
「铁制工具 → 食物 → 火把」三段从未开始。本轮把三段都做成表条目，调度器只查表。

## 1. 数据表

### `MILESTONE_GOALS`（`survival_tables.py`）

| 字段 | 含义 |
| --- | --- |
| `title` | 中文标题，页面与日志都用它 |
| `items` | 验收证据 `(物品, 数量)`；每项都是服务端背包数量，不认画面或消息 |
| `any` | `True` 表示任一物品达标即完成（食物储备：任意一种熟食 6 个） |
| `seek` | 缺料时该换区观察什么（`survey_terrain` 的 seek） |
| `builder` | 用哪个构建器实例化：`iron_tools` / `cooked_food` / `torches` |

三个目标：

| 目标 | 验收（服务端证据） | 材料预算 |
| --- | --- | --- |
| `iron_toolkit` 铁制工具包 | `iron_pickaxe ≥1` **且** `iron_sword ≥1` **且** `iron_axe ≥1` | 3+2+3 = 8 铁锭，即 8 块粗铁；木棍 2+1+2 = 5 根 |
| `food_reserve` 食物储备 | 任一熟食 `≥6`（`cooked_beef` / `cooked_porkchop` / `cooked_mutton` / `cooked_chicken` / `cooked_rabbit`） | 6 块生肉 + 熔炉燃料（煤/木炭，或木板） |
| `torches` 火把 | `torch ≥4` | 1 煤 **或** 1 木炭 + 1 木棍 |

食物只收熟食：生鸡肉等有饥饿风险，生食不进目标链。

### `RECIPES` / `SMELT` / `HUNT`

新增行：

* `iron_sword`（2 铁锭 + 1 木棍 → 1，需工作台）、`iron_axe`（3 铁锭 + 2 木棍 → 1，需工作台）。
* `torch`（1 木棍 + `alternatives`：1 煤或 1 木炭 → 4，徒手）。
* 八种 `*_planks`（1 原木 → 4，徒手）；此前它们在 `iron_plan.wood()` 里是隐式的。
* `charcoal`（任意原木 → 1 木炭，燃料煤）；五种熟食的熔炼行（生肉 → 熟肉）。
* `HUNT`：生肉 → 可猎生物（`beef→cow`、`porkchop→pig`、`mutton→sheep`、`chicken→chicken`、`rabbit→rabbit`）。

### `GOAL_CHAINS`

每一条都是 `mine → smelt → craft` 的表版本，步骤声明的依赖由
`compile_graph` 按「谁产出这个事实」自动连边，没有写死的边列表：

| 目标链 | 步骤 | 外部输入 |
| --- | --- | --- |
| `iron_sword` | `smelt(raw_iron→iron_ingot ×2)` → `craft(iron_sword)` | 粗铁、燃料、木棍、工作台 |
| `iron_axe` | `smelt(raw_iron→iron_ingot ×3)` → `craft(iron_axe)` | 同左 |
| `iron_pickaxe` | `smelt(raw_iron→iron_ingot ×3)` → `craft(iron_pickaxe)` | 同左（`iron_plan` 仍走专用路线，表用于报表） |
| `torch` | `craft(torch)`，`alternatives=("coal","charcoal")` | 煤或木炭、木棍 |
| `charcoal` | `smelt(oak_log→charcoal)` | 原木、燃料 |
| `cooked_beef` 等 5 条 | `hunt(mob)` → `collect_items` → `smelt(生肉→熟肉)` | 燃料、熔炉 |

`goal_chain_plan` 现在支持 `mine` / `smelt` / `craft` / `hunt` 四种步骤，以及
`needs`（必需输入）、`alternatives`（或组）、`station`（工作台/熔炉）、
`produce`（熔炼产物名）。材料不在背包时返回 `None`，绝不会发出一个注定失败的合成。

## 2. 依赖链（自动连边）

```text
粗铁(8) ──mine/collect──┐
                        ├─ smelt ×5 ── iron_ingot(5) ─┬─ craft iron_sword
煤(8) ──────────────────┘                             └─ craft iron_axe
木棍(5) ── craft(planks→stick) ────────────────────────┘
工作台/熔炉：已观察则直接用；背包有则先放置；都没有则按 RECIPES 先合成再放置。
```

* 铁剑需要铁锭：`iron_sword` 的 `needs` 含 `iron_ingot`，熔炼节点产出它，于是
  自动连边（测试断言 `milestone_craft_iron_sword.depends_on == ["milestone_smelt_ingots"]`）。
* 铁锭需要粗铁：熔炼节点的 `needs` 含 `raw_iron`。粗铁不够时先补采，每采一块
  都用递增计数串联（第 2 块依赖第 1 块的拾取），所以图不能只挑最后一块。
* 粗铁需要石镐：`MINING_TOOL["raw_iron"]`。已持有更好的镐时，需求事实写成
  **实际持有的那把**（`best_tool`），否则「只有铁镐」会因 `stone_pickaxe ≥1`
  为假而卡死。
* 火把需要煤或木炭：`alternatives` 是或组；没有煤且背包有原木+熔炉时，
  自动插入 `smelt(charcoal)` 节点。

## 3. 派发顺序

`dispatch_starter` 先按 `GOAL_CHAINS` 表顺序找「工具已具备且材料已到手」的链；
全部满足后调用 `next_milestone_plan`，按 `MILESTONE_GOALS` 顺序取第一个能
实例化的里程碑。`task_runner._plan` 在「已拿到铁镐 / `iron_route_finished`」
且本地路线已结束时调用同一个函数。

材料不足时的行为：

* 里程碑构建器返回 `(None, gap)`，`gap` 是一句人话，例如
  `铁制工具包材料不足：需要 5 个铁锭，背包 0 锭 + 2 粗铁，还差 3 块粗铁，可见铁矿面只有 1 处`。
* `next_milestone_plan` 继续尝试下一个里程碑；能做的先做，做不了的把
  `gap` 汇总进 `run["reason"]`。这条「不空转」的行为有 runner 级测试。

## 4. 页面

`_public()` 新增两个字段：

* `milestones_remaining`：`["铁制工具包（铁镐 1/1, 铁剑 0/1, 铁斧 0/1）", …]`，
  已完成的目标不出现；三个都完成时是 `[]`。
* `goals_remaining`：`[{"item": "iron_sword", "missing": []}, …]`，只列
  `MILESTONE_GOALS` 用到的产出链，避免被已完成的开局材料淹没。

任务图直接渲染 `node.title`，没有标题白名单，所以新里程碑的节点（熔炼铁锭、
合成铁剑/铁斧、狩猎并拾取、烤制、合成火把、补做木板/木棍）无需前端改动即可显示。
补的是动作标签：`hunt` 等 op 现在有中文名，不会在「当前步骤」里露出 id。

## 5. 新增一个里程碑

1. `MILESTONE_GOALS` 加一行（`title/items/any/seek/builder`）；若分组方式不同于
   现有三类，在 `milestone_plan` 的 `builders` 里加一个构建器。
2. 用到的物品要有 `RECIPES` 或 `SMELT` 行；生物掉落要有 `HUNT` 行；矿物要有
   `BLOCK_SOURCES` + `MINING_TOOL` 行。
3. 若要按目标链实例化，加 `GOAL_CHAINS` 行（`skill` + `needs`/`station`/`alternatives`）。
4. 补测试：完整子图能生成、依赖边正确、材料不足时报出缺什么。
5. 调度器不需要改。

## 6. 测试

新增 `tests/test_milestones.py`（33 个用例）：表形状、工具包全链与缺料、
食物链的计数串联、火把的煤/木炭两条路径、派发顺序、`all_of` 谓词。
另有 runner 级测试（`tests/test_survival.py`）断言 `_plan` 真的派发里程碑，
以及 `_public()` 的 `milestones_remaining` 在有/无铁镐时都正确。

运行：`python -m unittest discover -s tests -q`（本轮 352 个）。
