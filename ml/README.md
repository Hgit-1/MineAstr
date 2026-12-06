# MineAstr 生存决策行为克隆管线（`ml/`）

本目录把真实实跑日志与三段人类录像解析成数据集，训练一个多任务小网络，导出为
Node 可直接加载的 JSON 权重，并由 `src/agent/policy-scorer.js` 在**规则已经筛过的
合法候选**之间重排序。

模型不做的事（这是硬边界，见 `docs/learning-escalation-policy.md`）：

- 不决定哪些动作合法。低血撤退、水/岩浆/陡崖、受保护方块、禁挖支撑、命令限流、
  路线回退全部留在规则里。
- 不使用种子、区块缓存、隐藏地图或任何未来帧。特征只来自客户端可见信息与
  服务端回执（`inventory_at_least` / `block_is`）。
- 不进入验收链路。验收仍只看连续未剪辑第一人称录像 + 服务端证据。
- 出任何问题都确定性回落到规则顺序（缺模型 / 形状不符 / NaN / 越界 / 抛异常）。

## 1. 目录

| 文件 | 作用 |
|---|---|
| `feature_spec.py` | 冻结的特征顺序、动作词表、方向桶、tactic 词表。训练/导出/JS 三处共用。 |
| `extract_dataset.py` | 离线提取器：日志 + 录像时间轴 → `dataset/dataset.json` + `feature-spec.json` + `manifest.json`。 |
| `data.py` | 纯 Python 数据读取（不依赖 torch）。 |
| `model.py` | 多任务小网络（约 1.5 万参数）。 |
| `train.py` | 单种子训练，`DataLoader(num_workers>0)` 真多进程 worker。 |
| `run_parallel.py` | 并行启动多个种子的**独立进程**，自动选出最优并导出。 |
| `export_model.py` | checkpoint → JSON 权重 + 纯 JS 前向；同时做 torch/JS 数值一致性校验。 |
| `evaluate.py` | 与规则基线同口径对比。 |
| `tests/` | 提取、切分、特征宽度、导出一致性的单元测试。 |

## 2. 数据来源与规模

- 实跑轨迹：`/tmp/mineastr-loop-*-route.jsonl`（250 ms 一条 position + agent 自己
  宣告的 route 点）与 `/tmp/mineastr-loop-*.log`（`INITIAL` / `CAPTURE_START_MS` /
  `TIMELINE` / `GRAPH` / `DISPATCH` / `POSITION`）。
- 人类录像弱标签：`docs/video{1,2,3}-analysis.md` 的时间轴表格，只贡献 tactic 标签
  （录像没有可用的逐格坐标，因此从不参与候选排序标签）。
- 任务图快照 `/tmp/mineastr-live-flow-state.json` 只用于人工核对，不进入样本。

一个样本 = 一次 `DISPATCH` 之前的决策点。特征只用该时刻之前已可见的数据。
标签：

- `direction`：决策窗口（2.5 s）内的实际位移落到 8 个罗盘桶之一，或 `STAY`。
- `tactic`：派发的 op 映射到 8 个宏动作之一。
- `success` / `success_observed`：该节点在窗口内是否被服务端回执核验为
  `verified`/`done`，或 `blocked`（未观测到的尾巴不参与 value 损失）。
- `displacement`：窗口内实际位移距离（米）。

**训练/验证/测试按 `world_id` 切分**，同一世界不会跨 split（`choose_splits`
用固定种子的 sha256 排序，结果可复现）。当前提取结果：

```
runs=25  samples=1685  run_samples=1618  video_weak=67
splits: train=16 worlds  val=5 worlds  test=4 worlds
```

`buildState` 的 Python 与 JS 实现由 `tests/test_pipeline.py::CrossLanguageParityTest`
逐特征对比（同一输入必须逐位一致），避免两边静默漂移。

## 3. 环境准备

不需要系统级安装；用 `uv` 建独立 venv，避免和实跑客户端抢依赖：

```bash
cd /home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin
uv venv ml/.venv --python 3.12
uv pip install --python ml/.venv/bin/python "torch==2.5.1" numpy \
  --index-url https://download.pytorch.org/whl/cpu
ml/.venv/bin/python -c "import torch; print(torch.__version__)"
```

## 4. 复现训练

```bash
cd /home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin

# 1) 提取（可重复；两次跑出的 summary/splits 完全相同，测试里也在校验）
ml/.venv/bin/python ml/extract_dataset.py --out ml/dataset

# 2) 并行训练 4 个种子（最多 4 个进程；每个进程 2 个 torch 线程 + 2 个 DataLoader worker）
OMP_NUM_THREADS=2 ml/.venv/bin/python ml/run_parallel.py \
  --seeds 1,2,3,4 --epochs 60 --jobs 4 --threads 2 --workers 2 \
  --out ml/runs/final \
  --export-to ../auto-survival-mod/src/agent/models/policy-scorer.json

# 3) 离线评估（规则基线 vs 模型）
ml/.venv/bin/python ml/evaluate.py \
  --model ../auto-survival-mod/src/agent/models/policy-scorer.json \
  --out ml/runs/final/evaluation.json
```

产物：

```
ml/runs/final/
  seed1..4/{model.pt,metrics.json,train.log}
  leaderboard.json         # 各种子指标、均值/标准差、胜者、导出结果
  evaluation.json          # 与规则基线同口径对比
```

### 并行性说明

两层都是真的：

1. `run_parallel.py` 用 `subprocess` 起 `--jobs` 个独立 training 进程（默认上限 4，
   硬编码 `MAX_JOBS = 4`，避免饿死 Minecraft 客户端）。
