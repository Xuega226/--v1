"""按现实日期归档的日记：记录对话中出现的重大事项。

设计要点：

- **现实日期为准**：每条日记都带 `day`（本地 `YYYY-MM-DD`）与 `occurred_at`，
  不是"第几天"，所以跨月跨年、补记、周年回看都成立。
- **规则抽取，不额外烧 token**：用高精度关键词表识别考试、面试、体检、搬家、
  生日、纪念日、离别等重大事项，按类别权重 + 时间标记 + 情绪强度算显著度，
  只有过阈值的才入日记，避免流水账。
- **只记她看到的事**：抽取源是进来的人类消息，模型自己生成的回复不参与抽取，
  否则幻觉也会被写进日记。
- **隐私分级不越界**：每条记录 `privacy` 与 `scope_id`。私聊内容标记为 private，
  群聊上下文渲染时不会带出私聊内容，群友也看不到别人的私密条目。
- **幂等**：同一个人同一天重复出现同一件事只记一条。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
import hashlib
import os
import re
import sqlite3
from typing import Any, Iterator

from atomic_io import atomic_write_json

_PRIVACY_ORDER = {"private": 0, "relationship": 1, "public": 2}

# 类别权重：越高越像"重大事项"。
_CATEGORY_WEIGHT = {
    "milestone": 0.86,
    "health": 0.84,
    "relationship": 0.82,
    "exam": 0.80,
    "work": 0.78,
    "career": 0.80,
    "travel": 0.74,
    "loss": 0.80,
    "family": 0.78,
    "achievement": 0.76,
    "finance": 0.74,
    "emotion": 0.62,
    "daily": 0.40,
}

# 每类别的触发词。命中越"硬"的词权重越高（第一项最硬）。
_CATEGORY_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("milestone", ("生日", "纪念日", "周年", "结婚", "订婚", "领证", "毕业", "入学", "退休", "满月")),
    ("exam", ("考试", "高考", "中考", "考研", "考公", "考编", "面试", "笔试", "复试", "答辩",
              "录取", "上岸", "成绩", "分数", "挂科", "保研", "期末考", "资格证", "四六级")),
    ("career", ("入职", "转正", "升职", "加薪", "涨薪", "跳槽", "离职", "辞职", "被裁", "裁员",
                "创业", "融资", "签合同", "offer", "录用")),
    ("health", ("生病", "住院", "手术", "确诊", "复发", "化疗", "骨折", "受伤", "发烧", "抑郁",
                "焦虑症", "失眠", "吃药", "复查", "体检", "怀孕", "流产")),
    ("relationship", ("表白", "告白", "在一起", "分手", "复合", "离婚", "结婚", "吵架",
                      "和好", "异地", "暗恋", "相亲", "求婚", "出轨")),
    ("loss", ("去世", "离世", "走了", "过世", "葬礼", "白事", "安乐死", "没了", "逝世")),
    ("family", ("搬家", "搬到", "新房", "买房", "装修", "生孩子", "宝宝", "父母", "家里出事",
                "接爸妈", "回老家")),
    ("travel", ("旅行", "旅游", "出差", "飞往", "回国", "出国", "留学", "签证", "蜜月")),
    ("achievement", ("获奖", "得奖", "第一名", "冠军", "发表", "论文", "专利", "晋升", "拿了奖",
                     "通过了", "成功", "夺冠")),
    ("finance", ("中奖", "赚了", "亏了", "欠债", "还债", "贷款", "赔偿", "被骗", "投资")),
    ("emotion", ("崩溃", "想哭", "太难了", "撑不住", "好开心", "太幸福", "很痛苦", "绝望", "委屈")),
)

_COMPILED_PATTERNS = tuple(
    (category, re.compile("|".join(re.escape(word) for word in words)))
    for category, words in _CATEGORY_PATTERNS
)

# 时间标记：出现具体日期/时间锚点时更值得记。
_TIME_MARKER_RE = re.compile(
    r"今天|明天|后天|昨天|前天|这周|下周|上周|这个月|下个月|今年|明年|去年|"
    r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{4}\s*年|\d{1,2}[:：]\d{2}|"
    r"周[一二三四五六日天]|星期[一二三四五六日天]|过几天|下个?礼拜"
)
_DATE_STAMP_RE = re.compile(r"(?P<year>\d{4})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]?")
_MONTH_DAY_RE = re.compile(r"(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]")

_EMOTION_RE = re.compile(
    r"好开心|太开心|特别开心|幸福|太好了|激动|紧张|害怕|担心|难过|伤心|崩溃|哭了|"
    r"委屈|生气|愤怒|松了口?气|压力|焦虑|感动|舍不得"
)

# 明确的"值得记住"指令。
_EXPLICIT_RE = re.compile(r"记住|记下来|别忘了|纪念一下|留个念|重要|第一次|最后一次")

_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_WHITESPACE_RE = re.compile(r"\s+")
_DIGEST_NOISE_RE = re.compile(r"[^\w\u4e00-\u9fff]+")

MAX_SUMMARY_CHARS = 120


@dataclass(frozen=True)
class DiaryEntry:
    entry_id: str
    day: str
    occurred_at: float
    subject_id: str
    scope_id: str
    category: str
    summary: str
    significance: float
    privacy: str
    source: str
    nickname: str
    pinned: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def local_day(now: float | None = None) -> str:
    """本地现实日期（YYYY-MM-DD）。日记一律以它归档。"""
    moment = datetime.fromtimestamp(float(now)) if now is not None else datetime.now()
    return moment.strftime("%Y-%m-%d")


def _digest(text: str) -> str:
    normalized = _DIGEST_NOISE_RE.sub("", text or "")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]


class DiaryManager:
    """按现实日期记录的日记，带规则抽取与按日/按人查询。"""

    def __init__(
        self,
        db_path: str,
        *,
        enabled: bool = True,
        significance_threshold: float = 0.45,
        max_entries: int = 4000,
        retention_days: int = 0,
        context_days: int = 3,
        context_chars: int = 700,
        anniversary_days: int = 365,
    ):
        self.path = os.path.abspath(db_path)
        self.enabled = bool(enabled)
        self.significance_threshold = max(0.0, min(1.0, float(significance_threshold)))
        self.max_entries = max(50, int(max_entries))
        self.retention_days = max(0, int(retention_days))
        self.context_days = max(1, int(context_days))
        self.context_chars = max(200, int(context_chars))
        self.anniversary_days = max(30, int(anniversary_days))
        if self.enabled:
            self._initialize()

    # ── 存储 ─────────────────────────────────────────────

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """打开一次操作的独立连接，正常与异常路径都显式关闭。

        SQLite 的事务上下文（``with connection``）只负责 commit/rollback，
        不会 close。Windows 上未关闭的连接会一直持有数据库文件句柄，导致
        测试清理临时目录时报 WinError32。这里在 ``finally`` 中关闭连接；
        若连接设置（row_factory/PRAGMA）失败，已创建的连接同样会被关闭。
        """
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 10000")
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS diary_entries (
                    entry_id TEXT PRIMARY KEY,
                    dedupe_key TEXT NOT NULL,
                    day TEXT NOT NULL,
                    occurred_at REAL NOT NULL,
                    subject_id TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    significance REAL NOT NULL,
                    privacy TEXT NOT NULL,
                    source TEXT NOT NULL,
                    nickname TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_diary_dedupe ON diary_entries(dedupe_key)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_diary_day ON diary_entries(day DESC, significance DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_diary_subject ON diary_entries(subject_id, day DESC)"
            )

    # ── 抽取 ─────────────────────────────────────────────

    def extract(self, text: str, limit: int = 2) -> list[dict[str, Any]]:
        """从一条人类消息里抽出重大事项候选（不落库）。"""
        text = str(text or "").strip()
        if not text:
            return []
        candidates: list[dict[str, Any]] = []
        seen_digests: set[str] = set()
        seen_categories: set[str] = set()

        for sentence in _SENTENCE_SPLIT_RE.split(text):
            sentence = _WHITESPACE_RE.sub(" ", sentence).strip()
            if len(sentence) < 4:
                continue
            hits = [(category, pattern.search(sentence)) for category, pattern in _COMPILED_PATTERNS]
            hits = [(category, match) for category, match in hits if match]
            if not hits:
                continue
            # 取权重最高的类别作为主类别，其余命中作为加权证据。
            hits.sort(key=lambda item: _CATEGORY_WEIGHT.get(item[0], 0.5), reverse=True)
            category = hits[0][0]
            # 同一条消息里同一类别只保留信息量最大的那句，避免"拿到offer"和
            # "下周一入职"被拆成两条貌似独立的事件。
            if category in seen_categories:
                continue
            summary = self._summarize(sentence)
            fingerprint = _digest(summary)
            if fingerprint in seen_digests:
                continue
            seen_digests.add(fingerprint)
            seen_categories.add(category)
            candidates.append({
                "category": category,
                "summary": summary,
                "significance": self._score(sentence, hits),
                "fingerprint": fingerprint,
            })

        candidates.sort(key=lambda item: item["significance"], reverse=True)
        return candidates[:max(1, int(limit))]

    @staticmethod
    def _summarize(sentence: str) -> str:
        summary = sentence.strip()
        if len(summary) > MAX_SUMMARY_CHARS:
            summary = summary[: MAX_SUMMARY_CHARS - 1] + "…"
        return summary

    @staticmethod
    def _score(sentence: str, hits: list[tuple[str, re.Match]]) -> float:
        base = max(_CATEGORY_WEIGHT.get(category, 0.5) for category, _ in hits)
        score = base
        score += 0.04 * (len(hits) - 1)                      # 多重命中
        if _TIME_MARKER_RE.search(sentence):
            score += 0.06                                    # 带现实时间锚点
        if _DATE_STAMP_RE.search(sentence) or _MONTH_DAY_RE.search(sentence):
            score += 0.04
        if _EMOTION_RE.search(sentence):
            score += 0.05
        if _EXPLICIT_RE.search(sentence):
            score += 0.08
        return max(0.0, min(1.0, score))

    @staticmethod
    def _resolve_preferred_day(text: str, default_day: str) -> tuple[str, bool]:
        """把句子里的绝对日期解析成归档日；解析不到就用今天。

        返回 (day, 是否为过去日期)。只在明确写了完整年月日或月日时生效。
        """
        stamp = _DATE_STAMP_RE.search(text)
        if stamp:
            try:
                moment = datetime(
                    int(stamp.group("year")), int(stamp.group("month")), int(stamp.group("day"))
                )
            except ValueError:
                return default_day, False
        else:
            partial = _MONTH_DAY_RE.search(text)
            if not partial:
                return default_day, False
            try:
                moment = datetime(
                    datetime.now().year, int(partial.group("month")), int(partial.group("day"))
                )
            except ValueError:
                return default_day, False
        resolved = moment.strftime("%Y-%m-%d")
        return resolved, resolved < default_day

    # ── 写入 ─────────────────────────────────────────────

    def observe_message(
        self,
        *,
        text: str,
        subject_id: str | int,
        scope_id: str,
        nickname: str = "",
        is_owner: bool = False,
        surface: str = "group",
        source: str = "qq.message",
        message_id: str = "",
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """从一条对话消息中抽取并写入重大事项（静默，不产生回复）。"""
        if not self.enabled:
            return []
        text = str(text or "").strip()
        if not text:
            return []
        now = float(now) if now is not None else datetime.now().timestamp()
        today = local_day(now)
        # 群聊里群友说的事按私密处理，只有主人自己的事才允许出现在群聊上下文。
        if is_owner:
            privacy = "relationship"
        else:
            privacy = "private" if surface == "group" else "relationship"

        stored: list[dict[str, Any]] = []
        for candidate in self.extract(text):
            if candidate["significance"] < self.significance_threshold:
                continue
            day, is_past = self._resolve_preferred_day(candidate["summary"], today)
            entry = self.record(
                summary=candidate["summary"],
                subject_id=subject_id,
                scope_id=scope_id,
                category=candidate["category"],
                significance=candidate["significance"],
                privacy=privacy,
                source=source,
                nickname=nickname,
                occurred_at=now,
                day=day,
                dedupe_key=f"auto:{subject_id}:{day}:{candidate['fingerprint']}",
            )
            if entry:
                entry = dict(entry)
                entry["_past_date"] = is_past
                entry["_message_id"] = str(message_id or "")
                stored.append(entry)
        return stored

    def record(
        self,
        *,
        summary: str,
        subject_id: str | int = "self",
        scope_id: str = "owner_manual",
        category: str = "daily",
        significance: float = 0.7,
        privacy: str = "relationship",
        source: str = "owner_command",
        nickname: str = "",
        occurred_at: float | None = None,
        day: str = "",
        pinned: bool = False,
        dedupe_key: str = "",
    ) -> dict[str, Any] | None:
        """手写或抽取一条日记；重复内容返回 None。"""
        if not self.enabled:
            return None
        summary = _WHITESPACE_RE.sub(" ", str(summary or "")).strip()
        if not summary:
            raise ValueError("日记内容不能为空")
        if len(summary) > MAX_SUMMARY_CHARS * 2:
            summary = summary[: MAX_SUMMARY_CHARS * 2 - 1] + "…"
        occurred_at = float(occurred_at) if occurred_at is not None else datetime.now().timestamp()
        day = str(day or local_day(occurred_at))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError("日期格式必须是 YYYY-MM-DD")
        category = str(category or "daily")
        if category not in _CATEGORY_WEIGHT:
            category = "daily"
        privacy = privacy if privacy in _PRIVACY_ORDER else "relationship"
        dedupe_key = str(dedupe_key or f"manual:{subject_id}:{day}:{_digest(summary)}")
        entry_id = hashlib.sha1(f"{dedupe_key}:{summary}".encode("utf-8")).hexdigest()[:16]

        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO diary_entries (
                    entry_id, dedupe_key, day, occurred_at, subject_id, scope_id,
                    category, summary, significance, privacy, source, nickname,
                    pinned, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    dedupe_key,
                    day,
                    occurred_at,
                    str(subject_id),
                    str(scope_id),
                    category,
                    summary,
                    max(0.0, min(1.0, float(significance))),
                    privacy,
                    str(source)[:80],
                    _WHITESPACE_RE.sub(" ", str(nickname or ""))[:40],
                    int(bool(pinned)),
                    datetime.now().timestamp(),
                ),
            )
            inserted = cursor.rowcount > 0
            if inserted:
                self._trim(connection)
        if not inserted:
            return None
        return self._fetch_one(entry_id)

    def _trim(self, connection: sqlite3.Connection):
        if self.retention_days > 0:
            cutoff = (datetime.now() - timedelta(days=self.retention_days)).strftime("%Y-%m-%d")
            connection.execute(
                "DELETE FROM diary_entries WHERE pinned = 0 AND day < ?", (cutoff,)
            )
        row = connection.execute("SELECT COUNT(*) AS total FROM diary_entries").fetchone()
        total = int(row["total"] or 0)
        if total > self.max_entries:
            connection.execute(
                """
                DELETE FROM diary_entries WHERE entry_id IN (
                    SELECT entry_id FROM diary_entries
                    WHERE pinned = 0
                    ORDER BY significance ASC, day ASC
                    LIMIT ?
                )
                """,
                (total - self.max_entries,),
            )

    def _fetch_one(self, entry_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM diary_entries WHERE entry_id = ?", (entry_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def pin(self, entry_id: str, pinned: bool = True) -> bool:
        if not self.enabled or not entry_id:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE diary_entries SET pinned = ? WHERE entry_id = ?",
                (int(bool(pinned)), str(entry_id)),
            )
        return cursor.rowcount > 0

    def forget(self, entry_id: str) -> bool:
        if not self.enabled or not entry_id:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM diary_entries WHERE entry_id = ?", (str(entry_id),)
            )
        return cursor.rowcount > 0

    # ── 查询 ─────────────────────────────────────────────

    def day(self, day: str, *, subject_id: str | int | None = None) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        query = "SELECT * FROM diary_entries WHERE day = ?"
        params: list[Any] = [str(day)]
        if subject_id is not None:
            query += " AND subject_id = ?"
            params.append(str(subject_id))
        query += " ORDER BY significance DESC, occurred_at ASC"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def recent(
        self,
        *,
        days: int = 7,
        subject_id: str | int | None = None,
        limit: int = 20,
        minimum_privacy: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        cutoff = (datetime.now() - timedelta(days=max(1, int(days)) - 1)).strftime("%Y-%m-%d")
        query = "SELECT * FROM diary_entries WHERE day >= ?"
        params: list[Any] = [cutoff]
        if subject_id is not None:
            query += " AND subject_id = ?"
            params.append(str(subject_id))
        if minimum_privacy in _PRIVACY_ORDER:
            allowed = [name for name, level in _PRIVACY_ORDER.items() if level >= _PRIVACY_ORDER[minimum_privacy]]
            query += f" AND privacy IN ({','.join('?' for _ in allowed)})"
            params.extend(allowed)
        query += " ORDER BY day DESC, significance DESC LIMIT ?"
        params.append(max(1, min(200, int(limit))))
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def search(self, keyword: str, *, limit: int = 10, minimum_privacy: str | None = None) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        query = "SELECT * FROM diary_entries WHERE summary LIKE ?"
        params: list[Any] = [f"%{keyword}%"]
        if minimum_privacy in _PRIVACY_ORDER:
            allowed = [name for name, level in _PRIVACY_ORDER.items() if level >= _PRIVACY_ORDER[minimum_privacy]]
            query += f" AND privacy IN ({','.join('?' for _ in allowed)})"
            params.extend(allowed)
        query += " ORDER BY day DESC, significance DESC LIMIT ?"
        params.append(max(1, min(100, int(limit))))
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def _due_anniversaries(self, today: str, *, days_back: int, limit: int = 3) -> list[dict[str, Any]]:
        """往年同月同日的记录，供她自然提起（"去年今天…"）。"""
        if not self.enabled:
            return []
        try:
            current = datetime.strptime(today, "%Y-%m-%d")
        except ValueError:
            return []
        month_day = current.strftime("%m-%d")
        oldest = (current - timedelta(days=days_back)).strftime("%Y-%m-%d")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM diary_entries
                WHERE substr(day, 6, 5) = ? AND day < ? AND day >= ?
                  AND privacy != 'private'
                ORDER BY significance DESC, day DESC
                LIMIT ?
                """,
                (month_day, today, oldest, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def context(
        self,
        *,
        now: float | None = None,
        scope_id: str = "",
        subject_id: str | int = "",
        include_private: bool = True,
    ) -> str:
        """渲染喂给模型的日记上下文；群聊场景不要打开 include_private。"""
        if not self.enabled:
            return ""
        now_ts = float(now) if now is not None else datetime.now().timestamp()
        today = local_day(now_ts)
        lines: list[str] = [f"【日记·现实日期 {today}（{self._weekday_label(now_ts)}）】"]

        recent = self.recent(days=self.context_days, limit=12)
        if not include_private:
            recent = [item for item in recent if item.get("privacy") != "private"]
        if scope_id:
            # 群聊里优先本群相关；私聊上下文额外带上她自己的记录。
            recent = sorted(
                recent,
                key=lambda item: (item.get("scope_id") == scope_id, item.get("significance", 0.0)),
                reverse=True,
            )
        if recent:
            lines.append("最近记下的事：")
            for item in recent[:8]:
                marker = "★" if float(item.get("significance", 0)) >= 0.78 else "·"
                who = item.get("nickname") or ("我" if item.get("subject_id") == "self" else "")
                who_text = f"{who}：" if who else ""
                lines.append(f"- {item['day']} {marker} {who_text}{item['summary']}")
        else:
            lines.append("最近还没有新的记录。")

        anniversaries = self._due_anniversaries(today, days_back=self.anniversary_days)
        if anniversaries:
            lines.append("往年今天的记录：")
            for item in anniversaries:
                lines.append(f"- {item['day']} {item['summary']}")

        if subject_id not in ("", None):
            own = [item for item in recent if str(item.get("subject_id")) == str(subject_id)]
            if own:
                lines.append(f"与当前对话者相关：{own[0]['summary']}")

        lines.append(
            "用法：日记是真实生活记录，只用来让回应更连贯；不要逐条复述，"
            "也不要把它当成本轮必须回答的内容。"
        )
        text = "\n".join(lines)
        return text[: self.context_chars]

    @staticmethod
    def _weekday_label(now: float) -> str:
        names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
        return names[datetime.fromtimestamp(float(now)).weekday()]

    def stats(self) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "total": 0, "days": 0, "latest_day": "", "first_day": "",
                    "categories": {}, "today": 0}
        today = local_day()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       COUNT(DISTINCT day) AS days,
                       MIN(day) AS first_day,
                       MAX(day) AS latest_day,
                       SUM(CASE WHEN day = ? THEN 1 ELSE 0 END) AS today
                FROM diary_entries
                """,
                (today,),
            ).fetchone()
            category_rows = connection.execute(
                "SELECT category, COUNT(*) AS n FROM diary_entries GROUP BY category ORDER BY n DESC"
            ).fetchall()
        return {
            "enabled": True,
            "total": int(row["total"] or 0),
            "days": int(row["days"] or 0),
            "first_day": str(row["first_day"] or ""),
            "latest_day": str(row["latest_day"] or ""),
            "today": int(row["today"] or 0),
            "categories": {str(item["category"]): int(item["n"]) for item in category_rows},
        }

    def export(self, path: str, *, minimum_privacy: str | None = None) -> dict[str, Any]:
        """导出为可读 JSON（按日期分组），便于人工备份。"""
        if not self.enabled:
            return {"path": os.path.abspath(path), "days": 0, "entries": 0}
        query = "SELECT * FROM diary_entries"
        params: list[Any] = []
        if minimum_privacy in _PRIVACY_ORDER:
            allowed = [name for name, level in _PRIVACY_ORDER.items() if level >= _PRIVACY_ORDER[minimum_privacy]]
            query += f" WHERE privacy IN ({','.join('?' for _ in allowed)})"
            params.extend(allowed)
        query += " ORDER BY day ASC, occurred_at ASC"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        entries = [self._row_to_dict(row) for row in rows]
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in entries:
            grouped.setdefault(item["day"], []).append({
                "category": item["category"],
                "summary": item["summary"],
                "significance": round(float(item["significance"]), 2),
                "privacy": item["privacy"],
                "nickname": item["nickname"],
            })
        payload = {"exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "days": grouped}
        atomic_write_json(os.path.abspath(path), payload, indent=2)
        return {"path": os.path.abspath(path), "days": len(grouped), "entries": len(entries)}

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["pinned"] = bool(item.get("pinned"))
        item["significance"] = float(item.get("significance", 0.0))
        item["occurred_at"] = float(item.get("occurred_at", 0.0))
        return item
