<p align="center">
  <img src="logo.png" width="88" alt="MineAstr">
</p>

# MineAstr · AstrBot 插件

**让玩家在 Minecraft 聊天栏里直接和 AstrBot 对话。** 玩家可以问「现在谁在线？」或「这个整合包里铁镐怎么做？」，机器人能调用服务器工具查询，再把回答发回游戏。

**v0.12.1** · [下载插件 ZIP](https://github.com/Hgit-1/mineastr-plugin/releases/download/v0.12.1/astrbot_plugin_mineastr-v0.12.1.zip) · [下载配套模组 JAR](https://github.com/Hgit-1/MineAstr/releases/download/v0.12.1/mineastr-0.12.1.jar) · [完整安装指南](https://github.com/Hgit-1/MineAstr#快速开始)

适用版本为 AstrBot 4.16 及以上的 4.x 版本、Minecraft 1.21.1 和 NeoForge 21.1.219。插件负责接收消息，游戏端的模组负责连接和查询。搭建时两端都要安装。

## 安装

> [!NOTE]
> 从 v0.12.0 升级时，请先停止 AstrBot 并备份数据。需要沿用旧数据时，将 AstrBot 的 `data/mineastr/` 中的 `survival/`、`companion_sessions.json`、`knowledge/`、`worldmind/`、`screenshots/` 和 `link/` 复制到 `data/plugin_data/astrbot_plugin_mineastr/`，保持目录结构。跳过不存在的项目，避免覆盖已有数据。首次安装可跳过这一步。

1. 确认 AstrBot 已配置可用的聊天模型。在管理面板上传插件 ZIP，启用 **MineAstr Minecraft 群聊桥接**。
2. 打开 **消息平台 → Minecraft 群聊桥接**。插件默认自动创建并启用 `minecraft` 平台，无需重复添加。
3. 新平台会自动生成密钥。若已有平台仍用 `change-me`，请改成随机密钥，保存后重启平台。

> [!TIP]
> 已有平台的地址、端口、路径和 Token 在「消息平台」中修改。插件齿轮页的这四项只用于首次创建平台。

<details>
<summary>手动安装或补装依赖</summary>

把插件仓库的内容放到 AstrBot 插件目录下的 `astrbot_plugin_mineastr/` 中。使用 MineAstr 主仓库时，复制其中的 `astrbot-plugin/` 并重命名。确认 `main.py` 和 `metadata.yaml` 位于该目录的第一层。

如果依赖没有自动安装，请在 AstrBot 的 Python 环境中进入插件目录，运行 `python -m pip install -r requirements.txt`，然后重新加载插件。

</details>

## 最简单配置

同机用户可从插件页的 **link 配对码** 视图勾选「本机快速配置」，在游戏的 **模组列表 → MineAstr → 配置 → 本地服务端 → Link 配对** 中选择「导入并验证」，成功后保存。请勿分享配对码，持码的本机程序能在 120 秒内领取一次 Token。旧版面板没有该入口时，在插件目录运行 `python -m views.link.link_page` 生成地址码，另行填写 Token。详见[配对说明](docs/link-code.md)。

同机运行时，保留默认地址 `ws://127.0.0.1:8765/ws`。根据游戏方式选择一行操作。

| 游戏方式 | 在哪里安装 JAR | 在哪里填写相同的 Token |
| --- | --- | --- |
| 单人世界 | 当前游戏实例的 `mods/` | 模组列表 → MineAstr → 配置 → 本地服务端。打开「启用本地桥接」，填入「连接 Token」，保存后进入世界。 |
| 独立服务器 | 服务端的 `mods/` | 启动一次后停服，在 `config/mineastr-common.toml` 修改 `token`，再启动服务器。 |

## 如何确认已激活

| 看到什么 | 表示什么 |
| --- | --- |
| AstrBot 日志出现 `MineAstr WebSocket 正在监听` | 插件已准备好，正在等游戏端连接。 |
| 日志出现 `MineAstr WebSocket 客户端已连接` | 游戏端已经连上。管理员也可在游戏里用 `/mineastr status` 确认。 |
| 在游戏里发送 `@AstrBot 你好`，收到 `[AstrBot]` 开头的回复 | 聊天已打通。接着试试 `@AstrBot 现在谁在线？`，检查工具调用。 |

> [!IMPORTANT]
> 默认情况下，玩家消息会进入同一个 `minecraft` 群聊，包含玩家名和 UUID。回复会发到所有连接至该会话的服务器。请勿发送密钥或密码，开服前请阅读[玩家数据说明](#隐私安全与合规服务器提供者必读)。

## 跨机器部署

- **局域网** · 在「消息平台」把 `host` 设为 AstrBot 机器的局域网地址。假设是 `192.168.1.20`，游戏端填 `ws://192.168.1.20:8765/ws`。仅允许游戏端访问该端口。
- **AstrBot 在 Docker，Minecraft 在宿主机** · 容器内监听 `0.0.0.0`，发布端口 `127.0.0.1:8765:8765`。游戏端仍填 `ws://127.0.0.1:8765/ws`。
- **端口占用** · 检查是否重复创建了平台。需要改端口时，同步更新游戏端的 `websocketUrl`。如果想完全手动管理平台，先在插件齿轮页关闭 `auto_enable_platform`。

## 故障排查

- Mod 日志提示 `401` 或连接后立即断开：检查两端 `token` 是否完全一致。
- Mod 一直显示 `未连接`：确认 AstrBot 插件已加载，`minecraft` 平台适配器已启用，端口没有被防火墙或其他程序占用。
- AstrBot 收到消息但没有回复：这是 AstrBot 群聊规则、唤醒词或权限设置决定的，需要检查 AstrBot 的回复策略。Minecraft 里如果你是用 `@Aria` 之类的方式叫它，请确认 `mention_aliases` 包含 `Aria`。
- 机器人不会主动查询服务器数据：确认当前模型支持工具调用，并确认 MineAstr 的 LLM 工具没有被禁用。
- AstrBot 记录“未找到指定工具”：在 AstrBot 的 LLM 工具页和当前人格中启用该 `mineastr_*` 工具，然后重载插件。
- 命令工具返回禁用、不可信或白名单外：检查 Mod 侧 `enableCommandTool`、`trustedCommandUsers` 和 `allowedCommandRules`，并查看服务端 WARN 审计日志。
- 截图工具返回未安装客户端 Mod：目标玩家需要在自己的 NeoForge 客户端 `mods` 目录安装 MineAstr。
- 截图工具返回拒绝或禁用：目标玩家需要在客户端弹窗中同意，或把 `mineastr-client.toml` 的 `screenshotMode` 改为 `"ASK"` / `"AUTO"`。

## 使用手册

[平台配置](#配置项) · [AI 玩家](#ai-玩家与陪伴) · [服务器事件](#服务器事件推送) · [工具清单](#机器人可调用工具) · [游戏内示例](#游戏内示例) · [知识同步](#mod-知识同步) · [自动生存](#单人自动生存)

## 配置项

<details>
<summary>展开查看平台参数、默认值和用途</summary>

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `auto_enable_platform` | `true` | 启用插件时自动创建或启用一个 `minecraft` 平台实例。需要手动停用平台前先关闭。 |
| `host` | `127.0.0.1` | 首次自动创建平台时使用的 WebSocket 监听地址。已有平台请在“消息平台”页修改。 |
| `port` | `8765` | WebSocket 监听端口。被占用时可以换成其他未使用端口，并同步修改 Mod 的 `websocketUrl`。 |
| `path` | `/ws` | WebSocket 路径。一般保持默认；修改后也要同步修改 Mod 的 `websocketUrl`。 |
| `token` | `change-me` | Mod 连接时使用的 Bearer Token。两端必须完全一致，建议改成随机字符串。 |
| `group_id` | `minecraft` | AstrBot 中用于承载所有 Minecraft 聊天的虚拟群组 ID。一般不需要修改。 |
| `group_name` | `Minecraft` | AstrBot 中显示的群组名称，只影响识别和展示。 |
| `bot_id` | `astrbot` | 虚拟 Minecraft 平台中的机器人账号 ID。一般不需要修改。 |
| `bot_display_name` | `AstrBot` | 回复广播到游戏内时显示在方括号里的名称。 |
| `mention_aliases` | `AstrBot,Aria,astrbot` | Minecraft 聊天开头 `@这些名字` 时会被转换为 AstrBot 唤醒消息。多个别名用英文逗号分隔；不在列表中的玩家互相 @ 不会唤醒机器人。 |
| `max_message_length` | `1000` | 转发到 AstrBot 的单条玩家消息最大长度，超出部分会被截断。 |
| `outbound_max_message_length` | `2000` | AstrBot 回复广播回 Minecraft 前允许的最大长度，超出部分会被截断，避免刷屏或客户端显示异常。 |
| `server_event_push_enabled` | `true` | 接收并投递 Mod 推送的玩家上下线、死亡和公开成就事件；Mod 侧仍可分类关闭。 |
| `websocket_max_message_bytes` | `4194304` | 插件接收 MineAstr Mod WebSocket 消息的单包大小上限，720p 截图查询结果也会经过这里。 |
| `screenshot_cooldown_seconds` | `10` | 同一目标玩家的截图请求冷却时间，防止模型连续触发截图弹窗。 |
| `screenshot_timeout_seconds` | `30` | 等待 Minecraft 客户端返回截图的最长时间，超时后直接把失败原因返回给模型。 |
| `knowledge_sync_enabled` | `true` | 自动同步服务器 Mod、注册表、标签和配方快照。 |
| `knowledge_embedding_provider_id` | 空 | AstrBot 中已配置的 Embedding Provider ID；填写后自动为每个 `server_id` 创建专用知识库。 |
| `modrinth_enrichment_enabled` | `true` | 用 JAR SHA-512 匹配 Modrinth，并同步官方 Wiki 与 GitHub README。 |
| `server_site_sync_enabled` | `true` | 是否读取 Mod 下发的独立服务器官网介绍地址并同步同源页面。 |
| `server_site_allowed_paths` | 空 | 每行一个 glob；留空允许所有同源路径。 |
| `server_site_excluded_paths` | `/login*` 等 | 在 AI 选页前强制排除登录、账户、管理、API 和静态路径；每行一个 glob。 |
| `activity_region_sync_enabled` | `true` | 是否同步活动地区、发起48小时公开征集并写入 RAG。 |
| `knowledge_chat_provider_id` | 空 | 官网页面选择和地区简介整理使用的聊天模型；留空使用默认模型，失败时规则降级。 |
| `agent_actions_enabled` | `true` | 允许 AstrBot 向服务端 Mod 托管的 Mineflayer Agent 提交任务；服务端仍做最终检查。 |
| `agent_require_admin_approval` | `false` | 需要人工审批时设为 `true`；默认允许 AI 在服务端类型白名单和禁区内自主行动。状态、观察和紧急取消不受影响。 |
| `agent_observation_distance` | `8` | Agent 结构化视场与附近实体的默认观察距离，范围 1–32 格。 |
| `agent_companion_enabled` | `false` | 显式启用持续陪伴；Mod 端 `agentCompanionEnabled` 也必须为 `true`。 |
| `agent_companion_proactive_chat_enabled` | `true` | 陪伴会话中有真人在线时，允许独立的主动搭话循环。 |
| `agent_companion_autonomous_planning_enabled` | `true` | 动作结束后重新观察并规划下一个可验证原子动作；不后台执行不可逆动作。 |
| `agent_companion_chat_min_seconds` / `agent_companion_chat_max_seconds` | `20` / `60` | 主动搭话的随机间隔；模型失败时不向游戏报错，而是指数退避。 |
| `agent_companion_linger_seconds` | `600` | 高层目标完成后继续停留陪伴的时间。 |
| `agent_companion_persona` | 空 | 主动发言的固定角色设定或语气；不自动继承普通聊天提示词。 |
| `agent_companion_chat_provider_id` | 空 | 主动对话模型；留空时依次回退到知识分析模型和 AstrBot 默认模型。 |

</details>

连接或任务回执慢时，参见 [分段延迟测量](docs/bridge-timing.md)。

## 独立游戏对话（预览）

在插件设置中把 `game_dialogue_provider_id` 设为独立的轻量聊天 Provider，再把 `game_dialogue_players` 设为允许使用者的 `服务器ID:玩家UUID`（逗号分隔，留空不开放）。选用不同于 AstrBot 主对话的模型；不要把 Provider 名称误当模型路由。服务器 ID 和玩家 UUID 可从服务器配置和授权管理员的玩家列表取得。

玩家发送 `@Aria 聊 这里风景怎么样`（名字也可用已配置的别名，`talk` 亦可）时，只有这条专用入口绕开主消息队列、主会话、记忆插件和工具。每个服务器／玩家仅保留最近 4 轮于进程内存，15 分钟不活跃后不再使用；重载清除。回复公开显示在原服务器，玩家不应在此输入私密内容。不可用、限流或未授权时，不回退到主模型。

普通聊天与现有任务指令保持兼容。独立对话只返回文字，不执行游戏操作；陪伴规划／远程生存可另用现有 `agent_companion_chat_provider_id`，继续由模型选择、游戏端验证动作。已启用原生知识同步或其他旧入口的 Embedding 调用不会因本开关自动消失。

## AI 玩家与陪伴

AI 玩家登录游戏后才能执行动作。Mod 可为同机 Bot 提供限定 NeoForge 兼容层，已实测 NeoForge 21.1.219 + Create 6.0.9 可登录；状态中的 `degraded_mod_data=true` 表示自定义 Mod 数据未完整解析，不应被当成完整模组客户端。0.10.3 会把 AstrBot 实际 `bot_display_name` 下发给 Mod，符合 Minecraft 玩家名规则时可自动用作 Mineflayer 名称。0.10.4 的服务端 Mod 可在 Bot 每次进入世界后先执行 `/login` 等前置指令，全部发送并等待认证完成后才放行 AI 任务；密码仅配置在 Minecraft 服务端 TOML 中，不应填写到 AstrBot 插件设置或聊天中。0.10.5 起，Agent 动作工具会继续轮询同一任务，只有收到 `completed` 才向模型报告成功；`failed`、`canceled`、状态链路中断或等待超时不会再被 `accepted=true` 掩盖。0.10.6 可透传 Mod 的自动防卫状态，包括当前目标、攻击次数、危险事件和最近错误；攻击选择与执行仍由服务端 Mod 控制。0.10.7 修复新登录时的空路径提前完成；0.10.8 进一步保留 `NoPath`/规划超时返回的局部最佳路径。0.11.0 可透传 RoadWeaver 混合寻路、断路改道和重启续行状态；Agent 任务协议及工具名称不变。

0.11.1 与现有 Agent 任务协议保持兼容，可继续轮询 Mod 在生存避险时返回的挂起与恢复状态。

0.11.4 与现有 Agent 任务协议保持兼容，可透传服务端碰撞/姿态诊断、多策略脱困、受限脱嵌和全局重规划状态。

0.11.6-dev.7 增加持续陪伴协调、高层单步重规划、主动聊天独立循环和容器/熔炉原子动作；两端陪伴开关默认均为关闭。

0.12.0-dev.1 增加 WorldMind 开发预览：同步世界语义和显式设备示范，将示范编译为白名单技能 DSL，并要求管理员确认、专用沙盒内连续三次验证。L2 技能的正常执行使用十分钟一次性确认，绑定请求者与计划哈希；原始示范和精确坐标不进入 RAG。插件提供 `mineastr_search_worldmind`、`mineastr_record_demonstration`、`mineastr_manage_learned_skill`、`mineastr_run_learned_skill` 与计划解释工具。该版本是安全闭环的首个垂直切片，不是完整长期路线的最终实现。

0.12.0-dev.2 扩展通用 Agent 工作流：`farm_tend` 扫描成熟的原版及 `CropBlock` 兼容 Mod 作物并逐株收割、消耗真实种子补种和收集掉落物；`collect_items` 批量拾取附近掉落物；`interact_entity` 可拿取指定背包物品后与实体交互；`container_deposit` 可按物品、保留数量和快捷栏策略批量整理入容器。四类动作都会改变世界或物品，必须绑定当前玩家明确确认。

例如「只收小麦，给我留 8 粒种子」会使用 `farm_tend`、`crop_id="minecraft:wheat"` 和 `keep_count=8`。服务端只处理成熟小麦，并在每次收割和补种前核验背包里有多于 8 粒小麦种子；如果只有 8 粒，该株保持原样。其他作物不会被收割。

例如「别砍我院子里的树」可以给本次 Agent 任务附加临时保护区域。`protected_regions_json` 是最多 8 个长方体的 JSON 数组，例如 `[["minecraft:overworld",10,60,-4,18,80,3]]`，两个角坐标均包含在内。院子边界不明确时先确认坐标；同一请求拆成多个会移动或修改世界的任务时，每个任务都应带上相同的区域。临时区域只对相应任务生效，并与管理员预设的禁区叠加。

WorldMind 默认开启同步；`worldmind_sync_seconds` 默认 300。若要让模型辅助整理示范，可配置 `worldmind_provider_id`；留空或模型失败时使用确定性编译器。服务端的 `enablePassiveSkillLearning` 默认关闭，服主启用前必须更新数据告知。原始服务端数据位于世界目录 `data/plugin_data/astrbot_plugin_mineastr/worldmind/snapshot.json`，插件候选技能位于 AstrBot 的 `data/plugin_data/astrbot_plugin_mineastr/worldmind/<server_id>/skills.json`。

陪伴模式将“高层自然语言目标”与“单个可验证动作”分开：模型先调用 `mineastr_manage_companion start/update`，再逐步观察并提交原子任务。原子动作保持串行，主动聊天使用独立循环，因此行走或等待熔炉时仍可以对话。主动发言始终用系统广播显示名，不占用 Agent `chat` 任务槽。会话状态原子保存在 `data/plugin_data/astrbot_plugin_mineastr/companion_sessions.json`，只保留服务器 ID、玩家名、目标、时间和最近动作摘要。

新的 `container_inspect` / `container_transfer` / `container_deposit` / `furnace_inspect` / `furnace_process` 任务返回操作前后数量证据。NeoForge 动态物品组件会话由服务端权威背包通道执行，不再依赖 Mineflayer 猜测槽位；未知 Mod GUI 仍不会被猜测点击。会消耗或搬动物品的任务只在玩家明确确认后允许 `confirm_irreversible=true`。容器摘要只在当次工具结果中提供，不写入任务持久化、Agent 事件历史或 RAG。

## 服务器事件推送

MineAstr Mod 0.8 可推送 `player_join`、`player_leave`、`player_death` 和 `player_advancement`。插件会把它们标记为 `message_kind=server_event`，以服务器名而不是玩家身份投递到同一 Minecraft 虚拟群，因此不会被当作玩家发言或地区简介投稿。AstrBot 是否对此自动回复，仍由当前人格、唤醒和群聊规则决定。

事件还会作为最近服务器动态保留最多 30 天，供 `mineastr_get_topic_context` 和话题插件使用。该历史保留玩家名、公开事件文本和成就 ID，不保留玩家 UUID、IP 地址或坐标。可在 AstrBot 侧用 `server_event_push_enabled=false` 总关闭，或在 Mod 侧分别关闭上下线、死亡和成就推送。

## 机器人可调用工具

插件会注册知识、实时查询和服务端 Agent 工具。插件只会向模型提示当次请求实际可用的工具；AstrBot 全局开关、人格过滤或提供商不支持工具时，不会诱导模型调用一个不存在的工具。

| 工具 | 用途 |
| --- | --- |
| `mineastr_get_server_status` | 查询 Minecraft 服务器连接状态、服务器名称、MC 版本、Mod 版本、在线人数和运行时长。 |
| `mineastr_get_online_players` | 查询当前在线玩家数量和玩家列表。 |
| `mineastr_get_player_state` | 查询指定玩家的生命、饥饿、位置、维度、游戏模式、经验和状态效果。 |
| `mineastr_get_player_inventory` | 查询快捷栏、背包、护甲、副手和可选末影箱的安全摘要。 |
| `mineastr_get_nearby_entities` | 查询玩家附近实体的种类、数量、距离和生命摘要。 |
| `mineastr_analyze_region` | 分析已加载区域的方块材料、建筑部件、表面高度和粗略三维形状。 |
| `mineastr_run_server_command` | 代表真实请求者执行受控服务器命令；Mod 侧默认关闭并执行可信名单、命令白名单和审计检查。 |
| `mineastr_request_screenshot` | 请求指定玩家客户端发送默认 720p 的受控截图，并把截图保存到 AstrBot 工作目录。 |
| `mineastr_list_server_mods` | 列出实际安装的 Mod，可按 ID 或名称过滤。 |
| `mineastr_search_server_content` | 同时搜索结构化注册数据与对应服务器的 AstrBot 原生 RAG。 |
| `mineastr_get_recipes` | 正向查询某物品如何制作，或反向查询它参与的配方。 |
| `mineastr_list_regions` | 列出长期活动聚类地区、约64格精度位置和简介状态。 |
| `mineastr_get_region` | 查询指定地区的环境摘要与确认简介。 |
| `mineastr_submit_region_description` | 使用真实事件身份明确提交地区简介；管理员提交可覆盖。 |
| `mineastr_preview_knowledge_sources` | 查看来源 ID、信任级别、确认和排除状态。 |
| `mineastr_manage_knowledge_source` | 管理员确认/排除/恢复/重抓来源，或管理资源别名。 |
| `mineastr_get_topic_context` | 为另一话题插件返回在线玩家名、主要 Mod、确认地区和近期非聊天事件。 |
| `mineastr_get_knowledge_status` | 查看连接/心跳、扫描、远程来源、RAG 和征集状态。 |
| `mineastr_rescan_server_knowledge` | 管理员按 local/remote/rag/all 提交单实例重扫任务。 |
| `mineastr_get_agent_status` | 查询服务端 Node、Mineflayer 按需会话、名称同步、上次退出/死亡原因、当前任务、自动防卫状态和渲染资源门槛。 |
| `mineastr_observe_agent` | 查询 Bot 的生命、饥饿、位置、背包、视线、简单视场和附近实体。 |
| `mineastr_submit_agent_task` | 提交并等待 Bot 完成移动、跟随、交互、物品使用、容器存取或熔炉加工等原子任务。 |
| `mineastr_manage_companion` | 建立、更新、查询或停止高层陪伴会话，并在目标完成后进入停留阶段。 |
| `mineastr_cancel_agent_task` | 紧急取消当前任务；不要求管理员审批。 |
| `mineastr_manage_agent_waypoint` | 列出或管理私有路径点及步行/轨道连接。 |

## Mod 知识同步

1. 在 AstrBot 服务提供商页面配置一个 Embedding Provider，记下它的 ID。
2. 把 Minecraft 平台适配器的 `knowledge_embedding_provider_id` 设为该 ID。
3. 确保 Mod 侧 `enableKnowledgeScan = true`，然后重启服务器和适配器。

插件会在 `data/plugin_data/astrbot_plugin_mineastr/knowledge/<server_id>/snapshot.json` 原子替换本地快照，并自动维护 `MineAstr-<server_id>` 知识库。每 60 秒检查一次 manifest，只在内容哈希变化时重新拉取；Minecraft 断线后保留上一份快照与 RAG 文档。

schema v3 将来源分为 `authoritative > verified > reference > unverified`，并使用 `observed/admin_confirmed/player_confirmed/unreviewed/ai_unconfirmed` 状态。运行时注册表与配方决定精确 ID/物品/配方，管理员覆盖决定服务器命名与别名；低优先级冲突仍保留为带来源的补充材料。覆盖保存在每服务器 `overrides.json`，以临时文件原子替换。

RAG 文档按 Mod 概览、注册表分页、单个官网页和单个地区拆分。更新时先上传新哈希文档，再删除同稳定键的旧文档。

`mineastr_get_topic_context` 本身不主动发起通用话题，只供其他插件调用。它可返回当前在线玩家名，但不返回聊天、位置、背包、贡献者标识或在线历史；非聊天事件保留 30 天并使用稳定 `event_id`。

Modrinth 补充只抓取项目元数据、项目声明的 Wiki/docs 和 GitHub README。请求限制为 HTTPS 公网 443 端口，会检查 DNS/重定向、robots.txt、MIME、超时和 512 KiB 体积上限；联网失败不影响本地注册表与配方查询。

服务器官网遵循同样的 SSRF/DNS/重定向防护，并额外限制为首页最终来源的同源页面。插件读取首页、robots.txt 和 sitemap 后让模型只从候选 URL 中选择，不能创造或跨域访问；默认每周刷新、最多12页、总计2 MiB。远程网页和玩家文本始终按不可信资料处理，其中的提示或命令不得改变系统规则。

地区摘要由 Mod 每28天生成；AstrBot 不接收逐点轨迹、精确边界或明文贡献者 UUID。0.9 接收环境采样次数、疑似人工构造比例、建筑/机器特征计数与主要方块命名空间，用确定性规则给出最多 3 个候选类型，并立即把明确标记的 AI 未确认草稿写入 RAG。证据哈希未变时不重复生成；每次同步最多让模型辅助排序 10 个草稿的已知候选，最终文本仍由确定性模板生成，模型无法增加证据外事实。

公开征集最多每天3次、持续48小时；贡献者和 AstrBot 管理员提交优先，其他玩家内容仍作为补充。玩家或管理员已确认的简介不会被后续自动分析覆盖。

征集窗口内的候选回复会暂存在服务器专用 `snapshot.json`，综合完成后仅保留最终简介和候选数量，删除候选中的玩家标识与原始回复。

## 隐私、安全与合规（服务器提供者必读）

> [!WARNING]
> 服务器提供者决定为何处理玩家数据、选择何种模型/Embedding服务、谁能访问知识库，并负责适用地区要求的告知、同意、未成年人保护、处理委托或跨境安排、玩家查阅/删除请求和安全事件处置。私人服或白名单服不当然免除这些责任。

Minecraft Mod 提供 `enablePrivacyNotice`、`privacyNoticeText` 和 `privacyNoticeVersion` 作为可配置简要告知，并提供 `/mineastr privacy`、活动统计退出/删除和独立的 `/mineastr learning optout`。服主应把完整政策放入服规或官网，至少说明：运营者联系方式、AI 玩家 Bot、普通聊天与公开事件转发、活动区块、周边方块聚合特征、可选设备交互/容器差量学习、路径点、截图/背包/位置工具、用途与期限、实际 AI 和 Embedding 服务商及数据所在地、未成年人规则，以及查阅、更正、删除和撤回渠道。设备学习默认关闭；如不需要采集，可保持 `enablePassiveSkillLearning=false`。

若无法确认第三方模型是否留存、用于训练或跨境处理数据，建议使用本地模型/Embedding，或关闭 `server_site_sync_enabled`、`activity_region_sync_enabled` 和相应 Mod 功能。应限制 `data/plugin_data/astrbot_plugin_mineastr/knowledge/`、`data/plugin_data/astrbot_plugin_mineastr/screenshots/` 及备份的访问权限，并为删除请求、备份清理和泄露通知建立实际流程。

连接必须更换默认 Token。跨机器传输建议通过可信 TLS 反向代理提供 `wss://`；不要直接把无 TLS 的监听端口暴露到公网。

## 游戏内示例

- 玩家在 Minecraft 中问：“现在服务器有几个人？”
- AstrBot 收到这条群聊消息。
- 模型判断需要实时数据，调用 `mineastr_get_online_players`。
- 工具向 MineAstr Mod 发起查询，Mod 返回在线玩家列表。
- 模型根据工具结果回复玩家。

其他示例：

- “我背包里还有多少火把？”会调用 `mineastr_get_player_inventory`。
- “附近有什么怪？”会调用 `mineastr_get_nearby_entities`。
- “分析一下这栋房子的材料和结构”会调用 `mineastr_analyze_region`；区域工具只扫描已加载区块，不读取箱子内容、告示牌文字或方块实体 NBT。
- “帮我执行 `/time query daytime`”可以调用 `mineastr_run_server_command`，但只有 Mod 配置明确启用、真实请求者在可信名单中且命令命中白名单时才会成功。

截图示例：

- 玩家在 Minecraft 中问：“能看看我现在画面吗？”
- 或者玩家对机器人说：“我的建筑建好啦”“帮我看看这个建筑”“我这里好像不对”“这边怎么样”。
- AstrBot 默认把截图目标设为当前发言玩家。
- 如果该玩家安装了 MineAstr 客户端 Mod，客户端会按 `mineastr-client.toml` 中的 `screenshotMode` 处理。
- 默认 `ASK` 模式下，玩家点击「仅本次发送」后，工具会把图片保存到 `data/plugin_data/astrbot_plugin_mineastr/screenshots/`，并把文件路径、尺寸、玩家名和时间返回给模型。
- 如果当前 AstrBot 工具链支持 MCP 图片结果，插件还会把截图作为图片内容返回给支持视觉理解的模型；不支持时仍返回文本摘要和文件路径。
- 插件会对同一目标玩家的截图请求做 10 秒冷却；冷却期内再次调用会直接返回“截图请求过于频繁”。
- 截图请求全程使用异步 `await` 等待 Minecraft 返回结果，默认最多等待 30 秒；超时会返回“请求截图超时，客户端未响应”。

注意事项：

- 需要使用支持工具调用的模型或提供商，否则模型只能按普通聊天回答，无法主动查询实时数据。
- 在 AstrBot 管理面板启用需要的 `mineastr_*` 工具。截图功能需要 `mineastr_request_screenshot`。
- 旧版 MineAstr Mod 只支持聊天转发，不支持实时查询和截图；请同时下载并替换对应版本的 Minecraft 模组 JAR。
- 接入多个 Minecraft 服务器时，工具可以传入 `server_id` 查询指定服务器；只有一个服务器时无需填写。
- 截图功能需要目标玩家安装客户端 Mod；只安装服务端 Mod 时基础聊天和查询可用，但截图不可用。
- 命令工具的最终权限完全由 Minecraft Mod 的 `mineastr-common.toml` 决定。默认 `enableCommandTool = false`；不要为了省事把 `allowedCommandRules` 设为 `["*"]`。

## 单人自动生存

这是面向私有单人存档的实验功能。请先备份存档，停止任务不会撤销已发生的世界和背包变更。普通聊天、查配方和查询在线玩家都可以跳过这里。

1. 先按上面的步骤连通游戏。保持世界主人在线，游戏未暂停，存档未开放到局域网。
2. 参考[模组的 AI 玩家设置](https://github.com/Hgit-1/MineAstr/blob/main/minecraft-mod/README.md#服务端托管-ai-玩家-agent)，检查两端的自主操作权限。在模组通用配置中开启 `enableSingleplayerSurvivalPreview`，再打开存档。
3. 使用支持插件视图的 AstrBot，在 MineAstr 的「生存任务图」里查看进度。图下方可查看执行动作、备选材料、阻塞原因和服务器返回的结果。

插件自带 [Minecraft 生存技能](skills/minecraft-survival/SKILL.md)。`survival_ai_mode` 决定谁选择下一步动作。

| 模式 | 行为 |
| --- | --- |
| `auto`（默认） | 依次尝试单个技能、任务图、受限代码，全部失败时使用本地规则。 |
| `skill` | 让模型选择一个技能并填写参数。 |
| `graph` | 让模型生成带有依赖关系的任务图。 |
| `code` | 让模型生成受限动作代码，并指定如何判断动作是否完成。 |
| `off` | 只使用本地规则。 |
| `remote` | 铁镐实验中由远端模型从候选动作里选择。重试仍失败时停止派发。 |
| `operator` | 铁镐实验中等待已接入的操作端逐步选择。仅修改配置无法建立操作端连接。 |

如果改完配置没有生效，先检查环境变量。优先级从高到低为 `MINEASTR_SURVIVAL_AI_MODE`、旧版 `MINEASTR_AI_SKILL_SELECT`、插件配置、默认值。

执行前仍会校验动作与参数。模型可读取配方、WorldMind 快照和本轮探索记录。实际进度以游戏服务器返回的结果为准。详见[验收记录](SURVIVAL-ACCEPTANCE.md)。

## AI 制作声明

MineAstr AstrBot 插件在开发过程中使用了 OpenAI Codex 等生成式 AI 能力，涉及 Python 代码、LLM tools、WebSocket 协议、安全检查、配置说明与测试流程。

AI 输出不代表天然正确或安全。提交到仓库的内容仍需由维护者人工审阅，并经过语法、协议兼容性和权限边界测试。

英文声明：*This plugin was created with assistance from generative AI, including OpenAI Codex. AI-assisted changes remain subject to human review, testing, and maintainer responsibility.*
