# MineAstr 真人动作录制

真人录制默认关闭，仅支持未开放到局域网的 Minecraft 1.21.1 NeoForge 单人世界。它不依赖 AstrBot，不要求开启作弊，也不会把录制上传到网络。

## 使用方式

1. 安装含录制器的 MineAstr Mod，打开单人存档。
2. 输入 `/mineastrrecord start video` 同时录制玩家画面与事件；只录事件则使用 `/mineastrrecord start`。用 `/mineastrrecord status` 查看状态。
3. 游玩时可输入 `/mineastrrecord mark <标签>` 添加时间标记（1–120 字符）。完成后输入 `/mineastrrecord stop`。聊天窗口会显示输出目录和写盘丢失数。退出世界也会停止录制，但不会自动导出。
4. 安装 Python 3.11 或更新版本，以及 Rerun SDK：`python3 -m pip install 'rerun-sdk>=0.45,<0.46'`。然后输入 `/mineastrrecord export`，在后台把本次手动停止的录制导出为 `session.rrd`。Mod 使用 `PATH` 中的 `python3`（Windows 为 `python`）；如果离开游戏后修改了 `MINEASTR_RERUN_PYTHON`，重启游戏即可让 Mod 使用指定的 Python。
5. 用 `rerun /path/to/session.rrd` 查看时间轴。若导出失败，检查同目录下的 `rerun-export.log`；原始 JSONL 保留。

录制时游戏渲染亮度默认至少为原版「明亮」（`recordingGamma = 1.0`）。在保存的真实画面上，真人录像和自动回合还默认使用 `1.5` 的视频伽马提亮暗部。两项设置都不改变存档光照，也不会生成模拟画面。若要保留平时的像素亮度，真人录制在 `config/mineastr-client.toml` 设置 `recordingGamma = 0.0`、`recordingVideoGamma = 1.0`；自动回合用 `--video-gamma 1.0` 关闭视频提亮。已有客户端配置的显式值会被保留。

如需导出上次启动时留下的录制，或者在客户端外重试，可以从源码目录运行：

```bash
python3 tools/record_to_rerun.py --source mod /path/to/recording-directory --out session.rrd
```

## 在 Rerun 中回放

- 开启画面模式时，顶部 `Player video` 在同一时间轴上回放玩家画面。画面以带时间戳的 JPEG 帧嵌入 `.rrd`，查看时不需要原始帧或 MP4；原始帧仍保存在会话的 `player-video/` 目录。重新导出时传入 `--no-video` 可生成仅事件版。
- 左侧 3D 默认显示完整轨迹，圆点表示当前玩家位置。切换到 `3D - Last 10 seconds` 可只看当前时间之前 10 秒的采样点。
- 右侧显示速度和高度，下方列出挖掘、放置、合成、熔炼和手动标记。暂停播放后，单击事件左侧的时间戳，3D 位置和图表游标会跳到同一时刻。
- 灰色和棕色地面方块来自落地时的采样，不是完整地形。挖掘和放置时，受影响方块会用线框短暂高亮。旧录制可从原始 JSONL 补导，得到新布局。

可打开 `mineastr-rerun-lesson.rrd` 练习。它从真实游玩截取约 22 秒，按顺序保留挖石头、放工作台、合成石镐、取出熔炼铁锭。两处跳剪都在事件表中标明，时间戳是片段内的时间，不是原始录制时间。

## 数据内容

原始数据在游戏目录的 `mineastr/recordings/` 中。每段录制有独立子目录、编号 JSONL 分片和 `record-schema.json`。JSONL 包含会话 ID、顺序号、时间戳和游戏 tick，可以供本地训练工具消费。Rerun 用于检查轨迹和动作，不是训练格式，也不会自动开始训练。

录制包括游戏内移动、跳跃、潜行、疾跑、视角、快捷栏、攻击和使用动作。服务端记录玩家状态、背包变化、邻近实体、挖掘、放置、合成和熔炼事件。输入和可选画面只在窗口有焦点、没有打开界面、游戏未暂停且相机跟随玩家本人时采样；把相机切到 Bot 时不会把 Bot 画面录进玩家录像。画面取自 Minecraft 渲染缓冲区（包括游戏 HUD），最高 10 帧/秒、854×480；编码来不及时跳帧，按实际采样时间回放。画面达到 30 分钟或 512 MiB 时停止，事件继续录制。录制不采集麦克风、桌面、其他窗口或系统级键盘事件。画面可能包含游戏内可见文字，原始事件也可能包含玩家和存档标识，分享前应检查。

## 自动生存回合录制

`tools/demo_driver.py` 默认在隔离单人世界录制自动生存回合：原始 MP4 和计划日志继续保留，同时用与 `/mineastrrecord` 相同的 `record-schema.json` 和编号 JSONL 分片记录机器人的服务端状态、背包、附近实体及已经发生的挖掘、放置、合成和熔炼。机器人没有真人键鼠输入，不会为它生成这类记录，也不会把世界主人的动作混入机器人会话。

回合停止后，`round-NNN.rrd` 在同一 `replay_time` 时间轴上显示游戏实录、计划链、核验状态，以及录制器的完整/最近 10 秒轨迹、速度、高度和动作列表。需要重导时，从回合日志取 `capture_start_ms` 和 `MineAstrRecord 原始记录` 目录：

```bash
python3 tools/record_round_to_rerun.py round-NNN-original.mp4 round-NNN.log round-NNN.rrd \
  --telemetry /path/to/recording-directory --capture-start-ms <日志中的毫秒时间戳>
```

## 验证

`bash gradlew --offline test` 检查 Java 写盘与会话隔离。设置 `MINEASTR_TEST_RERUN=1` 后再运行该命令，可验证打包版导出器；需要 Rerun SDK 和 `rerun` 命令。`python3 -m unittest discover -s tools -p 'test_human_recording_export.py'` 检查分片合并与 Rerun 归档。

真人实机验收：打开单人存档后录制一次走路、转向、挖掘、放置和合成，停止后检查 JSONL，并用 Rerun 打开 `.rrd` 对照动作与轨迹。新开一段录制时，确认前一段文件没有被覆盖。
