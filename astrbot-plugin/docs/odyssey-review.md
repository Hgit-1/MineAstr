# Odyssey（IJCAI 2025）核实与可迁移性评估

调研日期：2026-11-29。核对方式：论文正式版 PDF（IJCAI proceedings）、arXiv v3 全文、GitHub 仓库文件树与关键源码、Hugging Face 模型/数据卡。凡未取得一手材料的内容在文中标「未核实」。

本文只做核实与评估，不改任何源码。

---

## 0. 结论摘要

1. 论文真实存在：**《Odyssey: Empowering Minecraft Agents with Open-World Skills》**，IJCAI-25 正刊（pp. 187–195，DOI `10.24963/ijcai.2025/22`），arXiv `2407.15325` v3。
2. 用户给的四组数字**基本核对成立，一处打折**：390,317 条 Wiki QA ✓、LoRA 微调出 MineMA-8B/70B ✓、183 组合技能 ✓、ObtainDiamond 2/5/10/15 分钟为 0.0%/21.7%/92.5%/100% ✓；"40 原子技能"是论文口径（32+8），但仓库只能数到 33 个文件，属**引用成立、复现打折**。代码 MIT、权重与数据在 HF 公开（70B 只发 adapter，13B 缺失）。
3. 但有 **两处归因需要纠正**，会直接影响 MineAstr 的判断：
   - ObtainDiamond 那组 21.7%→92.5%→100% 是**技能库**的成绩（论文 5.1 节标题即 "Open-World Skill Library"），不是 8B 模型的能力指标；模型的成绩在 Table 2/3 与 Fig. 4。
   - Odyssey **不使用像素输入**。观测是文本（biome / voxels / entities / inventory / health / position），决策链是"LLM 选出要执行的技能名（`{"program": ...}`）→ babel 解析该技能源码 → `await name(bot)`"。所以"像素输入不适用"这条对 Odyssey 不成立；真正不适用的是"每次决策调用一次 8B/70B 并执行模型选中的代码"这条链路。
4. 对 MineAstr 最有价值的不是模型，而是三件工程约定：**技能即"带前置/产出/证据的函数"**、**递归分派表（pre_item / pre_tool / pre_smelt / map_name / func）**、**停止原因是可路由的真实结果**（`stop_reason` 决定退出还是换点）。这三件与 MineAstr 现有 `task_graph` + `task_runner` + `survival-actions` 的结构高度同构，可直接借鉴；8B LoRA 与"生成代码"式策略不适用。

---

## 1. 用户说法逐条对照

| # | 用户说法 | 核实结果 | 一手证据 |
|---|---|---|---|
| 1 | Odyssey，IJCAI 2025 | **成立**。第 34 届 IJCAI（IJCAI-25），Proceedings pp. 187–195 | `https://www.ijcai.org/proceedings/2025/0022.pdf`；DOI `10.24963/ijcai.2025/22`；DBLP `conf/ijcai/0001LZCFZZS25` |
| 2 | 用 Wiki 生成 39 万条 QA | **成立**。精确数 **390,317** 条；来源为 Minecraft Fandom Wiki + minecraft.wiki 两站；爬虫开源 | 论文 Appendix D.1/D.2；数据卡写明 "over 390,000 instruction entries"；HF 数据集 `Aiwensile2/Minecraft_QA-pairs_Instruction_Dataset` |
| 3 | LoRA 微调出 MineMA-8B/70B | **命名成立**。基座 LLaMA-3-8B-Instruct / LLaMA-3-70B-Instruct；MineMA-8B-v3 的 LoRA 配置 r=64、alpha=128、dropout=0.1、lr=1e-4 | 论文 Appendix D.2 表 4；HF 仓库目录 `MineMA-3-8b-v1..v4`、`MineMA-3-70b-v1/v2` |
| 4 | 40 个原子技能 | **论文口径成立**：32 operational + 8 spatial = 40。**仓库只能数到 33 个文件**（`primitive/` 22 + `control_primitives/` 11，无重名），差额 7 个疑为未分发的 Voyager 原版技能。详见 §4.1 | 论文 Appendix C.1；仓库文件树（逐文件计数） |
| 5 | 183 个组合技能 | **成立**。`skill/compositional/` 恰 183 个 `.js`，`skills.json` 恰 183 条 | 仓库文件树 + `skills.json`（227 KB） |
| 6 | ObtainDiamond 5 分钟 21.7% | **成立**（Table 1 第 5 行；2 分钟为 0.0%） | 论文 Table 1；平均完成时间 6.48 ± 2.02 min |
| 7 | 10 分钟 92.5% | **成立** | 同上；正文原句 "from 21.7% at five minutes to 92.5% at ten minutes" |
| 8 | 15 分钟 100% | **成立** | 同上，第 4 列 100.0% |
| 9 | 代码/权重/数据全公开 | **成立**，但许可证分层且有权重缺口（见 §6） | 代码 `zju-vipa/Odyssey`（MIT，412★）；权重 HF `Aiwensile2/MineMA-8B`；数据 HF（CC BY-NC-SA 3.0） |

