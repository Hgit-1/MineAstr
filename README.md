# MineAstr

[![AI Assisted](https://img.shields.io/badge/AI-OpenAI%20Codex%20Assisted-10A37F?style=for-the-badge&logo=openai&logoColor=white)](#ai-制作声明)

> [!IMPORTANT]
> **AI 制作声明：MineAstr 采用生成式 AI 参与架构设计、编码、UI、文档与测试。** AI 生成或修改的内容由项目维护者审阅、验证并承担最终维护责任。

MineAstr 由两个工程组成，统一放在 `main` 分支的两个子目录中（由原 `astrbot-plugin`、`minecraft-mod` 分支以 subtree 方式合并，保留完整提交历史）。

## 目录结构

| 目录 | 内容 | 来源分支 |
| --- | --- | --- |
| [`astrbot-plugin/`](astrbot-plugin/) | AstrBot 插件端，目录本身就是可安装的 AstrBot 插件 | `astrbot-plugin`（已含 `fix/issue-2-rag-chunking`，PR #3） |
| [`minecraft-mod/`](minecraft-mod/) | Minecraft NeoForge Mod 端（Gradle/NeoForge 工程 + `src/agent` Node Mineflayer 运行时） | `minecraft-mod` + `feat/issue-4-server-entity-spike` |
| `.github/workflows/` | 插件测试与 ZIP、服务端实体实验测试与 ZIP | 由两个分支迁入 |

`feat/issue-4-server-entity-spike` 是 Phase 0 服务端实体实验，配置 `enableServerEntitySpike=false` 默认关闭，不改变现有 Mineflayer 后端与 AstrBot 协议，详见 [ADR 0001](minecraft-mod/docs/decisions/0001-server-entity-spike.md)。

## 连接方式

MineAstr 使用 AstrBot 插件侧启动的专用 WebSocket 服务。Minecraft 服务端或单人集成服务器中的 MineAstr Mod 会主动连接 AstrBot：

```text
Minecraft MineAstr Mod -> ws://AstrBot机器:8765/ws -> AstrBot minecraft 平台适配器
```

因此跨机器部署时，需要开放 AstrBot 所在机器的 WebSocket 监听端口，而不是 Minecraft 服务器端口。

## 开发流程

```powershell
# AstrBot 插件：测试
cd astrbot-plugin
python -m unittest discover -s tests

# AstrBot 插件：安装时把 astrbot-plugin 目录复制或软链接到 AstrBot 插件目录，并命名为 astrbot_plugin_mineastr

# Minecraft Mod：构建（JDK 21）
cd minecraft-mod
.\gradlew.bat build

# Mineflayer Agent 运行时测试（Node.js 22+）
cd minecraft-mod/src/agent
npm ci
npm test
```

## 当前版本

| 组件 | 代码版本 | 最新 Release |
| --- | --- | --- |
| AstrBot 插件 | `v0.12.0`（`astrbot-plugin/metadata.yaml`） | [v0.12.0](https://github.com/Hgit-1/mineastr-plugin/releases/tag/v0.12.0) |
| Minecraft Mod | `0.12.0`（`minecraft-mod/gradle.properties`） | [v0.12.0](https://github.com/Hgit-1/MineAstr/releases/tag/v0.12.0) |

## AI 制作声明

本项目使用了 OpenAI Codex 等生成式 AI 能力，参与 Java/Python 代码、LLM tools、客户端 UI、安全审查、README 与构建测试流程。AI 输出仍需经过人工审阅和实际测试。

英文声明：*This project was created with assistance from generative AI, including OpenAI Codex. AI-assisted changes remain subject to human review, testing, and maintainer responsibility.*
