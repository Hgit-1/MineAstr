# Agent 后端观察层设计（mineflayer 替代方案）

本文回答一个问题：**在不动动作执行的前提下，怎样让 Agent 的观察数据从「每方向一条射线」提升到「连续、tick 级、带服务端权威」**。文末给出推荐路线与「要真正替换 mineflayer 还差什么」的清单。

- 现状基线：`src/agent/` 共 10.7k 行 JS，`src/main/java/com/mineastr/` 共 10.8k 行 Java（32 个文件）。
- 基线测试：`npm test` **320 项全绿**；本轮新增 20 项，结束时整仓 361 项全绿。
- 运行环境：mineflayer 4.37.1 / minecraft-protocol 1.67.0 / minecraft-data 3.113.2 / MC 1.21.1 + NeoForge 21.1.80。

---

## 1. 问题定义（为什么现有观察层不够）

`index.js` 的 `observe()` 目前只做三件事：

| 数据 | 现状 | 缺口 |
| --- | --- | --- |
| 可见方块 | `visibleBlocks()` 用 12×5 组视线射线 + 下沉柱扫描 + `findBlocks` 候选补射，单次 `observe` 最多发上百条 `world.raycast` | 只有「当前朝向下能打到的东西」；身后的、被挡住但已知的方块不可见；无变化历史 |
| 实体 | `Object.values(bot.entities)` 里按距离截 32 条，字段是 `id/name/type/distance/position` | 无血量、无「是否敌对」的权威判断、无掉落物物品 ID/数量 |
| 掉落物 | 只能靠 `entity.getDroppedItem()` 在协议解析成功时拿到 | NeoForge 降级模式下 `packet_window_items`/`packet_set_slot` 被 `restBuffer` 吞掉，物品数据缺失 |
| tick / 速度 | 无 | `serverAwareness.tick` 只有 1 Hz，速度需从位置差分推断 |
| 方块变化 | 只有 `navigationCache` 内部使用 | 不对外暴露，无法驱动「刚挖的方块已消失」这类判断 |

直接后果就是用户抱怨的那几项：挖完看不到掉落物（掉落物信息不完整）、显示阻塞（可见性靠射线，数据抖动）、走路距离过短（规划器看到的地形不连续）。

---

## 2. 三条路线对比

### (a) 继续 mineflayer，只加厚观察层

在 Node 侧扩展 `observe()`：更密的射线、更长的扫描列表、从 `bot.entities[i].metadata` 里硬抠血量、用 `bot.findBlocks` 做全量方块普查。

| 维度 | 评估 |
| --- | --- |
| 改造量 | **小**：只需改 `index.js` 与新增 1~2 个模块，约 600–900 行 |
| 新增依赖 | 0 |
| 风险 | **中**。射线数量是 CPU 平方级增长：现有 `visibleBlocks` 一次已经 ~100 次 raycast，再加密 4 倍会明显挤占 pathfinder 每 tick 的预算。血量/敌对只能靠 `entity.metadata` 猜，NeoForge 自定义实体（`minecraft-data` 不认识的 mod 实体注册表）会退化成 `unknown`。掉落物仍然受 `restBuffer` 降级影响——**这一条是死路**：客户端根本没解析出物品数据，加多少射线都补不回来 |
| 可测性 | 高（纯函数，可用假 bot 单测），但只能测「代码按预期调用」，无法测「数据是否与服务器一致」 |
| 对 320 项测试冲击 | 低。只影响 `observe()` 相关断言，`runtime.test.js` 的字段断言需小幅更新 |
| 能否解决「挖完不捡」 | **不能**。根因是掉落物物品 ID 缺失 + 掉落物实体延迟，不是射线密度 |

### (b) 自研 Node 协议客户端（直接实现 1.21.1 protocol，packet 级解析）

丢掉 mineflayer，自己用 `minecraft-protocol`（或裸 TCP + VarInt 编解码）实现 login/configuration/play 三态，自己维护 chunk 与实体表。