### 需要纠正的两处

**(a) 21.7%→92.5% 的归属。** 论文 5.1 节的开头是 "To demonstrate the superior capability of our open-world skill library… we first tested it on 5 basic programmatic tasks. We conducted 120 repeated experiments on each task"。Table 1 的表头没有列模型，正文把这组结果归因于技能库。同一节的对比表（Table 2/3）才是 MineMA 与 LLaMA-3-8B、Qwen2-7B、Baichuan2-7B、GPT-4o 的对比。

> 结论：把 21.7% / 92.5% / 100% 说成"8B 模型的能力"会高估模型、低估技能库。对 MineAstr 的意义反而更正面——这组数字说明**只要技能库够全、终止条件够硬，小模型甚至无模型也能跑通取钻链路**。
>
> 「Table 1 的 120 次实验是否完全无 LLM 参与」——论文未明写执行主体，标**未核实**；按 5.1 的措辞与仓库 `test_mc_skill()` 的调用方式，**推断**为直接跑技能库的递归分解。

**(b) "像素输入"。** Odyssey 的 env 是 Voyager 式的**纯文本观测**：`biome / timeOfDay / voxels / entities / health / food / position / equipment / inventoryUsed / inventory`（`actor.py: render_human_message`）。没有截图、没有视觉编码器。MineMA 是一个**文本问答模型**（Wiki QA），不是 VLA。

> 结论：MineAstr"没有视觉模型"不构成与 Odyssey 的差异；真正的差异是 Odyssey 每步调用一次 LLM 做"技能选择"（8B 或 70B），再把**整份技能库源码字符串**拼进 `eval("(async () => {" + programs + code + "})()")` 交给 Node 执行；MineAstr 让模型只输出受限 JSON 计划，由确定性 Node 技能按白名单执行。后者在安全与可审计性上更强，代价是技能必须提前写死、不能现场生成。

---

## 2. 论文与出处

| 项 | 值 |
|---|---|
| 标题 | Odyssey: Empowering Minecraft Agents with Open-World Skills（PDF 排版为 "O DYSSEY"，小体大写首字母） |
| 作者 | Shunyu Liu, Yaoru Li, Kongcheng Zhang, Zhenyu Cui, Wenkai Fang, Yuxuan Zheng, Tongya Zheng, Mingli Song |
| 单位 | 浙江大学（ZJU）；杭州城市大学；区块链与数据安全全国重点实验室；滨江区块链与数据安全研究院 |
| 会议 | IJCAI-25（第 34 届国际人工智能联合会议），Proceedings pp. 187–195 |
| DOI | `10.24963/ijcai.2025/22` |
| arXiv | `2407.15325`（v1 2024-07-22；v3 2025-05-31） |
| 正式 PDF | `https://www.ijcai.org/proceedings/2025/0022.pdf` |
| 代码 | `https://github.com/zju-vipa/Odyssey`（分支 `master`） |
| 权重 | `https://huggingface.co/Aiwensile2/MineMA-8B`（8B 全量 + 70B LoRA adapter） |
| 数据 | `https://huggingface.co/datasets/Aiwensile2/Minecraft_QA-pairs_Instruction_Dataset` |
| 团队 | 浙江大学 VIPA Lab（`https://www.vipazoo.cn/`），联系人 liushunyu@zju.edu.cn |

相关后续（非本次核实重点）：同组《Parallelized Planning-Acting for Efficient LLM-based Multi-Agent Systems》（arXiv `2503.03505`），仓库内 `Multi-Agent/` 目录即其实现。

---

## 3. 核实到的关键数字

