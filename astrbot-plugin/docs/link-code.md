# MineAstr 配对码（Link Code）设计与威胁模型

本文是「把插件端 → MC 服务器的配置流程简化成配对码」这条工作线的规格说明。
实现分布在两处：

| 位置 | 文件 | 职责 |
| --- | --- | --- |
| 插件（Python） | `views/link/link_codec.py` | 格式、加解密、迁移、公网探测。唯一事实来源 |
| 插件（Python） | `views/link/link_page.py` | 本地 HTTP 配对页，零第三方依赖 |
| 插件（前端） | `views/link/index.html`、`app.js`、`style.css` | 生成/导入界面 |
| Java 模组 | `src/main/java/com/mineastr/MineAstrLinkCode.java` | 逐字节兼容的解析器/编码器 |
| Java 模组 | `src/main/java/com/mineastr/MineAstrLinkCommand.java` | 落盘、旧配置迁移、应用配置 |
| Java 模组 | `src/main/java/com/mineastr/MineAstrCommands.java` | `/mineastr link <code> [口令]` |

两端互换性由固定测试向量保证：`views/link/vectors.json`（由 Python 生成）被
Java 测试 `MineAstrLinkCodeTest.encodesByteIdenticalToPythonVectors` 读取，
同样的 salt/iv 必须产生同一个字符串。

## 1. 码格式

```
mineastr://link/ <base64url(无填充)>

blob = MAGIC(2)  FMT(1)  MODE(1)  FLAGS(1)  SALT(16)  IV(12)  KC(1)  CT+tag(16)
       "ML"      =1     1|2      0x01      随机      随机    校验字节 AES-256-GCM
```

* **MAGIC**：`ML`，让「粘贴了别的东西」在解码前就以「格式错」被拦下。
* **FMT**：容器版本，目前恒为 `1`。它与载荷里的 `v` 是两个层次：容器负责
  「怎么解密」，载荷负责「配置结构是什么版本」。这样未来换算法不必改动配置语义。
* **MODE**：`1` = 口令模式，`2` = 速配模式。
* **FLAGS**：目前只有 bit0 表示 zlib。
* **KC**：HMAC-SHA256(key, `"mineastr-link-keycheck-v1"`) 的首字节。用来把
  「口令错了」和「密文被改过」区分成两类人话错误。
* **CT**：AES-256-GCM 密文，AAD 是除 KC 以外的整个头部，因此 salt/iv/模式
  被改动同样会导致认证失败。

载荷是 **zlib 压缩的 UTF-8 JSON**，字段顺序固定，便于生成稳定向量：

| 字段 | 版本 | 约束 |
| --- | --- | --- |
| `v` | 1/2 | 结构版本 |
| `sid` | 1/2 | 服务器标识，`[A-Za-z0-9_.-]{1,64}` |
| `name` | 1/2 | 显示名，≤64 字符，可为空 |
| `host` | 1/2 | 主机名/IP，≤253，不含空格、`/`、`:` |
| `port` | 1/2 | 1–65535 |
| `path` | 2 | WebSocket 路径，必须以 `/` 开头，默认 `/ws` |
| `proto` | 2 | 插件-模组协议版本，1–255 |
| `digest` | 2 | `sha256:` + token 的 SHA-256 前 16 位十六进制，可为 null |
| `ts` | 2 | 生成时间（Unix 秒） |

典型码长 190–290 字符。`mineastr:link:` 作为宽松前缀兼容，多余空白会被忽略。

## 2. 密钥来源与加密

两种模式，出发点不同：

1. **口令模式（MODE=1，推荐）**
   `key = PBKDF2-HMAC-SHA256(口令, "mineastr-link-kdf-v1\0" + SALT, 120000, 32B)`。
   口令由人通过聊天/口头等另一条信道传递，码本身不含任何可推导密钥的材料。
2. **速配模式（MODE=2，零配置）**
   `key = SHA-256("mineastr-link-quick-v1\0" + SALT)`。SALT 就在码里，
   所以**它不提供机密性**，只提供：格式自检、压缩、篡改检测、以及
   「不是随便一段文本就能被当成配置导入」的结构约束。

