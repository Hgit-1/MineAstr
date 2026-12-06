# 固锁诊断与「规则 vs 线上 AI」路线评审

日期：2026-11-29
性质：只读诊断 + 设计评审。未改动任何源码、测试、配置，未启动 Minecraft，未跑 Gradle，未提交 git。
数据来源：本机两套测试的真实输出、`/tmp/mineastr-progress.log`、`/tmp/mineastr-loop-023..056*.log`（含 client 日志）、`run/config/mineastr/agent-runtime/` 下已部署的运行时快照、`src/` 当前工作树。
凡推测处均标「推测」。

---

## 0. 结论先行

1. **两套测试基线**：JS agent 首次跑为 **257 项 / 256 通过 / 1 失败**；Python 插件 **155 项全通过**。我分析期间有一项 JS 失败被另一个 worker 修掉了（详见 §1.2），收尾复跑为 **259/259 全通过**。
2. **「固锁」不在测试里，在运行时常量和测试写法里**。27 个可分析轮次中，**0 个**失败是因为某条断言把错误行为锁死了。按主因归类：逻辑 bug 14 个（51.9%）、保护规则过严 10 个（37.0%）、常量写死 2 个（7.4%）、真实能力不足 1 个（3.7%）。若把「某个 (c)/(d) 常量是失败诱因之一」也算进来，则 (c)+(d) 从 12 轮升到 **16/27 = 59.3%**（r37 属边界情形，见 §10）。
3. **唯一一条当前失败的测试不是固锁，是对的真 bug**：`stair_exit` 遇到一级无法落脚的台阶就把整轮判死。我复现确认它在物理合法的楼梯上依然失败，属于要修的缺陷，改断言会掩盖它。
4. **线上 AI 已经是既有依赖，不是新增依赖**。`main.py:208` → `companion._generate` → `context.llm_generate(chat_provider_id, prompt)` 早已接通并配好 provider。它现在不参与决策的原因是 `task_runner._plan` 的路由门（`local_route` + `seek or surveys<3`），不是缺能力。**最近 30 轮里模型调用次数 = 0**（60 个日志文件里 `模型` 出现 0 次）。
5. **建议：不放弃规则，也不急着上大模型。先做 A（放宽常量 + 修 4 个真 bug + 扩表），再以开关形式做 B（规则筛合法技能，模型只挑 id 和参数），不做 C（模型直接生成节点依赖图）。**
6. 顺带查到一个**比固锁严重得多的问题**：`skyAbove`（`survival-actions.js:490`）在 1×1 竖井里恒为真，导致无路线分支把 37 格深的井底判成「已到地表」，`escaped_steps: 0` 却报 `surface_reached`。这是**假成功**，直接破坏服务端证据的诚实性。见 §6.1。

---

## 1. 测试基线

### 1.1 首次实测（本次诊断的起点）

| 套件 | 命令 | 结果 |
|---|---|---|
| JS agent | `cd src/agent && npm test` | **257 项，256 通过，1 失败**，耗时 28.1 s |
| Python 插件 | `cd auto-survival-plugin && python -m unittest discover -s tests -q` | **155 项全通过**，耗时 0.81 s |

唯一失败项：

```
test at test/survival-actions.test.js:1530:1
✖ one unlandable tread in a long climb is skipped, not fatal
  AssertionError: the climb must continue past one bad tread (ended at y=60, error=none)
```

### 1.2 收尾复跑（重要：工作树在我分析期间被并发修改）

| 时间点 | 用例数 | 结果 |
|---|---|---|
| 首次跑（本次基线） | 257 | 256 通过 / 1 失败 |
| 收尾复跑 | **259** | **259 通过 / 0 失败** |

差异来自另一个 worker 在同一时段改动了 `src/agent/survival-actions.js`（14:31 → 15:13，文件从 82 KB 增到 88 KB）和 `test/survival-actions.test.js`（新增 `stairShaft()` 夹具、新增 `survival_tread_recut` 分支）。**本报告的行号以我最后一次读取（15:1x）为准，若与后续版本不一致请以 git diff 复核。**

结论上这一点很关键：**那条测试本身就是「对着真 bug 写的」，它失败说明实现没做到，改它才是固锁。**

---

## 2. 方法

1. 逐轮解析 `/tmp/mineastr-loop-0NN.log` 的 `DISPATCH` / `GRAPH` / `POSITION` / `RuntimeError` 行，取每轮最后一个 `GRAPH` 的 state 与 reason 作为阻塞点，并统计该轮每个 op 的派发次数。
2. 用 `/tmp/mineastr-progress.log` 里每轮的 `root cause #N` 记录交叉验证归类（该日志是执行者自己写的复盘，含修复动作，可作为「哪一类改动真的修好了它」的证据）。
3. 对每个可疑常量，回到源码确认它**实际被谁读、读来干什么**；对「疑似假成功」的分支，在 `/tmp/lockdiag/` 下用只读副本 + 桩对象做最小复现（不触碰 `src/`）。
4. 对模型链路，复制 `task_runner.py` / `survival_planner.py` / `survival_tables.py` 到 `/tmp/lockdiag/asplugin/`，用 `iron_plan` / `iron_survey_target` 的真实返回值复刻 `_plan` 的分支条件，枚举背包状态 × surveys ∈ {0,3,24}。

工作量：34 个日志文件、**1963 次动作派发**、27 个可分析轮次（另 2 轮是 harness 自身中止、1 轮尚未结束）。

---

## 3. 最近 30 轮的阻塞原因四分类

窗口：round 27–56（含 30 个编号）。
排除：**round 27 / 36 = harness 自身中止**（`Expected an empty, no-death start`，0 次派发）；**round 56 = 日志截断、尚未结束**（t=101 s，仍在 `soil_staircase`/`survey` 循环）。
有效样本：**27 轮**。

### 3.1 总表

