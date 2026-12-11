# QQ 分享视频总结改用字幕（B站链接自动总结）执行报告

- 状态：已完成并重启生效；真实 QQ 群分享消息待主人发一条验证
- 执行者与模型：DeepSeek Harness（deepseek-flash）
- 需求来源：主人问“把 QQ 的 B站分享视频读取也改成字幕总结是否可行”。
- 执行前快照：`.harness/runs/bili-digest-subtitle-20261023/20261023T071112.575233Z/`
- 测试日志：`.harness/runs/bili-digest-subtitle-20261023/logs/`
- 日期：2026-10-23（北京时间）

## 诊断结论

1. 现有 `BILI_SESSDATA`（.env 里主人旧账号的会话）**服务端已失效**：
   `nav` 接口返回 `code=-101, isLogin=False`，所以播放器接口按游客处理，**不返回 AI 字幕**。
   启动面板里的“字幕 可用”此前只检查 Cookie 是否存在，不代表登录态有效。
2. 未签名的 `/x/player/v2` 在 2026 还会返回**别的稿件**的字幕；2026-10-22 已改为
   WBI 签名的 `/x/player/wbi/v2`，并用 `aid+cid` 做归属校验。
3. 昨天创建的未名子小号 Cookie（`BILI_WATCH_COOKIE`）登录有效、能正常读取字幕
   （实测同一视频字幕 3000 字），且自主巡查已用它成功在评论区发出过评论。

## 本轮变更

- `config.py`：当 `BILI_COOKIE` 为空时，**自动复用 `BILI_WATCH_COOKIE`** 作为 B站读取
  登录态（只读；不会拿它发评论）。这样 QQ 分享总结与自主巡查共用她自己的小号登录。
- `bilibili_digest.py`：
  - 系统提示词新增“有字幕时必须以字幕原文为依据讲清视频内容，不要只复述标题/简介，
    不要假装看到了画面”；
  - 总结模式的要求改为“结合字幕说明视频具体讲了什么、最值得看的点；没有字幕才用
    标题/简介/标签概括”。
- `.env`：`BILI_DIGEST_MODE` 由 `random` 改为 `summary`；同时把
  `qq_sessions/bili_digest.json` 持久化状态里的 mode 也改为 `summary`
  （该状态会覆盖 `.env` 初始值）。
- `.env.example`：同步注释与推荐值（summary、字幕登录态复用说明）。
- `tests/test_bilibili_digest.py`：新增总结提示词使用字幕依据的断言。
- 重启 QQBot 生效（2026-10-23 15:15，旧 PID 32328 → 新 PID 29568，watchdog 拉起）。

## 验证证据

| 命令/操作 | 结果 | 日志 |
| --- | --- | --- |
| `unittest discover -p test_bilibili_digest.py` | 退出码 0，Ran 47，OK | `.harness/runs/bili-digest-subtitle-20261023/logs/test_bilibili_digest.log` |
| `unittest discover -p test_bilibili_watch.py` | 退出码 0，Ran 31，OK | `.harness/runs/bili-digest-subtitle-20261023/logs/test_bilibili_watch.log` |
| `py_compile bilibili_digest.py config.py qq_bot.py` | 退出码 0 | 命令行输出 |
| 真实环境 manager 级 dry 总结 `BV1xrnz6gEVD` | 读到字幕 3000 字；总结含“折一万次、零下二十度、折痕、打字/接电话、扬声器、充电续航、eSIM、无面容”等字幕细节；**未发送到 QQ** | 本次对话输出 |
| 重启后面板 | `B站自动总结: 启用；模式 summary；已总结 17 个；字幕 可用` / `B站自主巡查: 启用；来源 热门榜；今日 0/1 条；账号 已配置` | `qqbot.out.log` |
| 健康检查 | `bot_alive=True`、`account_online=True`、`napcat_port_3001=True` | `tools/qqbot_health.txt` |

真实 QQ 群分享消息尚未发送验证；本次 manager 级测试直接调用抓取与模型链路，不经过 QQ。

## 行为与边界

- `BILI_DIGEST_MODE=summary` 后，群里分享 B站链接都会做**字幕总结**，不再随机“感想”；
  想恢复随机可 `/bili mode random`。
- 有字幕时总结以字幕为主要依据；**没有字幕**时先尝试本地 Whisper 转写兜底
  （后续补充，见 `bili-asr-20261023.md`）；转写也失败才退回标题/简介/标签，不会编造视频内容。
- 读取字幕复用小号的登录态（只读）；带评论/@ 的写操作仍只由自主巡查负责，
  分享总结链路不会发评论。
- 主人旧 `BILI_SESSDATA` 已失效，可忽略（配置里保留）；如需清理可在 .env 删除该行。

## 主人下一步

1. 在 QQ 群里发一个 B站视频链接（或私聊发），确认回复是一条带具体内容的字幕总结。
2. 如果某个视频没有字幕，会先本地转写再总结（见 `bili-asr-20261023.md`）；转写失败才会只用简介概括。
3. 想只做总结/只做感想/随机，可用 `/bili mode summary|impression|random`。
