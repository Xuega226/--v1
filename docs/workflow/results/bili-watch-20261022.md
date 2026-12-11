# B站自主巡查（做进未名子本体）执行报告

- 状态：本地测试通过；真实环境已完成只读验证与 dry-run 预览，并按主人要求把 `BILI_WATCH_DRY_RUN` 改为 `false`、重启 QQBot 进入正式模式；**首次真实评论仍待观察**。
- 执行者与模型：DeepSeek Harness（deepseek-flash）
- 需求来源：主人直接指定“是 B 那种，而且是艾特我的 B站账号，不是 QQ”，并选择“做进未名子本体”“评论区 @ 我的 B站账号（公开）”。
- 执行前快照目录：
  - 初版：`.harness/runs/bili-watch-20261022/20261022T065821.093868Z/`
  - 字幕 WBI 修复前：`.harness/runs/bili-watch-20261022-wbi/20261022T072513.937625Z/`
- 测试日志目录：`.harness/runs/bili-watch-20261022/logs/`
- 日期：2026-10-22（北京时间）

## 本轮实际变更

- 新增 `bilibili_watch.py`：B站自主巡查模块。
  - `BiliWatchAPI`：读取 B站热门榜 / 排行榜候选；解析视频信息；用她自己的 B站账号
    在评论区发一级评论，并通过 `at_name_to_mid` 做 `@主人B站昵称` 的 UID 映射；
    对登录失效、CSRF、风控、验证码、评论区关闭等错误给出可读原因。
  - `BiliWatchManager`：候选过滤（时长/发布时间/播放量/已看过）→ 抓标题、简介、
    标签、热评、字幕节选 → 一次模型调用挑视频并写评论 → 发评论 → 去重、每日上限、
    运行时段、最小间隔、失败静默、状态落盘、JSONL 报告、后台线程。
  - `/bili watch status|on|off|run|dry|reset` 主人命令；默认关闭，必须显式开启。
  - 只使用项目已有的 `requests` 与现有 `bilibili_digest.BiliClient`，没有新增依赖。
- `bilibili_digest.py`：修复真实环境才暴露的字幕问题——2026 起未签名的
  `/x/player/v2` 可能返回**别的稿件**的 AI 字幕（实测内容对不上视频），改用观看页
  同款的 WBI 签名接口 `/x/player/wbi/v2`（自动从 nav 接口取 img/sub key、缓存 12h、
  失败刷新重试）；仍保留 `ai_subtitle` 地址的 aid+cid 归属校验作为兜底。
  这个修复同时让原有“B站链接自动总结”也能正确读到 AI 字幕。
- `config.py`：新增 `BILI_WATCH_*` 配置项（默认关闭，凭据为空）。
- `qq_bot.py`：创建 `BiliWatchManager`；群聊/私聊入口转发 `/bili watch` 命令；
  启动时启动后台线程、打印巡查状态；退出时停止线程。
- 新增 `tests/test_bilibili_watch.py`：31 项离线测试，全部不联网、不调用真实模型。
- `tests/test_bilibili_digest.py`：新增 5 项 WBI 字幕测试（签名、WBI 优先、无密钥回退、
  失败刷新重试），原有测试保持通过。
- `.env.example`、`README.md`、`QQBot指令集合.md`：补充配置说明、首次设置步骤与安全提示。
- 本地 `.env` 已由主人在对话中提供的小号 Cookie 和主人B站账号完成配置；Cookie 未写入本报告。

已有的工作树改动均保留，未恢复、清理或覆盖；`.env` 等私有路径没有作为快照输入。

## 行为与安全边界

- **默认关闭**：`BILI_WATCH_ENABLED=false`；即使开启，缺少她的小号 Cookie 或主人
  B站账号（数字 UID + 昵称）时也不会执行。
- `BILI_WATCH_DRY_RUN=true` 时只挑视频、写报告，不发评论；`/bili watch dry` 可预览。
- 每天评论条数是硬上限（`BILI_WATCH_DAILY_MAX`），手动 `/bili watch run` 也不能超过；
  同一视频只评论一次；有运行时段与两轮最小间隔。
- 评论内容要求模型只依据字幕/资料说话，不编造画面、不 @ 陌生人、不写隐私；
  发送后检查返回的 `content.members` 是否真的包含主人 UID，未确认时在日志中提示。
- 没有字幕的视频直接跳过，不使用标题/简介硬编视频内容。
- B站没有第三方 bot 开放写接口，自动评论存在风控/限流/封号风险；文档要求使用
  她自己的小号、低频、内容克制，Cookie 只放在本机 `.env`。

## 验证证据

所有单元测试均在独立 shell 中把 `TEMP`、`TMP` 指向 `.test_tmp`；测试本身不联网、
不发送真实 QQ/微信消息、未启动或重启 QQBot / NapCat / TTS 等服务。

