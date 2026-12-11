import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"

# dsv4.1 的正式模型名。deepseek-flash 对应的就是 DeepSeek-V4.1-Flash
# （2026-09-10 正式发布，原生多模态视觉理解，上下文 1M）。
# 旧名 deepseek-v4-flash / deepseek-v4-flash-vision-exp 只是临时兼容别名，
# 对应模型已退役，服务端会把它们路由到 V4.1 Flash，因此统一归一化到正式名。
DEFAULT_MODEL = "deepseek-flash"

# 服务端只认少数几个名字，其余写法都会被 400 拒绝，这里统一归一化。
# 用户写 deepseek-v4.1 / dsv4.1 这类口语简称、或写旧别名时，都落到正式名。
_MODEL_ALIASES = {
    "deepseek-flash": DEFAULT_MODEL,
    "deepseek-v4.1": DEFAULT_MODEL,
    "deepseek-v4.1-flash": DEFAULT_MODEL,
    "deepseek-v4.1-flash-expires-on-0910": DEFAULT_MODEL,
    "dsv4.1": DEFAULT_MODEL,
    "v4.1": DEFAULT_MODEL,
    # 旧的临时名，服务端仍兼容但官方已标记退役
    "deepseek-v4-flash": DEFAULT_MODEL,
    "deepseek-v4-flash-vision-exp": DEFAULT_MODEL,
}
# 2026-09-14 12:00 北京时间起，deepseek-v4-pro 的请求也会被路由到 V4.1 Flash。
# 该名字保留原样，避免被误当成读图模型（改名生效前它仍不支持图片输入）。
_CANONICAL_NAMES = {"deepseek-v4-pro"}


def normalize_model_name(name: str) -> str:
    """把口语化的模型名归一化成服务端接受的名称。"""
    clean = str(name or "").strip()
    lowered = clean.lower()
    if lowered in _CANONICAL_NAMES:
        return clean
    return _MODEL_ALIASES.get(lowered, clean or DEFAULT_MODEL)


DEEPSEEK_MODEL = normalize_model_name(os.getenv("DEEPSEEK_MODEL", DEFAULT_MODEL))

MAX_TOKENS = int(os.getenv("AGENT_MAX_TOKENS", "4096"))
TEMPERATURE = float(os.getenv("AGENT_TEMPERATURE", "0.7"))

MAX_TURNS = int(os.getenv("AGENT_MAX_TURNS", "20"))
COMPRESS_THRESHOLD = int(os.getenv("AGENT_COMPRESS_THRESHOLD", "8000"))

