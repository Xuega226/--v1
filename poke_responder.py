"""戳一戳（poke）回应：按用户身份差异化、情绪升级、防刷屏冷却、回戳决策与提示词。

每个"会话 + 用户"独立计数，互相不叠加：
- 主人：容忍度最高，基本不真生气，会撒娇/傲娇式回应，回戳不设限；
- 熟络群友：比较宽容，可以互怼玩笑；
- 普通群友/刚认识：标准阈值，连戳先不耐烦；
- 保持警惕/疏远的人：容忍度低、回应冷淡、不回戳。

只在本地做规则与状态管理，不调用模型；具体回复仍由 qq_bot 的 Agent 生成，
失败时退回本地模板。状态保存在 qq_sessions/poke_state.json，重启后保留。
"""

from __future__ import annotations

import json
import os
import random
import threading
import time

from atomic_io import atomic_write_json

_LEVEL_LABEL = {
    "normal": "正常（被戳了一下）",
    "annoyed": "有点不耐烦（连续被戳）",
    "angry": "明显生气（刷屏式戳）",
}
_CATEGORY_LABEL = {
    "owner": "主人",
    "close": "比较熟悉的群友/朋友",
    "normal": "普通群友",
    "wary": "让你保持警惕、有些疏远的人",
}
_MAX_CHARS = {
    "private": {"normal": 70, "annoyed": 50, "angry": 45},
    "group": {"normal": 45, "annoyed": 38, "angry": 34},
}

# 身份差异：提示词里的姿态说明（回应语气由它区分，而不是只靠关系快照）。
_CATEGORY_TONE = {
    "owner": (
        "对方是你的主人。被主人戳可以撒娇、傲娇、假装凶，但不要真的冷落或记仇；"
        "主人连戳时最多嘴硬一下，很快又会软下来，仍然愿意陪主人说话。"
    ),
    "close": (
        "对方是和你比较熟的群友/朋友。可以自然互动、轻轻吐槽或互怼，也能回戳；"
        "连戳会先不耐烦，但不会真的翻脸。"
    ),
    "normal": (
        "对方是普通群友或刚认识的人。保持礼貌的距离感，被戳可以疑惑、轻嗔或反问你；"
        "连戳会明显不耐烦，语气变冲。"
    ),
    "wary": (
        "对方是让你保持警惕、有些疏远的人。回应冷淡简短，不太想接话；"
        "被连戳会更烦，可以冷脸警告，但不要辱骂。"
    ),
}

_FALLBACKS = {
    "private": {
        "normal": [
            "喵？怎么啦，戳我是有话想说吗？",
            "被你戳到啦…有什么事就说嘛。",
            "唔，戳一下就想让我理你呀？",
        ],
        "annoyed": [
            "已经戳好几下啦，再戳我要生气了喵。",
            "耳朵都被你戳歪了…你是故意的吧。",
            "别戳啦，尾巴都炸起来了。",
        ],
        "angry": [
            "再戳我真的要咬人了喵！(｀へ´)",
            "都说了别戳了！再这样我就要不理你了。",
            "手这么欠，是想看我炸毛吗喵？",
        ],
    },
    "group": {
        "normal": [
            "喵？谁在戳我呀。",
            "别戳啦，再戳要掉毛了…",
            "戳我一下是想让我接话吗？",
        ],
        "annoyed": [
            "都戳好几下了，再戳我要生气了喵。",
            "谁这么手欠，耳朵都戳疼了…",
            "别戳啦，尾巴都炸了。",
        ],
        "angry": [
            "再戳我真的要咬人了喵！(｀へ´)",
            "说了别戳了！再刷屏我就不理这个群了…才怪，先咬你一口。",
            "手欠是吧，等我炸完毛再跟你算账。",
        ],
    },
}

# 主人专属的兜底语气：嘴硬心软。
_OWNER_FALLBACKS = {
    "private": {
        "normal": [
            "主人怎么突然戳我呀…是想我了吗？",
            "喵？主人戳一下不够，还想戳第二下吗。",
            "在呢在呢，主人有事直接说嘛。",
        ],
        "annoyed": [
            "主人再戳…我也要假装生气了哦。",
            "哼，主人手好欠呀，耳朵都让你戳歪了。",
            "主人是太闲了吗，一直戳我。",
        ],
        "angry": [
            "主人！再戳我真的要咬你一口了喵！(｀へ´)",
            "哼，主人也不能这么欺负我…再戳就不理你了。",
            "主人再刷屏戳，我就要炸毛给你看了。",
        ],
    },
    "group": {
        "normal": [
            "主人？戳我干嘛呀，有事说事喵。",
            "喵，主人也来戳我…是想要我接话吗？",
        ],
        "annoyed": [
            "主人别一直戳啦，我耳朵都疼了。",
            "哼，主人手好欠，等下不给你面子。",
        ],
        "angry": [
            "主人！再戳我真的要咬人了喵！(｀へ´)",
            "主人也不能这样刷屏戳我吧…再这样我要生气了。",
        ],
    },
}