### 3.1 Table 1：5 个基础程序化任务（每次任务 120 次重复）

| 任务 | 平均耗时 (min) | 2 min | 5 min | 10 min | 15 min |
|---|---|---|---|---|---|
| Crafting Table | 0.59 ± 0.79 | 95.8% | 99.2% | 100.0% | 100.0% |
| Wooden Tool | 0.95 ± 0.80 | 92.5% | 99.2% | 100.0% | 100.0% |
| Stone Tool | 1.48 ± 0.96 | 85.0% | 97.5% | 100.0% | 100.0% |
| Iron Tool | 4.43 ± 1.48 | 0.0% | 76.7% | 100.0% | 100.0% |
| **Obtain Diamond** | **6.48 ± 2.02** | **0.0%** | **21.7%** | **92.5%** | **100.0%** |

关键量级：**平均完成时间 6.48 ± 2.02 分钟，但 5 分钟内只有 21.7% 成功**——说明耗时分布明显右偏，慢的那部分不是"稍微慢一点"。对照 MineAstr 的实跑记录（`SURVIVAL-ACCEPTANCE.md`）：石镐在约 95–274 秒之间取得（不同世界差异大），粗铁只在 `a6f2c7f979e14576839b2302ed7cad34` 一次约 599 秒确认 1 块。也就是说 MineAstr 不是"慢一点"，而是**铁之后的路段基本没有跑通**，差距在组合技能与终止条件，不在模型。

### 3.2 Table 2/3 与 Fig. 4（模型能力，与技能库分开）

- 单轮长期规划（打怪）：MineMA-8B 在 1 zombie / 1 spider / 1 skeleton / 1 zombified piglin 上 8/8，LLaMA-3-8B 为 4/8；Voyager（GPT-4o-mini）为 3/3 但迭代次数高一个量级（67.3 vs 10.0）。
- 动态即时规划：MineMA-8B 在 Cook Meat 2/5、Obtain Leather 4/5、Collect Water 4/5；Qwen2-7B 与 Baichuan2-7B 多数 0/5–2/5。
- 自主探索：MineMA-8B 在 distinct items / distance / items crafted / recipes unlocked 四项上超过 Voyager(GPT-4o-mini)、DEPS、ReAct、AutoGPT。
- 消融（正文 5.3）：**去掉技能库后，8B 模型"largely incapable of generating executable codes"**；去掉 planner 则探索能力显著下降。这句是本文最重要的可迁移结论。
- MCQ 知识测试（Table 5，5 次平均）：Llama-3-8B-Instruct 61.09% / 54.38% → MineMA-8B-v3 62.99% / 62.42%；Llama-3-70B 77.41% / 72.52% → MineMA-70B-v1 78.11% / 73.03%。**知识增益有限（+1.9 / +8.0 个百分点）**，说明 Wiki QA 微调主要补的是"游戏常识"，不是"操作能力"。

### 3.3 实验条件（影响可迁移性，务必注意）

- Minecraft **1.19.4**（Fabric + Fabric API + Mod Menu + Complete Config + Multi Server Pause + Better Respawn）。MineAstr 是 **1.21.1 / NeoForge**。
- 初始化接口 `respawnAndClear(bot)`：换出生点、清空背包、**难度设为 peaceful**。也就是说 Table 1 的取钻成绩是在**无敌对生物**下取得的，与 MineAstr 的默认生存难度不可直接比较。
- 时间预算：单次推理上限 24,000 ticks（20 分钟），超过即中断（`inference_sub_goal` 中的 `if self.step_time[-1] >= 24000`）。

---

## 4. 仓库结构要点

`zju-vipa/Odyssey`（master，412★ / 31 fork，最后推送 2025-10-22），顶层：

```
LICENSE                     MIT，但版权行是 "Copyright (c) 2023 MineDojo Team"
LLM-Backend/                FastAPI 包一层 llama.cpp / HF 推理，供 Python 侧调用
MC-Crawler/                 Wiki 爬虫（Fandom + minecraft.wiki）→ markdown
MC-Comprehensive-Skill-Library/   递归式"取任意物品"技能库（789 种主物品）
MineMA-Model-Fine-Tuning/  LoRA 训练 / 数据生成 / 评测 / 模型用法
Odyssey/                   agent 主程序（planner / actor / critic / skill / env）
Multi-Agent/               后续论文的并行规划-执行框架
```

### 4.1 技能库如何定义

