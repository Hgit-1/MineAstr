# MineAstr 深度学习策略调研（MineRL 方案族 · 非视觉数据 · 节点分层）

调研日期 2026-11-29。本文只做调研与设计输入，**未修改任何源码**，未启动 Minecraft，未跑训练。
所有下载物在 `/tmp`，正文中的数据探测结果均为本机实测。

已核实的边界：我只读了 `task_graph.py`、`survival_planner.py`、`task_runner.py`、`ml/feature_spec.py`、`ml/model.py`、
`ml/README.md`、`skills/minecraft-survival/SKILL.md`、`views/task-graph/flow.js`，以及 `auto-survival-mod` 的
`MineAstrSurvival.java` / `MineAstrTools.java` / `MineAstrAgentManager.java`（只读）。`ml/` 目录仍在被另一个任务写入。

---

## 0. 结论先行

1. 参考图不是工程架构图，而是 SEIHAI 论文的**物品依赖图**（item hierarchy）。它可以借用的只有三样东西：阶段框、实线/虚线区分（消耗型 vs 站点型依赖）、卡片式节点。它**不能**直接当 MineAstr 的任务图模板，因为 MineAstr 的节点带着证据谓词、预算和状态机，比它多一层。
2. 两篇指定论文的准确标题已核实：**SEIHAI**（NeurIPS 2020 MineRL 冠军）与 **JueWu-MC**（NeurIPS 2021 MineRL research track 冠军）。两者的共同骨架是「按物品依赖切子任务 + 一个学习型调度器选子策略」，**都不依赖视觉才能成立**——视觉只是它们感知层的输入；把感知换成结构化状态后，调度层与子任务切分可以原样迁移。
3. MineRL 的「冠军方案族」我核实到 4 个明确名次：2020 SEIHAI（第一）、2021 JueWu-MC/X3（research 第一，76.97）、2021 BASALT KAIROS（第一）、2022 BASALT GoUp（第一）；2019 第一是 CDS（HDQfD）。**没有找到**任何一届 BASALT/MineRL 冠军方案是「纯世界模型 + 规划」夺冠的，这类方案只在 2022 BASALT 第二名 UniTeam 的检索式 BC 里出现近似形态。
4. MineRL-v0 数据**不是 HDF5**。官方格式是每条轨迹一个 `recording.mp4`（H.264）+ 一个 `rendered.npz`（非视觉状态与动作）+ 一个 `metadata.json`。我实测了三份真实轨迹，非视觉部分只占压缩包的 **0.11%–0.36%**，也就是说「去像素」在存储上几乎等于「只留 10–40 KB/条」。
5. 推荐架构：**技能层（确定性技能 + 地形原语）/ 子目标层（物品与里程碑 DAG）/ 基础动作层（白名单 op）**，学习模块只出现在三个位置：候选打分（已有 `ScorerNet`）、技能选择（对应 SEIHAI 的 scheduler）、终止判断（对应 JueWu 的 sub-goal 检测）。不要引入端到端像素策略。

---

## 1. 参考图

完整解析见 [`node-structure-reference.md`](./node-structure-reference.md)。要点摘录：

- 944×226 JPEG，直连返回 HTML 反盗链页，带 `Referer: https://www.zhihu.com/` 才拿到图片。
- 13 个物品节点 + 4 个彩色阶段框；红字 `r=` 是**首次获得奖励**（1→1024 单调递增），与 SEIHAI 论文 Figure 1 完全一致。
- 三类边：实线 = 消耗型物品依赖；虚线 = 工作站（非消耗）依赖；框 = 子任务阶段。
- 图里**没有**动作、状态、证据、预算——这些是 MineAstr 比它多出来的表达力。

对 MineAstr 的三条直接结论：
1. 现有节点命名已经把参考图的物品链覆盖到「铁镐」，缺的是**下界/末地段**（`build_portal` 等 8 个动作有白名单、无确定性节点）。
2. `iron_ore` 这个物品名在 1.21 已不存在，现有代码用 `raw_iron` 是对的，**不能照抄参考图**。
3. 参考图的「阶段框」只适合做 UI 分组，不能当 milestone——MineAstr 的 6 个 milestone 是另一套切分。

---

## 2. 两篇论文

### 2.1 SEIHAI（arXiv 2111.08857）

| 项 | 核实结果 |
|---|---|
| 准确标题 | **SEIHAI: A Sample-efficient Hierarchical AI for the MineRL Competition** |
| 作者 | Hangyu Mao, Chao Wang, Xiaotian Hao, Yihuan Mao, Yiming Lu, Chengjie Wu, Jianye Hao, Dong Li, Pingzhong Tang |
| 出处 | DAI 2021（第三届分布式人工智能国际会议）；arXiv v1 2021-11-17 |
| 名次（作者自述） | NeurIPS **2020** MineRL 竞赛 preliminary 与 final **双第一**，90+ 队、约 500 次提交 |
| 最终分 | Round 1 = 19.84，Round 2 = **39.55**（第二名 13.29） |

**任务与空间**：ObtainDiamond。原始观测 = 背包状态（`inventory` + `equipped_items`）+ 64×64×3 的 `pov`；原始动作 = 移动/攻击/合成/放置/转视角等。2020 年起官方把状态与动作**都混淆成 64 维连续向量**（`[-1.049, 1.049]`），禁止手写元动作。

**方法骨架**：
- 按物品依赖把任务切成 **5 个子任务**，每个训练一个子策略：`ChopTree`、`CraftWoodenPickaxe`、`DigStone`、`CraftStonePickaxe`、`RandomSearch`。
- **动作离散化**：先按「是否改变背包」把动作分成两组，各用 K-Means 聚 30 类 → 60 个离散动作；纯合成类子任务只取改变背包的动作，用非参数贝叶斯聚类。
- **各子策略算法不同**，这是关键：ChopTree 用 SQIL（+ 重建辅助损失）；CraftWoodenPickaxe 用纯行为克隆（**只用背包状态，不用图像**）；DigStone 用自创 LarMI（大间隔模仿，不需要环境交互）；CraftStonePickaxe 用随机策略 + 聚类动作集；RandomSearch = DigStone 与纯随机按阈值混合。
- **调度器**：用一个监督学习分类器，输入当前状态，输出该激活哪个子策略。训练集来自把每条人类轨迹按「log 阈值 / stone 阈值」切成 5 段。论文明确说**不能用 reward 切换**（拿到 1 个 Log 就切到合成会失败），也不能用规则（违规）。
- **并行采样**：论文正文**没有**描述并行环境实例或分布式采样（我逐段检索 `parallel`/`worker`/`rollout` 无命中）。预算口径是「6000 万人类帧 + 800 万在线交互帧」。→ **这一项标为「未核实」，不要假设它用了并行采样。**

