<p align="center">
  <img src="astrbot-plugin/logo.png" width="88" alt="MineAstr">
</p>

# MineAstr

**在 Minecraft 里直接问 AstrBot，谁在线、装了哪些模组、这件物品怎么合成。** MineAstr 把游戏聊天接入 AstrBot，让机器人能查询当前服务器的数据，再把回答发回游戏。

[安装指南](#快速开始) · [常见问题](#常见问题) · [AI 玩家](#让机器人进入世界) · [更新说明](https://github.com/Hgit-1/MineAstr/releases) · [反馈问题](https://github.com/Hgit-1/MineAstr/issues)

## 下载 v0.12.1

搭建服务需要下面两个文件。**如果你只是加入已接入 MineAstr 的服务器，直接进服聊天即可。** 想让机器人看你的游戏画面时，才需要在自己的客户端安装模组。

| 下载 | 安装位置 | 版本要求 |
| --- | --- | --- |
| [Minecraft 模组 · JAR](https://github.com/Hgit-1/MineAstr/releases/download/v0.12.1/mineastr-0.12.1.jar) | 独立服务端或单人游戏实例的 `mods/` 目录 | Minecraft 1.21.1，NeoForge 21.1.219 |
| [AstrBot 插件 · ZIP](https://github.com/Hgit-1/mineastr-plugin/releases/download/v0.12.1/astrbot_plugin_mineastr-v0.12.1.zip) | 在 AstrBot 管理面板中上传安装 | AstrBot 4.16 及以上的 4.x 版本 |

聊天和查询功能无需安装 Node.js，也无需自己编译。首次使用前，请先确认 AstrBot 已配置可用的聊天模型。

## 快速开始

### 同机快速配对（本分支构建）

安装同一份源码构建的插件 ZIP 和模组 JAR，启用插件，确认 Minecraft 消息平台已开始监听。上方旧版下载可能缺少此入口。

1. 在 AstrBot 插件页打开 MineAstr 的 **link 配对码** 视图。确认监听在本机环回地址，勾选「本机快速配置」，生成并复制配对码。只在可信同机环境使用，持码的本机程序可在 120 秒内领取一次平台凭据。
2. 在游戏中打开 **模组列表 → MineAstr → 配置 → 本地服务端 → Link 配对**。粘贴配对码，点击「导入并验证」，成功后保存，进入世界。
3. 发送 `@AstrBot 你好`。插件页可刷新连接状态。改过机器人名时请用实际名称。

没有插件视图时，在插件目录运行 `python -m views.link.link_page`，打开 [本机配对页](http://127.0.0.1:8940/)。独立页只保存端点记录，仍需单独填写 Token。Docker、跨机器和独立服务器请用下面的手动配置。公网请通过 TLS 反向代理手动配置 `wss://`，配对码不携带 TLS 设置。详见[配对说明](astrbot-plugin/docs/link-code.md)。

### 1. 在 AstrBot 设置连接密钥

1. 上传上面的插件 ZIP，启用 **MineAstr Minecraft 群聊桥接**。
2. 打开 **消息平台 → Minecraft 群聊桥接**。默认会自动创建 `minecraft` 平台，已有实例时直接打开它。
3. 新平台会自动生成密钥。复制平台的 `token` 留用。如果仍为 `change-me`，请换成随机密钥，保存并重启平台。
4. 在 AstrBot 日志里找到 `MineAstr WebSocket 正在监听`，再配置游戏端。

> [!TIP]
> 平台创建后，在「消息平台」里改地址和 Token。插件齿轮页里的连接参数只用于首次创建。

### 2. 选择你的游戏方式

以下步骤假设 AstrBot 和 Minecraft 在同一台电脑上直接运行。如果用了 Docker 或两台电脑，请先看[网络设置](#网络设置)。

**单人世界**

1. 把 JAR 放进当前游戏实例的 `mods/` 目录，启动游戏。
2. 在主菜单打开 **模组列表 → MineAstr → 配置 → 本地服务端**，打开「启用本地桥接」。
3. 在「连接 Token」粘贴刚才的密钥，地址保留 `ws://127.0.0.1:8765/ws`。点击「保存并返回」，进入世界后才会连接。

**独立服务器**

1. 把 JAR 放进服务端的 `mods/`，启动一次服务器，等配置文件生成后正常停服。
2. 打开 `config/mineastr-common.toml`，找到以下两项，替换引号里的密钥。保留文件中的其他设置。
3. 保存文件，重新启动服务器。

```toml
websocketUrl = "ws://127.0.0.1:8765/ws"
token = "替换为第 1 步设置的密钥"
```

### 3. 在游戏里发第一条消息

打开聊天栏，发送下面这条消息。

```text
@AstrBot 你好，能收到我的消息吗？
```

看到以 `[AstrBot]` 开头的回复，就说明消息已成功往返。管理员也可以输入 `/mineastr status` 查看连接状态，显示「已连接」说明两端已连通。

如果模型支持工具调用，并且当前人格启用了 MineAstr 工具，还可以试试下面这些问题。

| 在聊天栏输入 | 机器人可以查询 |
| --- | --- |
| `@AstrBot 现在谁在线？` | 当前在线玩家 |
| `@AstrBot 这个服的铁镐怎么合成？` | 服务器实际加载的配方 |
| `@AstrBot 我背包里还有多少煤炭？` | 服务器允许查询的背包信息 |

> [!IMPORTANT]
> 游戏聊天会发给 AstrBot，回复会广播给同一群聊下的服务器。请勿在聊天中发送 Token 或密码。截图默认逐次询问。服主请先阅读[玩家数据说明](minecraft-mod/README.md#隐私安全与合规服务器提供者必读)，玩家可用 `/mineastr privacy` 查看本服告知。

## 网络设置

**连接由 Minecraft 发起，AstrBot 负责监听。** 默认端口 `8765` 在 AstrBot 一侧。

| 部署方式 | AstrBot 消息平台 | Minecraft 的 WebSocket 地址 |
| --- | --- | --- |
| 同机直接运行 | 保持 `127.0.0.1` | `ws://127.0.0.1:8765/ws` |
| 两台电脑在同一局域网 | 监听 AstrBot 电脑的局域网地址，例如 `192.168.1.20` | `ws://192.168.1.20:8765/ws`，换成你的实际地址 |
| AstrBot 在 Docker，游戏在同一宿主机 | 容器内监听 `0.0.0.0`，发布端口 `127.0.0.1:8765:8765` | `ws://127.0.0.1:8765/ws` |

局域网部署时，仅允许 Minecraft 所在机器访问监听端口。请勿把明文 `ws://` 服务直接暴露到公网。

## 常见问题

| 遇到的情况 | 先检查这里 |
| --- | --- |
| 单人世界显示「未启动」 | 打开「本地服务端」里的「启用本地桥接」，保存后重新进入世界。 |
| 一直显示「未连接」 | 检查 AstrBot 监听日志，再对照[网络设置](#网络设置)核对地址、端口和 `/ws` 路径。 |
| 日志出现 `401` | 重新从「消息平台」复制 Token 到游戏端，确认没有多余空格，两端保存并重启。 |
| 已连接，机器人没回话 | 用 `@AstrBot` 开头并留一个空格。检查 AstrBot 的聊天模型、唤醒词和群聊权限。 |
| 能聊天，但查不到配方 | 确认模型支持工具调用、当前人格已启用 `mineastr_get_recipes`。管理员可用 `/mineastr knowledge status` 查看扫描进度。 |
| 没权限运行状态命令 | 状态和重连命令需要权限等级 2。普通玩家可以直接发送聊天消息。 |

仍有问题？查看[模组排查指南](minecraft-mod/README.md#故障排查)或[插件排查指南](astrbot-plugin/README.md#故障排查)。提交问题时请附上两端版本、部署方式和相关日志，先遮住密钥及玩家隐私信息。

## 让机器人进入世界

在未开放局域网的单人世界中，打开 **模组列表 → MineAstr → 配置 → 单人 Agent**。先备份存档，再选择允许陪玩或实验性自动生存。授权按存档保存，可随时在原处撤销。桥接开关和 Token 仍属于客户端连接设置。状态显示就绪后，试试 `@AstrBot 蹲下打招呼`。

[外部客户端与任务控制](minecraft-mod/docs/agent-controls.md)说明如何连接经服主许可的 Java 1.21.1 测试服，以及谁能改变执行中的目标。

想让机器人跟随玩家、收集掉落物或照料农田，可以另外启用 **AI 玩家**。该功能默认关闭。服务端需准备独立的机器人身份和 Node.js 22 或更高版本。请先在备份存档里按[AI 玩家设置](minecraft-mod/README.md#服务端托管-ai-玩家-agent)配置。

[单人自动生存](astrbot-plugin/README.md#单人自动生存)仍处于实验阶段。可以在支持插件视图的 AstrBot 中打开「生存任务图」，查看当前目标、已完成动作和卡住的原因。

## 更多文档

- [模组手册](minecraft-mod/README.md) · [游戏命令](minecraft-mod/README.md#命令) · [截图设置](minecraft-mod/README.md#客户端截图配置)
- [插件手册](astrbot-plugin/README.md) · [工具清单](astrbot-plugin/README.md#机器人可调用工具) · [模组与配方知识同步](astrbot-plugin/README.md#mod-知识同步)

<details>
<summary>开发者入口 · 源码、构建与测试</summary>

主分支包含 [AstrBot 插件](astrbot-plugin/) 和 [NeoForge 模组](minecraft-mod/)。插件目录本身可安装。下列命令均从仓库根目录开始。

```bash
# AstrBot 插件
(cd astrbot-plugin && python -m unittest discover -s tests)

# NeoForge 模组，使用 JDK 21
(cd minecraft-mod && ./gradlew build)

# Mineflayer 运行时，使用 Node.js 22+
(cd minecraft-mod/src/agent && npm ci && npm test)
```

Windows 下可在 `minecraft-mod` 目录运行 `.\gradlew.bat build`。构建产物位于 `minecraft-mod/build/libs/`。

[服务端实体实验](minecraft-mod/docs/decisions/0001-server-entity-spike.md)默认关闭。持续集成配置位于 [GitHub Actions 工作流](.github/workflows/)。

</details>

## AI 制作声明

项目使用 OpenAI Codex 等生成式 AI 辅助设计、编码、界面、文档和测试。维护者负责审阅与验证。参见 [贡献者](AUTHORS.md) 和 [AGPL-3.0-or-later 许可证](LICENSE)。
