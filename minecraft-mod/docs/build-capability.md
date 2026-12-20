# 建造能力可用性与可观性

这份文档记录三条独立工作线的结论：**计划链叠加**（录像里看得出"这一步为什么做"）、
**建造评测**（用节点序列、服务端证据与图像指标给建筑打分）、**地形俯视图**
（用真实存档渲染决策辅助图）。所有数字都来自本机真实输出；没能做到的段落明确写
"未实机执行"，不含估计值。

新增脚本全部在 `tools/`，本文件与 `docs/assets/` 下的样例图是本工作线唯一新增的文档。

## 1. 计划链叠加

### 1.1 为什么要扩展，而不是替换

`tools/render_navigation_overlay.py` 仍保留原样作为回退路径：它只画导航俯视图。
新工具 `tools/render_plan_overlay.py` 重写为两层：

| 层 | 数据来源 | 画什么 |
|---|---|---|
| 计划链（左上面板） | `GRAPH` 行 + 快照 | 目标、`n/N 完成`、逐节点 `☑ / ▶ / ☐ / ✖` + 标题，active 行高亮 |
| 当前节点（右下角） | 同左 | 当前节点标题、状态、**为什么做这一步**（上游依赖逐条列出，带状态）、当前动作、失败原因 |
| 导航俯视图（右上角） | `--trace` | 与旧工具一致：黄线规划路线、绿线实际轨迹、当前高度 |

节点标题、依赖与动作来自 `/tmp/mineastr-live-flow-state.json`（`runs[0].nodes`）；
**时间轴来自** `/tmp/mineastr-loop-NNN.log` 的 `GRAPH <秒> ('state', 'reason', [(id, state, reason, evidence), …])`
行，逐条回放，不是最后一帧快照。`GRAPH` 的时间戳本身就是录像相对秒数，因此无需换算。

诚实性约束（写进代码与自检）：某节点只出现在静态快照里、从未在任何 `GRAPH` 行出现时，
它的状态在整个录像中保持快照值，工具通过 `coverage` 字段报告
`graph_lines / snapshot_nodes / first_graph_s / last_graph_s`，读者据此能区分"真回放"与"常量面板"。

### 1.2 帧数、时长、分辨率必须逐项一致

`tools/verify_overlay.py` 用 `ffprobe` 逐字段比对，任一项不符就以非零码退出：

| 字段 | 原片 | 叠加片 | 结论 |
|---|---|---|---|
| width × height | 854 × 480 | 854 × 480 | 一致 |
| r_frame_rate | 30/1 | 30/1 | 一致 |
| nb_frames | 1669 | 1669 | 一致 |
| duration | 55.633333 s | 55.633333 s | 差 0.0 ms（容差 16.667 ms = 半帧） |

实现上叠加层是 ASS 字幕（`ass` 滤镜），只画文字与多边形，**不裁剪、不拼接、不改帧率**。

### 1.3 样片

> **重要前提**：本机 `/tmp` 是 tmpfs，22:01 重启后已被清空。`/tmp/mineastr-loop-064-original.mp4`、
> `064-route.jsonl`、`064.log` 在任何位置（含全盘 `find`）都不存在，因此**无法用 round 64 的真实录像与真实
> `GRAPH` 行出片**。下面这条样片用的是另一段真实录像（`run/mineastr-iron-pickaxe-original.mp4`，
> 854×480/30fps/1669 帧）+ 真实插件规划器产出的节点元数据（`starter_planks`、`starter_table` 等标题与动作
> 直接调用 `survival_planner.starter_plan()` 得到），**状态时间轴是按比例铺开的示意值**，
> 生成脚本 `tools/sample_plan_timeline.py` 在文件头写明这一点。

