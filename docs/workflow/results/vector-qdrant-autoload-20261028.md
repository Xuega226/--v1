# 执行报告：向量库（Qdrant）启动自动加载

- 状态：待验收
- 执行者与模型：DeepSeek Harness（deepseek-flash），Team Lead 直接执行
- 执行前快照目录：`.harness/runs/vector-qdrant-autoload/20261028T135345.473903Z`
- 开始和结束时间：2026-10-28 21:49 — 22:00（Asia/Shanghai）
- 任务来源：主人在 DeepSeek Harness 对话中直接要求实现，无编号任务单。按 `AGENTS.md`“用户明确要求直接实现时以用户要求为准”执行；本轮没有启动 `workflow_auto.py` 调度器。

需求原文：`我发现她每次启动的时候向量库都不一定启动，能不能加一个向量库自动加载`

## 实际变更

| 文件 | 变更 | 执行前状态 |
| --- | --- | --- |
| `vector_db.py` | 新增 `QdrantAutostart`：先查 `/healthz`；未就绪且是本机地址时，启动 Docker Desktop 引擎（`docker desktop start`，旧版回退 `Docker Desktop.exe`）、启动或创建 `unnameko-qdrant` 容器、轮询等待 `/healthz`。全程 fail-soft，不抛异常；单飞锁 + 独立报告锁，`/world status` 不会被冷启动阻塞。 | 新文件 |
| `worldbook.py` | `WorldBookManager` 新增可注入的 `vector_db_autostart`；预热线程在加载向量模型、检查 collection 之前先调用它；`status()` 增加 `vector_db` 报告；`/world status` 显示“向量库自启”一行。bootstrap 失败只降级该报告，不影响预热与机器人运行。 | 已有工作树修改，本轮追加 |
| `qq_bot.py` | 用 `config` 新配置构造 `QdrantAutostart` 并注入 `WorldBookManager`；启动横幅在 Qdrant 离线时区分“自动启动中 / 自启未成功 / 规则可降级”；即使 `WORLD_BOOK_PRELOAD=false` 也在后台线程里执行一次自启。 | 已有工作树修改，本轮追加 |
| `config.py` | 新增 7 个环境变量（见下）；`WORLD_BOOK_QDRANT_COMPOSE_FILE` 默认使用项目内绝对路径。 | 已有工作树修改，本轮追加 |
| `tests/test_vector_db.py` | 新增 13 个离线单元测试：已在运行、禁用、远程地址、无 docker、启动已停止容器、compose 创建、引擎启动、Docker Desktop 兜底、失败与超时、报告记忆等。全部用注入的 fake runner，不执行真实 Docker。 | 新文件 |
| `tests/test_worldbook.py` | 新增 2 个集成测试：预热时自启先于 collection 检查；自启异常不阻塞预热。 | 已有工作树修改，本轮追加 |
| `README.md`、`.env.example`、`infra/qdrant/README.md`、`QQBot指令集合.md` | 说明自动加载行为、配置项、失败重试方式（`/world warmup`、`/world status`）。 | 已有工作树修改，本轮追加 |

新增配置（默认值）：

```text
WORLD_BOOK_QDRANT_AUTOSTART=true
WORLD_BOOK_QDRANT_AUTOSTART_TIMEOUT=180
WORLD_BOOK_QDRANT_DOCKER_CONTAINER=unnameko-qdrant
WORLD_BOOK_QDRANT_COMPOSE_FILE=<项目根>/infra/qdrant/compose.yaml
WORLD_BOOK_QDRANT_START_DOCKER_DESKTOP=true
WORLD_BOOK_QDRANT_DOCKER_DESKTOP_PATH=
```

启动链路：`qq_bot.py main()` → `WorldBookManager.start_warmup()`（默认后台）→ `ensure_vector_db()` → `QdrantAutostart.ensure_running()`。因此 `start_qqbot.bat`、`start_qqbot_watchdog.bat`、控制台 `unnameko start qqbot` 等所有入口都会经过同一条自启链路；watchdog 重启 `qq_bot.py` 时也会再幂等检查一次。若把 `WORLD_BOOK_PRELOAD` 设为 `false`，`qq_bot.py` 仍会在后台线程里单独执行一次自启。

## 验证证据