| 类别 | 轮数 | 占比 | 说明 |
|---|---|---|---|
| (a) 真实能力不足 | 1 | 3.7% | 出生点在地穴口袋/树冠上，附近树与石都不可达；环境本身没有可采目标 |
| (b) 逻辑 bug | 14 | 51.9% | 路线记账、目标绑定、退出条件缺失、wiring 漏传 |
| (c) 保护规则过严/误判 | 10 | 37.0% | 结构置信度误判自然岩石、门闩半径、可开门方块误保护、寻路超时阈值 |
| (d) 常量/配置固锁 | 2 | 7.4% | 换区/干挖预算、勘探视线锥 |
| — | 27 | 100% | |

**(c)+(d) = 12 轮 = 44.4%**；若计入「(c)/(d) 是诱因之一」的 4 轮（30、38、40、55），则 **(c)+(d) 参与 16 轮 = 59.3%**（r37 属边界情形：主因是路线未清的逻辑 bug，但干挖预算被同一条规则连带耗尽，见 §10）。

**断言类固锁：0 轮。** 27 轮里没有一轮是因为「测试断言了旧行为，所以只能照旧实现」。

### 3.2 逐轮归类

| 轮次 | 阻塞现象 | 主类 | 诱因之一 (c)/(d) | 证据 |
|---|---|---|---|---|
| 28 | `来路已改变，拒绝强行返回` | b | — | `index.js` 只给 3 个 op 传了 `digSoil`，`stair_exit/cave_exit` 拿到 `undefined`，验证式上升被静默跳过 |
| 29 | 同上 | b | — | `mine_descent` 一步未挖却持久化了 1 点路线，`stair_exit` 要走一条不存在的通道 |
| 30 | `已用完换区观察次数`（811 s 原地） | b | d（`MAX_SURVEYS=24`） | 掉进 2 格坑后 `explore()` 无「被困」恢复分支 |
| 31 | `寻路超时 … 剩余=1.71 格` | **c** | — | 一格跳跃给了 5 s，pathfinder 放弃；修复是 5 s→9 s 重试 |
| 32 | `换区两次并已干挖一次` | **d** | — | 只走了 1 步竖井就判「站点耗尽」：`MAX_RELOCATIONS=2` 与真实勘探量不匹配 |
| 33 | 20 次 `已露出石面` 却挖不动 | **c** | — | `automaticNavigationBreakAllowed` 把任何 `openable` 方块（含自己放的工作台）当保护 → `服务端策略禁止破坏该方块` |
| 34 | `原台阶某级无法落脚` | b | — | 下一级在正上方同列，pathfinder 拿到「已重叠」目标永不落地 |
| 35 | `没有可用的原路返回记录` | b | — | `survey_terrain` 也没拿到 `digSoil`；失败的 `cave_enter` 未清洞内路线 |
| 37 | `换区两次并已干挖一次` | b | — | `stair_exit` 靠挖上升成功后未清台阶路线，`mine_descent` 每次都回「先退出已有的采石台阶」，整段下行预算空转 |
| 38 | 超时 1500 s（14 条竖井 × 3–4 格） | b | **d**（`DRY_DESCENT_LIMIT=4`、路线上限 24） | 规划器每轮重开新井而不在原井继续下挖 |
| 39 | `没有可用的原路返回记录` | b | — | 下行 `confirmedWalk` 失败时未记 tip，「零挖即删空路线」把 Bot 正在其中的井删了 |
| 40 | 29 次 survey、`没有找到能安全走到…的站位` ×6 | **a** | d（`approachSurvivalDig` 站点搜索范围） | 出生点 6 格口袋里所有树都不可达 |
| 41 | `原台阶某级无法落脚` | b | — | 上一轮「1.6 格容差算到达」本身是 bug，跳过了真实移动 |
| 42 | `没有可用的原路返回记录`（人在地表） | b | — | 0 挖下行清了空路线，随后 `stair_exit` 把「无井」当致命，缺「已在地表」短路 |
| 43 | 24 次 `mine_descent` 全 `no_safe_cut`，`cave_enter` 30 次失败 | **c** | — | 服务端 `computeStructureConfidence` 把自然岩石判成结构 |
| 44 | `cut_unavailable:stone` | **c** | — | 同上：`canBreak(stone)` 为 false |
| 45 | `can_break:stone:stone` | **c** | — | 同上，clause 诊断首次点名 |
| 46 | 到 y=58 后被 `can_break:nearby_door:st/di` 全否 | **c** | — | 「门在附近」判定用 ±4 垂直/10 水平，地表门否决 y=58 的所有切口 |
| 47 | `can_break:nearby_door:grass/gravel` | **c** | — | `awarenessAt` 未传入，clause 分类器只能落回「nearby_door」兜底 |
| 48 | `can_break:structure:gran/ande ≥80` | **c** | — | 埋深加分（12+15）不分材质，任何自然岩石都过 45/80 线 |
| 49 | 井到 y=48 后 `没有可用的原路返回记录` | b | — | `liquid_ahead` 在 `confirmedWalk` 记 tip 之前返回，10 格真井被当空路线删除 |
| 50 | `来路已改变`（站在自己起点上） | b | — | 挖完露头石后 Bot 升到 y=67、tip 在 y=66，缺「已高于 tip」判定 |
| 51 | `来路已改变` | b | — | 观察层把「可见但未走过」的探挖列喂进计划，`soil_staircase` 把它记成已走地面 |
| 52 | `can_break:structure:ande/ston`（58 次 can_break） | **c** | — | `enclosureIsBuilt` 修好后仍有另一条加分路径过 80 |
| 53 | `can_break:structure:ston` + `block:copper_ore` | **c** | — | `isLikelyConstructed` 先匹配构造词表且含 `copper`，矿脉被当人造；安山岩/花岗岩无匹配则默认 true |
| 54 | 87 次 survey 卡在一点 | **d** | a（树冠出生） | 勘探俯仰角写死 −30..+55°，站在树冠上树干永远在下方、射线被叶片挡 |
| 55 | 25 级下行到 y=49 后 `原台阶某级无法落脚` | b | **d**（部署版路线上限 24） | 单级台阶不可落脚即整轮判死；`depth_limit` 由 24 点上限触发 |

### 3.3 派发浪费分布（27 轮合计）