| 项 | 值 |
|---|---|
| 样片 | `run/publish/run64-with-plan.mp4`（668,271 字节） |
| URL | http://127.0.0.1:8939/run64-with-plan.mp4 |
| HTTP 状态 | **200**，`Content-Type: video/mp4` |
| 旧链接 | http://127.0.0.1:8939/run59-iron-pickaxe.mp4 → **200**，19,711,952 字节（文件保留未改名） |
| 同步校验 | `width/height/r_frame_rate/nb_frames/duration` 全部通过（见上表） |
| 节点数 | 13（挖原木 → … → 熔炼 → 铁镐），14 条 `GRAPH` |

发布方式：`tools/publish_video.py` 以只读方式服务已有目录，绑定前先探测端口，端口被占用就退出，
不会顶掉别人的服务。注意它是一次性服务进程（`--keep-seconds` 到期即退出），
长期可访问需要一个常驻服务；这一点如实标注。

### 1.4 插件侧的可观性

`views/task-graph/flow.js` 增加两个纯函数：

- `focusNode(nodes, running)`：优先 active，其次 blocked / held，运行结束后取最后一个已完成节点；
- `upstreamChain(nodes, id)`：返回该节点的**传递**上游（按计划顺序）。

`drawFlow` 给节点与边打 `data-trace="focus" | "why" | "other"`，`style.css` 用虚线/加粗区分。
这样网页端和视频端讲的是同一件事：当前节点 + 它依赖的上游。测试见
`tests/test_task_graph_view.py`（用 Node ESM 直接导入真实模块，不依赖 DOM）。

## 2. 建造评测

### 2.1 任务清单（递增）

| # | 任务 | 节点 | place 动作 | 目标单元 | 服务端证据（完成判定） |
|---|---|---|---|---|---|
| 1 | 3×3 庇护所（地基+围墙+封顶） | 4 | 27 | 26 | 8 邻域封闭 + 顶 + 地基支撑 |
| 2 | 带门和窗的小屋（4×4） | 7 | 58 | 56 | 地基 16 格、外墙 11/9 格、门 2 格、窗 2 扇、封顶无缺口 |
| 3 | 8 格桥（桥面+双侧护栏） | 3 | 33 | 32 | 桥面 BFS 连通、两列护栏连续 |
| 4 | 6 级台阶上楼（含平台） | 3 | 17 | 16 | 台阶层数 6、高度单调、顶部平台 4 格 |
| 5 | 10×10 围墙（留 2 格门） | 2 | 35 | 34 | 周界闭合（缺口恰好 2 格） |
| 6 | 7×7 檐口封顶 | 2 | 50 | 49 | 无顶视缺口、外挑 1 格 |

每个节点只使用 `goto` / `place_block` / `dig_block`，都在 `task_graph.ACTIONS` 白名单内。

### 2.2 离线可行性（不启动游戏）

`tools/build_tasks.py` 用 `minecraft-data` 1.21.1 的 `blocks.json` 与 `items.json` 做真实方块校验：

- 方块/物品存在且可作为建材（无碰撞箱的非火把方块被拒）；
- 放置目标都在完成判定表里，同一单元不会被两种方块占用；
- 材料数量 ≥ 放置次数，单节点步行 ≤ 8 格，任务必须有 `goto`。

**结果：6/6 任务通过，0 问题。**

服务端证据规则同样离线可测，负向控制（逐个删掉某个节点的全部放置动作）**15/15 全部被抓到**，
包括单格墙缺口、缺角、缺顶、缺门、窗数不对、桥面断开、护栏缺口、台阶层数不足。

### 2.3 图像指标

`tools/build_metrics.py` 只依赖 numpy + Pillow：

| 指标 | 含义 | 说明 |
|---|---|---|
| 轮廓 IoU | 截图结构掩码 vs 目标栅格 | 俯视对**手工设计图**；正/侧对**由同一批 cells 派生的投影**（因此正/侧是管线自检，不是设计验收） |
| 对称性 | 掩码与自身镜像的 IoU | 单列报告，不单独作为通过条件 |
| 封闭性 | 外接框边界上结构像素占比 | 读作"轮廓没有缺口" |
| 内部空洞 | 被轮廓包住、不与外界连通的空气像素 | 屋顶开洞会让它上升而封闭性不变，两个指标互补 |
| SSIM | 与目标栅格渲染的亮度结构相似度 | 单一窗口 11×11、σ=1.5 |