| 命令 | 退出码 | 结果 | 原始日志路径 |
| --- | --- | --- | --- |
| 改动前基线：`python -m unittest discover -s tests -p "test_worldbook.py" -v` | 0 | 9 tests OK（改动前基线，未单独保存日志） | 会话记录 |
| `.venv\Scripts\ruff.exe check vector_db.py config.py worldbook.py tests/test_vector_db.py tests/test_worldbook.py` | 0 | All checks passed | `.harness/runs/vector-qdrant-autoload/logs/ruff.log` |
| `python -m py_compile qq_bot.py config.py worldbook.py vector_db.py tests/test_vector_db.py tests/test_worldbook.py` | 0 | 无输出（成功） | `…/logs/py_compile.log` |
| `python -m unittest discover -s tests -p "test_vector_db.py" -v` | 0 | Ran 13 tests，OK | `…/logs/test_vector_db.final.log` |
| `python -m unittest discover -s tests -p "test_worldbook.py" -v` | 0 | Ran 11 tests，OK | `…/logs/test_worldbook.final.log` |
| 导入 `qq_bot` 的回归测试 7 个文件（attention_risk、diary、qq_vision_routing、qq_voice_delivery、bilibili_digest、bilibili_watch、tool_permissions） | 0 | 全部 OK（tool_permissions skipped=1） | `…/logs/regress-test_*.1.log` |
| 真实冷启动 1：Docker Desktop 引擎停止 → 运行生产 `QdrantAutostart` | 0 | `ok=true`、`action=started-container`、23.0s 内 Qdrant 就绪（引擎由 `docker desktop start` 拉起，容器原状态 exited） | `…/logs/qdrant-autostart-real.log`；随后 `docker desktop status` = running、`docker ps` = `unnameko-qdrant Up` |
| 真实冷启动 2：仅停止容器 → 运行生产 `QdrantAutostart` | 0 | `ok=true`、`action=started-container`、2.7s 就绪 | `…/logs/cold-container-start.json` |
| 真实幂等：Qdrant 运行中再次调用 | 0 | `ok=true`、`action=already-running`、0.018s，无 Docker 操作 | `…/logs/idempotent.json` |
| 真实预热链路：`WorldBookManager` + 生产 `QdrantAutostart` + 在线 Qdrant（512 维 fake embedder 代替模型） | 0 | 预热 `state=ready`，`vector_db.action=already-running`，`status.qdrant=true` | `…/logs/verify-warmup.json` |
| 真实 `QdrantStore.ensure_collection(512)` 对在线 Qdrant | 0 | 通过，`healthy=True` | 会话记录 |

补充说明：

- 真实冷启动 1 的 `.log` 是在 PowerShell 原生输出重定向下采集的，中文出现乱码（PowerShell 用本地代码页解码了 Python 的 UTF-8 输出）；其中 ASCII 的 `"ok": true`、`"action": "started-container"`、`"elapsed": 23.0` 仍可辨认。中文报告改用 Python 直接写 UTF-8 文件（`cold-container-start.json`、`idempotent.json`、`verify-warmup.json`）。
- 冷启动验证使用了项目现有 compose 定义与命名卷 `unnameko_qdrant_data`，没有删除数据；验证后 Qdrant 保持运行。
- 验证完成后本机状态：Docker Desktop 运行中，`unnameko-qdrant` 容器 Up，`/healthz` 返回 `healthz check passed`，collection `unnameko_worldbooks_bge_zh` 存在。

## 完成标准逐项对应

1. “她每次启动的时候向量库都不一定启动” → 世界书预热阶段会先做健康检查并自动拉起引擎与容器；所有启动入口最终都会运行 `qq_bot.py`，因此覆盖 `start_qqbot.bat`、watchdog、控制台三种方式。
2. “加一个向量库自动加载” → Docker Desktop 引擎、容器、健康等待三级幂等自启；已在真实环境验证引擎停止和容器停止两种冷启动。
3. 不破坏原有降级：Docker 不可用、启动超时、远程 Qdrant 等失败场景只记录 `[Qdrant]` 日志并报告，不抛异常；单测覆盖。
4. 可观测与可重试：`qqbot.out.log` 有 `[Qdrant]` 过程日志；`/world status` 显示最近一次自启结果；`/world warmup` 可手动重试。
5. 可关闭：`WORLD_BOOK_QDRANT_AUTOSTART=false` 恢复原来的纯手动方式。

## 阻塞、未运行项和遗留问题

- 没有阻塞项。
- 当前正在运行的 QQBot（PID 42408，21:46 启动）用的是改动前代码；需要在控制台执行重启（或等 watchdog 重启）后新逻辑才会生效。本次验证没有停止/重启真实机器人。
- 首次自启会打开 Docker Desktop 窗口（本机 `settings-store.json` 的 `AutoStart=false`，引擎平时未运行）；Docker Desktop 保持运行后，后续启动只做毫秒级健康检查。
- 冷启动的 23s 发生在世界书后台预热线程里，不会阻塞 QQ 连接与普通聊天；Docker 不可用时仍按原逻辑降级。
- `qq_bot.py` 存在 2 个与本轮无关的 ruff 告警（`resolve_group_dir` 未使用、`nickname` 未定义），已用执行前快照复现，确认是工作树原有问题，本轮未修改：`…/logs/ruff-qq_bot-prechange.log`。
- `.env.example` 因快照工具策略（禁止 `.env*`）未纳入快照；本轮对其只做文档性追加。
- 未提交、未推送；工作树原有修改均保留。

## 返工记录

- 第一次返工（仅测试）：`test_engine_start_failure_is_reported` 断言依赖“本机没有 Docker Desktop”，在装有 Docker Desktop 的机器上会解析到兜底路径；改为注入 fake spawn 后只断言失败结果，并确认不会启动真实进程。重新运行 13 tests OK。
- 第一次 ruff：全量检查 `qq_bot.py` 暴露 2 个既有告警；改用执行前快照复现后确认与本轮无关，本轮文件 ruff 全通过。