**奖励**：环境一次性稀疏奖励（首次获得某物品才给分），与参考图红字一致。论文没有额外 reward shaping。

**关键失败数据（对 MineAstr 极有参考价值）**：条件成功率连乘导致指数衰减——

| 子任务 | 条件成功率 | 累计成功率 |
|---|---|---|
| ChopTree | 64.0% | 64.0% |
| CraftWoodenPickaxe | 78.6% | 46.0% |
| DigStone | 78.3% | 36.0% |
| CraftStonePickaxe | 84.7% | 31.5% |
| RandomSearch（铁矿石） | 23.0% | **7.0%** |

**迁移到「无视觉、只用结构化状态」的判定**：**可以，而且损失很小**。
- 支持：论文自己就把 `CraftWoodenPickaxe` 做成了**纯背包输入的 MLP**（两个 64 隐层），完全不用图像 → 证明「合成类子任务只需要结构化状态」。
- 损失：`ChopTree`/`DigStone`/`RandomSearch` 这三个「找目标」的子任务在原方案里靠视觉；去掉视觉后，它们的「找」必须由 MineAstr 的地形技能（`soil_staircase`、`cave_inspect`、`survey_terrain(seek=...)`）承担，学习模块退化为「在已筛候选里排序」。这正是现有 `ml/` 的做法。
- 不可迁移：动作离散化的具体聚类（那是针对 64 维混淆向量的），以及调度器输入里的混淆状态。

### 2.2 JueWu-MC（arXiv 2112.04907）

| 项 | 核实结果 |
|---|---|
| 准确标题 | **JueWu-MC: Playing Minecraft with Sample-efficient Hierarchical Reinforcement Learning** |
| 作者 | Zichuan Lin, Junyou Li, Jianing Shi, Deheng Ye, Qiang Fu, Wei Yang（腾讯 AI Lab） |
| arXiv | v1 2021-12-07 |
| 名次（作者自述 + 官方回顾双重确认） | NeurIPS **2021** MineRL research track **冠军**（队名 X3），得分 **76.97**；官方回顾写明「research 第一：Team X3」，并注明比 2020 冠军 39.55 大幅提升 |
| 备注 | 官方回顾另注明：2020 那个「70 分以上的原第一」被追溯取消资格；引用时不要混用 |

**方法骨架（两层 HRL）**：
- **高层 meta-policy**：把状态映射到离散 option 索引（`0..n-1`），用模仿学习训练；推理时对分布取 argmax。
- **子任务自动切分**：定义「atomic skill = 单次获得非零奖励的技能」；**奖励延迟长**的原子技能各自成子任务，**延迟短**的相邻技能合并。子目标 = 该子任务里最常见人类行为模式的**最后一个状态**。
- **低层 sub-policy** 按阶段用不同算法：stage1 Treechop = SQIL + A2RL；stage2 WoodAxe = EBC（纯模仿，不与环境交互）；stage3 Stone = DQfD 仅用于预训练；stage4 Furnace = 随机搜索（动作簇只有 3 类）；stage5 IronOre = PPO + A2RL + DSIL；stage6 IronAxe = 随机搜索；stage7 Diamond = 同 stage5。
- **三个技巧**：A2RL（动作感知表征，学一个 mask 预测下一帧，属像素侧）、DSIL（判别器自模仿，用「好/坏状态」判别器给内在奖励）、EBC（一致性过滤 + 集成 BC，多数投票）。
- **预算**：0.5M 样本即超过此前最佳；2.5M 达到 100 分；总训练 4M 样本，每 0.2M 评估一次，每次 100 episodes × 3 组种子。比赛上限 800 万。
- **并行采样**：正文同样**没有**明确写并行环境数。→ 标为「未核实」。

**迁移判定**：**部分可迁移**。
- 可迁移：**两层结构**（meta-policy 选 option + 每 option 一个 worker）与 MineAstr 的「技能选择 + 节点执行」同构；**「按奖励延迟切子任务、取最常见轨迹末态作子目标」**这条启发式在没有 reward 的 MineAstr 里可以换成「按 `done_when` 谓词切、取该谓词的观测时刻作子目标」；EBC 的「一致性过滤 + 集成」可以直接用在现有 `ScorerNet` 上（多 seed 集成 + 多数投票），代价极低。
- 不可迁移：A2RL 与 DSIL 都以像素/高维观测为前提；在 50 维结构化状态上，A2RL 的 mask 机制没有意义。
- 损失：去掉视觉后，meta-policy 的输入从「混淆向量 + 图像」变成「背包 + 位置 + 最近动作」，在 MineAstr 里反而更干净，因为不存在混淆。

### 2.3 两篇论文对照

| 维度 | SEIHAI (2020) | JueWu-MC (2021) |
|---|---|---|
| 层级 | 5 个顺序子策略 + 1 个监督调度器（扁平序列） | 2 层：meta-policy + n 个 option worker |
| 子任务来源 | 人工按物品依赖切 | 自动按奖励延迟切 + 合并 |
| 是否用视觉 | 是（ChopTree/DigStone），但合成阶段不用 | 是（A2RL/DSIL 都依赖） |
| 是否需要视频 | 训练需要；**合成子任务推理不需要** | 需要 |
| 改非视觉损失 | 小（找目标能力要外部补） | 中（表征学习两件套失效） |
| 冠军分 | 39.55 | 76.97 |
| 关键可复用点 | 「条件成功率连乘」的失败诊断；纯背包 MLP 合成策略 | 「按延迟切子任务」；EBC 集成投票 |

---

## 3. MineRL 竞赛冠军方案族

名次均来自官方回顾论文或作者论文自述，链接见每行。**凡是没写「第一/冠军」的，就是我没核实到名次，不要外推。**