| 维度 | 评估 |
| --- | --- |
| 改造量 | **极大**。`minecraft-protocol` 只是编解码层（2.9k 行），上层要自己写：chunk 段解码与光照（prismarine-chunk 1.4 万行级别的等价物）、实体元数据索引（1.21.1 的 `metadataKeys` 随注册表变化）、区块加载/卸载、`synchronize_position` 校正、KeepAlive 与超时、维度切换、NeoForge 的 `custom_payload` 协商，再接上现有 6.3k 行 mineflayer 插件里用到的能力（挖方块需要正确的 `player_action` 序列与 `acknowledge_player_digging` 语义，放置需要 `block_place` 的 `sequence` 与 `cursor` 语义）。粗估 **8k–15k 行新代码 + 一个版本升级就重写一遍** |
| 新增依赖 | 0（但会引入「自己维护协议」的长期债务） |
| 风险 | **极高**。任何一处 VarInt/状态机错位都会让 Bot 静默错位（仓库中已有 `recent_protocol_frames` / `recent_protocol_packets` 诊断，说明这类问题真实发生过）。且**无法绕过 NeoForge 的注册表协商**：mod 方块/物品的 state id 由服务端注册表动态分配，自研客户端照样要在降级模式下跑 |
| 可测性 | 低。协议层只能靠录制的字节流回放，录制成本高；且真实服务器行为（延迟、重连、维度切换）难以在单测里复现 |
| 对 320 项测试冲击 | **全部**。`navigation`/`combat`/`survival-actions`/`work-actions` 里 200+ 项都是围绕 mineflayer 的 bot 形状写的假对象，替换协议层等于全部重写 |
| 能否解决用户抱怨 | 理论上能拿到最完整数据，但**今晚交付不了**，且引入的风险远大于收益 |

### (c) 混合：保留 mineflayer 执行动作，新增高带宽观察通道（Mod 主动推送 + 客户端缓存）

动作仍走 mineflayer（挖掘、放置、寻路、战斗全部不变）；观察侧新增一条通道：
- **Mod 侧**在方块变化（break/place）与每 200 ms 的实体摘要上主动 HTTP POST 到 Agent 的 `/observation`；
- **Agent 侧**聚合三路数据（mineflayer 世界 + 现有射线结果 + Mod 推送），缓存成结构化快照，`observe()` 在开关打开时附加 `rich_observation` 字段。

| 维度 | 评估 |
| --- | --- |
| 改造量 | **小且可增量**：Node 侧新增 `observation-channel.js`（624 行）+ `index.js` 6 处接入点；Java 侧新增 `MineAstrObservationStream.java`（189 行）+ 4 处钩子。本轮实测新增/改动约 **1.1k 行新文件 + 约 60 行改动** |
| 新增依赖 | 0（复用现有 loopback control API、现有 `HttpClient`、现有 NeoForge 事件总线） |
| 风险 | **低**。① 开关默认关闭，关闭时只有一次布尔判断，行为与现在逐字节一致（有测试断言 status 里不出现新键）；② 推送是 fire-and-forget，失败只打 debug 日志，绝不阻塞服务器 tick；③ 观察层只读，不授予 Agent 任何新权限；④ 不触碰 `survival-actions.js` / `navigation.js` / `combat.js` |
| 可测性 | **高**。通道是纯 Node 模块，可用假 bot + 假时钟完整单测（缓存过期、位图编解码、恶意推送拒绝、实体 TTL）；开关行为可用真实子进程 + 假 WS/HTTP 消息端到端验证 |
| 对 320 项测试冲击 | **零**。新增测试文件独立，`index.js` 的旧字段语义完全不变（`visible_blocks` 仍是原来的数组，`nearby_entities` 仍是原来的形状），现有断言一条不用改 |
| 能否解决用户抱怨 | **能覆盖大部分**：掉落物 ID/数量/位置由服务端权威给出（绕过 `restBuffer` 降级）；方块变化 200 ms 内到达（解决「挖完看不到」）；16³ 体素位图给规划器连续地形（解决「显示阻塞/走路过短」的数据侧根因） |

### 结论：推荐 (c)

理由按优先级：

1. **它是唯一能在本轮交付且不破坏现有 320 项测试的路线**。(a) 解决不了掉落物根因，(b) 是数周工程。
2. **它把「协议降级」变成「协议降级也不影响观察」**。NeoForge 下客户端解析不了 `packet_window_items`，但服务端本来就持有权威背包与实体表——让持有真相的一方推送，比让猜的一方加采样率正确得多。
3. **它是可回退的**。默认关闭 + 单一环境变量 `MINEASTR_RICH_OBSERVATION=1`，出问题改一个变量即可回到今天的形态；同时它为将来 (b) 留了接口：`observation-channel.js` 的输入是「快照源」，若将来换协议客户端，只需换数据源，不必改上层消费方。
4. **它顺手解决了 tick 级数据缺失**。现有 `serverAwareness` 只有 1 Hz，而推送带 `server.getTickCount()`，Agent 能按 tick 对齐事件，这是 (a) 拿不到的。

