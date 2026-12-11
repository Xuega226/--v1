# 未名子控制台

双击 `start_console.bat` 或原有控制台快捷方式。启动器优先使用 PowerShell 7，未安装时使用 Windows PowerShell 5.1；业务失败不会换引擎重跑。

## 面板

- 固定区域显示 QQBot、桌宠、TTS；仅重绘变化的行，不追加状态、不周期清屏。
- 默认每 5 秒在后台采集一次状态，按键检查间隔约 40 ms。`-LiveIntervalSec 2` 可调快采集频率。
- 慢探测时保留上次快照，并显示最近更新时间。操作也在后台执行。
- 中文按终端显示宽度截断；预留最后一行、一列，避免触发自动换行和滚屏。
- 经典 Windows 控制台中临时关闭 QuickEdit，避免误选文字让进程暂停；退出时恢复输入模式、颜色和光标。
- 建议窗口至少 80 × 24；小窗口自动压缩，小于 17 行会提示放大。

| 按键 | 操作 |
| --- | --- |
| `s` / `S` / `r` | QQBot 启动 / 停止 / 含 NapCat 重新登录 |
| `p` / `P` / `R` | 桌宠启动 / 关闭 / 重启 |
| `t` / `T` | TTS 启动 / 停止 |
| `a` | 启动 QQBot、桌宠和 TTS |
| `f` | 总览 / 固定区域日志 |
| 空格 | 暂停 / 恢复日志跟随；服务状态继续更新 |
| `v` | 打开或唤起独立扫码窗口，自动跟随当前 profile 的二维码更新 |
| `l` | 打开日志目录 |
| `c` / `h` | 重绘面板并请求刷新状态 |
| `q` / Ctrl+C | 退出；正在执行操作时等操作完成后退出 |
| `y` / Esc | 确认 / 取消关闭冲突 QQ 的提示 |

大小写有不同含义。按键不会回显到面板；执行期间忽略重复操作。退出控制台后服务继续运行。

扫码使用独立 WPF 窗口，显示带白边的原始二维码并以整倍数放大，不依赖终端字符或默认图片查看器。控制台检测到新码且账号尚未在线时自动展示一次；手动关闭后不会反复弹出，按 `v` 可再次打开。`unnameko login` 也默认使用同一窗口。

二维码文件更新后在原窗口自动替换，文件读取后立即释放，不妨碍 NapCat 写入。3 分钟以上的旧图会被隐藏（这是本地新鲜度保护，不代表服务器的精确有效期）。缺码或旧码时，窗口在后台通过本机 NapCat WebUI 请求新码；“获取新二维码”也会真实请求刷新，等待期间隐藏旧图。请求失败会显示原因，自动重试至少间隔 15 秒。WebUI 凭据只保存在内存，不写入日志、URL 或命令行。账号在线后约 2 秒自动关闭窗口。

`r` 优先通过经过认证的 NapCat 重启接口重建登录会话，兼容以管理员权限运行、无法读取进程路径的 QQ，并打开扫码窗口等待新码。如果接口不可用且无法确认 QQ 进程归属，会明确报错，不再把“只重启机器人”当作登录会话重启成功。窗口自身不会自动重启 QQ；仅当刷新长时间不产出新码时，提示按 `r`。

后台守护负责掉线通知与自动重登，控制台不再另行自动弹窗。启动时等待快速登录；确认持续掉线后，守护先自动尝试免扫码快速登录，失败则重建登录会话、必要时再用 `.env` 里配置的密码回退（详见 `QQBot指令集合.md` 16.3），扫码窗口作为最后手段仍会通知并打开。同一次掉线只提示一次，关闭窗口、二维码刷新、守护重启均不会重复弹出；可随时按 `v` 手动打开。账号连续在线至少 30 秒后，才允许下一次掉线重新通知。登录服务持续无法连接 60 秒时，提示“服务暂未连接”，不将未知状态误报为账号掉线。Windows 勿扰或系统通知设置可能隐藏托盘提示，扫码窗口仍会打开。

已有启动器未退出或已有 QQ 阻止注入时，守护不会重复启动 CMD。一次守护运行最多自动请求一次管理员启动，失败后等待手动恢复，防止 UAC/命令行窗口不断出现。

`-Status`、`-Hero` 输出一次总览，`-Live` 输出一次日志面板，`-Json` 输出机器可读快照。重定向输入或输出时自动使用只读快照，不进入无限交互循环。

## 模块边界

`s` 会检查现有登录会话：若 NapCat 已运行但 QQ 未登录，直接打开扫码窗口，保留当前 NapCat 会话。控制台显示“待扫码”，不会把尚未开放的 OneBot 端口误报为“等待 NapCat”。登录状态复用当前守护最近 75 秒内的心跳，避免每次刷新都重新认证 WebUI；过期或不同守护进程的心跳不会被采用。扫码登录后，守护继续启动机器人。

```text
unnameko_console.ps1                 参数与终端入口
module/Unnameko/Private/Terminal.ps1  布局、差量绘制、键盘、后台任务
module/Unnameko/Runtime.psm1          共享控制接口
  Private/State.ps1                  配置、进程身份、统一快照、诊断
  Private/Actions.ps1                启停、操作互斥、结果与确认请求
  Private/Login.ps1                  二维码新鲜度、自动展示、窗口复用
tools/show_login.ps1                 原图扫码窗口、换码与登录成功检测
module/Unnameko/Unnameko.psm1         CLI 兼容入口
qqbot_control.ps1                    QQBot 管理兼容入口
qqbot_watchdog.ps1                   守护循环，复用进程归属识别
tools/napcat_profiles.json           安装路径、默认 profile、提权需求
```

一次快照只枚举一次相关进程、读取一次 TCP 表；仅在端口监听时检查 OneBot 和 TTS。不会为了刷新启动 Python 或调用 Get-NetTCPConnection。机器人就绪要求确认项目进程、OneBot 连接和账号在线，不依赖 PID 文件存在。

停止操作按项目路径或 profile 的 QQ 路径确认归属，并在终止前复核进程创建时间。权限不足不等于归属确认；不会按进程名称结束全部 QQ，也不会按端口结束未知进程。守护的父子实例识别改用进程关系，不再按相近启动时间合并。守护与控制操作分别采用按项目划分的互斥锁。

`requiresElevation` 决定 NapCat 启动是否请求 UAC；启动后若需要批准，仍需在 Windows 提示中操作。修改脚本不会热替换已运行的旧守护；下一次通过控制台停止并启动 QQBot 才会加载新守护代码。

## 日志与验证

QQBot 输出保留在根目录 `qqbot.out.log`；管理日志位于 `tools/logs/console.log`、`qqbot_watchdog.log`。桌宠启动输出为 `desktop-control.log`，TTS 输出为 `tts.out.log` / `tts.err.log`。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tests/console/test_console.ps1
pwsh -NoProfile -ExecutionPolicy Bypass -File tests/console/test_console.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File unnameko_console.ps1 -Status -NoColor
```

回归测试使用模拟进程和动作，不启停真实服务。完整模型加载、QQ 登录及桌宠启动依赖本机安装与账号状态，应在实际使用时验证。
