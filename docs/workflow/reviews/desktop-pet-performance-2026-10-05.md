# 桌宠性能与内存分析

- 日期：2026-10-05（北京时间）。
- 范围：当前 F:\agent_unnameko 的 WPF 桌宠源码、打包 PNG、桌面 Python 通信与会话；只读分析，业务代码未改。
- 结论：有明确优化空间，优先为按尺寸解码图片、音乐刷新按状态暂停、聊天批量更新与可见历史限额。
- 证据目录：`.harness/runs/desktop-performance-20261005/`。
- 报告创建前快照：`.harness/runs/desktop-performance-20261005/20261005T111243.553460Z/`。

## 测量边界

本轮两次只读进程查询未找到 Unnameko.Desktop 或匹配的 Python/.NET 进程。没有当前桌宠的 CPU、工作集、私有内存、GC 或 GPU 实测曲线，不能声称总内存是多少、已经存在泄漏或优化能让整进程下降某个百分比。

当前源码引用 AvatarRuntime、MusicPlayerService、WaveformView，但当前工程目录及排除构建产物后的 C# 源文件搜索未找到这三个实现。因此不能检查 Live2D 的原生纹理/帧率、音乐解码/FFT 缓冲、波形内部是否避免重复绘制。本轮没有重新构建，也不据此断言已有可执行文件不可用。

未启动桌宠、核心、音乐或模型，未截图、读取私密会话/配置或向外发送。证据读取只限源代码、素材头与进程元数据。

## 优先改进项

| 优先级 | 已确认的现状 | 推荐改法 | 收益与边界 |
| --- | --- | --- | --- |
| 高 | LoadAvatarFrames 一次加载九张 1254×1254 图片，没有 DecodePixelWidth；两处预览也按原尺寸加载 | 按实际 DIP×DPI×最大动画缩放选择解码尺寸并复用 Freeze 后的图片；预览也设置解码限额 | 九张图按 BGRA32 估算约 53.99 MiB；512×512 约 9 MiB，672×672 约 15.50 MiB。可减少约 38–45 MiB 的单份像素数据；不是进程实际节省保证 |
| 高 | _musicUiTimer 为 33 ms，Loaded 后启动，RenderMusicPlaybackFrame 没有播放/可见性检查，每次调用两个波形更新、进度条和时间字符串 | 只在播放且波形可见时启动高频刷新；仅更新当前可见波形；进度/时间使用 250–1000 ms 的较慢频率，暂停时由状态事件刷新 | 约 30 次/秒的例行工作可在暂停/隐藏时停止；播放中保留视觉流畅。内部波形和 Snapshot 的分配量待实现或实测确认 |
| 高 | 每个 chat.token 新增一个 Run；整个 ChatText 无清理或数量上限；每个 HandleMessage 都 ScrollToEnd，接收端同步 Dispatcher.Invoke | 合并 30–50 ms 的 token 到当前回复对象；状态消息不滚动；按消息组织聊天，限制最近 100–200 条/字符预算，旧记录按需加载；规模更大时使用虚拟化消息列表 | 减少对象数、排版/滚动次数与长时间保留；持续增长是明确的保留策略问题，目前没有证明是 GC 泄漏 |
| 中 | 关闭按钮只 Hide；没有集中暂停音乐 UI、眨眼与无限呼吸/漂浮时钟；只有退出时停止部分定时器 | 建立可见/最小化/托盘的表现层运行状态；隐藏时停纯视觉工作，恢复时同步状态。保留音乐音频、核心生活与权限结果 | 主要降低后台 CPU/GPU 与唤醒；隐藏不会自动清掉现有图片和控件内存 |
| 中 | 初始化完整面板与桌宠视图，切换只设置 Collapsed；图片生成预览仍持有最近大图 | 工作/设置面板按首次打开延迟创建；不再需要的预览清除 Source，避免保留不用的原图 | 降低启动对象和闲置保留，实际大小待堆分析；Collapsed 减少布局/渲染，不会让仍被引用的控件自动回收 |
| 中低 | 窗口跟踪每 500 ms 调用布局同步，同时位置、大小、可见事件也同步；Python 管道空闲每 25 ms Peek 一次 | 对布局尺寸/位置去重并合并变更；再评估阻塞/异步管道读取替代轮询 | 布局/空闲轮询有重复工作，但通常先于前几项优化的收益较小，且原生 host 更新开销未知 |

源码定位：