# ── QQ Bot 配置 ──────────────────────────────────────────
QQ_BOT_WS_URL = os.getenv("QQ_BOT_WS_URL", "ws://127.0.0.1:3001")
QQ_BOT_HTTP_URL = os.getenv("QQ_BOT_HTTP_URL", "http://127.0.0.1:3000")
QQ_BOT_ACCESS_TOKEN = os.getenv("QQ_BOT_ACCESS_TOKEN", "")
QQ_BOT_SESSION_TIMEOUT = int(os.getenv("QQ_BOT_SESSION_TIMEOUT", "1800"))
QQ_BOT_MAX_SESSIONS = int(os.getenv("QQ_BOT_MAX_SESSIONS", "50"))
QQ_MSG_MAX_LEN = int(os.getenv("QQ_MSG_MAX_LEN", "2000"))
QQ_MESSAGE_MERGE_WINDOW = float(os.getenv("QQ_MESSAGE_MERGE_WINDOW", "1.8"))
QQ_WORKSPACE_DIR = os.getenv("QQ_WORKSPACE_DIR", "./qq_workspace")
QQ_BOT_NAME = os.getenv("QQ_BOT_NAME", "未名子")
QQ_BOT_CREATOR_ID = os.getenv("QQ_BOT_CREATOR_ID", "")
QQ_BOT_CREATOR_NAME = os.getenv("QQ_BOT_CREATOR_NAME", "薛嘉锐")
QQ_BOT_PERSIST_DIR = os.getenv("QQ_BOT_PERSIST_DIR", "./qq_sessions")
QQ_BOT_TTS_VOICE = os.getenv("QQ_BOT_TTS_VOICE", "zh-CN-XiaoxiaoNeural")
QQ_BOT_TTS_DIR = os.getenv("QQ_BOT_TTS_DIR", "./tts_output")
QQ_RISK_ENABLED = os.getenv("QQ_RISK_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_RISK_THRESHOLD = int(os.getenv("QQ_RISK_THRESHOLD", "3"))
QQ_RISK_FILE = os.getenv("QQ_RISK_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "risk_counts.json"))
QQ_AUTO_REPLY_ENABLED = os.getenv("QQ_AUTO_REPLY_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_AUTO_REPLY_COOLDOWN = int(os.getenv("QQ_AUTO_REPLY_COOLDOWN", "30"))
QQ_AUTO_REPLY_MAX = int(os.getenv("QQ_AUTO_REPLY_MAX", "3"))
QQ_AUTO_REPLY_WINDOW = int(os.getenv("QQ_AUTO_REPLY_WINDOW", "600"))
QQ_AUTO_REPLY_QUIET = int(os.getenv("QQ_AUTO_REPLY_QUIET", "300"))
QQ_CONTEXT_MESSAGES = int(os.getenv("QQ_CONTEXT_MESSAGES", "6"))
QQ_CONTEXT_CHARS = int(os.getenv("QQ_CONTEXT_CHARS", "800"))
QQ_SOCIAL_ENABLED = os.getenv("QQ_SOCIAL_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_SOCIAL_FILE = os.getenv("QQ_SOCIAL_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "social_state.json"))
QQ_SOCIAL_EMOTION_HALF_LIFE = int(os.getenv("QQ_SOCIAL_EMOTION_HALF_LIFE", "21600"))
QQ_SOCIAL_CONTEXT_CHARS = int(os.getenv("QQ_SOCIAL_CONTEXT_CHARS", "650"))
QQ_SOCIAL_MAX_EVENTS = int(os.getenv("QQ_SOCIAL_MAX_EVENTS", "6"))
QQ_PROACTIVE_DM_ENABLED = os.getenv("QQ_PROACTIVE_DM_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_PROACTIVE_DM_FILE = os.getenv(
    "QQ_PROACTIVE_DM_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "proactive_dm.json")
)
QQ_PROACTIVE_DM_CHECK_INTERVAL = int(os.getenv("QQ_PROACTIVE_DM_CHECK_INTERVAL", "900"))
QQ_PROACTIVE_DM_DAILY_MAX = int(os.getenv("QQ_PROACTIVE_DM_DAILY_MAX", "2"))
QQ_PROACTIVE_DM_MIN_IDLE = int(os.getenv("QQ_PROACTIVE_DM_MIN_IDLE", "3600"))
QQ_PROACTIVE_DM_MAX_IDLE = int(os.getenv("QQ_PROACTIVE_DM_MAX_IDLE", "5400"))
QQ_PROACTIVE_DM_UNANSWERED_GAP = int(os.getenv("QQ_PROACTIVE_DM_UNANSWERED_GAP", "43200"))
QQ_PROACTIVE_DM_QUIET_START = os.getenv("QQ_PROACTIVE_DM_QUIET_START", "00:30")
QQ_PROACTIVE_DM_QUIET_END = os.getenv("QQ_PROACTIVE_DM_QUIET_END", "08:30")
QQ_PROACTIVE_OUTBOX_FILE = os.getenv(
    "QQ_PROACTIVE_OUTBOX_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "proactive_outbox.json")
)
QQ_PROACTIVE_OUTBOX_CHECK_INTERVAL = max(
    5, int(os.getenv("QQ_PROACTIVE_OUTBOX_CHECK_INTERVAL", "30"))
)
QQ_PROACTIVE_OUTBOX_DAILY_MAX = max(
    1, min(10, int(os.getenv("QQ_PROACTIVE_OUTBOX_DAILY_MAX", "3")))
)
QQ_PROACTIVE_OUTBOX_MIN_GAP = max(
    60, int(os.getenv("QQ_PROACTIVE_OUTBOX_MIN_GAP", "7200"))
)
QQ_PROACTIVE_AUTONOMY_MIN_VALUE = max(
    0.0, min(1.0, float(os.getenv("QQ_PROACTIVE_AUTONOMY_MIN_VALUE", "0.65")))
)
QQ_QZONE_ENABLED = os.getenv("QQ_QZONE_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_QZONE_FILE = os.getenv(
    "QQ_QZONE_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "qzone_posts.json")
)
QQ_QZONE_MODE = os.getenv("QQ_QZONE_MODE", "review").strip().lower()
QQ_QZONE_VISIBILITY = int(os.getenv("QQ_QZONE_VISIBILITY", "4"))
QQ_QZONE_CHECK_INTERVAL = int(os.getenv("QQ_QZONE_CHECK_INTERVAL", "1800"))
QQ_QZONE_DAILY_MAX = int(os.getenv("QQ_QZONE_DAILY_MAX", "1"))
QQ_QZONE_WEEKLY_MAX = int(os.getenv("QQ_QZONE_WEEKLY_MAX", "3"))
QQ_QZONE_MIN_GAP = int(os.getenv("QQ_QZONE_MIN_GAP", "64800"))
QQ_QZONE_QUIET_START = os.getenv("QQ_QZONE_QUIET_START", "00:30")
QQ_QZONE_QUIET_END = os.getenv("QQ_QZONE_QUIET_END", "08:30")
QQ_ACTIVITY_LEDGER_ENABLED = os.getenv("QQ_ACTIVITY_LEDGER_ENABLED", "true").lower() in (
    "true", "1", "yes"
)
QQ_ACTIVITY_LEDGER_DB = os.getenv(
    "QQ_ACTIVITY_LEDGER_DB", os.path.join(QQ_BOT_PERSIST_DIR, "activity_ledger.db")
)
QQ_LIFE_STATE_ENABLED = os.getenv("QQ_LIFE_STATE_ENABLED", "true").lower() in (
    "true", "1", "yes"
)
QQ_LIFE_STATE_FILE = os.getenv(
    "QQ_LIFE_STATE_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "life_state.json")
)
QQ_LIFE_TICK_INTERVAL = int(os.getenv("QQ_LIFE_TICK_INTERVAL", "120"))
QQ_MEMORY_ENABLED = os.getenv("QQ_MEMORY_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_MEMORY_DB = os.getenv(
    "QQ_MEMORY_DB", os.path.join(QQ_BOT_PERSIST_DIR, "long_term_memory.db")
)
QQ_MEMORY_CONTEXT_CHARS = int(os.getenv("QQ_MEMORY_CONTEXT_CHARS", "900"))
QQ_MEMORY_MAINTENANCE_INTERVAL = int(os.getenv("QQ_MEMORY_MAINTENANCE_INTERVAL", "21600"))
QQ_MEMORY_CANDIDATE_DAYS = int(os.getenv("QQ_MEMORY_CANDIDATE_DAYS", "14"))
QQ_MEMORY_EXPORT_DIR = os.getenv(
    "QQ_MEMORY_EXPORT_DIR", os.path.join(QQ_BOT_PERSIST_DIR, "memory_exports")
)
QQ_BEHAVIOR_ENABLED = os.getenv("QQ_BEHAVIOR_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_BEHAVIOR_FILE = os.getenv(
    "QQ_BEHAVIOR_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "behavior_planner.json")
)
QQ_BEHAVIOR_MODE = os.getenv("QQ_BEHAVIOR_MODE", "balanced").strip().lower()
QQ_BEHAVIOR_OUTBOUND_MIN_GAP = int(os.getenv("QQ_BEHAVIOR_OUTBOUND_MIN_GAP", "1800"))
QQ_BEHAVIOR_HISTORY_LIMIT = int(os.getenv("QQ_BEHAVIOR_HISTORY_LIMIT", "80"))

# ── 戳一戳（poke）──────────────────────────────────────────
# 私聊和群聊都会回应；连续戳会升级为不耐烦/生气，并允许回戳。
# 状态保存在 poke_state.json，重启后保留情绪等级。
QQ_POKE_ENABLED = os.getenv("QQ_POKE_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_POKE_FILE = os.getenv(
    "QQ_POKE_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "poke_state.json")
)
# 同一用户两次回应之间的最小间隔（秒），避免连续戳时刷回复；被忽略的戳仍计入情绪。
QQ_POKE_REPLY_COOLDOWN = int(os.getenv("QQ_POKE_REPLY_COOLDOWN", "2"))
# 计数窗口（秒）：窗口内被戳次数决定情绪等级。
QQ_POKE_SPAM_WINDOW = int(os.getenv("QQ_POKE_SPAM_WINDOW", "180"))
# 窗口内达到 annoyed_at 次开始不耐烦，达到 angry_at 次真正生气并保持 anger_seconds 秒。
QQ_POKE_ANNOYED_AT = int(os.getenv("QQ_POKE_ANNOYED_AT", "3"))
QQ_POKE_ANGRY_AT = int(os.getenv("QQ_POKE_ANGRY_AT", "6"))
QQ_POKE_ANGER_SECONDS = int(os.getenv("QQ_POKE_ANGER_SECONDS", "600"))
# 是否允许回戳，以及同一会话两次回戳的最小间隔（秒）。
QQ_POKE_BACK = os.getenv("QQ_POKE_BACK", "true").lower() in ("true", "1", "yes")
QQ_POKE_BACK_COOLDOWN = int(os.getenv("QQ_POKE_BACK_COOLDOWN", "2"))

# ── 日记 ──────────────────────────────────────────────────
# 按现实日期归档对话中出现的重大事项，并提供 /日记 手动增删与回看。
QQ_DIARY_ENABLED = os.getenv("QQ_DIARY_ENABLED", "true").lower() in ("true", "1", "yes")
QQ_DIARY_DB = os.getenv("QQ_DIARY_DB", os.path.join(QQ_BOT_PERSIST_DIR, "diary.db"))
# 显著度阈值：低于它的日常琐事不入日记，避免流水账。
QQ_DIARY_SIGNIFICANCE_THRESHOLD = float(os.getenv("QQ_DIARY_SIGNIFICANCE_THRESHOLD", "0.45"))
QQ_DIARY_MAX_ENTRIES = int(os.getenv("QQ_DIARY_MAX_ENTRIES", "4000"))
QQ_DIARY_RETENTION_DAYS = int(os.getenv("QQ_DIARY_RETENTION_DAYS", "0"))  # 0 = 永久保留
QQ_DIARY_CONTEXT_DAYS = int(os.getenv("QQ_DIARY_CONTEXT_DAYS", "3"))
QQ_DIARY_CONTEXT_CHARS = int(os.getenv("QQ_DIARY_CONTEXT_CHARS", "700"))
QQ_DIARY_ANNIVERSARY_DAYS = int(os.getenv("QQ_DIARY_ANNIVERSARY_DAYS", "365"))
QQ_DIARY_EXPORT_DIR = os.getenv(
    "QQ_DIARY_EXPORT_DIR", os.path.join(QQ_BOT_PERSIST_DIR, "diary_exports")
)

# ── B站链接自动总结 ────────────────────────────────────────
# 群里有人转发 B站视频时，她用公开接口抓标题/简介/标签/热评，再写一条总结或感想。
# BILI_SESSDATA 只用来读字幕（人工CC或AI字幕）；留空时只用免登录素材，功能照常可用。
BILI_DIGEST_ENABLED = os.getenv("BILI_DIGEST_ENABLED", "true").lower() in ("true", "1", "yes")
BILI_DIGEST_FILE = os.getenv(
    "BILI_DIGEST_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "bili_digest.json")
)
# random = 每次随机二选一（总结/感想）；summary / impression 固定一种
BILI_DIGEST_MODE = os.getenv("BILI_DIGEST_MODE", "random").strip().lower()
BILI_DIGEST_COOLDOWN = max(0, int(os.getenv("BILI_DIGEST_COOLDOWN", "600")))
BILI_DIGEST_HOURLY_MAX = max(1, int(os.getenv("BILI_DIGEST_HOURLY_MAX", "3")))
BILI_DIGEST_PRIVATE_ENABLED = os.getenv(
    "BILI_DIGEST_PRIVATE_ENABLED", "true"
).lower() in ("true", "1", "yes")
# 单条消息最多处理几个视频，避免有人一次甩一堆链接
BILI_DIGEST_MAX_LINKS = max(1, int(os.getenv("BILI_DIGEST_MAX_LINKS", "1")))
# 输出长度上限（汉字数）；只影响提示词和兜底截断
BILI_DIGEST_MAX_CHARS = max(80, int(os.getenv("BILI_DIGEST_MAX_CHARS", "400")))
# 同一个视频在这个天数内只总结一次
BILI_DIGEST_RETENTION_DAYS = max(1, int(os.getenv("BILI_DIGEST_RETENTION_DAYS", "30")))
BILI_DIGEST_MAX_RECORDS = max(50, int(os.getenv("BILI_DIGEST_MAX_RECORDS", "2000")))
BILI_DIGEST_TIMEOUT = max(5, int(os.getenv("BILI_DIGEST_TIMEOUT", "20")))
BILI_DIGEST_MAX_COMMENTS = max(0, int(os.getenv("BILI_DIGEST_MAX_COMMENTS", "6")))
# 可选：B站登录态。只填 SESSDATA 即可拿到字幕（人工CC或AI字幕）。
BILI_SESSDATA = os.getenv("BILI_SESSDATA", "").strip()
# 可选：完整 cookie 串（buvid3 等），用于绕开风控；留空即可
BILI_COOKIE = os.getenv("BILI_COOKIE", "").strip()

# ── B站自主巡查（主动上B站挑视频，在评论区 @ 主人） ─────────────
# 注意：这是写操作，默认关闭；必须配置她自己的B站小号完整 Cookie 和主人的B站账号才生效。
# BILI_WATCH_COOKIE 形如 "SESSDATA=...; bili_jct=...; DedeUserID=...; buvid3=..."，
# 只放在本机 .env，不要提交、不要发给别人。
BILI_WATCH_ENABLED = os.getenv("BILI_WATCH_ENABLED", "false").lower() in ("true", "1", "yes")
BILI_WATCH_FILE = os.getenv(
    "BILI_WATCH_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "bili_watch.json")
)
BILI_WATCH_REPORT_FILE = os.getenv(
    "BILI_WATCH_REPORT_FILE", os.path.join(QQ_BOT_PERSIST_DIR, "bili_watch_report.jsonl")
)
# popular = B站热门榜；ranking = 排行榜
BILI_WATCH_SOURCE = os.getenv("BILI_WATCH_SOURCE", "popular").strip().lower()
# 每轮候选池大小
BILI_WATCH_POOL_SIZE = max(1, int(os.getenv("BILI_WATCH_POOL_SIZE", "20")))
# 每轮最多读几条字幕（决定模型调用成本）
BILI_WATCH_MAX_SUBTITLES = max(1, int(os.getenv("BILI_WATCH_MAX_SUBTITLES", "5")))
# 每轮最多发几条评论
BILI_WATCH_MAX_PER_ROUND = max(1, min(5, int(os.getenv("BILI_WATCH_MAX_PER_ROUND", "1"))))
# 每天最多发几条评论
BILI_WATCH_DAILY_MAX = max(1, int(os.getenv("BILI_WATCH_DAILY_MAX", "1")))
# 后台检查间隔（秒）与两轮之间的最短间隔（秒）
BILI_WATCH_CHECK_INTERVAL = max(60, int(os.getenv("BILI_WATCH_CHECK_INTERVAL", "1800")))
BILI_WATCH_MIN_GAP = max(0, int(os.getenv("BILI_WATCH_MIN_GAP", "21600")))
# 允许运行的本地时间段，逗号分隔；留空 = 全天
BILI_WATCH_ALLOWED_HOURS = os.getenv("BILI_WATCH_ALLOWED_HOURS", "18-23").strip()
# 评论正文（不含 @ 前缀）最多多少汉字
BILI_WATCH_MAX_CHARS = max(80, int(os.getenv("BILI_WATCH_MAX_CHARS", "220")))
# 只看最近多少小时内发布的视频（0 = 不过滤）
BILI_WATCH_MAX_AGE_HOURS = max(0, int(os.getenv("BILI_WATCH_MAX_AGE_HOURS", "72")))
# 视频时长过滤（秒，0 = 不限）
BILI_WATCH_MIN_DURATION = max(0, int(os.getenv("BILI_WATCH_MIN_DURATION", "60")))
BILI_WATCH_MAX_DURATION = max(0, int(os.getenv("BILI_WATCH_MAX_DURATION", "1800")))
BILI_WATCH_MIN_VIEWS = max(0, int(os.getenv("BILI_WATCH_MIN_VIEWS", "0")))
BILI_WATCH_RETENTION_DAYS = max(1, int(os.getenv("BILI_WATCH_RETENTION_DAYS", "30")))
BILI_WATCH_MAX_RECORDS = max(50, int(os.getenv("BILI_WATCH_MAX_RECORDS", "2000")))
# 她自己的B站小号完整 Cookie（只用于巡查读取字幕和发评论）
BILI_WATCH_COOKIE = os.getenv("BILI_WATCH_COOKIE", "").strip()
# B站链接自动总结也需要登录才能读到 AI 字幕；如果没单独配置 BILI_COOKIE，
# 就复用她自己的小号登录态（只用于读取，不会拿这个 Cookie 去发评论）。
if not BILI_COOKIE and BILI_WATCH_COOKIE:
    BILI_COOKIE = BILI_WATCH_COOKIE
# 主人自己的B站账号：昵称必须与B站显示名一致，用于评论里的 @
BILI_WATCH_OWNER_MID = os.getenv("BILI_WATCH_OWNER_MID", "").strip()
BILI_WATCH_OWNER_NAME = os.getenv("BILI_WATCH_OWNER_NAME", "").strip()
# true = 只挑视频、写报告，不发评论（正式跑之前可以先预览）
BILI_WATCH_DRY_RUN = os.getenv("BILI_WATCH_DRY_RUN", "false").lower() in ("true", "1", "yes")
BILI_WATCH_TIMEOUT = max(5, int(os.getenv("BILI_WATCH_TIMEOUT", "20")))

# ── B站视频本地语音转写（无字幕视频的内容兜底） ─────────────
# 视频没有人工 CC / AI 字幕时，下载音频并用本机 faster-whisper 转写后再总结。
# 模型和依赖已随项目提供；默认关闭，配置 BILI_ASR_ENABLED=true 才启用。
BILI_ASR_ENABLED = os.getenv("BILI_ASR_ENABLED", "false").lower() in ("true", "1", "yes")
BILI_ASR_MODEL_DIR = os.getenv("BILI_ASR_MODEL_DIR", "./whisper_models/small").strip()
# auto = 先试 CUDA，不行再退回 CPU；也可以固定成 cuda / cpu
BILI_ASR_DEVICE = os.getenv("BILI_ASR_DEVICE", "auto").strip().lower()
# 留空 = CUDA 用 float16、CPU 用 int8；一般不用改
BILI_ASR_COMPUTE_TYPE = os.getenv("BILI_ASR_COMPUTE_TYPE", "").strip()
# 只转写前多少秒音频，避免长视频拖慢 QQ 回复
BILI_ASR_MAX_SECONDS = max(30, int(os.getenv("BILI_ASR_MAX_SECONDS", "600")))
BILI_ASR_MAX_CHARS = max(200, int(os.getenv("BILI_ASR_MAX_CHARS", "4000")))
BILI_ASR_TIMEOUT = max(10, int(os.getenv("BILI_ASR_TIMEOUT", "120")))

# ── 原生 Windows 桌面 Agent ───────────────────────────────
# 核心进程与 WPF 窗口通过命名管道通信。桌面状态单独存放，长期记忆和
# 活动账本仍与 QQ 侧共享，避免两个进程同时改写同一个 JSON 状态文件。
DESKTOP_AGENT_ENABLED = os.getenv("DESKTOP_AGENT_ENABLED", "true").lower() in ("true", "1", "yes")
DESKTOP_AGENT_DATA_DIR = os.getenv("DESKTOP_AGENT_DATA_DIR", "./agent_sessions")
DESKTOP_AGENT_PIPE_NAME = os.getenv("DESKTOP_AGENT_PIPE_NAME", "unnameko-agent-v1").strip()
DESKTOP_AGENT_RUNTIME_DB = os.getenv(
    "DESKTOP_AGENT_RUNTIME_DB", os.path.join(DESKTOP_AGENT_DATA_DIR, "agent_runtime.db")
)
DESKTOP_AGENT_LIFE_FILE = os.getenv(
    "DESKTOP_AGENT_LIFE_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "life_state.json")
)
DESKTOP_AGENT_BEHAVIOR_FILE = os.getenv(
    "DESKTOP_AGENT_BEHAVIOR_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "behavior.json")
)
DESKTOP_AGENT_SESSION_FILE = os.getenv(
    "DESKTOP_AGENT_SESSION_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "desktop_owner.json")
)
DESKTOP_AGENT_PROACTIVE_FILE = os.getenv(
    "DESKTOP_AGENT_PROACTIVE_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "desktop_proactive.json")
)
DESKTOP_AGENT_PROACTIVE_BUDGET = max(
    1, min(8, int(os.getenv("DESKTOP_AGENT_PROACTIVE_BUDGET", "3")))
)
DESKTOP_AGENT_PROACTIVE_STYLE_ENABLED = os.getenv(
    "DESKTOP_AGENT_PROACTIVE_STYLE_ENABLED", "true"
).lower() in ("true", "1", "yes")
DESKTOP_AGENT_PROACTIVE_STYLE_TIMEOUT = max(
    3, min(20, int(os.getenv("DESKTOP_AGENT_PROACTIVE_STYLE_TIMEOUT", "8")))
)
DESKTOP_AGENT_PROJECTS_FILE = os.getenv(
    "DESKTOP_AGENT_PROJECTS_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "desktop_projects.json")
)
DESKTOP_AGENT_HEARTBEAT_INTERVAL = max(
    10, int(os.getenv("DESKTOP_AGENT_HEARTBEAT_INTERVAL", "30"))
)
DESKTOP_AGENT_RESPONSE_TIMEOUT = max(
    15, int(os.getenv("DESKTOP_AGENT_RESPONSE_TIMEOUT", "45"))
)
DESKTOP_AGENT_PLANNING_TIMEOUT = max(
    30, int(os.getenv("DESKTOP_AGENT_PLANNING_TIMEOUT", "90"))
)
DESKTOP_AGENT_WORKSPACE_DIR = os.getenv("DESKTOP_AGENT_WORKSPACE_DIR", "./agent_workspace")
DESKTOP_AGENT_AUTONOMY_FILE = os.getenv(
    "DESKTOP_AGENT_AUTONOMY_FILE", os.path.join(DESKTOP_AGENT_DATA_DIR, "desktop_autonomy.json")
)
DESKTOP_AGENT_DRAFTS_DIR = os.getenv(
    "DESKTOP_AGENT_DRAFTS_DIR", os.path.join(DESKTOP_AGENT_WORKSPACE_DIR, "unnameko_drafts")
)
DESKTOP_AGENT_APPROVAL_TTL = max(
    60, int(os.getenv("DESKTOP_AGENT_APPROVAL_TTL", "900"))
)
WORLD_BOOK_ENABLED = os.getenv("WORLD_BOOK_ENABLED", "true").lower() in ("true", "1", "yes")
WORLD_BOOK_DIR = os.getenv("WORLD_BOOK_DIR", os.path.join(QQ_WORKSPACE_DIR, "worldbooks"))
WORLD_BOOK_DB = os.getenv("WORLD_BOOK_DB", os.path.join(QQ_BOT_PERSIST_DIR, "worldbooks.db"))
WORLD_BOOK_QDRANT_URL = os.getenv("WORLD_BOOK_QDRANT_URL", "http://127.0.0.1:6333")
WORLD_BOOK_QDRANT_COLLECTION = os.getenv("WORLD_BOOK_QDRANT_COLLECTION", "unnameko_worldbooks_bge_zh")
WORLD_BOOK_EMBED_MODEL = os.getenv("WORLD_BOOK_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
WORLD_BOOK_EMBED_DEVICE = os.getenv("WORLD_BOOK_EMBED_DEVICE", "cpu")
WORLD_BOOK_MODEL_CACHE = os.getenv(
    "WORLD_BOOK_MODEL_CACHE", os.path.join(QQ_WORKSPACE_DIR, "embedding_models")
)
WORLD_BOOK_MODEL_SOURCE = os.getenv("WORLD_BOOK_MODEL_SOURCE", "modelscope")
WORLD_BOOK_MODELSCOPE_MODEL = os.getenv(
    "WORLD_BOOK_MODELSCOPE_MODEL", "AI-ModelScope/bge-small-zh-v1.5"
)
WORLD_BOOK_TOP_K = int(os.getenv("WORLD_BOOK_TOP_K", "8"))
WORLD_BOOK_CONTEXT_TOKENS = int(os.getenv("WORLD_BOOK_CONTEXT_TOKENS", "1600"))
WORLD_BOOK_RULE_TOKENS = int(os.getenv("WORLD_BOOK_RULE_TOKENS", "800"))
WORLD_BOOK_RECURSION_DEPTH = int(os.getenv("WORLD_BOOK_RECURSION_DEPTH", "3"))
WORLD_BOOK_GLOBAL_SOURCE = os.getenv("WORLD_BOOK_GLOBAL_SOURCE", "unnameko_daily.yaml").strip()
WORLD_BOOK_GLOBAL_NAME = os.getenv("WORLD_BOOK_GLOBAL_NAME", "日常").strip()
WORLD_BOOK_PRELOAD = os.getenv("WORLD_BOOK_PRELOAD", "true").lower() in ("true", "1", "yes")
WORLD_BOOK_PRELOAD_BACKGROUND = os.getenv("WORLD_BOOK_PRELOAD_BACKGROUND", "true").lower() in (
    "true", "1", "yes"
)
# ── 世界书向量库（Qdrant）自启 ──────────────────────────────
# 她启动、世界书预热时如果 Qdrant 没在跑，就自动把 Docker Desktop 引擎和
# qdrant 容器拉起来，而不是每轮都默默降级成关键词检索。
# 只对本地 Qdrant 生效；WORLD_BOOK_QDRANT_URL 指向别的机器时只做健康检查。
WORLD_BOOK_QDRANT_AUTOSTART = os.getenv("WORLD_BOOK_QDRANT_AUTOSTART", "true").lower() in (
    "true", "1", "yes"
)
WORLD_BOOK_QDRANT_AUTOSTART_TIMEOUT = max(
    15, int(os.getenv("WORLD_BOOK_QDRANT_AUTOSTART_TIMEOUT", "180"))
)
WORLD_BOOK_QDRANT_DOCKER_CONTAINER = os.getenv(
    "WORLD_BOOK_QDRANT_DOCKER_CONTAINER", "unnameko-qdrant"
).strip()
_PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
WORLD_BOOK_QDRANT_COMPOSE_FILE = os.getenv(
    "WORLD_BOOK_QDRANT_COMPOSE_FILE",
    os.path.join(_PROJECT_ROOT, "infra", "qdrant", "compose.yaml"),
)
WORLD_BOOK_QDRANT_START_DOCKER_DESKTOP = os.getenv(
    "WORLD_BOOK_QDRANT_START_DOCKER_DESKTOP", "true"
).lower() in ("true", "1", "yes")
WORLD_BOOK_QDRANT_DOCKER_DESKTOP_PATH = os.getenv(
    "WORLD_BOOK_QDRANT_DOCKER_DESKTOP_PATH", ""
).strip()
# ── 图片识别（DeepSeek v4.1 原生读图，不依赖任何本地部署）──────────
# 图片直接以 image_url 数据块发给 DeepSeek 多模态接口，本机不再需要
# Ollama / PaddleOCR / 显存门控。
# 注意：当前 API 只有 deepseek-flash 支持图片输入；deepseek-v4-pro 会返回
# “无法查看图片”，不要把它配成 VISION_MODEL。
VISION_ENABLED = os.getenv("VISION_ENABLED", "true").lower() in ("true", "1", "yes")
VISION_API_BASE_URL = os.getenv("VISION_API_BASE_URL", DEEPSEEK_BASE_URL).rstrip("/")
VISION_API_KEY = os.getenv("VISION_API_KEY", "") or DEEPSEEK_API_KEY
VISION_MODEL = normalize_model_name(os.getenv("VISION_MODEL", DEEPSEEK_MODEL))
VISION_CACHE_DIR = os.getenv("VISION_CACHE_DIR", os.path.join(QQ_WORKSPACE_DIR, "vision_cache"))
VISION_CACHE_DB = os.getenv("VISION_CACHE_DB", os.path.join(QQ_BOT_PERSIST_DIR, "vision_cache.db"))
VISION_MAX_BYTES = int(os.getenv("VISION_MAX_BYTES", str(10 * 1024 * 1024)))
VISION_MAX_PIXELS = int(os.getenv("VISION_MAX_PIXELS", "20000000"))
VISION_MAX_EDGE = int(os.getenv("VISION_MAX_EDGE", "1280"))
VISION_MAX_IMAGES = max(1, int(os.getenv("VISION_MAX_IMAGES", "3")))
VISION_TIMEOUT = int(os.getenv("VISION_TIMEOUT", "120"))
# 读图模型的思考过程会先占用 token，预算太小会导致正文还没输出就被截断。
VISION_MAX_TOKENS = max(512, int(os.getenv("VISION_MAX_TOKENS", "2400")))
# ── 图片强加载（先发图、再单独让她看）──────────────────────
# 当前消息没带图时，回查最近聊天记录里最后一张图再识别；
# 避免她回"没看到图"。
QQ_VISION_STRONG_LOAD = os.getenv("QQ_VISION_STRONG_LOAD", "true").lower() in ("true", "1", "yes")
# 只加载这个时间窗口内的历史图片（秒），太旧的不算"刚才发的图"。
QQ_VISION_STRONG_LOAD_AGE = int(os.getenv("QQ_VISION_STRONG_LOAD_AGE", "21600"))
# 一次强加载最多识别几张（默认 1 张：最近那张）。
QQ_VISION_STRONG_LOAD_IMAGES = max(1, int(os.getenv("QQ_VISION_STRONG_LOAD_IMAGES", "1")))
# 回查最近多少条消息来寻找图片。
QQ_VISION_STRONG_LOAD_SCAN = max(5, int(os.getenv("QQ_VISION_STRONG_LOAD_SCAN", "40")))

# ── ComfyUI / Z-Image 图片生成 ────────────────────────────
IMAGE_GEN_ENABLED = os.getenv("IMAGE_GEN_ENABLED", "true").lower() in ("true", "1", "yes")
IMAGE_GEN_COMFYUI_URL = os.getenv("IMAGE_GEN_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
IMAGE_GEN_WORKFLOW_FILE = os.getenv(
    "IMAGE_GEN_WORKFLOW_FILE", "./comfy_workflows/zimage_api.json"
)
IMAGE_GEN_OUTPUT_DIR = os.getenv("IMAGE_GEN_OUTPUT_DIR", "./generated_images")
IMAGE_GEN_TIMEOUT = max(30, int(os.getenv("IMAGE_GEN_TIMEOUT", "300")))
IMAGE_GEN_QUEUE_WAIT = max(1, int(os.getenv("IMAGE_GEN_QUEUE_WAIT", "300")))
IMAGE_GEN_MAX_EDGE = max(512, int(os.getenv("IMAGE_GEN_MAX_EDGE", "1536")))
IMAGE_GEN_MAX_PIXELS = max(512 * 512, int(os.getenv("IMAGE_GEN_MAX_PIXELS", str(1536 * 1024))))
IMAGE_GEN_MAX_BYTES = max(
    1024 * 1024, int(os.getenv("IMAGE_GEN_MAX_BYTES", str(10 * 1024 * 1024)))
)
IMAGE_GEN_POSITIVE_NODE = os.getenv("IMAGE_GEN_POSITIVE_NODE", "6")
IMAGE_GEN_NEGATIVE_NODE = os.getenv("IMAGE_GEN_NEGATIVE_NODE", "7")
IMAGE_GEN_SAMPLER_NODE = os.getenv("IMAGE_GEN_SAMPLER_NODE", "3")
IMAGE_GEN_SIZE_NODE = os.getenv("IMAGE_GEN_SIZE_NODE", "13")
IMAGE_GEN_OUTPUT_NODE = os.getenv("IMAGE_GEN_OUTPUT_NODE", "9")
# 连不上 ComfyUI 时是否自动拉起本机便携版（隐藏窗口）。首次启动要加载依赖和模型，
# 所以等待上限默认给足；用 .env 的 IMAGE_GEN_COMFYUI_HOME 指向便携版根目录。
IMAGE_GEN_AUTO_START = os.getenv("IMAGE_GEN_AUTO_START", "true").lower() in ("true", "1", "yes")
IMAGE_GEN_COMFYUI_HOME = os.getenv("IMAGE_GEN_COMFYUI_HOME", "").strip()
IMAGE_GEN_START_TIMEOUT = max(30, int(os.getenv("IMAGE_GEN_START_TIMEOUT", "300")))
# 只允许主人通过自然语言触发画图；默认关闭（群友也可以请求）。
IMAGE_GEN_OWNER_ONLY = os.getenv("IMAGE_GEN_OWNER_ONLY", "false").lower() in ("true", "1", "yes")
GPT_SOVITS_API = os.getenv("GPT_SOVITS_API", "http://127.0.0.1:9880")
GPT_SOVITS_REF_AUDIO = os.getenv("GPT_SOVITS_REF_AUDIO", "")
GPT_SOVITS_PROMPT_TEXT = os.getenv("GPT_SOVITS_PROMPT_TEXT", "")

# ── 搜索引擎 API 配置 ──────────────────────────────────────
# 可选值: auto | deepseek | bing_html | bing | brave | searxng | duckduckgo
#   auto      = DeepSeek Search 优先，失败回退 bing_html → [Bing API] → [Brave]
#               → DuckDuckGo → SearXNG
#   deepseek  = DeepSeek 官方自研搜索引擎（与模型共用 API Key，按成功请求计费）
#   bing_html = cn.bing.com 的 HTML 结果页，免 API Key，国内网络可达
#   bing/brave = 需要 API Key；searxng/duckduckgo = 免费，但在部分网络会被重置连接
SEARCH_API_TYPE = os.getenv("SEARCH_API_TYPE", "auto")
# DeepSeek 官方 Search / Fetch API（复用 DEEPSEEK_API_KEY）：
#   Search: POST {base}/v1/tools/search   Fetch: POST {base}/v1/tools/fetch
#   计费：每 1000 次成功请求 5 元；失败/无结果/超时不计费；Search 100 QPS、Fetch 25 QPS。
DEEPSEEK_SEARCH_API_KEY = os.getenv("DEEPSEEK_SEARCH_API_KEY", "") or DEEPSEEK_API_KEY
DEEPSEEK_SEARCH_BASE_URL = os.getenv("DEEPSEEK_SEARCH_BASE_URL", DEEPSEEK_BASE_URL).rstrip("/")
# 网页抓取引擎: auto（DeepSeek Fetch 优先，失败回退本地 HTML 解析）| deepseek | local
WEB_FETCH_ENGINE = os.getenv("WEB_FETCH_ENGINE", "auto").strip().lower()
# Bing Search API（需要 Azure + 银行卡）
BING_SEARCH_API_KEY = os.getenv("BING_SEARCH_API_KEY", "")
BING_SEARCH_ENDPOINT = os.getenv("BING_SEARCH_ENDPOINT", "https://api.bing.microsoft.com/v7.0/search")
# Brave Search API（仅需邮箱注册: https://brave.com/search/api/ → Free Plan）
BRAVE_SEARCH_API_KEY = os.getenv("BRAVE_SEARCH_API_KEY", "")
# SearXNG 自托管实例（留空则自动使用公共实例）
SEARXNG_URL = os.getenv("SEARXNG_URL", "")
# 搜索结果数量
SEARCH_RESULT_COUNT = int(os.getenv("SEARCH_RESULT_COUNT", "5"))

# ── 微信 Bot 配置（ClawBot 官方插件） ─────────────────────
# API 基地址（默认使用微信 iLink 云 API）
WECHAT_BOT_API_BASE = os.getenv("WECHAT_BOT_API_BASE", "https://ilinkai.weixin.qq.com")
# Bot Token（扫码登录后获得，存储在 .env 中）
WECHAT_BOT_TOKEN = os.getenv("WECHAT_BOT_TOKEN", "")
# 微信机器人名称（用于 system prompt）
WECHAT_BOT_NAME = os.getenv("WECHAT_BOT_NAME", "未名子")
# 创造者微信 ID（格式: user@im.wechat）
WECHAT_CREATOR_ID = os.getenv("WECHAT_CREATOR_ID", "")
# 微信消息最大长度（字节）
WECHAT_MSG_MAX_LEN = int(os.getenv("WECHAT_MSG_MAX_LEN", "2000"))