---

## 3. 原型实现（本轮已落地）

### 3.1 数据流

```
                 ┌──────────────────────────────┐
  NeoForge 服务端 │ MineAstrObservationStream     │
                 │  · BlockEvent.Break/Place     │  200 ms 批量
                 │  · 附近实体摘要（≤64 条）      │──────────┐
                 └──────────────────────────────┘          │ HTTP POST /observation
                                                           │ (loopback + Bearer token)
                 ┌──────────────────────────────┐          │
  mineflayer     │ bot.world / bot.entities      │          │
                 │ bot.blockAt / raycast         │          │
                 └──────────────┬───────────────┘          │
                                │                          │
                 ┌──────────────▼──────────────────────────▼──┐
                 │ observation-channel.js                    │
                 │  · 16×16×16 占据位图（1 bit/格）           │
                 │  · 材料分类位图（2 bit/格）                │
                 │  · 实体合并（client ∪ server_push，TTL）   │
                 │  · 可见方块合并（sightline ∪ server_push） │
                 │  · 最近 N 个方块变化（有界）               │
                 │  · 缓存（TTL 250 ms，变化即失效）          │
                 └──────────────┬────────────────────────────┘
                                │ richObservationView()
                 ┌──────────────▼────────────────────────────┐
                 │ observe() → { ...旧字段, rich_observation }│
                 └───────────────────────────────────────────┘
```

### 3.2 Node 侧 `src/agent/observation-channel.js`

- `richObservationEnabled(env)`：只认 `1/true/yes/on`，其余一律关闭。
- `ObservationChannel`：
  - `snapshot(bot, context)`：世界部分（体素位图 + 实体合并）按 `cacheTtlMs` 复用；自身部分（坐标/速度/背包/视线方块）每次实时读取——warmer 在 100 ms 前生成的快照不会被误当作「当前位置」。返回对象带 `cached` / `age_ms` / `stale`，且每次合并都是新对象，调用方改返回值不会污染缓存。
  - `buildVoxel()`：16³ 体素普查。占据 1 bit/格（512 字节 → base64 684 字符），材料分类 2 bit/格（`air/solid/liquid/other`）。**实测重建 0.45 ms，快照命中缓存 0.003 ms，整包 JSON ≈ 8 KB**。位图按 `bitmapIntervalMs`（默认 500 ms）重建，只有落在窗口内的方块变化才使其失效。
  - `mergeEntities()`：客户端实体 + 服务端推送按实体 ID 合并，服务端字段优先（血量、敌对、掉落物 ID）。服务端实体有 `entityTtlMs`（默认 3 s），过期自动移除，防止「幽灵实体」。
  - `mergeVisibleBlocks()`：`visible_blocks` 的每一项带 `source`：`sightline`（射线）/ `server_push`（服务端权威）。
  - `ingestServerPush(payload)`：把整个 payload 当不可信输入——坐标必须有限、数组截断、`despawn` 走删除分支、非法项计数但不抛错。
  - `start()/stop()`：可选 warmer，每 `intervalMs` 主动刷新一次快照，让数据在两次请求之间也是连续的。
  - `status()`：给 `/status` 与运维看的计数器（重建次数、缓存命中、推送数、拒绝数、最后错误）。
- `decodeVoxelBitmap(snapshot)`：公开的解码器，可视化工具与测试都用它还原体素，避免「只有写没有读」的私有格式。

### 3.3 Java 侧

- 新增 `MineAstrObservationStream`：`recordBlockChange()` 累积到有界队列（128 条），`tick()` 每 200 ms 取一次实体摘要并 POST。关掉时只有一次布尔判断。
- `MineAstr.java`：在 `BreakEvent` / `EntityPlaceEvent` 里加一次 `recordObservationBlockChange(...)`（**对所有玩家生效**，不只 Agent——Agent 必须看到别人挖掉的墙）。
- `MineAstrBridge.java`：持有 stream 实例，`tickActivity()` 里驱动，`start()/stop()` 里复位/停止。
- `MineAstrAgentManager.java`：新增 `pushObservation(JsonObject)`（fire-and-forget，失败 debug 日志），`request()` 的白名单加入 `/observation`。
- `MineAstrConfig.java`：新增 `agentRichObservationEnabled`，**默认 false**。

