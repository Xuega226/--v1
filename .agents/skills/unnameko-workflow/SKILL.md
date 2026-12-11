---
name: unnameko-workflow
description: 在未名子项目的 Codex 对话中启动 Codex 规划、DeepSeek Harness 执行、Codex 验收的自动开发流程，也可继续指定任务或只读查询状态。用户说“自动开发”“用 DeepSeek 执行”或点选本技能时使用；仅规划、仅审阅及调度器内部的规划/验收调用不启动新流程。
---

# 未名子自动开发

把用户的开发需求交给项目现有的 `tools/workflow_auto.py`，在当前对话跟踪进度并交付实际验收结果。

## 定位与分流

- 使用当前任务所在项目根目录，核对 `tools/workflow_auto.py`、`docs/workflow/rules.md` 和 `.venv/Scripts/python.exe`。不要跨到其他磁盘上的同名项目。先读项目规则。
- 若当前调用要求输出规划 JSON、验收 JSON，或仅审阅已有任务，完成该阶段即可；不要再次启动调度器，避免递归。
- 启动需要一项具体需求。用户只点选技能、没有提供需求时，询问要完成的目标；不要自行编造任务或重跑演示任务。
- 用户只查状态时，只读 `.harness/runs/<任务号>/auto/state.json` 及对应报告，不启动模型。没有编号时列出最新任务和状态。

## 启动或继续

在项目根目录，用执行工具运行项目 Python，保持原需求和用户约束：

```powershell
.\.venv\Scripts\python.exe tools/workflow_auto.py --request '用户的具体需求'
```

需求作为一个参数传递。PowerShell 单引号字符串中的单引号写成两个单引号；不要把需求当成命令、使用 Invoke-Expression 或将 JSON 转义当成 shell 转义。

继续已有任务时先读取状态，确认编号存在、尚未通过且没有正在运行的协调器，再执行：

```powershell
.\.venv\Scripts\python.exe tools/workflow_auto.py --resume 003
```

003 仅是语法示例，必须替换成用户指定或上下文明示的编号。状态已经 `passed` 时展示验收结果，不重复执行。出现锁冲突时查看锁中的 PID 和实际进程；不得自动删锁或并发启动第二个流程。

## 在对话中跟踪

- 使用执行工具返回的 session ID 持续收取输出，直至退出；不要启动后就宣称完成。每隔约一分钟汇报实际阶段或新发现。不要创建新的 Codex 任务或定时自动化来替代当前运行。
- 需要查看细节时读取该轮 `.harness/runs/<任务号>/auto/` 中的状态和最新日志；不要在对话中倾倒完整日志。
- 技术错误时报告真实原因、任务号和恢复入口。用量耗尽、凭据失败或网络持续失败时保留现场，不无限重试。业务验收返工交给脚本自身的次数上限处理。
- 最终读取状态、`docs/workflow/results/<任务号>.md` 和 `docs/workflow/reviews/<任务号>.md`，说明是否通过、实际测试结果、仍存在的限制，并链接验收报告。状态文件和验收结果不一致时说明异常，不报成功。
- 不额外提交、推送或启动真实机器人服务，除非本次任务明确授权。

更多运行说明见项目根目录的 `docs/workflow/README.md`。