为什么保留速配模式：这个功能的第一诉求是「少一步配置」。多数用户会把码
直接发在同一个聊天窗口里，口令和码走同一信道并不会提升实际安全性；
需要抗截图外传时再开口令模式即可，两者格式不同、互不干扰，解析器按
MODE 自动选择。

### 威胁模型

| 场景 | 速配模式 | 口令模式 |
| --- | --- | --- |
| 码被截图/转发给同事 | 对方能解出 host/port/path/显示名/token 摘要 | 对方拿不到任何配置字段 |
| 码被发到公开群 | 同上；**不能**得到 token 原文 | 同左，但需额外保护口令本身 |
| 攻击者改一个字节 | GCM 认证失败，拒绝并提示「校验失败」 | 同左 |
| 攻击者伪造一个全新码 | 可以（密钥是公开派生的），但只能指向攻击者自己的服务器 | 不可以 |
| 攻击者用旧码重放 | 可以；码没有一次性/过期语义 | 同左 |
| token 原文泄露 | 不会进入码、日志或页面响应 | 同左 |

明确**不**解决的问题：码没有签名身份、没有过期时间、没有防重放，也
不证明 host 真的属于声称的服务器。它压缩的是「配置搬运」这一步，不是
服务器身份认证。跨不可信网络分发时请用口令模式，并另行核对 host。

## 3. 版本化

* 容器版本 `FMT`：解码前的结构。
* 载荷版本 `v`：配置语义。

向下兼容规则（两端一致）：

* v2 解析器读 v1 码：`path` 补 `/ws`，`proto` 补 `1`，`digest` 补 null，
  `ts` 补 0，并在返回里标注 `upgraded_from=1` / `payload_version=1`。
* v1 解析器读 v2 码：先检查 `v > maxVersion`，抛 `VERSION_UNSUPPORTED`，
  错误文案是「码版本 v2 高于本解析器支持的 v1」，不会尝试按 v1 字段解析。
* 未知版本（如 v3）：`VERSION_UNSUPPORTED`。
* 未知字段：`PAYLOAD_INVALID`，避免未来字段被静默丢弃。

v1 样例码（固定 salt/iv，见 `vectors.json` 的 `v1_quick`）：

```
mineastr://link/TUwBAgEAAQIDBAUGBwgJCgsMDQ4PcHFyc3R1dnd4eXp74RSI8Dc-ig2o6KdcbS-m42law9sPGNnSE4GPvWYoeGi5axhqsrIBGrX1xT42e65nLMQ9MY2WqbNo6Ubz-9JJweOryatECKCTemv2sr1SP8RFZ4B0Gmj9g9SkAf3K4JoNHRlTil4
```

它编码的载荷是 `{"v":1,"sid":"legacy","name":"旧版服务器","host":"192.168.1.10","port":8765}`。
`tests/test_link_code.py::VersionTest::test_v1_code_reads_as_v2` 与
`MineAstrLinkCodeTest.readsV1CodeAsV2` 分别证明两端都能读入。

## 4. 校验

* GCM 认证标签（128 bit）负责密文完整性。
* AAD 覆盖 MAGIC/FMT/MODE/FLAGS/SALT/IV，头部被改也会失败。
* KC 单字节先把「口令错」分流成 `key_mismatch`，避免把用户的手误报成「码坏了」。
* 长度上限：码 4096 字符，解压后载荷 4096 字节，JSON 嵌套深度 ≤8，
  防止解压炸弹与病态输入。

错误分类（Python `LinkCodeError.kind` / Java `Kind`，两端字符串一致）：

| kind | 含义 | 人话提示 |
| --- | --- | --- |
| `format` | 前缀/编码/头部结构不对 | 请确认复制完整，且以 mineastr://link/ 开头 |
| `version_unsupported` | 版本高于本端支持 | 这个码来自更新版本的 MineAstr |
| `checksum` | 认证标签不匹配 | 内容被截断或篡改，请重新生成 |
| `key_mismatch` | 口令错 | 请向生成者确认口令 |
| `passphrase_required` | 码需要口令但没提供 | 请在口令一栏填入 |
| `payload_invalid` | 字段缺失/越界/未知字段 | 字段缺失或超出允许范围 |
| `crypto_unavailable` | 缺 cryptography / JCE | 环境缺少加密库 |