### 3.4 开关与接入点

| 项 | 值 |
| --- | --- |
| Agent 开关 | `MINEASTR_RICH_OBSERVATION=1` |
| 采样间隔 | `MINEASTR_OBSERVATION_INTERVAL_MS`（默认 100，夹在 20–1000） |
| Mod 开关 | `agentRichObservationEnabled`（`config/mineastr-common.toml`，默认 false） |

`index.js` 的接入点严格限制在 6 处（已登记到 `runtime-state/progress.log`）：
1. 顶部 `require`；
2. 常量区构造 `richObservation`；
3. `blockUpdate` 回调（客户端变化入日志）；
4. `spawn` 后 `start()` warmer；
5. `end` 时 `stop()`；
6. `observe()` 附加字段 / `/observation` 端点 / `status()` 附加键。

**未触碰** `survival-actions.js`、`navigation.js`、`combat.js`。

### 3.5 `observe()` 新增字段

旧字段（`state`/`health`/`position`/`visible_blocks`/`nearby_entities`/`inventory`/…）语义**完全不变**。开关打开时多一个顶层键：

```
rich_observation: {
  schema_version, generated_at_ms, assembled_at_ms, cached, age_ms, stale,
  tick, dimension,
  self:   { position, velocity, yaw, pitch, on_ground, height, health, food, held_item },
  voxel:  { origin, size:{x:16,y:16,z:16},
            encoding:{occupancy:'1bit', classification:'2bit', order:'x-fastest,then-z,then-y'},
            occupancy:<base64>, classification:<base64>,
            counts:{air,solid,liquid,other}, block_counts:{<name>:<count>…}, age_ms },
  visible_blocks: [ { name, display_name, position, bounding_box,
                      source:'sightline'|'server_push', changed? } ],
  entities: [ { id, name, type, kind:'hostile'|'player'|'item'|'other', distance, position,
                hostile, retreat_threat, health, item_id, item_count,
                source:['client'|'server_push'], server_at_ms?, observed_at_ms } ],
  dropped_items: [ { id, item_id, count, distance, position, source } ],
  inventory: [ …与 inventorySummary() 同形状… ],
  recent_block_changes: [ { x,y,z, name, previous_name, change, source, at_ms, age_ms } ],
  server_push: { tick, last_push_at_ms, age_ms, pushes,
                 block_changes_received, entity_updates_received }
}
```

开关关闭时，`status()` 里**不会出现** `rich_observation` 键（测试已断言），`/observation` 返回 `409 rich_observation_disabled`——这样 Mod 侧能区分「没开」与「路径错了」，而关闭时的 JSON 与今天逐字节一致。

### 3.6 测试

| 文件 | 项数 | 覆盖 |
| --- | --- | --- |
| `test/observation-channel.test.js` | 17 | 开关解析、间隔夹取、快照结构、位图编解码往返、缓存 TTL 与命中、窗口内/外变化对缓存的影响、变化日志有界、恶意推送拒绝、实体合并与 TTL、despawn、无实体时不抛错、warmer 运行、status 计数、self 位置始终实时、命中缓存仍重算视线、返回值不可污染缓存 |
| `test/rich-observation-switch.test.js` | 3 | 真实子进程：关闭时 `/observation` 409 且 status 无新键；开启时接受 Mod 形状的推送并计数；坏 JSON 不会打挂进程 |

本轮结束时整仓 `npm test`：**361 项通过，0 失败**。其中 20 项来自本轮新增文件，其余为基线 320 项加上并行任务在同一时间段新增的用例（`test/policy-combat.test.js` 等）；本轮两个新文件的用例单独运行均为全绿。

Java：`bash gradlew --offline compileJava` → **BUILD SUCCESSFUL**（仅 1 条 deprecation 提示，为既有代码）。

---

## 4. 「替换 mineflayer 还差什么」清单

按「要摆脱 mineflayer」为目标，当前 (c) 只解决了**观察**，以下是仍然缺口的完整列表。每项标注：是否阻塞、以及 (c) 之后还剩多少。

### A. 协议层（自研客户端的硬门槛）