| op | 次数 | 占比 | 备注 |
|---|---|---|---|
| `survey_terrain` | 429 | 21.9% | 其中大量是同一个 6 格口袋内重复观察（r40、r54） |
| `dig_block` | 270 | 13.8% | — |
| `craft` | 268 | 13.7% | 重复合成木板/工作台 |
| `stair_exit` | 237 | 12.1% | 绝大多数是撤离，不是推进 |
| `collect_items` | 185 | 9.4% | — |
| `cave_enter` | 171 | 8.7% | **全部失败**（`附近没有安全可达且能进入的可见矿洞` 出现 234 次） |
| `soil_staircase` | 160 | 8.2% | — |
| `mine_descent` | 144 | 7.3% | — |
| `place_block` | 70 | 3.6% | — |
| `cave_inspect` | 21 | 1.1% | 从未产出铁矿目标 |
| `cave_exit` | 8 | 0.4% | — |

**读法**：8.7% 的派发花在一条从未成功的技能上（`cave_enter`），而它正是三段录像里人类取铁的主路径。这不是模型能力问题，是**入口判据过严**（§5 第 15 项）。

---

## 4. (c)(d) 具体条目表

「断言 or 常量」列区分三种：**常量** = 运行时写死的数；**断言** = 测试把某个数/行为钉死；**规则** = 判定逻辑本身过严。

| # | 轮次 | 现象 | 涉及文件:行 | 类型 |
|---|---|---|---|---|
| 1 | 31 | 一格跳跃 5 s 超时即放弃 | `survival-actions.js:407`（`[5, 9]` 秒） | 常量（时间上限） |
| 2 | 32 | 走 1 步竖井就判站点耗尽 | `task_runner.py:26-27`（`MAX_SITE_BLOCKS=2`、`MAX_RELOCATIONS=2`） | 常量 |
| 3 | 33 | 自己放的工作台让邻近圆石不可挖 | `index.js:301`（`PROTECTED_OPENABLE` 曾覆盖所有 `openable`） | 规则 |
| 4 | 43–45 | 自然岩石 `canBreak=false` | `MineAstrAgentManager.java:1363-1392`（`computeStructureConfidence`） | 规则 |
| 5 | 46 | 地表门否决 y=58 的所有切口 | `index.js:307-310`（±4 垂直 / 10 水平） | 常量（半径） |
| 6 | 47 | clause 退化成 `nearby_door` | `index.js:1382/1398`（未传 `awarenessAt`） | 规则（wiring） |
| 7 | 48 | 埋深加分不分材质，自然岩石 45+ | `MineAstrAgentManager.java:1370-1378` | 规则 |
| 8 | 48 / 52 | 阈值 80 即绝对否决 | `index.js:300`、`index.js:1382`、`index.js:1398`、`human-actions.js:132`、`human-actions.js:225` | **常量 + 断言**（`MineAstrAgentNavigationTest.java:13` 断言 85 是「高置信」，而 JS 把 85 当「永不挖」） |
| 9 | 52 | 另一条加分路径仍过 80 | `MineAstrAgentManager.java:1393-1410`（`enclosureIsBuilt`） | 规则 |
| 10 | 53 | `copper_ore` 命中 `copper` → 人造；安山岩无匹配 → 默认 true | `MineAstrTools.java:455`（`isLikelyConstructed`） | 规则 |
| 11 | 54 | 站在树冠上永远看不到树干 | `survival-actions.js:1060-1061`（俯仰角表） | 常量（视线锥） |
| 12 | 55 | 24 点路线上限触发 `depth_limit` | 部署版 `survival-actions.js`（`route.points.length <= 24`）；`src` 已改为 `SHAFT_ROUTE_LIMIT = 72`（`:899`） | 常量（已在 src 放宽） |
| 13 | 30 / 40 / 43 / 52 / 54 | `MAX_SURVEYS=24` 到顶 | `task_runner.py:20`，判定在 `:788`、`:975` | 常量 |
| 14 | 38 | 单次干挖 4 格，14 条井共 56 格 | `survival-policy.js:25`（`DRY_DESCENT_LIMIT=4`），用于 `survival-actions.js:853` | 常量 |
| 15 | 全窗口 | 171 次 `cave_enter` 全失败 | `survival-actions.js:1132`（`visibleStoneRoof` 默认 `[2,3,4]`）、`:1243`（`hasCaveRoof` 2..10） | 常量（洞顶判据） |
| 16 | 40 / 45 / 46 / 55 | `没有找到能安全走到且够得着目标的站位` 共 30 次 | `human-actions.js:187`（±3×±3、y 仅 +2/−3）、`:201`（只试 3 个站位） | 常量（搜索范围） |
| 17 | 55 | 一级不可落脚 → 整轮判死（**部署版**；src 已修） | 部署版 `survival-actions.js:409` `throw new Error('原台阶某级无法落脚')` | 规则（退出条件） |
| 18 | 56 | `soil_staircase` 反复「实际下行 0 格」 | `survival-policy.js:23`（`STAIR_DEPTH_LIMIT=4`）→ `survival-actions.js:819`；上报门 `task_runner.py:728`（`0 <= depth <= 6`） | 常量 |

**最严重的 3 条**（按「吞掉的轮数 × 修复前完全无法绕开」排序）：

1. **服务端 `computeStructureConfidence` 把自然岩石判成结构**（#4/#7/#9/#10）。它单枪匹马封死了 r43–r48、r52–r53 共 8 轮，而且表现为「Bot 挖不动自己的井壁」——如果不是 clause 诊断一步步点名，从日志上看起来就像「路径不存在」。这是**规则误判**，不是能力不足，也绝不能靠改测试绕过。
2. **`structure_confidence >= 80` 被复制成 5 处绝对否决**（#8）。阈值本身没有单一来源，Java 侧测试还断言 `enclosureConfidence(4,4,false) == 85`——等于把「一个四面有墙有顶的口袋算高置信结构」写进了测试，而 JS 侧用同一个 85 当「永久禁挖」。**这是全仓库唯一一处真正的「断言固锁」**：跨语言两侧对同一个数赋予了相反含义。
3. **`DRY_DESCENT_LIMIT=4` + 换区预算 2 次的组合**（#2/#14）。单看每项都像合理保护，合起来保证「永远到不了 y≤48 的铁矿带」：4 格/次 × 一次性站点 = 结构上不可能完成。

---