技能不是"动作"，而是**一段 `async function name(bot, ...)` 的 JS 源码 + 一句自然语言描述**，以文本形式注册进向量库：

- `Odyssey/skill_library/skill/primitive/*.js`：22 个文件
  - **8 个空间技能**：`findSuitablePosition`、`goto`、`checkAdjacentBlock`、`checkBlockAbove`、`checkBlocksAround`、`checkNearbyBlock`、`checkNoAdjacentBlock`、`getAnimal`
  - **14 个新增操作技能**：`plantSeeds`、`feedAnimals`、`killAnimal`、`killMonsters`、`cookFood`、`eatFood`、`equipArmor`、`equipAxe/Hoe/Pickaxe/Shovel/Sword`（5 个）、`getLogsCount`、`getPlanksCount`
- `Odyssey/odyssey/control_primitives/*.js`：**11 个**——`mineBlock`、`craftItem`、`smeltItem`、`placeItem`、`killMob`、`exploreUntil`、`shoot`、`useChest`、`craftHelper`、`givePlacedItemBack`、`waitForMobRemoved`。
- `skill/compositional/*.js`：**183** 个，按家族分布（本次逐一统计）：

| 家族 | 数量 | 家族 | 数量 |
|---|---|---|---|
| `craft*` | 94 | `kill*` | 17 |
| `collect*` | 21 | `mine*` | 14 |
| `equip*OrCraftOne` | 8 | `smelt*` | 6 |
| `breed*` | 4 | `cook*` | 4 |
| `place*` | 4 | `make*` | 3 |
| `plant*` | 3 | `catch*` / `deposit*` / `hoe*` / `shear*` / `take*` | 各 1 |

- `skill/description/*.txt`：每个组合技能一句英文描述，与 `compositional/` 一一对应（184 个文件，比代码多 1 个残留）。
- `skill/skills.json`：`{"<name>": {"code": "<整段源码>", "description": "Name: X; Description: ..."}}`，183 条，227 KB。由 `generate_skill_json.py` 从上述两个目录拼装。

> **口径差异（重要）**：论文说 "32 operational + 8 spatial = 40"，并称其中 18 个 operational 来自 Voyager。但仓库里能数到的只有 `primitive/` 22 个 + `control_primitives/` 11 个 = **33 个不同文件**（两者无重名）。差的 7 个应是 Voyager 原版里未随本仓库分发的部分（`SkillManager` 从 `skill_library/skill/primitive/` 与 `control_primitives/` 两处加载，见 `agents/skill.py: load_skill_primitives/load_mc_skill_primitives`）。**"40" 只能按论文引用，落到代码是 33 个文件**——论文与仓库不一致，标**部分核实**。
>
> 推论：所谓"40 个原子技能"不是硬性工程数字，可增可减。MineAstr 的 26 个 op 已经是一个自洽的原子集，不需要向 40 看齐。

**接口约定（这是最值得抄的部分）**：

- 统一签名 `async function skillName(bot, ...params)`，`bot` 是 mineflayer 实例，其余是基本类型或 `Vec3`。
- **无显式前置条件字段**：前置条件写在函数体里（`if (!ironPickaxe) await craftIronPickaxe(bot)`），也就是"**缺什么就递归补什么**"。
- **无显式后置条件/证据**：成功判定靠函数内的 `bot.chat("... mined.")` 加外部的 critic；`bot.save("xxx_mined")` 只是发事件。
- **失败处理是"聊天 + 静默返回"**：183 个文件里 **70 个**含 `bot.chat(...)` 后紧跟裸 `return;`（失败与成功对调用方不可区分），**0 个**抛出 `Error`。这是 Odyssey 的明显弱点，MineAstr 不能照抄。

### 4.2 技能如何组合与调度

两条**并存**的路线，容易混淆，分开看：

**(A) MC-Comprehensive-Skill-Library：查表递归（确定性，无 LLM）**

```js
obtainItem(bot, count, type)            // 入口：我要 count 个 type
  → getFunc(type)                       // 查 func.json：craft / mine / smelt / kill / collect_mine
  → craftItem | mineItem | smeltItem | collectItem
      → 查 pre_item.json / pre_tool.json / pre_smelt.json / pre_collect.json 得到"下一步要什么"
      → 递归回 obtainItem
```