背景分离用边框环的**众数色 + 地面中位色**，所以同一套阈值能处理白天/夜晚与不同生物群系；
下采样改成按面积平均再取 50%，避免 1 像素偏移翻转整格判定。

### 2.4 真实得分（离线渲染）

`tools/preview_build.py` 把节点序列的 cells 做正交体素投影（前/俯/侧），再送进上面的指标。
**这些分数说明"计划里的方块与设计图一致"，不代表游戏里真的盖出来了。**

| 任务 | 节点 | 视图 | 俯视 IoU | 正/侧 IoU | 对称性 | 封闭性 | SSIM |
|---|---|---|---|---|---|---|---|
| 3×3 庇护所 | 4 | 3 | 1.000 | 1.000 | 1.000 | 1.0 | 0.894 |
| 带门和窗的小屋 | 7 | 3 | 1.000 | 1.000 | 1.000 | 1.0 | 0.898 |
| 8 格桥 | 3 | 3 | 1.000 | 1.000 | 1.000 | 1.0 | 0.904 |
| 6 级台阶 | 3 | 3 | 1.000 | 1.000 | 0.714 | 1.0 | 0.904 |
| 10×10 围墙 | 2 | 3 | 1.000 | 1.000 | 1.000 | 0.9497 | 0.902 |
| 7×7 封顶 | 2 | 3 | 1.000 | 1.000 | 1.000 | 1.0 | 0.903 |

两处非满分都有明确原因，不是调参掩盖的：台阶的正/侧投影天然不对称（0.714）；
围墙因为留了 2 格门，外接框边界上有 2 格空缺（0.9497 ≈ 34/36）。

SSIM 停在 0.9 左右是渲染差异（平涂色 vs 参考的加粗描边），这一列只看相对高低。

### 2.5 实机部分：链路跑通，建筑未执行

按约定的前置检查（`8765` 未被 demo 占用、`pgrep -af mineastr-demo.py` 为空）通过后，
我启动了一个**完全独立**的实例：`Xvfb :77` + 本工作树的 `gradlew runClient`，
不碰使用方的 `:0` / `:1`，也不碰它正在跑的客户端。

已验证的部分：

- `tools/capture_build_shots.py` 能从 `:77` 的真实 Minecraft 窗口（`854x480`）抓到 PNG
  （`/tmp/build-shots/live-title.png`，348 KB，已用 Read 查看确认是标题画面）；
- `tools/build_eval.py --live :77` 的整条链路（抓图 → 每视图评分 → 表格）跑通，6 个任务 × 3 视图 = 18 张真实截图全部产出；
- **同一张真实截图喂给 6 个不同目标会得到 6 组不同分数**（IoU 0.00–0.38，SSIM 0.46–0.55），
  说明指标确实对目标敏感，不是常量输出。

**没做到的部分**：这一轮没有让客户端进入世界并执行建筑。原因有两条，都是真实约束：

1. 在客户端里"真的盖一座 3×3"需要控制玩家视角、选物品、瞄准并放置——而我被明确禁止
   使用命令、给物品、瞬移，且没有 GUI 自动化工具（环境里 `xdotool` / `wmctrl` / `ydotool` 均不存在）。
2. 更关键的是：MineAstr 当前的 `place_block` 走的是 agent（Mineflayer bot）回路，
   它需要插件侧的 `task_runner` 与授权链路；那条链路正被另一条工作线在改，我不去动它。

因此实机表格**没有建筑得分**。上面 18 张真实截图只证明了"抓图 + 打分"链路可用，
其中分数高低反映的是"标题画面 vs 建筑期望"，**不应读作建造成败**。已产出文件保留在
`/tmp/mineastr-build-eval/live/`，便于后续接上 agent 回路后重跑同一命令。

## 3. 地形俯视图（MCTopoSuit 对照）

### 3.1 MCTopoSuit 是什么