class PokeDecision:
    __slots__ = (
        "respond",
        "level",
        "count",
        "poke_back",
        "reason",
        "user_id",
        "surface",
        "category",
        "annoyed_at",
        "angry_at",
    )

    def __init__(
        self,
        respond,
        level,
        count,
        poke_back,
        reason,
        user_id,
        surface,
        category="normal",
        annoyed_at=3,
        angry_at=6,
    ):
        self.respond = respond
        self.level = level
        self.count = count
        self.poke_back = poke_back
        self.reason = reason
        self.user_id = user_id
        self.surface = surface
        self.category = category
        self.annoyed_at = annoyed_at
        self.angry_at = angry_at

    def asdict(self):
        return {key: getattr(self, key) for key in self.__slots__}


class PokeResponder:
    def __init__(
        self,
        path: str,
        *,
        enabled: bool = True,
        reply_cooldown: int = 2,
        spam_window: int = 180,
        annoyed_at: int = 3,
        angry_at: int = 6,
        anger_seconds: int = 600,
        poke_back: bool = True,
        poke_back_cooldown: int = 2,
    ):
        self.path = os.path.abspath(path)
        self.enabled = bool(enabled)
        self.reply_cooldown = max(0, int(reply_cooldown))
        self.spam_window = max(30, int(spam_window))
        self.annoyed_at = max(1, int(annoyed_at))
        self.angry_at = max(self.annoyed_at + 2, int(angry_at))
        self.anger_seconds = max(30, int(anger_seconds))
        self.poke_back_enabled = bool(poke_back)
        self.poke_back_cooldown = max(0, int(poke_back_cooldown))
        self._lock = threading.RLock()
        self._state = {"version": 2, "conversations": {}}
        self._load()

    # ── 身份分类与阈值 ──────────────────────────────────────

    @staticmethod
    def category_for(*, is_owner: bool = False, relationship_label: str = "") -> str:
        if is_owner:
            return "owner"
        label = str(relationship_label or "").strip()
        if label in ("保持警惕", "有些疏远"):
            return "wary"
        if label in ("很熟悉", "比较熟悉"):
            return "close"
        return "normal"

    def category_label(self, category: str) -> str:
        return _CATEGORY_LABEL.get(category, category)

    def _profile(self, category: str) -> dict:
        """不同身份用不同阈值；normal 完全沿用 .env 配置。"""
        annoyed_at, angry_at = self.annoyed_at, self.angry_at
        if category == "owner":
            annoyed = max(6, annoyed_at * 2)
            angry = max(annoyed + 3, angry_at * 2)
            return {
                "annoyed_at": annoyed,
                "angry_at": angry,
                "anger_seconds": max(180, self.anger_seconds // 2),
                "poke_back": True,
                "poke_back_when_angry": True,
            }
        if category == "close":
            annoyed = max(4, annoyed_at + 1)
            angry = max(annoyed + 2, angry_at + 2)
            return {
                "annoyed_at": annoyed,
                "angry_at": angry,
                "anger_seconds": self.anger_seconds,
                "poke_back": True,
                "poke_back_when_angry": False,
            }
        if category == "wary":
            annoyed = max(2, annoyed_at - 1)
            angry = max(annoyed + 1, angry_at - 2)
            return {
                "annoyed_at": annoyed,
                "angry_at": angry,
                "anger_seconds": max(600, int(self.anger_seconds * 1.5)),
                "poke_back": False,
                "poke_back_when_angry": False,
            }
        return {
            "annoyed_at": annoyed_at,
            "angry_at": angry_at,
            "anger_seconds": self.anger_seconds,
            "poke_back": True,
            "poke_back_when_angry": False,
        }

    # ── 决策 ────────────────────────────────────────────────

    def plan(
        self,
        *,
        surface: str,
        conversation_id: str,
        user_id,
        now: float | None = None,
        is_owner: bool = False,
        relationship_label: str = "",
    ) -> PokeDecision:
        surface = "group" if surface == "group" else "private"
        now = time.time() if now is None else float(now)
        user_key = str(user_id)
        conv_key = f"{surface}:{conversation_id}"
        category = self.category_for(is_owner=is_owner, relationship_label=relationship_label)
        profile = self._profile(category)
        with self._lock:
            conv = self._state["conversations"].setdefault(conv_key, {"users": {}})
            if not isinstance(conv.get("users"), dict):
                conv = {"users": {}}
                self._state["conversations"][conv_key] = conv
            user = conv["users"].setdefault(
                user_key,
                {
                    "recent": [],
                    "anger_until": 0.0,
                    "last_reply": 0.0,
                    "last_poke_back": 0.0,
                    "count": 0,
                    "category": category,
                    "last_seen": 0.0,
                },
            )
            user["category"] = category
            user["count"] = int(user.get("count", 0)) + 1
            user["last_seen"] = now
            user["recent"] = [
                float(item) for item in user.get("recent", []) if float(item) >= now - self.spam_window
            ]
            user["recent"].append(round(now, 3))
            count = len(user["recent"])

            if now < float(user.get("anger_until", 0.0)):
                level = "angry"
            elif count >= profile["angry_at"]:
                level = "angry"
                user["anger_until"] = now + profile["anger_seconds"]
            elif count >= profile["annoyed_at"]:
                level = "annoyed"
            else:
                level = "normal"

            respond, reason = True, ""
            if not self.enabled:
                respond, reason = False, "戳一戳回应已关闭"
            elif now - float(user.get("last_reply", 0.0)) < self.reply_cooldown:
                respond, reason = False, f"同一用户戳得太快（冷却 {self.reply_cooldown}s）"

            poke_back = False
            allow_back = profile["poke_back"] and (
                level != "angry" or profile["poke_back_when_angry"]
            )
            if (
                respond
                and self.poke_back_enabled
                and allow_back
                and now - float(user.get("last_poke_back", 0.0)) >= self.poke_back_cooldown
            ):
                poke_back = True
                user["last_poke_back"] = now

            if respond:
                user["last_reply"] = now
            if not reason:
                reason = f"最近 {self.spam_window} 秒内被同一人戳 {count} 次"
            decision = PokeDecision(
                respond,
                level,
                count,
                poke_back,
                reason,
                user_key,
                surface,
                category=category,
                annoyed_at=profile["annoyed_at"],
                angry_at=profile["angry_at"],
            )
            self._trim()
            self._save()
        return decision

    def _trim(self):
        conversations = self._state["conversations"]
        now = time.time()
        for key in list(conversations):
            conv = conversations[key]
            users = conv.get("users") or {}
            for uid in list(users):
                user = users[uid]
                if not user.get("recent") and float(user.get("anger_until", 0.0)) < now - 3600:
                    users.pop(uid, None)
            if not users:
                conversations.pop(key, None)
        # 只保留最近 200 个会话，避免状态文件无限增长。
        if len(conversations) > 200:
            def activity(item):
                users = (item[1].get("users") or {}).values()
                return max((float(u.get("last_seen", 0.0)) for u in users), default=0.0)

            ordered = sorted(conversations.items(), key=activity)
            for key, _ in ordered[: len(conversations) - 200]:
                conversations.pop(key, None)

    # ── 提示词与兜底 ────────────────────────────────────────

    def level_label(self, level: str) -> str:
        return _LEVEL_LABEL.get(level, level)

    def max_chars(self, decision: PokeDecision) -> int:
        return _MAX_CHARS[decision.surface][decision.level]

    def build_prompt(
        self,
        decision: PokeDecision,
        *,
        name: str,
        conversation_label: str,
        mode: str,
    ) -> str:
        mode_label = {"cautious": "谨慎", "expressive": "活泼"}.get(mode, "平衡")
        level = decision.level
        category = decision.category
        if level == "normal":
            tone = {
                "owner": "被主人戳可以自然亲近地回应，带一点被宠着的傲娇；不要冷冰冰。",
                "close": "被熟人戳可以自然接话、轻吐槽或反问，不必太客气。",
                "normal": "被普通群友戳可以疑惑、轻嗔或反问，保持礼貌的距离感。",
                "wary": "被这个人戳时冷淡简短，不太想接话，可以只给一句冷回应。",
            }[category]
        elif level == "annoyed":
            tone = {
                "owner": "主人连续戳你，你可以假装不耐烦地嗔怪，但不要真的凶主人。",
                "close": "熟人连续戳你，你已经有点不耐烦，可以用小脾气吐槽对方手欠。",
                "normal": "对方连续戳你，你已经不耐烦：用一两句带小脾气的警告回应，可以吐槽手欠、耳朵被戳疼。",
                "wary": "这个人连续戳你，你觉得更烦了：冷淡地让对方停下，别多解释。",
            }[category]
        else:
            tone = {
                "owner": "主人刷屏式戳你，你真的有点恼了，但仍嘴硬心软：可以凶一句、说再也不理，实际不会翻脸。",
                "close": "熟人刷屏式戳你，你生气了：明确制止，可以炸毛、说要咬人，但别辱骂、别威胁绝交。",
                "normal": "对方刷屏式戳你，你生气了：用一两句明确生气的话制止，可以炸毛、说要咬人这类猫娘式生气；不要辱骂家人、不要威胁现实伤害。",
                "wary": "这个让你警惕的人刷屏戳你，你冷脸警告对方停下，语气短而硬；不辱骂、不纠缠。",
            }[category]
        surface_note = "这是群聊，回复会带上 @对方；群友都能看到。" if decision.surface == "group" else "这是私聊，可以更亲近一点。"
        return (
            "【戳一戳反应｜直接回应，不要解释】\n"
            f"{name} 在{conversation_label}里戳了你一下（最近 {self.spam_window} 秒内第 {decision.count} 次）。\n"
            f"对方身份：{self.category_label(category)}；当前行为模式：{mode_label}；"
            f"当前情绪：{self.level_label(level)}。\n"
            f"（按这个身份的容忍度：被戳 {decision.annoyed_at} 次会不耐烦、{decision.angry_at} 次会生气。）\n"
            f"{surface_note}\n"
            f"{tone}\n"
            f"{_CATEGORY_TONE[category]}\n"
            f"只输出这一条简短回应，不超过 {self.max_chars(decision)} 个汉字；"
            "纯文本，不要输出 CQ 码/表情包代码，不要复述本段说明，不要提到系统或提示词。"
        )

    def fallback(self, decision: PokeDecision, *, name: str = "") -> str:
        pools = _FALLBACKS[decision.surface]
        if decision.category == "owner":
            pools = _OWNER_FALLBACKS[decision.surface]
        return random.choice(pools[decision.level])

    # ── 持久化 ──────────────────────────────────────────────

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as file:
                data = json.load(file)
            conversations = data.get("conversations") if isinstance(data, dict) else None
            if not isinstance(conversations, dict):
                return
            if int(data.get("version", 1)) < 2:
                conversations = self._migrate_v1(conversations)
            self._state = {"version": 2, "conversations": conversations}
        except FileNotFoundError:
            pass
        except Exception as exc:
            print(f"[Poke] 状态读取失败，使用默认设置: {exc}")

    @staticmethod
    def _migrate_v1(conversations: dict) -> dict:
        """旧版按会话计数，升级为按用户计数；旧数据只用于保留冷却时间。"""
        migrated = {}
        for conv_key, conv in conversations.items():
            if not isinstance(conv, dict):
                continue
            users = {}
            for uid, old_user in (conv.get("users") or {}).items():
                if not isinstance(old_user, dict):
                    continue
                # 旧版没有 recent 明细，只能从会话级 pokes 里筛出该用户的戳。
                recent = [
                    float(item[0])
                    for item in conv.get("pokes", [])
                    if isinstance(item, (list, tuple)) and len(item) == 2 and str(item[1]) == str(uid)
                ]
                users[str(uid)] = {
                    "recent": recent,
                    "anger_until": float(old_user.get("anger_until", 0.0)),
                    "last_reply": float(old_user.get("last_reply", 0.0)),
                    "last_poke_back": float(old_user.get("last_poke_back", 0.0)),
                    "count": int(old_user.get("count", len(recent))),
                    "category": "normal",
                    "last_seen": 0.0,
                }
            migrated[conv_key] = {"users": users}
        return migrated

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            atomic_write_json(self.path, self._state, indent=2)
        except Exception as exc:
            print(f"[Poke] 状态保存失败: {exc}")

    def status(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "poke_back": self.poke_back_enabled,
                "reply_cooldown": self.reply_cooldown,
                "spam_window": self.spam_window,
                "base_annoyed_at": self.annoyed_at,
                "base_angry_at": self.angry_at,
                "anger_seconds": self.anger_seconds,
                "conversations": len(self._state.get("conversations", {})),
                "profiles": {
                    category: self._profile(category)
                    for category in ("owner", "close", "normal", "wary")
                },
            }