参数表规模（实测）：`func.json` **788** 条物品→方式映射；`pre_item.json` **630** 条配方（如 `furnace => [["8 cobblestone"], 1, true]`）；`pre_tool.json` **92** 条"物品→所需镐"；`pre_smelt.json` **51** 条；`map_name.json` **22** 条方块↔掉落映射（如 `diamond => ["diamond_ore","deepslate_diamond_ore"]`）。README 称覆盖三维度共 **789 种主物品**。

这就是一个**纯数据驱动的依赖图**：加一种新物品只需加表项，不改调度代码。

**(B) Odyssey agent：LLM 选技能 + eval 执行（论文里的主链路）**

```
Planner(Curriculum) ── 产出子目标列表（JSON 数组，如 ["craft stone pickaxe", "mine diamond"]）
      ↓
SkillManager ── Chroma 向量库（paraphrase-multilingual-MiniLM-L12-v2），按子目标检索 top-k（默认 10）技能源码
      ↓
ActionAgent ── 把检索到的源码 + 任务 + 上轮 critique 拼成 prompt，让 LLM 输出
               {"program": "<技能名>", "reason": "..."}
      ↓
babel 解析被选中的源码取函数名（`actor.py`），Node 桥再把
「整份技能库源码 + `await name(bot)`」拼成字符串 `eval` 执行（`index.js:256`）
      ↓
Critic ── 判定本轮是否完成子目标；未完成则产出 critique 进入下一轮
```

注意：ActionAgent 的输出**不是动作，也不是坐标或参数**，而是"**从检索到的候选技能里选一个名字**"（`action_template.txt` 明确要求只回 `{"program": ..., "reason": ...}`）。所以论文说的"LLM 写代码"实际是**LLM 选技能**；技能代码本身是离线写好的（Voyager 式积累 + 作者手写），不在推理时生成。

四条 prompt 分支对应三个任务：`combat_sys_prompt`（长期规划，只允许 `craft X`）、`farming_sys_prompt`（动态即时规划）、`explore_sys_prompt`（自主探索）。

### 4.3 LoRA 微调的数据格式

`MineMA-Model-Fine-Tuning/LoRA Fine-Tuning Codes/LLaMA3 Fine-tune code.py`：

- 数据：`pandas.read_json` → **95% / 5% 随机切分**，字段为 `instruction` / `output`。
- 模板：手写 Llama-3 chat 头
  ```
  <|start_header_id|>system<|end_header_id|>\n\n<固定系统提示：你是回答 Minecraft 问题的 LLM><|start_header_id|>user<|end_header_id|>\n\n{instruction}<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n{output}<|eot_id|>
  ```
- **loss 只算回答**：`labels = [-100] * len(instruction_ids) + response_ids`。
- `MAX_LENGTH = 1024` 硬截断。
- LoRA：`target_modules = [q,k,v,o,gate,up,down]_proj`，`r=32, alpha=64, dropout=0.1`（脚本默认值；论文 Table 4 中 v3 用 r=64/alpha=128）。
- 基座：`AutoModelForCausalLM` + `device_map="auto"`，bf16；70B 用 4×A6000，8B 用 1×A6000。

数据生成（`Training Dataset Generation/training dataset generation code.py`）：用 OpenAI 兼容接口（模型名留空，说明可换任意后端）按四类模板批量生成——**Short / Long / Bool / Normal Answer**，每段 Wiki 文本要求生成 20–30 对，格式用 `prompt / ---- / response / ----` 分隔再解析。**注意**：数据卡写的是 GPT-3.5-Turbo，论文正文写 "GPT-assisted"，生成脚本本身不锁模型——「39 万条分别由哪个模型生成」**未核实**。

### 4.4 模型在系统里承担什么角色

四个 LLM 角色，全部可用 MineMA 替换（`main.py` 里四个 `*_model_name` 同填一个模型）：

| 角色 | 输入 | 输出 | 是否直接控制 Bot |
|---|---|---|---|
| Planner（curriculum） | 任务 + 背包 + 里程碑 | 子目标列表 JSON | 否 |
| ActionAgent | 候选技能源码 + 观测 + critique | `{"program": "<技能名>"}` | 否（间接：选中的技能会跑） |
| Critic | 观测 + 任务 + 上下文 | `{"success": bool, "reasoning": ...}` | 否 |
| Comment | 观测 + 任务 | 一句自然语言 | 否 |