| 命令 | 退出码 | 结果 | 原始日志 |
| --- | --- | --- | --- |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_bilibili_watch.py" -v` | 0 | Ran 31，OK | `.harness/runs/bili-watch-20261022/logs/test_bilibili_watch.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_bilibili_digest.py" -v` | 0 | Ran 46，OK（含 5 项 WBI 字幕测试） | `.harness/runs/bili-watch-20261022/logs/test_bilibili_digest.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_qq_vision_routing.py" -v` | 0 | Ran 9，OK | `.harness/runs/bili-watch-20261022/logs/test_qq_vision_routing.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_qq_voice_delivery.py" -v` | 0 | Ran 26，OK | `.harness/runs/bili-watch-20261022/logs/test_qq_voice_delivery.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_attention_risk.py" -v` | 0 | Ran 9，OK | `.harness/runs/bili-watch-20261022/logs/test_attention_risk.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_tool_permissions.py" -v` | 0 | Ran 41，OK（1 项跳过） | `.harness/runs/bili-watch-20261022/logs/test_tool_permissions.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_trpg_permissions.py" -v` | 0 | Ran 21，OK | `.harness/runs/bili-watch-20261022/logs/test_trpg_permissions.log` |
| `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_search_policy.py" -v` | 0 | Ran 14，OK | `.harness/runs/bili-watch-20261022/logs/test_search_policy.log` |
| `.venv\Scripts\python.exe -m py_compile bilibili_watch.py bilibili_digest.py qq_bot.py config.py` | 0 | 语法编译通过 | 命令行输出已记录 |
| `.venv\Scripts\python.exe -c "import qq_bot, bilibili_watch, config"` | 0 | 模块导入通过 | 命令行输出已记录 |

测试覆盖包括：Cookie/时段/评论清洗/JSON 解析；候选过滤；评论 @ 映射与 csrf/oid 参数；
风险码映射；同视频去重；无字幕跳过；抓取失败不中断；模型失败不发评论；发送失败计数；
每日硬上限；运行时段；状态恢复；群聊 `/bili watch` 命令真的转发到巡查管理器；
WBI 签名与字幕接口优先/回退/重试。

## 真实环境只读验证与 dry-run（2026-10-22 15:1x–15:3x）

使用主人在对话中提供的小号 Cookie 和主人 B站账号完成以下**只读/预览**操作，未发任何评论：

1. `nav` 接口验证小号登录有效；账号昵称与小号一致。
2. 通过公开 `card` 接口确认主人 B站账号昵称与 UID 有效（已写入 `.env`）。
3. 第一次 dry-run：5 个候选全部因“字幕归属校验失败”被跳过，日志显示
   `字幕地址不属于当前视频，已跳过`。
4. 诊断确认：未签名的 `/x/player/v2` 返回的 AI 字幕内容属于别的视频（实测把美食/电影
   字幕塞给了 iPhone 评测视频）；WBI 签名的 `/x/player/wbi/v2` 返回的字幕内容与视频
   标题一致，且地址含 aid+cid。
5. 修复后第二次 dry-run：成功从热门榜候选里挑出 `BV1xrnz6gEVD`（iPhone Duo 折叠评测），
   生成了带 `@主人B站昵称` 前缀的预览评论，内容引用了字幕里的折叠次数、温度、打字姿势等
   具体信息；`posted=0`，报告写入临时目录，未污染正式状态与 `qq_sessions`。

## 尚未完成 / 真实环境验收项

1. **真实评论尚未观察**：评论区 POST、B站审核/风控、`@` 是否真实弹通知，需要在
   `/bili watch run` 或 18:00 后的自动巡查触发后到 B站 确认。
2. **QQBot 已于 2026-10-22 15:33（北京时间）按主人要求重启**：旧 PID 34152 → 新 PID 6160，
   watchdog 自动拉起，NapCat / 登录态未动；启动面板显示
   `B站自主巡查: 启用；来源 热门榜；今日 0/1 条；账号 已配置`。`.env` 的
   `BILI_WATCH_DRY_RUN` 已改为 `false`。
3. **关键词搜索 / 关注 UP 主更新**两种来源尚未实现；当前只有热门榜（popular）和
   排行榜（ranking）。
4. Cookie 曾在对话中出现，建议主人在方便时到 B站「退出所有设备」后重新登录小号，
   把新 Cookie 自己填回 `.env`（无需再发到聊天）。

## 主人下一步

1. 在 QQ 私聊或群里发 `/bili watch status`，确认显示「模式：正式」和
   `@对象：XueGA_226（1215353451）`。
2. 发 `/bili watch run` 手动触发第一轮（**现在会真实发一条公开评论**，并占用今天
   1/1 的名额）；然后到 B站 视频评论区确认评论可见、`@` 通知正常。
3. 如果失败：看 `/bili watch status` 的“最近错误”、`qqbot.out.log` 里的
   `[BiliWatch]` 行、以及 `qq_sessions/bili_watch_report.jsonl`；验证码/风控时先降低
   频率、手动发一条评论预热小号，再重试。
4. 18:00–23:00 之间她也会按配置自动巡查；每天最多 1 条评论，同一视频只评论一次。