用 GitHub API 读取上游 `README.md`（4,228 字节）与文件树：

- **定位**：Tkinter 桌面小软件，读 Minecraft Java 存档目录（含 `level.dat`）生成地形图；
- **输入**：本地存档文件夹（`saves/<世界名>`），支持主世界/下界/末地；
- **输出**：PNG，9 种图样（分层设色、等高线、山体阴影、卫星风格、水体、群系、坡度、高程灰度…），
  可调等高距/计曲线间隔、专业标识（山脊线、山谷线、陡崖、峰谷注记）；
- **依赖**：Python 3.9+、`numpy`、`Pillow`，`tkinter` 随 Python；**需要完整存档**，不需要 Java；
- **代码量**：`mcmapper/` 下 4 个模块（nbt 4.8 KB、world 23 KB、render 32 KB、app 25 KB），
  自带合成存档自测 `tests/selftest.py`。

结论：它是**全存档制图工具**，不是给 Bot 用的实时决策组件。直接复用要拖进 Tkinter GUI
和整套等高线/山体阴影算法，对"Bot 附近已加载区块的俯视图"来说过重，而且它面向"整片区域成图"而非"跟随 Bot"。

### 3.2 本仓库的轻量实现

`tools/terrain_map.py` 只用 numpy + 标准库 zlib 读 region 文件（自带最小 NBT 解析），
借鉴 MCTopoSuit 的**两个思路**（不是代码）：

1. 树木单独成层——把树叶/原木从地表剥离，地面块保持可见，树冠只做半透明绿色叠加；
2. 山体阴影按坡度打光——让断崖与洞口在一张平涂俯视图里也能读出来。

差异（明确列出）：

| 维度 | MCTopoSuit | `tools/terrain_map.py` |
|---|---|---|
| 交互 | Tkinter GUI，拖拽缩放、双窗格预览 | 无 GUI，一条命令出 PNG |
| 图样 | 9 种 + 专业地形标识 | 1 种（方块着色 + 山体阴影 + 树冠层） |
| 范围 | 指定中心 + 半径或整个已生成区域 | 以 Bot 坐标为中心，只读已存在区块 |
| 未生成区块 | 透明 | 透明（同样不编造） |
| 依赖 | numpy + Pillow + tkinter | numpy + 标准库 |
| 用途 | 出版级地形图 | 选洞穴/矿点/建造点的快速俯视 |

### 3.3 真实样例

| 项 | 值 |
|---|---|
| 存档 | `run/saves/New World (75)`（真实单人世界） |
| 命令 | `python3 tools/terrain_map.py "run/saves/New World (75)" docs/assets/terrain-sample.png --radius-chunks 12 --scale 2` |
| 输出 | `docs/assets/terrain-sample.png`，768×768，155,666 字节 |
| 覆盖 | 576 个区块、147,456 列，高度 26–198 |
| 耗时 | **11.5 s**（含 576 个区块的完整区块解析，单进程） |

图里能看到高山雪顶、湖泊、断崖阴影、森林树冠与裸露的矿脉/沙地，足以支撑"去哪挖、在哪建"的判断。

## 4. 新增文件

mod 工作树（`auto-survival-mod`）：

| 文件 | 作用 |
|---|---|
| `tools/plan_chain.py` | `GRAPH`/快照解析、时间轴回放、动作中文标签 |
| `tools/render_plan_overlay.py` | 计划链 + 导航两层叠加，输出 ASS 后交给 ffmpeg |
| `tools/verify_overlay.py` | `ffprobe` 逐字段比对帧数/时长/分辨率 |
| `tools/sample_plan_timeline.py` | 样片用的示意时间轴（文件头声明非真实轮次） |
| `tools/publish_video.py` | 只读静态发布 + 端口占用保护 + HTTP 探测 |
| `tools/build_tasks.py` | 6 个递增任务、方块注册表校验、服务端证据规则 |
| `tools/build_metrics.py` | 轮廓 IoU / 对称性 / 封闭性 / 内部空洞 / SSIM |
| `tools/preview_build.py` | 离线正交投影渲染前/俯/侧 |
| `tools/build_eval.py` | 串起 plan / preview / live 三阶段并出表 |
| `tools/capture_build_shots.py` | 指定 display 抓真实客户端窗口 |
| `tools/terrain_map.py` | 轻量俯视图（region → PNG） |
| `tools/test_plan_overlay.py` | 7 项测试 |
| `tools/test_build_eval.py` | 17 项测试 |
| `docs/build-capability.md` | 本文件 |
| `docs/assets/terrain-sample.png` | 真实地形样例 |