- `desktop_agent/Unnameko.Desktop/MainWindow.xaml.cs:46–54`：定时器；`377–409`：初始化、启动与隐藏；`471–501`：加载与共享表情图；`1697–1717`：常驻变换动画。
- 同文件 `705` 附近：流式 token 处理；`1002`：每个消息后滚动；`2700`：追加 Run；`2510`、`2721`：预览原尺寸解码。
- 同文件 `2987`：面板切换；`4587`：音乐每帧刷新；`4706`：退出清理。
- `MainWindow.xaml:136` 与 `1212`：头像显示尺寸分别 132 和 224 DIP。即使 224 DIP 在 200% DPI 下为 448 像素，仍明显小于当前 1254 像素；512 仅为估算方案，高 DPI/动画放大需动态判断，不能固定缩小所有显示场景。
- `PipeClient.cs:108`：消息 Clone；MainWindow 接收事件使用同步 Dispatcher.Invoke。不能直接每 token 改成不受控 BeginInvoke，否则可能把积压从读取端转到 Dispatcher 队列。
- `desktop_agent_core.py:1459` 附近：25 ms 管道轮询；`622`：会话保存只写最近 80 条。

微软 WPF 文档说明，默认图片按完整尺寸解码，应该按所需尺寸解码以降低工作集与解码开销；这支持图片优化方案。[WPF 图像优化](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/optimizing-performance-2d-graphics-and-imaging)

大规模聊天可采用 UI 虚拟化与容器复用，但虚拟化只减少 UI 对象，不自动限制源数据保存；消息数量/字符上限仍需单独管理。[WPF 控件优化](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/optimizing-performance-controls)

## 已有合理设计

- 九张表情有固定上限，字典缓存、Freeze、两处头像共享同一个 ImageSource，切表情不重新解码。应保留这些设计；Freeze 能减少对象变化通知开销。[Freezable 文档](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/freezable-objects-overview)
- 呼吸/漂浮采用 RenderTransform 的 WPF 动画；没有发现按帧改 Width/Height 的布局循环。保留可见状态的小幅动作，不必为了优化删掉活人感。
- 气泡历史最多三条；待发送感知上下文约 12000 字上限；限时观察有忙碌门限、变化阈值、视觉分析最多五次、至少 30 秒间隔，不是一直高频截全屏。
- Python 发送队列最多 512 项，聊天并发有锁。这里是队列项数上限而非字节上限，单条大消息仍值得设置字节限额，但没有证据把它列为目前最大内存来源。
- 共同生活片段 80 条、近期事件 128 条、回合缓存 32 条、兴趣提供记录 80 条，且无新后台模型轮询；其量级通常小于图片和 UI 对象。

## Python 核心的补充风险

模型聊天会执行 Agent 的会话压缩；本地回复分支直接往 agent.messages 追加。_save_session 的最近 80 条只控制写盘，不会裁剪内存中的 messages，所以长时间纯本地互动仍有增长空间。应加不会破坏系统消息、摘要和 tool_calls 配对的独立历史限额，不能把持久化限额当作内存限额。

模型超时会替换 Agent 并重置模型传输，但启动的流式 worker 是 daemon thread，没有显式协作取消；若底层请求关闭未让 worker 退出，可能暂时保留旧上下文。需要测量超时重试后的线程数和对象保留，当前不能认定已经发生泄漏。

WPF 的 AllowsTransparency、阴影、透明度与动画缩放有 GPU/CPU 成本，但是否使用硬件/软件渲染取决于实际环境；不把透明窗口一律描述为软件渲染，也不推荐先关闭全部动画或强制 GC。[WPF 渲染与硬件](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/optimizing-performance-taking-advantage-of-hardware)

## 建议验收方法

下一次正常启动后分别测“可见静置、托盘隐藏、播放音乐、长回复、连续多轮聊天、反复开关预览”，先取启动后稳定基线，再做 30–60 分钟同场景对照；关闭预览/回到静置后查看是否稳定。

WPF 和 Python PID 分开统计工作集、Private Bytes、CPU 时间增量、线程/句柄数；WPF 额外看 GC 堆、分配速率、GC 次数、UI 响应/帧间隔与 GPU。工作集不是私有分配，GC 堆也不包含全部原生图片/音频/GPU资源；不直接把两进程工作集相加当唯一总占用。

.NET 可使用 dotnet-counters 查看运行时计数，必要时使用堆快照确认谁持有对象；本轮没有安装或执行这些诊断工具。[dotnet-counters](https://learn.microsoft.com/en-us/dotnet/core/diagnostics/dotnet-counters)

第一批建议只实现：DPI 感知图片解码、音乐与隐藏状态节流、token 合并和聊天历史预算。验收目标是同等视觉体验下像素/对象分配下降、暂停/隐藏不再持续高频刷新、长聊回到静置后占用趋稳；CPU 或整进程内存百分比以实测为准。