**唯一的硬成功判定在 `critic.py: check_subgoal_success`**，是 5 条 `if` 的背包查表（`crafting_table` / `wooden_pickaxe` / `stone_pickaxe` / `iron_pickaxe` / `diamond` in inventory），其余情况走 LLM critique。也就是说：**Odyssey 的证据链是"背包文本 + LLM 自评"**，没有服务端方块状态回执、没有 tick 对齐、没有 run_id/bot_uuid 绑定。MineAstr 的 `evidence` 通道（`inventory_at_least` / `block_is` / `milestone` / `dimension_is` + tick/epoch 新鲜度 + run 绑定）在这一维度上明显更强，属于**不要往回退**的部分。

---

## 5. 可迁移 / 需改造 / 不适用

### 5.1 可直接借鉴（照结构抄，不改语义）

| 借鉴点 | Odyssey 的做法 | MineAstr 落点 |
|---|---|---|
| **技能 = 带前置/产出的独立单元** | 组合技能靠"缺什么就递归补什么"（前置写在函数体里，没有独立字段） | 已有：`task_graph` 的 `requires/produces/done_when` + `from_any` 备选；MineAstr 的字段化表达比 Odyssey 更强，需要补的只是"技能登记表" |
| **递归分派表** | `func.json`(788) / `pre_item.json`(630) / `pre_tool.json`(92) / `pre_smelt.json`(51) / `map_name.json`(22) | `survival_planner.iron_plan()` 里的 `craft()/dig()/station()` 是同一思路的**硬编码版**；可把配方/工具/掉落三张表抽成 JSON，让"取任意物品"不再写死链 |
| **方块↔掉落映射** | `map_name.json`：`diamond → [diamond_ore, deepslate_diamond_ore]` | `EXPOSED_ROCK` 正则 + `IRON_FACES` 集合硬编码在 JS；抽表后可支持铜/金/红石而无需改代码 |
| **停止原因是真实结果** | `mineDiamond` 找不到矿只 `bot.chat` + `return`（弱点） | MineAstr 已有 `stop_reason`：`iron_visible / depth_limit / sand_below / no_safe_cut / low_health / liquid_ahead / steep_drop / walk_failed / surface_reached`，且 Python 侧分成 `TERRAIN_HAZARD_STOPS` 与 `TERRAIN_SITE_STOPS` 两类路由——**比 Odyssey 好，保留** |
| **技能库规模化的组织方式** | 按 `<动词><目标>` 命名，一族一文件，描述与代码同目录 | 建议 MineAstr 用同样命名：`craft_stone_pickaxe`、`collect_cobblestone`、`mine_raw_iron`、`smelt_raw_iron` |
| **技能描述可检索** | 描述文本进向量库，按任务检索 top-k | MineAstr 的 `skills/minecraft-survival/SKILL.md` 已是同类"知识段"，配合 `knowledge.py` 的 RAG 即可，**不需要向量库 + Chroma** |

### 5.2 必须改造（结构可留，机制要换）

| 事项 | Odyssey | MineAstr 必须改成 | 原因 |
|---|---|---|---|
| **规划表示** | LLM 输出子目标字符串 → 再选技能 | 受限 JSON 计划（`schema_version/nodes/actions`），白名单 op，`task_graph` 编译 + 环检测 | 已实现，且是安全边界；字符串子目标无法静态校验 |
| **成功判定** | 背包 + LLM critic（`check_subgoal_success` 5 条硬编码 if） | 服务端证据：`inventory_at_least` / `block_is` / `milestone`，带 tick/run 绑定与新鲜度 | LLM 自评不可复现、不可审计 |
| **失败传播** | 70/183 技能 `chat + return`，调用方无法区分成功失败 | 回执必须带 `stop_reason` + 结构化字段（`target/can_continue/depth/stone_exposed`），且分类到 HAZARD/SITE/PRECONDITION | 否则上层只能靠 LLM 猜，MineAstr 会静默续跑 |
| **技能选择** | 每步一次 LLM 调用（8B/70B） | 规则先筛合法候选 → 小模型只做**排序**（已有 `policy-scorer.js`，~1.5 万参数，纯 JS 前向，默认关闭） | 无 8B 推理预算；且 `ml/README.md` 已证明打分器比规则基线 top1 高 7.7–12.6 pt，但不宜默认开启 |
| **组合技能的表达** | 源码递归调用（运行时才知依赖） | 声明式图（`requires.from_any` 有序备选 + `depends_on` 解析），运行前即可静态检查 | 可离线验证"这条路走不通"，而不是跑到半路才发现 |
| **探索动作** | `exploreUntil(direction, 60s, predicate)`：任意方向、任意时长、由 predicate 决定何时停 | 模型候选计划里不许出现 `explore`；`survey_terrain` 必须带 `seek`；再由 `MAX_SURVEYS=24` 封顶 | 防止"无限转圈"；Odyssey 的 `exploreUntil` 每次最长 1200 s，且失败只返回 undefined |
| **世界版本** | 1.19.4 + Fabric + peaceful | 1.21.1 + NeoForge + 默认难度 | 方块名（`deepslate_*`）、配方、生物行为都要按 1.21 重验 |