## 5. 逐项常量/断言清单与建议

判定标准：**安全底线** = 越过它会造成不可逆损失（掉血、岩浆、丢失证据、误挖玩家建筑），应保留；
**历史补丁** = 为修某一轮的特定失败而定的数，真实约束比它宽，应放宽或可配置。

| # | 项 | 位置 | 现值 | 判定 | 理由 |
|---|---|---|---|---|---|
| 1 | `STAIR_DEPTH_LIMIT` | `survival-policy.js:23` | 4 | **安全底线（保留）** | 这是「土台阶探石」的探挖深度，4 格内没见石就该换点，与录像一致；它**不该**被当成竖井的深度上限（后者是 `DRY_DESCENT_LIMIT`，见 #2） |
| 2 | `DRY_DESCENT_LIMIT` | `survival-policy.js:25` | 4 | **历史补丁 → 放宽/可配置** | 从 y≈70 到铁矿带 y≤48 需要 20+ 格；单次 4 格 + 每轮重开新井 = 结构性失败（r38 的 14 条井） |
| 3 | `CAVE_STEP_LIMIT` | `survival-policy.js:27` | 8 | **历史补丁 → 放宽** | 录像里洞内单轮约 100 s 步行；8 步约等于 8 格，走不到洞道拐角。建议 24，并保留健康闸门 |
| 4 | 洞内累计 `inspectionSteps` 24 | `survival-actions.js:1284/1296/1298` | 24 | **历史补丁 → 放宽** | 24 是**整条洞内路线**的累计上限，不是单轮；一次真实洞探就耗尽 |
| 5 | `terrainDropLimit` | `survival-actions.js:1168` | 3..6 | **安全底线（保留）** | 对应原版摔落伤害（>3 格开始掉血），且已与 `minimumHealth` 联动。**但** `:1457` 的扫描从 `depth = 4` 起，3 格的安全落点永远不被考虑——这是扫描下界写死，应改为从 2 或 `minimumHealth` 推导 |
| 6 | `MAX_SURVEYS` | `task_runner.py:20` | 24 | **历史补丁 → 可配置 + 换语义** | 它是「失败观察次数」，不是「换过的区域数」。r40/r54 在同一个 6 格口袋里刷掉 20+ 次。建议改成「连续 N 次未进入新 4×4×4 单元」才计数 |
| 7 | `MAX_UNPRODUCTIVE` | `task_runner.py:19` | 10 | **保留（可配置）** | 30 轮里从未触发（该文案 0 次），不构成瓶颈 |
| 8 | `MAX_REPLANS` | `task_runner.py:18` | 160 | **保留（可配置）** | 单轮最多 206 次派发，离 160 次重规划还很远 |
| 9 | `MAX_SITE_BLOCKS` / `MAX_RELOCATIONS` | `task_runner.py:26-27` | 2 / 2 | **历史补丁 → 放宽** | 与 #2 组合必死；且「站点耗尽」被记在 `survey` 失败上，语义漂移 |
| 10 | `climb > 1` | `survival-actions.js:366` | >1 | **安全底线（保留）** | 两格高差确实无法步行，这是世界规则不是策略选择。**问题在触发后的处理**（直接抛错/上升），不在判定 |
| 11 | `EMERGENCY_ASCENT_LIMIT` | `survival-policy.js:29` | 24 | **历史补丁 → 放宽** | 应急上升应覆盖「井深 + 余量」；25 级井（r55）刚好越过 |
| 12 | `structure_confidence >= 80` | `index.js:300/1382/1398`、`human-actions.js:132/225` | 80，5 处复制 | **历史补丁 → 收敛为单一可配阈值，且不作为绝对否决** | 阈值散落 5 处；对「Bot 自己正在挖的井壁」不应生效。建议：`structureVeto(point)` 单函数 + 配置项 + 「该点在本 run 的 active route 内则豁免」 |
| 13 | `enclosureConfidence(4,4,false) == 85` | `MineAstrAgentNavigationTest.java:13` | 断言 85 | **断言固锁 → 需与 JS 语义对齐** | 测试把 85 定义为「合法的强结构」，JS 把 85 定义为「永不挖」。二者必须择一：要么提高 JS 阈值到 >85，要么让 Java 测试断言「分数单调性」而不是具体值 |
| 14 | `approachSurvivalDig` 搜索范围 | `human-actions.js:187` | dx,dz ∈ ±3；dy ∈ {0,−1,1,−2,2,−3}；取前 3 | **历史补丁 → 放宽/可配置** | 树干常在 4–6 格外；±3 且只试 3 个站位，导致 r40/r45/r46 的「够不着」 |
| 15 | 洞顶判据 | `survival-actions.js:1132`（默认 `[2,3,4]`）、`:1243`（2..10） | 2–4 / 2–10 | **历史补丁 → 放宽** | 天然洞口常 5–8 格高。171 次 `cave_enter` 全失败、0 次洞内出铁，说明这条判据让录像主路径实际不可用。**注意：用户提到的 `CAVE_ROOF_HEIGHTS` 在本仓库两个 worktree 里都不存在**，上表两个函数是它的实际替身 |
| 16 | `SHAFT_ROUTE_LIMIT` | `survival-actions.js:899` | 72（部署版 24） | **已放宽（保留为可配置）** | 部署版 24 直接造成 r55 的 `depth_limit` |
| 17 | `skyAbove` 窗口 | `survival-actions.js:490-498` | dy 2..6 | **不是固锁，是 bug** | 1×1 竖井对任何深度都「见天」；见 §6.1 |
| 18 | `0 <= depth <= 6` 上报门 | `task_runner.py:728` | 6 | **历史补丁 → 由策略推导** | 只影响日志措辞，但会让放宽后的深井「无描述」 |

### 5.1 计数

