# 运行状态持久化（runtime-state）

`/tmp` 在本机是 tmpfs，已两次在重启后把夜间运行记录整体清空。运行状态现在写在
**工作区文件**里，不提交 git（`auto-survival-plugin/.gitignore` 已加入 `runtime-state/`）。

| 文件 | 内容 | 写入方 |
|---|---|---|
| `progress.log` | 每轮 JSON 记录：round、run_id、world_id、时长、各里程碑 tick、阻塞原因、运行时 hash、视频 | `tools/progress_journal.py` |
| `nightly.md` | 由 `progress.log` 重新生成的滚动小结 | `tools/progress_journal.py --refresh` |
| `flow-state.json` | 最新计划图快照（8938 的 `/state`） | `tools/demo_driver.py` |
| `survival-runs.json` | 插件调度器检查点 | `task_runner.SurvivalRunner` |
| `logs/round-NNN.log` | 每轮驱动日志，含 `GRAPH` 行 | `tools/demo_driver.py` |
| `rounds/round-NNN-route.jsonl` | 每轮导航轨迹副本 | `tools/demo_driver.py` |
| `rounds/round-NNN-flow.json` | 从该轮真实 `GRAPH` 行重建的节点快照 | `tools/round_flow_snapshot.py` |
| `recordings/` | 本轮原始录像与叠加版 | `tools/demo_driver.py` / `render_plan_overlay.py` |
| `build-report.md` | 实机建造结果 | `tools/build_loop.py` |

路径由 `tools/runtime_paths.py` 统一解析，可用 `MINEASTR_RUNTIME_DIR`、`DEMO_OUTPUT`、
`DEMO_GRAPH_SNAPSHOT`、`DEMO_TRACE` 覆盖。

## 三个常驻服务

`systemd --user` 单元，`WantedBy=default.target`，重启后自动拉起：

- `mineastr-live_view-8931.service` → `tools/live_view.py`（`/`、`/frame` 返回 JPEG）
- `mineastr-task_graph_server-8938.service` → `tools/task_graph_server.py`（`/`、`/state`）
- `mineastr-publish_server-8939.service` → `tools/publish_server.py`（`run/publish` + `runtime-state/recordings`，只读）

`tools/preview_keepalive.py` 是同样三者的独立守护进程，可在没有 systemd 时使用。