## 5. Java 命令

```
/mineastr link <配对码> [口令]
/mineastr link                 # 打印用法
```

需要权限等级 2。成功后返回类似：

```
已导入配对码：服务器=生存一服；服务器标识=survival-1，端口=8765，协议=v2；原始版本=v2；
已更新 websocketUrl=ws://mc.example.com:8765/ws；注意：配对码的认证摘要与本机 token 不一致，请把生成端 token 手动填到本机配置
```

退出码（`MineAstrLinkCommand`）：

| 退出码 | 含义 |
| --- | --- |
| 1 | 成功 |
| 0 | 格式错 |
| 2 | 落盘/迁移失败 |
| 3 | 版本不支持 |
| 4 | 校验失败 |
| 5 | 口令不匹配 |
| 6 | 载荷不合法 |
| 7 | 缺少口令 |

落盘位置 `config/mineastr/link/endpoint.json`，写法是临时文件 + `ATOMIC_MOVE`。
若发现旧版手填配置（`{"version":1,"url":"ws://host:port/path","token":...}`），
先写 `endpoint.json.v1.bak` 备份，再原子替换；任何一步失败都回滚原字节并
以退出码 2 报告。

## 6. 插件页

两种运行方式：

1. 独立进程（浏览器可直接打开，无需 AstrBot）：

   ```
   python -m views.link.link_page --port 8940
   # 打开 http://127.0.0.1:8940/
   ```

   可用 `--open` 自动拉起浏览器，`--store <path>` 指定端点文件，
   `--probe-ip <ip>` 用假探测结果做演示（不访问网络）。
2. AstrBot 视图：`/astrbot_plugin_mineastr/link/`，同一套 HTML/JS，
   接口挂在 `/astrbot_plugin_mineastr/link/api/{state,generate,import}`。

   **内嵌注册约定（已按 AstrBot 4.30.1 源码核对）**：

   * 页面发现：`astrbot/dashboard/services/plugin_page_service.py` 的
     `PLUGIN_PAGE_ROOT_DIR_NAMES = ("views", "pages")` 会在插件根下找
     `views/<name>/index.html`。本插件的 `views/link/index.html` 符合，
     无需在 `metadata.yaml` 里另外声明 `views:`（声明只影响标题/描述/i18n）。
   * 视图内容地址：`/api/v1/plugins/<plugin>/views/link/_t/<token>/`，相对资源
     由同目录路径自然继承 token。
   * 接口代理：视图里的 `bridge.apiGet("link/api/state")` 由
     `plugin_page_bridge.js` 拼成
     `/api/v1/plugins/extensions/<plugin>/link/api/state`，再交给
     `_match_registered_web_api` 对 `register_web_api` 注册的完整路由做
     **`re.fullmatch`**。
   * 因此注册路径必须是完整前缀 `/astrbot_plugin_mineastr/link/...`、
     结尾不带斜杠、不含 `<>` 占位符。本插件的四条路由满足该约定：

     | 路由 | 方法 |
     | --- | --- |
     | `/astrbot_plugin_mineastr/link` | GET |
     | `/astrbot_plugin_mineastr/link/api/state` | GET |
     | `/astrbot_plugin_mineastr/link/api/generate` | POST |
     | `/astrbot_plugin_mineastr/link/api/import` | POST |

   * 前端必须区分两种运行方式：有 `window.AstrBotPluginView`（内嵌）时走
     bridge，没有（独立进程）时才 `fetch('/api/...')`。此前的写法用
     `location.pathname.startsWith('/astrbot_plugin_mineastr/link')` 判断，
     而内嵌视图的实际路径是 `/api/v1/plugins/.../views/link/...`，导致内嵌时
     请求打到错误的同源地址并 404；现已改为按 bridge 是否存在分流。

   静态检查结论：**通过**（路由字符串、结尾斜杠、视图入口、扩展匹配算法
   四项均有 `tests/test_link_code.py::EmbeddedRouteTest` 断言）。真机待验
   部分见第 9 节。

页面功能：

* 生成码：填 sid/显示名/host/端口/路径/协议/token/口令。token 只以摘要
  进入码，页面在响应里只回显摘要。
