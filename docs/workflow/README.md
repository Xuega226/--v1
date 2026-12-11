# Codex 规划 / DeepSeek 执行

本项目采用文件交接、顺序执行的开发流程。Codex 负责规划和验收，DeepSeek Harness 负责代码修改。可以使用命令行自动跑完一张任务，也可以在两个界面中手动交接。自动模式会独立重跑任务明确列出的 Python 单元测试，供 Codex 验收。

## 在 Codex 界面中使用

本项目已添加技能 `.agents/skills/unnameko-workflow/`，显示名称为“未名子自动开发”。在本项目的 Codex 对话输入框输入 `$unnameko-workflow` 并补充需求，例如：

```text
$unnameko-workflow 为指定模块修复这个问题：……；修改范围：……；验收标准：……
```

也可以直接说“自动开发：……”或“用 DeepSeek 执行：……”。Codex 会调用已有脚本，在当前对话跟踪执行，并链接最终验收报告。无需手动打开外部终端。

- 继续中断的任务：`$unnameko-workflow 继续任务 003`（替换为实际编号）。
- 只查结果：`$unnameko-workflow 查看任务 002 的状态`。

这是输入框的技能入口。Codex 支持项目 `.agents/skills` 下的技能并自动检测更改；若技能选择器没有出现该项，重启 Codex 后重新打开项目。项目 `AGENTS.md` 也登记了自然语言入口。[官方技能说明](https://learn.chatgpt.com/docs/build-skills)。

## 一条命令运行一张任务

从项目根目录执行：

```powershell
.\.venv\Scripts\python.exe tools/workflow_auto.py --request "在这里填写一个边界明确的开发需求"
```

调度器按顺序调用 Codex CLI 的只读规划、DeepSeek Harness headless 执行、明确列出的 Python 单元测试、Codex CLI 的只读验收。通过后更新任务状态；需返工时最多自动返工两次，之后停止并保留现场。报告、快照、原始日志、阶段状态位于 `docs/workflow/` 和被 Git 忽略的 `.harness/runs/<任务号>/auto/`。运行需要已登录的 Codex CLI 和已配置 `deepseek-flash` 的 Harness；无需先打开 Web UI。[Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)、[Harness headless 入口](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/README.md)。

规划和验收默认使用 `gpt-6-sol`、`medium`；可用 `--codex-model`、`--codex-effort` 覆盖。DeepSeek 模型来自 Harness 用户设置，请确认当前默认模型仍是 `deepseek-flash`。

失败后从保存的阶段继续，例如：

```powershell
.\.venv\Scripts\python.exe tools/workflow_auto.py --resume 002
```

`--resume` 会重试失败阶段，不会自动提交、推送或清理工作树。Codex CLI 达到用量上限时，日志中会留下原因；恢复可用后执行 `--resume`。每次运行都有超时、唯一任务编号和执行日志。若进程被强制结束导致 `.harness/runs/workflow-auto.lock` 残留，请先确认没有 `workflow_auto.py` 进程，再移除该锁文件。

Windows 上 Harness 的受限 shell 可能拒绝 Python 测试写入临时文件。执行者须在报告中保留失败证据；调度器对任务单列明的 `tests/test_*.py` 文件用项目 Python 独立重跑，保存原始输出及退出码。Codex 审阅两边证据后才给出结论。其他验证命令仍由任务执行者运行，并由验收者判断是否充分。自动模式不会运行计划中任意的 shell 文本。

## 启动

在项目根目录双击 `start_deepseek_harness.bat`，或运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\start_deepseek_harness.ps1
```

启动器固定使用 `@deepseek-ai/dsh@0.1.5-rc.3`，首次使用由 npm 下载。默认复用 Harness 的用户配置；不读取或复制项目 `.env`。打开终端打印的本地 URL，在 Settings → Models 确认 DeepSeek 凭据，选择 `deepseek-flash`（V4.1 Flash），并在 Choose workspace 选择本项目的绝对路径。使用 Standard 模式。

只有选好模型和工作区之后，才发送任务。当前版本需通过启动时打印的带令牌 URL 访问，启动入口默认自动打开该 URL；直接打开无令牌的根地址可能提示认证错误。若已有服务占用 3080，启动器会报错，避免误把别的服务当作 Harness。

本次安装验证记录见 `setup-verification.md`。项目根目录 `AGENTS.md` 已登记默认分工。

## 手动交接示例

首张任务 `tasks/001.md` 已完成，用于核对开发基线与运行小范围测试。后续手动任务可参照这套交接方式，将下面的话发给 DeepSeek Harness（替换任务号）：

> 阅读 docs/workflow/rules.md 和 docs/workflow/tasks/<编号>.md，执行该任务。先创建文件快照；遵守任务的修改范围；把实际命令、退出码、结果、快照路径和阻塞项写入 docs/workflow/results/<编号>.md。

完成后，在当前 Codex 任务发送：

> 请根据 docs/workflow/tasks/<编号>.md、docs/workflow/results/<编号>.md、执行前快照和实际代码核验任务。将结论写入 docs/workflow/reviews/<编号>.md。若不通过，给出具体返工要求，不自行接管实现。

## 后续任务

1. 将需求交给 Codex，要求按 `templates/task.md` 生成递增编号的任务单。一次只安排一个可独立验收的目标。
2. DeepSeek 阅读规则与任务单，创建快照，实施并运行相关测试，按 `templates/result.md` 写报告。
3. Codex 对照实际代码和原始日志，按 `templates/review.md` 验收。失败时 DeepSeek 根据意见返工，最多两次；仍失败则由 Codex重新规划。
4. 通过后再进入下一张任务。提交、推送、启动真实 QQ/微信服务等动作只按具体任务授权执行。

可复制给 Codex 的规划提示：

> 作为规划者，阅读 docs/workflow/rules.md 和相关代码，按任务模板生成任务单。写清允许修改的文件、依赖、步骤、测试和完成标准。这轮只编写计划。需求：……

## 快照与测试

快照工具仅保存明确列出的任务文件，不会收集 `.env` 或会话目录。源文件副本、Git 状态与日志保存在 Git 忽略的 `.harness/runs/` 内；这不是整个仓库的备份，也不是权限沙箱。

```powershell
.\.venv\Scripts\python.exe tools/workflow_snapshot.py --task 001 --files behavior_planner.py tests/test_behavior_planner.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_behavior_planner.py" -v
```

控制台任务参考 `docs/console.md` 中的 PowerShell 回归命令。桌面任务使用项目 `.dotnet` 中的 SDK，按具体改动选择构建和测试。这里列出的命令不代表测试已经通过，实际结果以每轮日志为准。

## 官方参考

- Harness 启动：https://github.com/deepseek-ai/deepseek-harness
- 工作区与模型：https://deepseek-harness.github.io/deepseek-harness/en/guide/quickstart
- 后续自动执行接口：https://deepseek-harness.github.io/deepseek-harness/en/guide/python-sdk
- Codex 结构化自动化：https://learn.chatgpt.com/docs/non-interactive-mode

自动模式每次只处理一张任务；它不会自行定时运行或监视新需求。