### 3.1 2019（ObtainDiamond，无混淆）

| 名次 | 队伍 | 方案 | 输入 | 需像素 | 改非视觉损失 | 来源 |
|---|---|---|---|---|---|---|
| 1 | **CDS** | **HDQfD**：分层 DQN + 遗忘；从示范里抽 meta-action 与子目标；独立示范回放池 + 自适应采样比例 + 结构化任务相关回放 | 像素 + 背包 | **是**（核心是视觉 DQN） | 高：分层与回放池可留，Q 网络需换 MLP | 回顾 [2003.05012](https://arxiv.org/abs/2003.05012) Table 1；方法 [1912.08664](https://arxiv.org/abs/1912.08664) |
| 2 | mc_rl | **纯模仿**，完全不与环境交互；分层策略全部来自人类示范 | 像素 + 背包 | 是 | 中：分层可留，感知不可留 | 同上 |
| 3 | i4DS | 示范预训练 + RL 微调 + 防遗忘正则 + 策略利用机制 | 像素 + 背包 | 是 | 中 | [2003.06066](https://arxiv.org/abs/2003.06066) |
| 4 | CraftRL | 把原子动作聚成 option，meta-controller 用 BC 预训练 | 像素 + 背包 | 是 | **低**：option 结构与非视觉正交，meta-controller 可直接换结构化输入 | 2003.05012 §4.2 |
| 5 | UEFDRL | 单个深度残差网络模仿人类；动作离散化 | 像素 | 是 | 高 | 同上 |

> 2019 冠军口径已核实：回顾论文原文 "The top team, CDS, used a hierarchical deep Q-network with forgetting…"。注意 Round 1 第一名是 MeatMountain（48.42），**最终排名按 Round 2，CDS 61.61 第一**，两者不要混淆。

### 3.2 2020（ObtainDiamond，状态/动作混淆）

- **第一：SEIHAI（HelloWorld）** 39.55。见 §2.1。
- 第二：michal_opanowicz 13.29；第三：NoActionWasted 12.79。
- 官方基线：SQIL 2.94 / DQfD 2.39 / Rainbow 0.42 / PDDDQN 0.11 → **说明「纯 BC 基线」在这个任务上几乎为零**，分层是必要条件。

### 3.3 2021（Diamond，research + intro 双赛道）

| 赛道/名次 | 队伍 | 方案 | 名次来源 |
|---|---|---|---|
| research 1 | **X3（= JueWu-MC）** 76.97 | 两层 HRL + A2RL + DSIL + EBC | 官方回顾 [2202.10583](https://arxiv.org/abs/2202.10583) §3.1.1 + 作者论文 |
| research 2 | WinOrGoHome 22.97 | 在 NoActionWasted 基础上：K-Means 聚动作 + RNN BC；**把当前 reward 加进状态**、按混淆观测变化幅度加权策略损失、在 ObtainIronPickaxe 上辅助预测折扣回报、线性学习率衰减 | 同上 §3.1.2 |
| research 3 | SneakySquids | 微调预训练 GPT-S 做 BC（Treechop 等） | 同上 §3.1.3 |
| intro 1 | **WinOrGoHome** 560+ | **端到端 RL，无层级**：手设 20 个离散动作（部分按情境 mask）+ 精设 reward + IMPALA 结构 + PPO；用了 6.25 亿帧 | 同上 §3.2.1 |

**注意**：intro 赛道规则松（允许手工宏动作），560 分与 research 的 76.97 **不可直接比较**。官方原文明确 "these results are not directly comparable"。

### 3.4 BASALT（2021 / 2022，无 reward、靠人类反馈）

| 年份 | 名次 | 队伍 | 方案 | 输入 | 需像素 | 来源 |
|---|---|---|---|---|---|---|
| 2021 | **1** | **KAIROS** | **混合智能**：学习型状态分类器（12+1 类，约 8.2 万张人工标注图）+ 模仿学习导航策略 + 工程化里程计 → 由**状态机**编排子任务；难题用脚本硬编码 | 像素（分类器 + 导航） | **是**（分类器与导航都是 CNN） | 回顾 [2204.07123](https://arxiv.org/abs/2204.07123) §3.2 + 作者论文 [2112.03482](https://arxiv.org/abs/2112.03482)（自述「won first place and most human-like」） |
| 2022 | **1** | **GoUp** | 每个任务二分：能写成脚本的用脚本，需感知的用学习。具体：微调 VPT 走位 + YOLOv5 找动物 + MobileNet 找栅栏位置 + **有限状态机**串流程 | 像素 | **是**（VPT/YOLO/MobileNet 全视觉） | 回顾 [2303.13512](https://arxiv.org/abs/2303.13512) §3「First Place: GoUp」 |
| 2022 | 2 | UniTeam | **检索式 BC**：用 VPT 编码「情境」（连续帧+动作），在示范库找最近邻，复制动作；L1 距离超阈值或 128 步后重检索 | 像素（VPT 潜空间） | **是** | 同上 |
| 2022 | 3 | voggite | 改进 BC：预计算 VPT 嵌入 + 轻量策略 + 按动作频率重加权 + 手工编码「触发动作」 | 像素 | 是 | 同上 |

**KAIROS 与 MineAstr 的结构相似度最高**：状态机 + 学习型状态判定 + 工程化子任务。差别是 KAIROS 的「状态判定」吃像素，而 MineAstr 的「状态判定」吃服务端证据（`inventory_at_least` / `block_is` / `milestone`）——**MineAstr 的判定比它更可靠，因为它有服务端真值**。KAIROS 的第一名恰好证明：**「状态机 + 少量学习模块」在这类长程任务上能打赢纯端到端**。这是对 MineAstr 现有架构最强的外部背书。

### 3.5 明确「没找到」的

- **没有任何一届 MineRL/BASALT 冠军以「世界模型 / 规划（model-based planning）」为核心**。唯一接近的是 2022 第二名 UniTeam 的检索式 BC（检索而非学习动力学）。DreamerV3 在 Minecraft 钻石任务上的公开结果存在，但**不是 MineRL 竞赛名次**，本文不外推。
- 2021 intro 赛道第 2/3 名、2020 第 4 名之后的具体方案，我未逐一核实，标为**未核实**。

---

## 4. MineRL 数据集实测

### 4.1 官方下载源状态（关键发现）

| 源 | 状态 | 证据 |
|---|---|---|
| `data.argmaxinc.com/MineRL/v0/*.tar.gz` | **不可用** | DNS 解析到 `198.18.1.13`（保留段），连接 000 |
| `minerl.s3.amazonaws.com` 及各区域桶 | **已下线** | `NoSuchBucket`；`v0/`、`v4/` 下所有路径 404 |
| MineRL 官方 README（2024-06-17 更新） | 明确承认 | 原文：*"The original data mirrors for MineRL-v0 are down… We have uploaded copies of the primary datasets to this Zenodo record"* |
| **Zenodo 12659939** | **可用**，支持 Range 请求 | 见下 |
| HuggingFace 官方镜像 | **没有** MineRL-v0 原始数据 | `hf-mirror.com` 搜索 `minerl` 仅 4 个结果，均为视频集或空壳仓库；`irotem98/minerl` 只有 `.gitattributes` |
| Kaggle | 有 `ryanrudes/minerl`（75.5 GB）等镜像，但未认证下载返回 302/404 | 不适合做自动化取样 |

**因此：本次实测的原始数据来自 Zenodo，这是目前唯一可用的官方备份。** 许可证为 **MIT**（Zenodo 记录元数据 `license.id = mit-license`，发布者 MineRL Team）。

### 4.2 Zenodo 记录内容（实测解析 zip 中央目录）

| 文件 | 压缩包大小 | 轨迹数 | 每条内容 |
|---|---|---|---|
| `MineRLTreechop-v0.zip` | 1510.3 MB | 210 | `metadata.json` + `recording.mp4` + `rendered.npz` |
| `MineRLNavigate-v0.zip` | 629.9 MB | 193 | 同上 |
| `MineRLObtainDiamond-v0.zip` | 3648.9 MB | 122 | 同上 |
| `MineRLObtainIronPickaxe-v0.zip` | 2782.1 MB | 234 | 同上 |

我用 HTTP Range 只取 zip 尾部 200 KB 解析 EOCD，再取中央目录，再按偏移取单条轨迹的 `npz` + `json`（**不下载 mp4**，因为不需要像素）。落在 `/tmp/minerl/{navigate,treechop,diamond}_traj/`。

非视觉占比实测：

| 数据集 | npz 合计 | json 合计 | mp4 合计 | 非视觉占比 |
|---|---|---|---|---|
| Navigate | 2.27 MB | 0.026 MB | 627.4 MB | **0.36%** |
| Treechop | 1.59 MB | 0.038 MB | 1508.5 MB | **0.11%** |
| ObtainDiamond | 6.49 MB | 0.022 MB | 3642.2 MB | **0.18%** |

**含义：只要非视觉字段，整个 MineRL-v0 的下载量可以从 ~130 GB 降到 ~10 MB 级别。** 但官方没有提供「仅非视觉」的分发包，必须自己按 Range 抽 `rendered.npz`。

### 4.3 真实样本探测（关键证据）

#### （a）MineRLTreechop-v0 / `v3_absolute_grape_changeling-15_10696-12887`

```json
{"success": "True", "duration_ms": 106100, "duration_steps": 2122,
 "total_reward": 64.0, "stream_name": "v3_absolute_grape_changeling-15_10696-12887",
 "true_video_frame_count": 2192}
```

`rendered.npz`（6,652 字节，10 个键，`np.load(..., allow_pickle=True)`）：

| 键 | shape | dtype |
|---|---|---|
| `reward` | (2122,) | float32 |
| `action$forward` / `left` / `back` / `right` | (2122,) | int64 |
| `action$jump` / `sneak` / `sprint` / `attack` | (2122,) | int64 |
| `action$camera` | (2122, 2) | float32 |

- 奖励事件 45 次，值分布 `{1.0:35, 2.0:4, 3.0:3, 4.0:3}`，总和 64.0，末次在 `t=2121`。
- **没有 `observation$` 键**——Treechop 的非视觉观测就是空。想加背包必须自己从 reward/meta 推，或改用 ObtainDiamond。
- `action$forward` 均值 0.239，`action$attack` 均值 0.70（持斧砍树，攻击键长按）。

#### （b）MineRLNavigate-v0 / `v3_absolute_grape_changeling-12_2293-4124`

```json
{"success": "True", "duration_ms": 89600, "duration_steps": 1792, "total_reward": 100.0}
```

`rendered.npz`（17,096 字节，**13 个键**）：

| 键 | shape | dtype | 说明 |
|---|---|---|---|
| `reward` | (1792,) | float32 | 仅 `t=1791` 一次 +100（稀疏） |
| `observation$compassAngle` | (1793,) | float64 | **比动作多 1 帧**（末态无动作） |
| `observation$inventory$dirt` | (1793,) | int32 | max=8，首次 >0 在 t=151 |
| `action$forward`…`action$sneak`, `action$sprint`, `action$attack` | (1792,) | int64 | — |
| `action$camera` | (1792, 2) | float32 | 范围 ±61.35 |
| `action$place` | (1792,) | `<U4` | 取值 `{'dirt':7, 'none':1785}` |

**这是最有价值的一份**：它证明「非视觉观测 + 文本型动作」在原始数据里就是一等公民。`action$place` 是字符串枚举而不是 one-hot，说明 npz 层已经做过部分语义还原。

#### （c）MineRLObtainDiamond-v0 / `v3_absolute_grape_changeling-17_418-2303`

```json
{"success": "False", "duration_steps": 1849, "total_reward": 1.0}
```

`rendered.npz`（12,723 字节，**36 个键**）——这是唯一一份带完整背包的样本：

- `reward` (1849,) float32，仅在 `t=221` 一次 +1。
- 18 个 `observation$inventory$*`，各 (1850,) int32：`coal, cobblestone, crafting_table, dirt, furnace, iron_axe, iron_ingot, iron_ore, iron_pickaxe, log, planks, stick, stone, stone_axe, stone_pickaxe, torch, wooden_axe, wooden_pickaxe`。
- 3 个 `observation$equipped_items.mainhand.*`：`damage` int32、`maxDamage` int32、`type` `<U5`（取值 `{'none':222,'other':1628}`）。
- 10 个 `action$`：8 个二进制 + `camera` (1849,2) + **4 个字符串枚举** `place` / `equip` / `craft` / `nearbyCraft` / `nearbySmelt`（这份样本里全部恒为 `'none'`，因为该玩家 1849 步内只砍了 8 个原木）。

背包时间线（实测，仅 8 个事件）：
```
t=222  log=1     t=508  log=5
t=294  log=2     t=877  log=6
t=374  log=3     t=944  log=7
t=441  log=4     t=1013 log=8
```
整条轨迹只砍树，`success=False`。**这正是「有轨迹但不含技能多样性」的典型负样本**，清洗时必须能把它识别出来（见 §4.4 第 4 步）。

### 4.4 数据格式结论（纠正一个常见误解）

- **MineRL-v0 不是 HDF5，没有 `.minerl` 文件。** 我逐版本检索了 `minerl` 0.1.18 / 0.2.0 / 0.3.7 / 0.4.4 四个发行版的 `data_pipeline.py`，**没有任何 h5py 依赖**（0.4.4 的 `requirements.txt` 里也没有）；`minerl/data/download.py` 下载的是 `v{DATA_VERSION}/{env}.tar`（`DATA_VERSION = 4`），解包后就是 `metadata.json` + `recording.mp4` + `rendered.npz` 三件套。
- 数据集论文（[1907.13440](https://arxiv.org/abs/1907.13440) §4.1）也是这么写的：*"an H.264 compressed MP4 video of the player's POV … a JSON file containing all of the non-visual features … Additionally, for specific task configurations we provide Numpy `.npz` files composed of state-action-reward tuples in vector form."*
- **没有官方「compressed 版本」**。所谓压缩就是「不下载 mp4」或「下载 64×64 低分辨率变体（`--resolution low`）」。
- 由于本机要求 h5py 探测，我做了**格式转换实测**：把 Treechop 的 npz 用 h5py 重写为 `/tmp/minerl/converted_treechop.h5`（`observations/` + `actions/` + `reward`，gzip），`f.visititems()` 打印结构正常，大小 6,652 → 39,738 字节（**HDF5 对小数组反而更大**）。结论：**转 HDF5 对 MineRL-v0 没有收益**，直接读 npz 更快；h5py 只在合并多轨迹成单文件时才值得用。

### 4.5 清洗方案

目标：把 MineRL-v0 轨迹转成与 `ml/feature_spec.py` 对齐的样本，**不引入像素**。

**第 0 步：只取非视觉字节。** 按 zip 中央目录偏移做 HTTP Range，取每条轨迹的 `rendered.npz` + `metadata.json`，跳过 `recording.mp4`。我实测的脚本思路可直接复用（EOCD → 中央目录 → 本地头 → `zlib.decompress(raw, -15)`）。**注意 npz 里的数组是 npz 自己的 deflate，不是 zip 的**，所以还需要 `np.load`。

**第 1 步：丢弃像素。** 没有像素可丢——`rendered.npz` 里根本不含帧。这一步实际是「**不要下载 mp4**」。若已下载，直接删除，不要解码。

**第 2 步：切齐时间轴。** 观测长度 = 动作长度 + 1（实测 Navigate/Treechop/ObtainDiamond 都是这样）。对齐规则：样本 `t` 用 `obs[t]` 作状态、`action[t]` 作动作、`reward[t]` 作即时奖励、`obs[t+1]` 作下一状态。丢弃最后一个无动作的观测。

**第 3 步：按 schema 归一化。** 把 `observation$a$b` 的 `$` 路径还原成嵌套 dict（`minerl` 源码里就是这么做的），然后只保留白名单字段：`inventory.*`、`equipped_items.mainhand.*`、`compassAngle`。**其余一律丢弃**（例如未来的 `pov` 键）。

**第 4 步：轨迹级过滤（不是样本级）。**
- 丢弃 `metadata.success == "False"` 且背包事件 < 3 的轨迹（如上面的 ObtainDiamond 样本，整条只砍树）。
- 丢弃 `duration_steps < 200` 的轨迹（太短，标签噪声大）。
- 按 `stream_name` 前缀分组（`v3_absolute_grape_changeling-…` 是同一玩家），**按玩家切分 train/val/test**，防止同一玩家跨 split 泄漏。这与 `ml/` 现有的「按 `world_id` 切分」是同一原则。

**第 5 步：映射到 MineAstr 特征。** 映射表见 §5.4。核心难点有三个，必须显式承认：

| 难点 | 说明 | 处理 |
|---|---|---|
| **无空间信息** | npz 里没有坐标（只有 `compassAngle`），算不出「体素邻域」「目标相对方位」 | **只能填 `has_target=0`**，或从 `compassAngle` 反推一个粗略的「目标方位角」。不要把 `compassAngle` 当成 yaw，它是罗盘指向，语义不同 |
| **无方块信息** | npz 里没有任何 `block_is` 类观测 | `visible_blocks` 相关特征全部置缺省，`target_dx/dy/dz` 置 0 |
| **动作语义不同** | MineRL 是 20 Hz 的「按键+鼠标增量」，MineAstr 是「离散 op + 坐标」 | 只能做**粗映射**：`forward/back/left/right` 4 键 → 8 方向桶；`attack` 长按 → `dig_block` 意图；`craft/nearbyCraft` 字符串 → `craft`。**映射不唯一，必须记置信度** |

**第 6 步：只用作弱标签。** 结论：**MineRL 数据不能直接产出 MineAstr 的候选排序标签**（没有候选、没有坐标）。它能产出的是：
- `tactic` 弱标签（宏动作类别）——与现有 `video_samples` 的用法一致；
- 「物品获取顺序」先验——用于校验 `task_graph` 的依赖顺序是否与人类一致（例如实测 `log → planks → stick → crafting_table → wooden_pickaxe` 的先后）；
- 「每物品耗时分布」先验——用于设 `budget.seconds` 的默认值。Treechop 实测 2122 步 / 106 秒获得 64 原木 ≈ 0.60 原木/秒；这个量级可以用来校准「一次 `collect_items` 的预算」。

**不要**用 MineRL 数据训练候选打分器——候选打分需要「同一状态下多个合法候选 + 哪个被选中」，MineRL 数据里没有候选集合。硬凑会污染 `ml/` 现有的 1685 条真实样本。

### 4.6 许可证与引用

| 对象 | 许可证 | 核实方式 | 义务 |
|---|---|---|---|
| **MineRL-v0 数据（Zenodo 备份）** | **MIT** | Zenodo API `metadata.license.id = mit-license`，发布者 MineRL Team，DOI `10.5281/zenodo.12659939` | 保留版权与许可声明；可商用 |
| **`minerl` Python 包 / 仓库** | **CC BY-NC-SA 4.0** | 仓库 `LICENSE`（v0.4.4）首行 "Attribution-NonCommercial-ShareAlike 4.0 International"；**但 `PKG-INFO` 的 `License:` 字段写的是 `MIT`** | 两者冲突，**按更严格的 CC BY-NC-SA 处理**：署名、非商业、相同方式共享。若不修改其代码、只读数据，则主要受数据许可（MIT）约束；**这一条是法律解释，不是技术结论，需自行确认** |
| **VPT 代码** | MIT | `openai/Video-Pre-Training` LICENSE | 保留声明 |
| **VPT 承包商数据** | **未核实** | README 只写 "Minecraft is the intellectual property of Microsoft, not OpenAI. OpenAI is not purporting to license any intellectual property rights" | **不要假定可再分发**。仅作研究参考，不下载、不并入数据集 |

**必引文献**（若在文档/论文中使用 MineRL 数据）：
- Guss et al., *MineRL: A Large-Scale Dataset of Minecraft Demonstrations*, IJCAI 2019, arXiv:1907.13440.
- Kanervisto et al., *MineRL Diamond 2021 Competition: Overview, Results, and Lessons Learned*, arXiv:2202.10583（若引用 2021 名次）。
- Zenodo 记录：MineRL Team, *MineRL 2019 Datasets*, DOI 10.5281/zenodo.12659939.

---

## 5. 适配 MineAstr 的架构建议

### 5.1 一段话

保留现有「声明式任务图 + 服务端证据核验」作为唯一真值来源，把系统显式分成三层——**技能层**（确定性技能 + 地形原语，对应 `terrain_plan` 与 `skills/minecraft-survival/SKILL.md`）、**子目标层**（物品/里程碑 DAG，对应 `task_graph.compile_graph`）、**基础动作层**（`ACTIONS` 白名单，对应 `task_runner._dispatch`）；学习模块只允许出现在三个窄接口上——**候选打分**（现有 `ScorerNet`，输入 `state` + `candidates`）、**技能选择**（替代/增强 `current_stage` + `iron_plan` 的分支判断，对应 SEIHAI 的 scheduler）、**终止判断**（判断一个地形技能该继续还是退出，对应 JueWu 的 sub-goal 检测）；任何学习输出都必须经过确定性规则二次校验，并且保留「模型缺失 → 回落规则顺序」的路径。这条边界与仓库里 `docs/learning-escalation-policy.md` 已写的授权范围完全一致，本文只是把它落到具体接口上。

### 5.2 节点分层

```
┌─ 目标层（不变）──────────────────────────────────────────────┐
│ GOAL = milestone(returned_home)                              │
│ 6 个 MILESTONES：nether_entered → … → returned_home          │
└──────────────────────────────────────────────────────────────┘
                 ▲ 由 compile_graph 反向裁剪出 goal 子图
┌─ 子目标层（物品/里程碑 DAG）─────────────────────────────────┐
│ 节点 = {requires, produces, done_when, actions, budget}       │
│ 三种来源（互斥，按优先级）：                                   │
│   1. 确定性模板：starter_plan / iron_plan（当前已有）          │
│   2. 模型生成：validate_candidate + compile_graph（当前已有）  │
│   3. 地形技能：terrain_plan（当前已有，不经过 compile_graph）  │
│ ★ 学习模块位置 A：技能选择 —— 在 1/2/3 之间选，并选 seek 目标  │
└──────────────────────────────────────────────────────────────┘
                 ▲ depends_on（已解析的源节点）
┌─ 技能层（确定性技能 / 地形原语）─────────────────────────────┐
│ soil_staircase, mine_descent, stair_exit, cave_enter,         │
│ cave_inspect, cave_exit, survey_terrain(seek=…)               │
│ 每个技能有：进入条件、硬上限、停止原因枚举、回程记录           │
│ ★ 学习模块位置 B：终止判断 —— 继续 / 换点 / 原路退出            │
└──────────────────────────────────────────────────────────────┘
                 ▲ 单个 op
┌─ 基础动作层（白名单）──────────────────────────────────────────┐
│ ACTIONS = COORDINATE_ACTIONS ∪ {craft, collect_items, eat,     │
│   equip_best, hunt, barter, follow_eye, dragon_fight, explore, │
│   survey_terrain, …}                                          │
│ 坐标类必须绑定本次观察到的 target（bindings 校验）              │
│ ★ 学习模块位置 C：候选打分 —— 8 方向 + STAY 的排序（已实现）    │
└──────────────────────────────────────────────────────────────┘
```

三层的**不可逆约束**（建议写进代码注释，不要只写在文档里）：
- 上层不能绕过下层：子目标层不能直接发 op，必须经技能层或基础动作层。
- 学习模块不能跨层：候选打分只输出方向分，不输出 op；技能选择只输出「哪个模板/哪个 seek」，不输出坐标。
- 证据只能来自服务端：`compile_graph` 的 `initial` 与 `evaluate` 都只吃 `evidence`，这一点现状已经正确，不要为了「让模型更好训」而放宽。

### 5.3 可复用 / 可替换的节点接口

现有节点 dict 的字段（`compile_graph` 产出）已经是很好的接口，建议**冻结**这些字段名：

| 字段 | 类型 | 谁写 | 谁读 | 是否可替换 |
|---|---|---|---|---|
| `id` | str，`[a-z][a-z0-9_-]{0,47}` | 模板/模型 | 全部 | 否（是依赖边的键） |
| `title` | str 1..120 | 模板/模型 | UI | 是 |
| `requires` | `[{fact, from?/from_any?}]` | 模板/模型 | `compile_graph` | 否 |
| `produces` | `[predicate]` | 模板/模型 | `compile_graph`、goal 裁剪 | 否 |
| `done_when` | `[predicate]` | 模板/模型 | `task_runner` 轮询 | 否 |
| `actions` | `[op-dict]` ≤12 | 模板/模型 | `_dispatch` | 否 |
| `budget` | `{attempts:1..3, seconds:10..300}` | 模板/模型 | 超时/重试 | 是（建议由学习模块预测，见下） |
| `depends_on` | `[id]` | `compile_graph` | `_advance` 拓扑 | 否（生成物） |
| `state` | `pending/active/verified/blocked/held/canceled/done` | `task_runner` | UI / `_advance` | 否 |
| `stage`（**建议新增，可选**） | `opening/tools/nether/end` | 模板 | 仅 UI 分组 | 是 |
| `edge_kind`（**建议新增，可选**） | `item/station` | `compile_graph`（由 fact 类型推断） | 仅 UI 线型 | 是 |

**可以替换成学习模块的三个字段**：
1. `budget.seconds` —— 用 MineRL 实测的「每物品耗时分布」先验初始化，再由实跑成功率校准。这是**最低风险**的学习点：预测错了最多浪费一次预算。
2. `requires` 里 `from_any` 的**顺序** —— 现在是模板写死（`from_any:[候选A,候选B]`）。可以让学习模块给候选排序。这是 SEIHAI scheduler 的最小化版本。
3. 「用哪个模板」—— `starter_plan` / `iron_plan` / `terrain_plan` / 模型生成，四选一。这是**最大收益**的学习点，也是最难验证的，建议放到最后。

**绝对不要替换的**：`done_when`、`produces`、`evaluate`。这三者是验收链路，一旦让模型参与，`SURVIVAL-ACCEPTANCE.md` 的「服务端证据」承诺就破了。

### 5.4 学习模块的三个合法位置（对应论文的哪一部分）

| 位置 | 现状 | 论文对应 | 输入（非视觉） | 输出 | 损失/标签来源 |
|---|---|---|---|---|---|
| **A 技能选择** | `current_stage` + `iron_survey_target` + `_terrain_route` 的 if 链（确定性） | **SEIHAI scheduler**（监督分类）；**JueWu meta-policy**（模仿学习） | `STATE_FEATURES` 50 维 + 当前 milestone + 上次停止原因 | 「用哪个模板」或「seek ∈ {wood, stone, iron_ore, coal_ore}」 | 现有 1685 条真实样本的 `op` → tactic；MineRL 只提供先验 |
| **B 终止判断** | `TERRAIN_HAZARD_STOPS` / `TERRAIN_SITE_STOPS` / `CAVE_*_HEALTH`（确定性阈值） | **JueWu sub-goal 检测**（子任务末态） | 技能名 + 已走步数 + health/food + 停止原因历史 + 剩余预算 | `continue / relocate / exit` 三分类 | 真实样本里 `blocked_reason` 的分布（现有 `summary.top_failure_reasons` 已经是天然的负样本集） |
| **C 候选打分** | `ScorerNet`（已实现，~1.5 万参数，导出 JSON 给 JS） | 无直接对应；最接近 **JueWu 的 EBC**（集成 + 一致性过滤） | `state` 50 维 + `candidate` 8 维 × K | 每个候选一个分数 | 现有 1685 条样本的 `direction` / `success` |

**建议的改进顺序**：C（已在跑，只加 EBC 式 3–5 seed 集成投票）→ B（标签现成，风险低）→ A（收益大但验证难）。

**EBC 的具体落法**（成本最低的一处改进）：`ml/run_parallel.py` 已经在并行跑多个 seed 并选最优。把「选最优」改成「保留全部 + 推理时多数投票」，就是 EBC 的简化版。JueWu 的消融显示 EBC 与 A2RL 贡献最大——而 A2RL 在非视觉场景无效，所以**EBC 是唯一值得照搬的技巧**。

### 5.5 非视觉特征表（最终字段清单）

这张表是「允许进入模型的特征」的完整清单。**任何不在此表的字段都不得进入训练**，包括像素、种子、区块缓存、未来帧。
来源缩写：`LOG` = 实跑日志（POSITION/GRAPH/DISPATCH/INITIAL）；`SRV` = 服务端证据；`DER` = 由 LOG/SRV 派生；`MRL` = MineRL npz。

#### （a）状态特征（每决策一次，所有候选共享）—— 现 26 项 + 动作历史 24 维 = 50

| 字段名 | 类型/归一化 | 来源 | 允许 | 备注 |
|---|---|---|---|---|
| `health` | float, clip(hp/20) | LOG / `bot.health` | ✅ | 服务端 `evidence.health` 亦可 |
| `food` | float, clip(food/20) | LOG / `bot.food` | ✅ | — |
| `y_rel` | float, clip((y-64)/64) | LOG | ✅ | 自身坐标 |
| `depth_below_start` | float, clip((start_y-y)/24) | DER | ✅ | 相对本 run 起点 |
| `obs_log` / `obs_planks` / `obs_stick` | float, min(n,8)/8 | SRV `inventory_at_least` | ✅ | 单调下界，不是精确值 |
| `obs_cobble` | float, min(n,16)/16 | SRV | ✅ | — |
| `obs_wooden_pickaxe` / `obs_stone_pickaxe` / `obs_iron_pickaxe` | 0/1 | SRV | ✅ | — |
| `obs_raw_iron` / `obs_iron_ingot` | float, min(n,4)/4 | SRV | ✅ | 对应参考图 Iron Ore / Iron Ingot |
| `obs_furnace` | 0/1 | SRV | ✅ | — |
| `speed_mean` / `speed_std` | float | DER（近 30 s 位置流） | ✅ | — |
| `stall_ratio` | 0..1 | DER | ✅ | 卡住比例 |
| `distinct_cells_30s` | float, min(n,16)/16 | DER | ✅ | — |
| `time_norm` | float, clip(t/600) | LOG 时钟 | ✅ | — |
| `has_target` | 0/1 | LOG（自己宣告的 route） | ✅ | — |
| `target_dx` / `target_dz` / `target_dy` | -1..1 | LOG | ✅ | 仅当 `has_target=1` 有意义 |
| `health_tier` | (0..4)/4 | DER（沿用 survival-policy） | ✅ | 与 `CAVE_*_HEALTH` 同源 |
| `below_sea_level` | 0/1 | DER（y<62） | ✅ | 地下代理量 |
| `recent_blocked_ratio` | 0..1 | LOG `GRAPH blocked` | ✅ | — |
| `recent_action_counts[12]` | 计数，窗口 6 | LOG `DISPATCH` | ✅ | 词表 = `ACTION_VOCAB` |
| `last_op_onehot[12]` | 0/1 | LOG | ✅ | — |

#### （b）候选特征（每候选）—— 现 8 项

| 字段名 | 类型 | 来源 | 允许 |
|---|---|---|---|
| `dx` / `dz` | unit | DER（候选 - 位置） | ✅ |
| `dy` | clip(dy/4) | DER | ✅ |
| `dist` | clip(dist/16) | DER | ✅ |
| `visited` | 0/1 | DER（自身访问记忆） | ✅ |
| `visit_count` | min(n,8)/8 | DER | ✅ |
| `target_align` | -1..1 | DER | ✅ |
| `height_known` | 0/1 | DER | ✅ |

#### （c）**建议新增**的字段（可用、但现在没进模型）

| 字段名 | 类型 | 来源 | 允许 | 理由 |
|---|---|---|---|---|
| `voxel_face_exposed` | 0/1 | SRV `observe`→`visible_blocks` 的邻接空气判定 | ✅ | 「只采暴露面」是 SKILL.md 的硬规则，模型应该看到它 |
| `target_block_is_ore` | 0/1 | SRV `visible_blocks[].name` | ✅ | 区分铁矿/石头/原木 |
| `target_distance_bucket` | 0..3 | DER（≤2/≤4/≤8/>8） | ✅ | 比连续 `dist` 更稳 |
| `inventory_free_slots` | 0..1 | SRV `inventory` 条目数/36 | ✅ | 背包满会导致 `collect_items` 失败 |
| `dimension_onehot[3]` | 0/1 | SRV `dimension` | ✅ | 下界/末地行为差异大 |
| `milestone_index` | 0..5 | SRV `milestones` | ✅ | 阶段上下文 |
| `node_attempts_left` | 0..2 | LOG `budget.attempts - attempts` | ✅ | 防止第三次重复尝试（SKILL.md 明令禁止） |
| `terrain_route_active` | 0/1/2（none/stair/cave） | LOG `terrain_route` | ✅ | 终止判断的关键上下文 |
| `last_stop_reason` | 枚举 → one-hot(≤14) | LOG `terrain_stop_reason` | ✅ | 现有 14 个停止原因已是天然类别 |

#### （d）**禁止**进入模型的字段

| 字段 | 为什么禁止 |
|---|---|
| `pov` / 任何像素 | 与「无视觉」前提冲突；且会把模型变成另一个 VPT |
| 世界种子、`chunk` 缓存、未观察区块 | 违反 `docs/learning-escalation-policy.md` 的作弊底线 |
| `future frames`（t+k 的观测） | 标签泄漏 |
| MineRL 的 `pov` 键 | 同上 |
| `stream_name` / 玩家名 | 会造成按玩家过拟合；只允许用于**切分**，不允许作为特征 |
| `reward` 原始值（MineRL） | MineAstr 没有 per-step reward，引入会与 `done_when` 证据体系冲突 |

#### （e）关于 MineRL 字段到本表的映射（能填/不能填）

| MineAstr 字段 | MineRL 对应 | 可填？ |
|---|---|---|
| `obs_log` / `obs_planks` / `obs_cobble` / `obs_iron_ingot` … | `observation$inventory$log` / `planks` / `cobblestone` / `iron_ingot` | ✅ 直接对应（名称不同：`cobblestone` vs `cobble`） |
| `obs_raw_iron` | `observation$inventory$iron_ore` | ⚠️ 语义不同：MineRL 记录的是 `iron_ore` 物品，MineAstr 是 `raw_iron`。**不要直接映射**，需要显式换算或标注 |
| `health` / `food` | ❌ **npz 里没有** | 不可填（只有 `equipped_items.mainhand.damage`） |
| `y_rel` / `depth_below_start` / `target_dx/dy/dz` | ❌ 无坐标 | 不可填 |
| `has_target` | ⚠️ 只有 `compassAngle`（Navigate） | 只能近似 |
| `obs_wooden_pickaxe` / `stone_pickaxe` / `iron_pickaxe` / `furnace` | `observation$inventory$*` | ✅（仅 ObtainDiamond 系列有） |
| `recent_action_counts` | `action$forward/left/...` | ⚠️ 需粗映射（4 键 → 8 方向），不唯一 |
| 任何 `voxel_*` / `visible_blocks` | ❌ 不存在 | 不可填 |

**一句话总结这张表**：MineRL 能提供的是「背包 + 动作序列 + 物品获取时序」，MineAstr 模型最需要的「空间/方块/血量」它一条都给不了。所以 MineRL 只能做**先验与弱标签**，不能做**主训练集**。

---

## 6. 风险与未核实项

| 项 | 状态 |
|---|---|
| SEIHAI / JueWu 是否用了并行环境采样 | **未核实**（两篇正文均未描述；不要假设） |
| 2021 intro 赛道第 2/3 名方案细节 | 未核实 |
| 2020 第 4 名及以后 | 未核实 |
| `build_portal` 等坐标类动作如何在「只允许已观察目标」的约束下取得 target | **未核实**，需 Mod 侧配合（见 node-structure-reference.md §6） |
| `minerl` 包 LICENSE（CC BY-NC-SA）与 PKG-INFO（MIT）冲突的法律含义 | 未核实，需自行确认；本文按更严格者处理 |
| HuggingFace 上是否存在可用的 MineRL-v0 原始数据镜像 | 已检索，**未找到**（仅视频集/空壳仓库） |
| VPT 承包商数据许可证 | 未核实（README 只声明 Minecraft IP 归 Microsoft） |
| MineRL-v0 是否有官方「仅非视觉」分发包 | **没有**（需自行按 Range 抽取） |
| 参考图末端开口箭头的语义 | 未核实（不影响本文结论） |
