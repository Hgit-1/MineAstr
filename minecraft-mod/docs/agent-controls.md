# AI 玩家与任务控制

## 执行中的任务

Mineflayer 托管后端根据消息平台和用户 ID 判断发起者。发起者和授权控制者可改变行走、等待或跟随目标。正在挖掘、放置或操作容器时，先等待当前动作结束。其他玩家的普通指令按顺序排队。延后转向只会在所属任务的安全节点打断该任务，不会抢占后续不相关任务。最多暂存 16 条，进程退出后清空。独占的生存任务仍从任务图控制。

插件配置 `agent_controllers` 接受以逗号分隔的 `平台:用户ID`，例如 `minecraft:玩家UUID`。`agent_steer_prefix` 默认是 `ST`。机器人名取自平台显示名。示例消息为 `@Aria ST 去洞口等我`。前缀本身不授予权限。管理员审批和修改世界前的确认仍然有效。已排队、等待安全中断点和已转向均为调度回执，最终结果看任务状态。

跟随不挖方块、不搭路。目标消失后等 5 秒，长时间无位移则最多重试 3 次。可在任务状态中查看提示，完成或不可达时查看 `follow_metrics`。

## 独立外部客户端

仅用于服主明确授权的 Java 1.21.1 服务器。需要 Node.js 22+、专用正版账号、服务器白名单许可和单独配置的 AstrBot 平台。请确保平台内操作人员有权限查看游戏信息。无需给目标服安装 MineAstr。

在 `minecraft-mod/src/agent` 下运行 `npm ci` 和 `node patch-pathfinder.js`。在仓库外保存以下 JSON，替换服务器地址、账号、平台地址和唯一的服务器标识。取得服主许可后再设置 `ownerApproved` 为 `true`。

```json
{
  "ownerApproved": false,
  "allowedServers": ["mc.example.org:25565"],
  "host": "mc.example.org",
  "port": 25565,
  "account": "bot@example.org",
  "auth": "microsoft",
  "serverId": "approved-java",
  "bridge": "ws://127.0.0.1:8765/ws"
}
```

通过环境变量 `MINEASTR_AGENT_TOKEN` 传入平台密钥，运行 `node external-client.js /path/to/config.json`。首次登录按 Microsoft 提示操作。远程桥接要求 wss。仅本机 127.0.0.1 测试服可选择 offline。按 Ctrl+C 正常退出。被拒绝、协议错误或断线后停止，不自动重试。

从其他已授权的 AstrBot 会话按服务器标识调用观察、玩家列表、状态、聊天、移动或跟随。动作只接受管理员授权。移动限同维度 64 格内。仅管理员可在 AstrBot 紧急取消外部客户端动作。若同时连接多个服务器，提交和取消都须指定唯一的服务器 ID。客户端不转发外服玩家聊天，不执行斜杠命令。客户端完成回执不提供服务端验收、配方同步、自动生存或整合包兼容保证。

在 `src/agent` 安装依赖并运行 `node patch-pathfinder.js` 后，执行
`node --test test/external-client.test.js test/task-routing-follow.test.js`。
测试启动无 MineAstr 的本机 Java 1.21.1 协议测试服，使用真实客户端和寻路器，
由服务端记录移动、开门、跨台阶和挖掘请求。路线包含平地、绕树、木门加台阶、目标暂时消失。
每条路线输出丢失次数、恢复次数、恢复耗时（毫秒）和无位移重规划次数。
另验证身份、白名单与版本拒绝时断开连接，错误信息不转发原始踢出文本。
协议测试不覆盖 Microsoft 在线认证、第三方反作弊或完整原版服务器物理。