- **应放宽 / 可配置**：`DRY_DESCENT_LIMIT`、`CAVE_STEP_LIMIT`、洞内 24 步、`MAX_SURVEYS`、`MAX_SITE_BLOCKS`+`MAX_RELOCATIONS`、`EMERGENCY_ASCENT_LIMIT`、`structure_confidence` 阈值、`approachSurvivalDig` 范围、洞顶判据、`depth<=6` 上报门 = **10 项**（若把已放宽的 `SHAFT_ROUTE_LIMIT` 也算作清单项则为 11）。
- **应保留为安全底线**：`STAIR_DEPTH_LIMIT`、`terrainDropLimit`、`climb > 1`、`MAX_UNPRODUCTIVE`、`MAX_REPLANS` = **5 项**（其中 `terrainDropLimit` 需修扫描下界，`climb>1` 需修触发后的处理）。
- **纯 bug（不属于固锁）**：`skyAbove` 假成功、`terrainDropLimit` 的扫描下界、`isLikelyConstructed` 词表、失败的 `cave_enter` 不清路线 = **4 项**。（`nearby_door` 半径已在「应放宽」表内，不重复计。）

---

## 6. 顺带查到的、比固锁更严重的问题

### 6.1 `skyAbove` 会把井底判成地表（假成功）

`survival-actions.js:490` 只检查脚下 2..6 格是否通透，**不检查上方是否真的通向天空**。1×1 竖井里这段永远是空气，于是：

```
// 只读复现：Bot 站在 37 格深井的井底 y=30，没有任何路线记录
EMIT survival_route_already_surface {"route":"stair_exit","position":{"x":0,"y":30,"z":0}}
RESULT {"stop_reason":"surface_reached","escaped_steps":0,"recovered":true}
```

同一函数在 `:520` 被 `emergencyAscent` 当作「已到地表」的唯一证据。后果：**Bot 可以声称完成了一次它没有完成的撤离**，而 `escaped_steps: 0` 已经写在返回值里，说明「零步成功」是允许的。这与 `SURVIVAL-ACCEPTANCE.md` 的验收精神直接冲突。

正确判据（建议）：记录本 run 可信的地表 y（`routeStore` 的 `anchor.y` 或首次下降前的 y），只有 `bot.entity.position.y >= surfaceY` **且** 该列到 build limit 全通透才算到达；否则一律走真实上升并把 `escaped_steps` 作为必填证据。

### 6.2 「零步成功」在多处被接受

`escaped_steps: 0` 在 `:281` 和 `:1516` 两处被显式允许。`:1516` 已经补了 `escaped_steps > 0` 的守卫，`:281` 没有。建议统一：任何 `surface_reached` 必须附带「站上锚点」或「真实挖出 ≥1 格」二者之一。

### 6.3 部署运行时与 `src` 不一致

`run/config/mineastr/agent-runtime/0.12.0-dev.3-094d84bf1023/survival-actions.js`（14:00，round 55 用的就是它）与 `src`（15:13）差异很大：

| 项 | 部署版 | src |
|---|---|---|
| 路线上限 | 硬编码 `24` | `SHAFT_ROUTE_LIMIT = 72` |
| 单级台阶不可落脚 | `throw '原台阶某级无法落脚'` | 侧移 / 跳过 / 重切 / 上升四级回退 |
| `skyAbove` | dy 2..6 | dy 2..6（**同样有问题**） |

**读法**：r55 的复盘在 `src` 里已经被修了，但**线上跑的还是旧包**。诊断任何一轮之前，必须先确认它加载的是哪个 hash——否则会把「旧版缺陷」误当成「当前能力」。

补充核实（全量扫描，非抽样）：`run/config/mineastr/agent-runtime/` 下共 **63 个**运行时快照，其中 **19 个**仍含这条致命分支 `throw new Error('原台阶某级无法落脚')`，最新的是 `...-094d84bf1023`（14:00）。`src/agent/survival-actions.js` 里该字符串出现 **0 次**。也就是说：**修复只存在于 `src`，尚未被任何一次实跑加载过**。r34 / r41 / r53 / r55 四轮的失败文案都来自这些旧快照。

---

## 7. Odyssey 方案与线上 AI 的现实核对

### 7.1 现有文档的关键结论（`docs/odyssey-review.md`、`docs/skill-library-design.md`、`docs/learning-escalation-policy.md`）

- Odyssey 的 21.7%→92.5%→100% 是**技能库**的成绩（论文 5.1 节标题即 "Open-World Skill Library"），不是 8B 模型的成绩。真正可迁移的是三件工程约定：技能=带前置/产出/证据的函数、递归分派表、停止原因是可路由的真实结果。
- Odyssey 的 ActionAgent 输出**不是代码也不是坐标**，而是 `{"program": "<技能名>"}`——「LLM 写代码」实际是「LLM 选技能」。
- 它的成功判定是「背包文本 + LLM 自评」，**没有**服务端方块回执、tick 对齐、run 绑定。MineAstr 的 evidence 通道在这一维更强，**不应回退**。
- `learning-escalation-policy.md` 规定：只有在「规则已回归 + 真实失败 ≥3 次 + 属感知/控制精度不足」时才升级到学习方案，且必须带确定性回退。
- **对本次诊断的直接影响**：27 轮里属「感知或连续控制精度不足」的只有 r31（寻路超时）和 r54（视线锥），其余全是逻辑分支缺失、目标绑定错误、规则误判——**按该政策明确禁止升级到模型**。

### 7.2 线上 AI 现在在什么条件下被调用（已核实）

调用链：

```
task_runner._plan (task_runner.py:482)
  └─ survival_planner.prompt_for(...)            # :556
  └─ self.generate(adapter, prompt)              # :557, asyncio.wait_for(..., 75)
       └─ main.py:208 _generate_survival_plan
            └─ companion._generate                # companion.py:405
                 └─ context.llm_generate(chat_provider_id=..., prompt=...)  # 60 s 超时
```

provider 解析顺序（`companion.py:405-424`）：`agent_companion_chat_provider_id` → adapter 的 `knowledge_chat_provider_id` → `context.get_using_provider()`。三者都空才报「未配置可用于陪伴对话的模型」。

**模型分支的进入条件**（`task_runner.py:546-566`，三选一，且前两个优先）：

| 顺序 | 条件 | 结果 |
|---|---|---|
| 1 | `starter is not None`（`iron_plan` 给出了可验证子图） | 本地图，**不调模型** |
| 2 | `local_route and (seek or surveys < 3)` | 单个 `survey_terrain` 节点，**不调模型** |
| 3 | 否则 | `prompt_for` → `generate` → `parse_plan` → `validate_candidate` |