2. 每个训练进程内 `DataLoader(num_workers=2)` 会在**独立 PID** 里加载批次。这一点
   在报告中用实测 PID 列表验证过（主进程 + 3 个 worker 各不相同）。

`OMP_NUM_THREADS=2` + `--threads 2` 限制每个种子只用 2 个 torch 线程，总 CPU
线程需求为 `jobs × (threads + workers) = 16`，24 核机器上留足余量。

## 5. 模型与标签设计

单 trunk + 4 个头：

| 头 | 输出 | 用途 |
|---|---|---|
| `preference` | 8 个候选的分数（只在真实移动的样本上做 softmax） | JS 排序用 |
| `hold` | 状态级"这一步不该走"的概率 | 诊断；行走/停留仍由规则决定 |
| `tactic` | 8 个宏动作 | 诊断；也是与规则对比的第二指标 |
| `value` | 所选动作得到服务端核验的概率 | 诊断；评估里报告 AUC |
| `displacement` | 所选动作的预期位移（米） | 诊断；MAE |

为什么把 `preference` 限制在 8 个方向、把"停留"拆成 `hold`：实跑里约 39% 的决策是
原地合成/挖掘/等待。把 `STAY` 放进同一个 9 分类头会让模型塌缩到多数类，Top-1 看着
不低但实际排不动任何候选。拆开后 `preference` 只在真正走了的样本上学习。

## 6. 离线指标（规则基线 vs 模型）

同一验证/测试集，同一批候选，只有排序不同。`top1` 只在真实移动的样本上算。

| split | 排序器 | top1 | 与实跑一致率 | 一致时失败率 | 失败基准率 | 失败方向分位 |
|---|---|---|---|---|---|---|
| val | **模型** | **0.3714** | 0.3373 | 0.2143 | 0.2048 | 0.2731 |
| val | 规则(route_alignment) | 0.2114 | 0.1988 | **0.1515** | 0.2048 | 0.5294 |
| val | 规则(unvisited) | 0.1143 | 0.1205 | 0.2000 | 0.2048 | 0.4748 |
| val | 规则(forward_only) | 0.2057 | 0.1928 | 0.1562 | 0.2048 | 0.5168 |
| val | 多数类 | 0.2571 | 0.2651 | 0.2955 | 0.2048 | 0.3445 |
| test | **模型** | **0.3824** | 0.3824 | 0.2051 | 0.1765 | **0.1905** |
| test | 规则(route_alignment) | 0.3039 | 0.3039 | **0.0968** | 0.1765 | 0.5476 |

`hold` 头（"这一步不该走"）：val accuracy 0.7063 / AUC 0.7648；test 0.7263 / 0.7910。

**结论要如实说**：模型在模仿实跑选择上明显优于规则（val +16.0pt，test +7.9pt），
在两个 split 上都把失败方向排到更后面（val 分位 0.273 vs 0.529，test 0.191 vs 0.548；
随机洗牌对照约 0.50）。但"一致时失败率"在两个 split 上都不如规则（val 0.214 vs 0.152，
test 0.205 vs 0.097）：它匹配到的是实跑自己的决策，包括那些决策失败的那些。这一版
**不建议默认启用**，详见报告。

## 7. 集成方式与开关

`src/agent/policy-scorer.js`：

- 默认关闭。只有 `MINEASTR_POLICY_SCORER` 为肯定值（`1/true/yes/on`）时才加载模型。
- 模型路径默认 `src/agent/models/policy-scorer.json`，可用 `MINEASTR_POLICY_MODEL` 覆盖。
- 校验 `format`、每层 `in/out`、权重/偏置形状、`feature_spec.state_dim` 与特征名顺序。
  任何不符 → 返回原顺序。
- `score(state, candidates)` 只返回一个排列；不会增删候选。出现重复索引、NaN、
  `|score|>1e4`、value 越界都回落到原顺序，并在 `stats.lastReason` 记录原因。
- `buildState` / `buildCandidates` 按 `feature_spec.py` 的冻结顺序构造输入，
  并由 `test/policy-features.test.js` 对着 `models/feature-spec.json` 校验宽度与顺序。

接入点只有一处：`survival-actions.js` 的 `explore()`。规则先用自己的安全筛选
（干地、有支撑、有视线、非禁地、落差在上限内）得到候选列表，`rerankCandidateCells`
才把前 8 个交给模型排序；模型不可用或结果异常就返回规则原顺序。每次调用最多咨询
一次，并发出 `survival_policy_scorer_ranked` / `survival_policy_scorer_fallback`
事件便于事后审计。

```bash
# 试跑时启用
MINEASTR_POLICY_SCORER=1 node src/agent/index.js
# 关闭（默认）
node src/agent/index.js
```

## 8. 测试

```bash
# 插件侧（含 ml/tests）
cd /home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin
python -m unittest discover -s tests -q
ml/.venv/bin/python -m unittest discover -s ml/tests -q

# Agent 侧
cd /home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-mod/src/agent
npm test
```

## 9. 已知局限

1. **标签来自实跑自身**，而实跑的成功率并不高（失败节点占比约 20%）。行为克隆会把
   失败示范一并学进去，这是 val 上"一致时失败率"不如规则的原因。
2. **候选空间是 8 邻域**，不是完整的可达面。规则的真实候选是三维可达格，这里用
   8 个罗盘桶近似，所以模型判断的是"往哪个方位走"，而不是"走向哪一格"。
3. **录像只提供 tactic 弱标签**，没有逐格坐标，无法用于排序头。
4. **样本量仍小**（1618 条决策、25 个世界），test 只有 102 条行走样本，置信区间很宽。
5. 迭代训练（DAgger）需要在线环境，见报告中的后续条件。