### 5.3 不适用（明确不做）

| 事项 | 理由 |
|---|---|
| **LoRA 微调 8B/70B 做 Minecraft QA** | ① 无推理预算（现网是 Node + 纯 JS 打分器）；② 收益有限：MCQ 只 +1.9/+8.0 pt（Table 5），而 MineAstr 的瓶颈是"石镐之后没有可执行计划"，不是游戏常识；③ 训练需 A6000 级算力，超出授权范围（`docs/learning-escalation-policy.md` 要求先用规则证明失败 3 次且属感知/控制精度问题）。**如需游戏常识，走 `knowledge.py` 的 RAG，成本低两个数量级** |
| **让 LLM 生成可执行 JavaScript** | Odyssey 的 Node 桥用 `eval("(async () => {" + 全量技能源码 + 执行代码 + "})()")` 跑代码（`env/mineflayer/index.js:253`）。移植这条等价于把任意代码执行权交给模型，与"模型输出是数据不是代码"（`task_graph.py` 首行）直接冲突；MineAstr 的 `ACTIONS` 白名单是硬约束 |
| **像素 / 视觉输入** | Odyssey 本身也不用像素（纯文本观测），所以这不是"抄不来"，而是"两家都不需要"；MineAstr 若引入视觉，属于新增能力而非迁移 |
| **peaceful 难度下的成绩作为基准** | Table 1 在 peaceful 下取得；MineAstr 有怪、会掉血、会溺水（SURVIVAL-ACCEPTANCE.md 多次记录溺水/死亡）。同类比较必须注明难度 |
| **Vector DB（Chroma）+ 嵌入模型** | 183 条技能规模下，关键词/白名单查表足够；引入 Chroma 会增加一个 Python 长驻依赖和 400 MB 级模型，与"节点不跑 8B"的约束同源 |
| **`bot.chat` 作为状态通道** | MineAstr 的状态通道是 WebSocket 回执 + 服务端证据；聊天栏不可靠（会被玩家看到、会被截断、无 ack） |
| **`mineflayer-collectblock` 直接挖** | MineAstr 有"禁挖支撑、保护方块、可见性校验、命令限流"等约束，`collectBlock` 会绕过这些。现有 `dig_block` 走 `human-actions` + `navigationAllowDigging` 才是合规路径 |

---

## 6. 许可证与合规

| 资产 | 许可证 | 备注 |
|---|---|---|
| 代码 `zju-vipa/Odyssey` | **MIT** | `LICENSE` 的版权行是 **`Copyright (c) 2023 MineDojo Team`**，因为整个 agent 框架派生自 Voyager（MineDojo，MIT）。若借鉴代码，**必须同时保留 MineDojo 与 Odyssey 作者的版权声明**；MIT 允许商用与闭源再分发，但需带许可文本 |
| 数据集 `Minecraft_QA-pairs_Instruction_Dataset` | **CC BY-NC-SA 3.0** | **禁止商业使用**；衍生作品须同协议共享。MineAstr 若打包该数据（哪怕只做评测）需评估"非商业"是否成立；若只是本地实验则风险低，但**不可随发行版分发** |
| 模型权重 `Aiwensile2/MineMA-8B` | 卡片标 **CC BY 4.0** | 但基座是 LLaMA-3，**Meta Llama 3 Community License 仍然适用**（署名 "Built with Meta Llama 3"、月活 >7 亿需单独授权）。两协议叠加后，"CC BY 4.0"不能单独作为依据 |
| 项目自身（MineAstr 插件 / Mod） | **AGPL-3.0** | 与 MIT 兼容（MIT → AGPL 方向可合），但 AGPL 的分发义务会作用于包含 MIT 代码的整体；引用 Odyssey 代码片段时在文件头保留 MIT 声明即可 |