插件工作树（`auto-survival-plugin`）：

| 文件 | 作用 |
|---|---|
| `views/task-graph/flow.js`（改） | 新增 `focusNode` / `upstreamChain`，节点与边打 `data-trace` |
| `views/task-graph/style.css`（改） | focus / why 两种高亮样式 |
| `tests/test_task_graph_view.py` | 3 项测试（真实 ESM 导入） |

未改动：`src/agent/survival-actions.js`、`src/agent/index.js`、`task_runner.py`，以及所有已有的
`video1..3-analysis.md` / `odyssey-review.md` / `lock-and-ai-tradeoff.md`。未提交 git。

## 5. 测试结果

| 套件 | 命令 | 结果 |
|---|---|---|
| JS agent | `cd src/agent && npm test` | **311 / 311 通过**（27.8 s） |
| 插件 | `python -m unittest discover -s tests -q` | **195 / 195 通过**（含新增 3 项） |
| tools | `python -m unittest discover -s tools -p "test_*.py"` | **27 / 27 通过** |
| `git diff --check` | 两个工作树 | 均无输出 |

## 6. 未完成 / 已知限制

1. **round 64 原片与日志在重启后丢失**，样片用的是另一段真实录像 + 示意的状态时间轴；
   真实 `GRAPH` 回放需要等下一轮实跑产出新日志（命令不变，加 `--graph-log` 即可）。
2. **8939 目前不是常驻服务**：`publish_video.py` 是一次性进程，探测到 200 后才退出；
   要长期可访问需要把它挂成常驻。
3. **实机建筑未执行**：链路与指标已验证（18 张真实截图），但没有"agent 真的盖出来"的截图分数；
   原因见 2.5，没有用合成图或猜测值代替。
4. **图像指标对"缺上层构件"不敏感**：从俯视图看，少一层屋顶与完整屋顶的轮廓几乎一样
   （负向控制里 `-roof` 的俯视 IoU 仍是 1.0）。这类缺陷由**服务端证据规则**兜住（15/15 抓到），
   两条证据链互补，不能只靠截图。
5. 地形图目前只支持方块着色一种图样，没有等高线/群系图层；一分钟级的大半径渲染（>20 区块）
   会随区块数线性变慢（12 区块约 11.5 s）。

### Issue #7 / #10 的独立实机回归

从 `minecraft-mod/` 运行，使用一次性游戏目录和另一个空闲的本机端口。先用
`tools/prepare_world.py --saves <临时游戏目录>/saves` 准备指定名称的测试存档；
不要把已有工作中的世界用作测试存档。新目录不需要复制 `options.txt`，启动器会跳过首次
无障碍引导。启动结果只表示窗口出现；需要用桥接返回的存档名和 Agent 状态确认进入了指定世界。
客户端提前退出、窗口未出现、桥接未连接、存档不匹配或 Agent 未就绪是不同的故障。

用 `tools/client_broker.py run` 持有测试客户端，在同一进程环境里运行
`tools/shelter_probe.py --world <存档名> --port <同一端口> --gather-from-empty`。
该模式要求开局背包为空，以正常挖掘和拾取获得 38 块泥土，包含 35 个建筑目标和 3 个临时踏步。
主动领取动作以后按本次任务回执继续，以服务端背包确认实得数量；缺材料或站位不安全就停止。
最终必须由服务端逐格确认 35/35 个目标，临时踏步不计分。已有材料模式不算从零验收。