而 `local_route`（`:494`）= `mark == "nether_entered"` 且在主世界且没有铁镐。`current_stage()` 返回**第一个未达成**的里程碑，所以只要还没进下界，`local_route` 恒为真——**整个前中期（也就是 30 轮的全部内容）都不可能走到模型分支**。

我的只读复刻（枚举背包 × surveys）验证了这一点：

```
--- surveys=0 ---
  rules  empty inventory        survey_terrain (seek=wood)
  rules  table+wood pick        survey_terrain (seek=stone)
  rules  stone pick             survey_terrain (seek=iron_ore)
  MODEL  iron pick              not local_route -> model
--- surveys=3 ---
  rules  stone pick             survey_terrain (seek=iron_ore)
  MODEL  stone pick+3 ingot     model (seek=None, surveys=3)
```

**日志侧证据**：60 个日志文件里 `模型` 出现 **0 次**；`provider_plan` 从未被写入（没有 `模型未给出可执行子图：` 的回落文案）。**结论：最近 30 轮模型调用 = 0 次，全部走本地规则。**

### 7.3 为什么「大多走本地规则」

1. **路由门**：`local_route` 把模型锁在「进下界之后」，而项目连铁镐都还没稳定拿到。
2. **本地规划足够勤**：`iron_plan` 只要视野里有一块原木/圆石/粗铁就能出图（`starter_plan` 同理），`_terrain_route` 又会对 `stair/mine/cave` 三种路线态直接短路成地形节点。
3. **兜底太快**：模型 75 s 超时或任何 `PlanError` 都直接退化成单个 `survey` 节点，且 `unproductive += 1`；连续 10 次就 `PlanError("多次规划未取得可核验进展")`。也就是说，模型**表现差时会被静默降级**，日志里只留下 `survey`，看不出它参与过。
4. **预算**：服务端硬预算 1200 次派发 / 8 h。一次 75 s 的计划调用相当于 300 次 ACTIVE_INTERVAL(0.25 s) 的等待，占预算的方式与派发不同，但对墙钟极贵。

### 7.4 模型输出已经被约束到什么程度（`validate_candidate`，`survival_planner.py:412`）

- `objective` 必须等于当前里程碑且当前**未**满足；
- `compile_graph`：≤32 节点、每节点 ≤12 动作、`budget.attempts ∈ 1..3`、`seconds ∈ 10..300`、`done_when` 必须能推出 `produces`、`from_any` 有序且不重复、环检测报错；
- op 白名单（`ACTIONS`），**禁止** `explore`、禁止无 `seek` 的 `survey_terrain`；
- `probe` 只能由本地路线产生，模型给了也报错；
- 所有 `target` 必须绑定到**本轮 observation**（`bindings`），否则 `PlanError`；
- 最后按 128 个一批交给服务端 `validate` 校验物品与配方。

**所以 C 路线的真实风险不是「模型执行任意代码」**（白名单守得住），而是「**目标绑定失败率**」和「**不可复现**」。这一点很重要：把 C 说成「安全风险」会评错重点。

---

## 8. 三条路线对比

| | **A. 本地规则 + 放宽固锁 + 扩表** | **B. 规则兜底 + 线上 AI 只选技能** | **C. 规则兜底 + 线上 AI 生成节点依赖图** |
|---|---|---|---|
| **做什么** | 把 §5 的 10 项改成可配置并放宽默认值；修 §6 的 4 个真 bug；`survival_tables.py` 扩矿种/工具/掉落行；cave 入口判据放宽 | 新增 `skill_catalog()`（从 `ACTIONS` + `survival_tables` 派生：id / 前置事实 / 参数 schema / 证据谓词）；新增一个只回 JSON 的 prompt（「从这 2–6 个 id 里选一个 + 参数」）；新增 `validate_skill_choice()`（复用 `validate_candidate` 的 op/参数/绑定校验，**不做图编译**）；每个子目标调 1 次，失败回退当前规则顺序 | 保持现在的 `prompt_for` + `validate_candidate` 全量校验，但**解除 `local_route` 门**，并按子目标而非按里程碑调用；补充 plan 差分、重试/修复循环、LLM 延迟预算、可回放 |
| **改造量** | **小**：约 8–10 个常量 + 4 个函数 + 2 张表。无新依赖、无新进程、无新配置面（可复用 `_conf_schema.json`） | **中**：约 1 个新模块（~300 行 Python）+ 1 个新 prompt + 1 个校验函数 + 1 个配置开关 + 离线 A/B 脚本 | **大**：在上述基础上再加 4 项（差分、修复循环、延迟预算、回放）；`MAX_REPLANS=160` × 75 s 的最坏等待需要重算 |
| **风险** | **低**。确定性不变；放开的是「深度/步数/半径」，收的是「假成功」（§6.1） | **中低**。不生成图，失败面 = 选错一个节点，受该节点 `budget.attempts` 约束；新增延迟与 provider 限流风险 | **最高**。不是代码执行风险，而是**不可复现**：每轮计划唯一，失败无法二分定位到规则；75 s × 160 次重规划的理论墙钟可达 3.3 h |
| **可验证性** | **最高**。每项改动都能用同一套服务端证据跑一轮对照；成功指标 = 到达阶段 + 阻塞直方图 | **较好**。模型输出是「合法集合内的一个 id」，可断言「所选 ∈ 合法集」而不是「计划 == 某值」；可对固定世界集做 on/off A/B | **最弱**。同一状态两次调用给出不同图，`test lock` 问题会被掩盖而不是解决 |
| **如何避免测试固锁** | 新测试改写成**性质/边界/矩阵**（见 §9.3）：断言「不变量」而非具体 y；常量测试改成断言「单调性/可配置性」 | 断言「chosen_id ∈ legal_ids」「参数在 schema 内」「失败必须回退到规则第一项」——天然不锁具体行为 | 只能断言「通过校验」与「失败必回退」，无法断言内容；等于放弃行为级回归 |
| **如何保持服务端证据验收** | 完全不变。禁作弊/禁给物品/禁瞬移的通道一字不改；额外**加强**：所有 `surface_reached` 必须带「站上锚点」或「真实挖出 ≥1 格」 | 不变。模型只选 id，`target` 仍只能来自本轮 `observe`，`block_is`/`inventory_at_least` 仍由服务端回执 | 不变（`validate_candidate` 全量校验仍在），但失败率上升会放大 `survey` 兜底，看起来像「规则退化」 |
| **实跑怎么衡量成功率与耗时** | 每轮记录：到达阶段（wood→table→wooden_pick→stone_pick→任意 y 等级→raw_iron→iron_pick）、**每阶段派发数**、**墙钟**、阻塞直方图。目标：`soil_staircase` 复现率、`cave_enter` 成功率、平均井深 | 同上 + **决策质量**：`chosen_id` 的失败率 vs 规则首选失败率（同状态配对比较，类似已有的 `fail-rate-given-agreement`）；**每子目标 1 次调用的平均延迟**、超时率、回退率 | 同上 + **计划可用率**（`validate_candidate` 一次通过率）、**绑定失败率**、**每阶段重规划次数**、**平均计划延迟** |
| **是否解决「固锁」** | **是**，且是唯一直接解决的：固锁的载体就是这些常量 | **部分**：不再需要为「模型可能选 X」写死断言，但常量问题仍在（模型也会被 4 格上限挡住） | **否**：它会**增加**不可复现性，使「这是固锁还是能力不足」更难判断 |
| **依赖政策** | 完全合规 | 合规（模型只做选择，不接管安全底线；带确定性回退） | 需要先证明「感知/控制精度不足」，而 27 轮里只有 2 轮符合——**当前不满足 `learning-escalation-policy.md` 的门槛** |