**结论**：代码层面可安全借鉴（MIT），但要注意 LICENSE 里的 MineDojo 版权；**数据不要进发行包**；**权重不要随项目分发**（体积 + 双协议）。

---

## 7. 未核实 / 存疑清单

1. Table 1 的 120 次实验是否完全不用 LLM——论文未明写，**未核实**（推断为直接跑技能库）。
2. 390,317 条 QA 分别由哪个模型生成、四类各占多少、去重率——论文与数据卡口径不一（GPT-3.5-Turbo vs "GPT-assisted"），**未核实**。
3. 数据卡声称的 `MineMA-13B`（v1/v2，基于 LLaMA-2-13B-Chat）在 HF 仓库中**不存在**：66 个文件里只有 `MineMA-3-8b-v1..v4` 与 `MineMA-3-70b-v1/v2`。论文 Table 4 也未列 13B。属**文档与产物不一致**。
4. 论文称"All datasets, model weights, and code are publicly available"，但 **70B 只发 LoRA adapter**（需自备 LLaMA-3-70B-Instruct 基座，受 Meta 许可与访问审批约束），**13B 缺失**。严格说是"部分公开"。
5. 仓库 `Odyssey/skill_library/skill/primitive/goto.js` 存在拼写错误 `bot.entity.positon`（无 `i`），该函数实际会抛 `TypeError`。说明**仓库代码未经完整回归**，借鉴时不能默认"官方实现即正确"。
6. `skills.json` 中部分条目与 `compositional/` 源码存在细微差异（如 `mineDiamond` 的描述文本被 `generate_skill_json.py` 追加了前缀），**不影响行为**，但说明存在手工编辑痕迹。
7. 仓库无 CI、无测试目录、无 `requirements` 锁定（`LLM-Backend/requirements.txt` 未固定版本），**复现性未核实**。
8. `MC-Comprehensive-Skill-Library/README.md` 声称 789 种主物品，本次**未逐一验证**该计数（只验证了 `func.json` 788 条键）。
9. **"40 个原子技能"的 7 个缺口**：论文称 32 operational，仓库只有 25 个 operational 文件（22 − 8 spatial + 11 control_primitives）。差的 7 个属"论文声称但未随仓库分发"，**未核实**具体是哪 7 个。不影响"40/183"作为论文引用的真实性，但**不能把 40 当成可复现的工程数字**。

---

## 8. 与已有调研文档的关系

`docs/` 下现有：`learning-escalation-policy.md`、`video1-analysis.md`、`video2-analysis.md`、`video3-analysis.md`。**`docs/ml-strategy-review.md` 不存在**（本次核实，工作区与插件 worktree 内均无该文件）。

因此本文与 `learning-escalation-policy.md` 对齐，未发现术语冲突。该文档定义的三条边界在本文中的对应关系：

| `learning-escalation-policy.md` 的约束 | 本文的对应结论 |
|---|---|
| 学习方案只能在"规则已回归 + 真实失败 ≥3 次 + 属感知/控制精度"时启用 | §5.2 / §5.3：Odyssey 的 8B LoRA 不满足该门槛（瓶颈是缺计划，不是精度） |
| 模型只做候选打分，不接管安全底线 | §5.2：保留 `policy-scorer.js` 的"只重排合法候选"契约 |
| 不得用种子/区块缓存/隐藏信息 | §5.2：Odyssey 的 `exploreUntil` 用 `bot.findBlock(maxDistance:32)` 属于"客户端可见"，可接受；但 MineAstr 更严，仍走 `clearSight` 视线校验 |
| 必须带确定性回退 | §5.2：`policy-scorer` 的 6 种 `FALLBACK` 原因即该要求的实现 |

**唯一需要指出的口径差异**：`ml/README.md` 把模型定位为"`explore()` 内的 8 邻域候选排序"，而本文建议把同一套打分器扩展到"技能选择"层面（见 `skill-library-design.md` §8）。两者不冲突——前者是"往哪走"，后者是"下一步做哪个技能"，可以共用同一个 JSON 权重文件与同一套回退逻辑，但不能共用同一个输出头。