* 导入码：粘贴 + 可选口令，服务端解密后写入 `data/plugin_data/astrbot_plugin_mineastr/link/endpoint.json`，
  并在页面上显示摘要、指纹、是否从 v1 升级、备份文件名。
* 公网可达性提示：生成时调用 `detect_public_ip`，依次尝试
  `api.ipify.org` / `ifconfig.me` / `icanhazip.com`，2 秒超时。失败、超时、
  返回私网地址都归为「未检测到公网 IP，局域网外可能无法连接。」并额外说明
  监听地址本身是不是内网/通配。
* 截图证据：`docs/assets/link-page-initial.png`（无配置初始态）、
  `docs/assets/link-page-generated.png`（生成码成功态，含码长 256 字符、
  服务器标识 survival-1、端口 8765、协议 v2）、
  `docs/assets/link-page-warning.png`（强制公网探测失败后的提示态）。
  均在 8940 端口用 headless Chrome 实际渲染后截图。

## 7. 兼容性迁移

旧格式只有 `version/serverId/serverName/url/token`。迁移会：

1. 校验 JSON、字段集合、`url` 形如 `ws(s)://host:port/path`、token 是字符串；
2. 把 `url` 拆成 `host/port/path`，`token` 换成 `tokenDigest`，
   并写 `tokenStored:false`——**明文 token 不落到新文件**；
3. 写 `.v1.bak`，再原子替换。

失败（非 JSON、未知字段、url 形式不对、字段类型错、写入失败）时保证原文件
字节不变、不留半成品备份，错误写进页面 `migration_error` 或命令退出码 2。
Python 与 Java 各有一组成功/失败测试。

## 8. 测试

* Python：`python -m unittest discover -s tests -q` —— 本轮 254 个测试通过，
  其中 `tests/test_link_code.py` 31 个（原有 26 个 + 本轮新增 5 个静态路由
  断言）覆盖往返、5+ 位置篡改、v1/v2 互读、公网提示（含假探测）、迁移成功
  与回滚、页面服务层，以及 `EmbeddedRouteTest`（注册前缀、结尾斜杠、视图
  入口、`re.fullmatch` 匹配正反例）。
* Java：`bash gradlew --offline compileJava` 成功；
  `bash gradlew --offline test --tests 'com.mineastr.MineAstrLinkCodeTest'`
  15 个测试通过，包含与 Python 向量的逐字节一致性。
* 浏览器证据：`docs/assets/link-page-initial.png`（无配置初始态）、
  `docs/assets/link-page-generated.png`（生成成功态）、
  `docs/assets/link-page-warning.png`（公网探测失败提示态），均为 headless
  Chrome 在 `http://127.0.0.1:8940/` 实际渲染。

## 9. 已知限制

* 速配模式不提供机密性（见威胁模型），页面文案已写明。
* 码没有过期与一次性语义，重放不可检测。
* 公网 IP 探测依赖第三方服务；全部失败时只是提示，不阻止生成码。
* AstrBot 视图路由已按 4.30.1 源码静态核对（路由字符串、结尾斜杠、视图
  入口、`re.fullmatch` 扩展匹配），并有 5 个静态断言；但本机没有 AstrBot
  运行时，**真机内嵌加载、登录态（`request.username`）与 bridge 代理仍是
  待验项**。独立进程模式已实测可用。
* Java 侧没有启动 Minecraft 客户端，仅做编译与纯逻辑单测。

## 10. 速配模式是否默认强制口令：已按选项 A 落地并加了页面警示

- **当前行为**：默认速配（MODE=2），不加密内容，只做 zlib 压缩与
  AES-GCM 完整性/篡改检测；口令模式（MODE=1)是可选项。
- **风险**：码被截图或转发外传时，对方能解出 host、端口、显示名与 token
  摘要，但拿不到 token 原文，也无法用它伪造一个通过认证标签的新码。
- **选项 A（保持现状，本轮采用）**：零配置，多数用户在同一聊天窗口里传码，
  口令与码同行不会真正提升安全性；需要抗外传时再手动开口令。
- **选项 B（默认强制口令）**：跨不可信信道分发时更安全，但每次配对都要
  先约定并另行传递口令，配置步骤变多，与「少一步配置」的初衷冲突。