---

## 9. 建议与第一步

### 9.1 明确结论

**先做 A，再做 B，不做 C。**

理由（按重要性）：

1. **固锁的载体不是测试，是常量。** 27 轮里 0 轮因断言而失败；而 `DRY_DESCENT_LIMIT=4` + `MAX_RELOCATIONS=2` 这一对组合，在数学上就保证到不了铁矿带。上任何模型之前不改这两个数，模型只会被同一个上限挡住，然后把失败归因给模型。
2. **线上 AI 已经是既有依赖，门槛在路由而不在能力。** 现在把模型放进来，等于让一个 75 s 延迟、不可复现的规划器，去解一个「路线记账」问题——r49/r50/r51 三连败都是 tip 记录顺序，模型帮不上，还会让日志更难读。
3. **先修假成功，再谈自动化。** §6.1 的 `skyAbove` 会让 `stair_exit` 在井底报 `surface_reached`。在这个前提下增加任何「智能决策」，都是在给一个会说谎的证据链加装饰。
4. **B 值得做，但要等 A 给出干净基线。** 只有 A 把常量放开之后，「模型选的技能是否比规则首选更好」才是一个可测的问题；否则基线本身是被人为压死的。
5. **C 的收益与代价不匹配。** Odyssey 论文里 92.5% 的成绩来自技能库，不来自「LLM 生成计划」；而 MineAstr 现有 `validate_candidate` 已经比 Odyssey 的 `bot.chat + return` 严格得多。C 唯一新增的是「组合自由度」，而当前瓶颈是「单技能执行不可靠」。

### 9.2 第一步具体改动清单（文件级）

按依赖顺序，**每一步都能单独跑一轮验证**：

| 步 | 文件 | 改什么 | 验收 |
|---|---|---|---|
| 1 | `src/agent/survival-actions.js:490` | 重写 `skyAbove`：需要可信地表 y（`routeStore` 的 `anchor.y` 或首次下降前记录的 y），且该列到 build limit 通透；不再接受「脚上 6 格空气」 | 新性质测试：井底 y=30 的任何调用都不得返回 `surface_reached`；`escaped_steps: 0` 不再单独构成成功 |
| 2 | `src/agent/survival-policy.js` | 把 4 个上限收进一个 `LIMITS` 对象，读环境变量（`MINEASTR_SURVIVAL_*`），默认 `DRY_DESCENT_LIMIT 4→32`、`EMERGENCY_ASCENT_LIMIT 24→96`、`CAVE_STEP_LIMIT 8→24`、`STAIR_DEPTH_LIMIT` 保持 4 | 配置矩阵测试：三组上限下同一夹具的「到达深度」单调不减；不得断言等于某个数 |
| 3 | `src/agent/survival-actions.js:1457` | 落点扫描下界 `depth = 4` 改为由 `minimumHealth`/`terrainDropLimit` 推导（最小 2） | 边界测试：3 格落点必须被考虑；`terrainDropLimit` 本身不改 |
| 4 | `src/agent/survival-actions.js:1132/1243` | 洞顶高度列表改为可配置，默认 `[2,3,4,5,6,8]`；`cave_enter` 增加「第一格可站立即可」的分支 | 实跑：`cave_enter` 成功率从 0/171 变成 >0；不得为通过而在测试里放宽 `safeCell` |
| 5 | `src/agent/human-actions.js:187/201` | 站位搜索 ±3 → ±5，尝试数 3 → 6，两者可配 | 边界测试：目标在 5 格外、6 格高的夹具必须找到站位 |
| 6 | `src/agent/index.js:300/1382/1398` + `src/agent/human-actions.js:132/225` | 抽出单一 `structureVeto(point)`，阈值可配；**该点在本 run 的 active route 内 → 不否决** | 测试：Bot 自己井壁上的石头永不因 `structure_confidence` 被拒；玩家建筑仍被拒 |
| 7 | `src/main/java/.../MineAstrAgentManager.java:1363-1410` + `MineAstrTools.java:455` | 把 `enclosureIsBuilt`/`isLikelyConstructed` 的判定与 JS 阈值对齐；`isLikelyConstructed` 改为「显式自然词表 + 显式构造词表 + 未知默认自然」 | Java 测试改为断言**单调性**与**分类表**，不再断言 `==85` |
| 8 | `auto-survival-plugin/task_runner.py:18-27, 728, 788, 975` | `MAX_SURVEYS` / `MAX_SITE_BLOCKS` / `MAX_RELOCATIONS` 收进 `SurvivalLimits`（env 覆盖）；`MAX_SURVEYS` 语义改为「连续 N 次未进入新 4×4×4 单元」；`:728` 的 `depth <= 6` 由策略上限推导 | 单测：同一 `surveys` 计数下，进入新单元会重置计数；放宽配置后 `已用完换区观察次数` 只在真的没换区时出现 |
| 9 | `auto-survival-plugin/survival_tables.py` | 扩矿种/工具/掉落行（对齐 Odyssey 的 `func/pre_item/pre_tool/map_name` 四表思路），**不改 `iron_plan` 分支** | 单测：「新增一种矿只需加表项」的那条已有用例扩到 2 种新矿 |