1. **状态机与握手**：handshaking → status/login → configuration → play 四态；`login_success`、`configuration_finish`、`game_login` 的时序，1.20.5+ 的 `known_packs` / `registry_data` 顺序。
2. **注册表同步**：1.21.1 的 `registry_data` 携带 dimension/biome/damage_type/enchantment 等；缺一项就解不出 chunk 或实体元数据索引。
3. **NeoForge 协商**：`neoforge:register` / `extensible_enum_data` / `feature_flags` 三段握手（现有代码已实现兼容层），自研客户端必须原样复刻，否则被踢。
4. **Chunk 解码**：1.21.1 的 paletted container（block states 支持 single/palette/bit-storage 三型）、biomes、heightmaps、block entities、光照。这是 `prismarine-chunk` 的主体工作量。
5. **实体元数据**：metadata index → key 的映射依赖注册表，mod 实体无映射时只能丢弃。
6. **VarInt / 长度前缀 / 压缩阈值**（`set_compression`）的边界处理。

### B. 世界模型（mineflayer 现在的隐藏价值）

7. **区块生命周期**：`chunk_batch_start/finished`、`unload_chunk`、维度切换时的清空语义。
8. **位置同步与校正**：`synchronize_player_position`（服务端拉回）、`entity_teleport` 的 delta 编码、`vehicle_move`。
9. **方块更新语义**：`block_update` 与 `section_blocks_update`（1.21 的批量段更新）合并后的最终状态。
10. **碰撞与物理**：`installAuthoritativeWorldCollision` 目前依赖 `prismarine-world` 的 collision shapes；自研要实现 AABB 收集与步高/流体判定。

### C. 动作层（最容易被低估）

11. **挖掘序列**：`player_action` 的 `status` 0/1/2 + `sequence` + `acknowledge_player_digging` 的因果；不同工具/附魔的破坏速度与「预测性挖掘」的取消逻辑。
12. **放置序列**：`block_place` 的 `hand`/`location`/`direction`/`cursor`/`insideBlock`/`sequence`；`sequence` 错了服务端会静默拒绝。
13. **物品交互**：`use_item`、`interact`（entity）、`player_command`（开容器/骑马），以及 `container_click` 的 `stateId` 校验。
14. **背包**：`window_items` 的 `stateId` 与 `set_slot` 的增量合并；这正是当前 NeoForge 降级丢数据的地方。
15. **聊天/命令**：1.19+ 的签名链、`chat_command` 与 `chat_message` 的区别（现有 `authority-channel.js` 依赖 `chat_command` 的节流语义）。

### D. 可运维性

16. **重连与节奏**：指数退避、spam 惩罚（`CommandBudget`）、`login_timeout`。
17. **诊断**：现有 `recent_protocol_frames` / `recent_protocol_packets` 的等价物——自研客户端出问题时没有这些就无从查起。
18. **版本迁移**：每次 MC 升级都要重跑 A–C。这是 (b) 路线最大的隐性成本。

### (c) 之后还剩什么

| 缺口 | 状态 |
| --- | --- |
| 掉落物 ID/数量/位置 | **已解决**（服务端推送） |
| 方块变化延迟（挖完看不到） | **已解决**（200 ms 推送 + 缓存失效） |
| 连续地形（显示阻塞/走太短的数据根因） | **已缓解**（16³ 位图 + 100 ms 快照） |
| 实体血量/敌对权威判定 | **已解决**（服务端 `LivingEntity#getHealth`、`instanceof Enemy`） |
| tick 级对齐 | **已解决**（推送带 `getTickCount()`） |
| 自身精确速度 | **已解决**（`entity.velocity`） |
| 反作弊/服务端视角的「真实」位置 | 未做（需服务端把 Agent 的 `ServerPlayer` 位置回推） |
| 超过 16 格的地形 | 未做（位图只有 16³；需分块或按路径窗口滑动） |
| 完全摆脱 mineflayer | **未做**，也不建议在近期做——A–D 共 18 项，按现有代码密度估算 8k–15k 行 |

---

## 5. 后续（不在本轮范围）

1. 把 16³ 位图改成「以 Agent 为中心、沿路径滑动的 32³ 窗口」，覆盖长距离寻路。
2. 让 Mod 推送补上 `ServerPlayer` 的真实位置与 `onGround`，用于校验客户端预测。
3. 若未来确定走 (b)，把 `observation-channel.js` 的 `snapshot()` 输入抽象成 `ObservationSource` 接口，mineflayer 与自研客户端各实现一份，上层不动。
4. 用 `tools/live_view.py` 消费 `rich_observation.voxel`，把体素位图直接画成可视化图层。