- **本轮实现**：保留 A 作为默认，并把建议里「页面警示」那半句做掉。
  `LinkPageService.generate` 现在返回 `unencrypted` 与 `unencrypted_warning`：
  未设口令时，前者为 `true`，后者是一句明确的「此码未加密内容……请勿公开
  分享」；设了口令时前者为 `false`、后者为 `null`。页面把这句话放在生成
  结果里、可达性提示**之上**，用加粗红框（`.warn.unencrypted`）渲染，并带
  `role="alert"`。带 token 摘要时的文案会点明「token 摘要」也会被读出。
- **测试**：`tests/test_link_code.py` 的
  `test_quick_mode_with_a_digest_warns_that_the_code_is_unencrypted`、
  `test_quick_mode_without_a_token_still_warns_but_not_about_the_digest`、
  `test_passphrase_mode_reports_no_unencrypted_warning`、
  `test_the_page_renders_the_warning_element` 四条断言把「有/无口令」与
  「页面真的有这个元素」都固定下来。
- **状态**：仍可由用户改选 B（强制口令）；选 B 只需把 `generate` 在无口令时
  返回 400，页面文案不需要再改。

## 11. `main.py` 合并冲突预检（与 astrbot-plugin 线）

配对码改动落在 `main.py` 的三个位置，共 21 行，范围完全落在插件类内：

| 位置 | 行号 | 内容 |
| --- | --- | --- |
| `__init__` 尾部 | 108 | `self._register_link_web()` |
| 方法区 | 191–250 | `_register_link_web` + `_link_service_or_none` + `_link_page_{state,generate,import}` |
| — | — | 无其它挂钩（`terminate` 未改） |

与 `astrbot-plugin` 线（`MINEASTR_VERSION` 升级、`_config_keys` 追加 10 项）
做真实三方合并测试的结果：

* **`main.py` 自动合并成功，无冲突**：两线修改的是不同 hunk，git 的 diff3
  能直接合入；合并后 `main.py` 通过 `py_compile`，且两边新增块都完整保留。
* **真正的冲突在 `companion.py`**：生存线在 `_run_action` 里插入了
  `if self.action_reserved(server_id): return`，插件线在同一 `return` 前插入了
  `_authorize_action` 确认逻辑，两段夹着同一个 `return`，git 无法自动判定顺序。
  合并后需手工写成「先授权确认、再让出被保留的动作」：

  ```python
  confirmed_irreversible = self._authorize_action(session, task_type)
  if confirmed_irreversible is None:
      session["next_plan_at"] = self.clock() + self.random_uniform(20, 60)
      self._save()
      return
  if self.action_reserved(server_id):
      return
  ```

  按此顺序解冲突后，合并树的 `python -m unittest discover -s tests -q`
  256 个测试全部通过（含两线测试）。

  本轮已把该顺序手工落进本工作树的 `companion.py`：`_authorize_action` 在
  `action_reserved` 之前，两个分支各有自己的 `return`；同时补齐了插件线依赖的
  `WORLD_CHANGE_ACTIONS` / `RESOURCE_ACTIONS` / `IRREVERSIBLE_ACTIONS` 常量、
  session 里的预算字段，以及 `submit_agent_task` 的 `confirmed_irreversible`
  实参。`tests/test_companion.py` 新增 4 条测试钉住这个顺序（授权先扣额度，
  保留动作后判；12 秒重复间隔；小时额度用尽；只读动作不要求确认）。
  解冲突后本工作树 352 个插件测试全部通过。

* **合并顺序建议**：先合 `astrbot-plugin`（版本号与配置键改动面小、纯增量），
  再合本线；这样冲突只会出现在 `companion.py` 一处，`main.py` 无需手工处理。
* 注意：`main.py` 里生存线的五个方法（`_register_survival_web`、
  `_survival_panel`、`_survival_control`、`_generate_survival_plan` 及
  `terminate` 收尾）与配对码的四个方法在方法区相邻但互不嵌套；本轮已修复
  一处 `_survival_control` 被误嵌进 `_link_page_import` 的缩进错误（原会导致
  `register_web_api` 拿到 `None` 并在启动时报错）。