限定：**第 1 步必须先做**。它不影响任何常量，但决定后面所有「成功率」数字是否可信。

### 9.3 应该新增的「不锁死行为」的测试类型

现有测试的问题是**注入式单测 + 具体 y 值断言**（`assert.equal(depth, 4)`、`assert.equal(position.y, 60)`），它能证明「这次照这样跑通了」，不能证明「换个数也对」。建议补五类：

1. **性质测试（不变式）**
   - 「任何 `stop_reason === 'surface_reached'` 必须伴随 `position.y >= 可信地表 y` 或 `escaped_steps >= 1`」；
   - 「任何返回的 `position` 必须通过 `safeCell`」；
   - 「路线点必须按 y 单调（surface-first）」；
   - 「`skip`/`recut` 之后，剩余路线仍可逐级步行」。
   *这类断言对实现方式不敏感，改常量不会红。*
2. **边界探测测试（参数扫描，不断言具体值）**
   - 对 `L ∈ {4, 8, 16, 32, 72}` 各跑同一夹具，断言「要么在 L 处停并报 `depth_limit`，要么完成」——**只断言二选一，不断言选了哪个**；
   - 洞顶高度扫描 `[2,4,6,8]`：断言「高度越大，`cave_enter` 的成功集合单调不减」。
3. **配置矩阵测试**
   - 同一夹具 × 3 组 `LIMITS`，断言**序关系**（更大上限 ⇒ 到达深度 ≥ 更小上限），而不是等值。
4. **随机化 / 属性生成测试**
   - 复用已经出现的 `stairShaft()` 生成器，随机化「坏台阶的位置」「坏台阶的数量」「有无侧洞」；
   - 断言：不允许在**没有具名 `stop_reason`**的情况下结束；不允许结束时低于坏台阶。
   *这是替代「为 r55 这一个形状写一条断言」的正确做法。*
5. **证据/防作弊测试**
   - 用一个「永远不会放下方块」的桩服务端，断言 `place_block` 不可能返回成功；
   - 断言生存动作不读区块缓存中未观测的区块；
   - 断言 `inventory_at_least` 只认服务端回执，不认客户端背包快照。
   *这三条与常量完全解耦，是真正的「不锁行为」。*

另外两条纪律性建议：

- **禁止**新增 `assert.equal(<某个策略常量>, <字面量>)`。现有 `test/survival-policy.test.js:50-52` 三条应改为「可被环境变量覆盖且默认值落在合理区间」。
- **禁止**用「注入 `digSoil` 的桩」来验证 wiring。r28/r35 两个 bug 都是桩注入把这个洞盖住了——应保留一条**不注入**的接线测试（`survival-wiring.test.js` 已经在做这件事，方向对）。

### 9.4 什么情况下我会改主意

- 如果 A 做完 3–5 轮后，`cave_enter` 成功率仍为 0、井深仍卡在 4–8 格，且阻塞已经全部落在「该走哪条路」而不是「路走不通」——那时 B 的收益才有意义。
- 如果 B 的离线 A/B 显示「模型首选失败率」显著低于规则首选（要求同状态配对、≥20 个正样本/类，参照 `ml-strategy-review.md` 对样本量的结论），才考虑把 B 变成默认。
- 如果出现「模型必须生成新组合才能通过」的证据（例如需要临时搭建脚手架绕过岩浆），那才进入 C 的讨论范围。**目前没有任何一轮呈现这个形状。**

---

## 10. 未核实 / 存疑

1. **round 56 未结束**，其阻塞原因未判定（日志 t=101 s 仍在 `soil_staircase`↔`survey` 循环）。若它最终仍是「0 格 + 已露石面却挖不动」，应归回 (c) 类。
2. **部署运行时与 `src` 的确切对应关系**：`agent-runtime/` 有 10+ 个 hash，我只能按 mtime 推断 round 55 用的是 `...-094d84bf1023`（14:00）。**推测**，未从日志中取到运行时 hash 字符串。
3. **`CAVE_ROOF_HEIGHTS` 这个名字**在两个 worktree 中均不存在（含 `.md`/`.py`/`.js` 全域搜索）。本文用 `visibleStoneRoof` / `hasCaveRoof` 作为其替身；若该名来自另一分支或旧版，需重新核对。
4. **模型调用的「0 次」**基于日志中不出现 `模型` 与 `provider_plan` 相关文案。若 provider 调用失败被 `except Exception` 静默吞掉（`task_runner.py:301` 会写「连接或证据暂不可用」），也不会有模型字样——但那样会出现 `reason` 变化，30 轮里未见。
5. **`structure_confidence` 的实际分布**未采样。我只有日志里的 `:80`、`:85` 这类 clause 文本，没有逐方块分数。
6. **A 路线的改造量估算（2–4 天）是推测**，依据是改动点数量与每点需要的实跑验证轮次，不是历史速度。
7. **Java 侧 `enclosureConfidence(4,4,false) == 85` 与 JS `>= 80` 的冲突**是否已经造成实际误判，取决于 `enclosureIsBuilt` 是否放行该口袋；r48/r52 的日志（`can_break:structure:gran/ande`）表明**是**，但我没有逐块复算那两轮的分数。
8. **r37 的归类**：主因是「挖上去的上升没有清掉台阶路线」这个逻辑 bug，`MAX_RELOCATIONS` 只是让它的后果显性化。我按主因记为 (b)；若按「失败文案由预算耗尽给出」记为 (d)，则 (c)+(d) 为 17/27 = 63.0%。两种记法在文档里都写明了，请按需要取用。
