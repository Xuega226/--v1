"""Grounded curiosity, gentle conversational pacing and an opt-in bedtime ritual.

Pure state helpers used under SharedLifeManager's lock, with no timers or IO.
"""

from __future__ import annotations

from datetime import datetime
import json
import math
import re
from typing import Any


_TOPIC = re.compile(r"(?:你(?:最近)?(?:想聊什么|对什么感兴趣|有什么想聊的|喜欢什么)|聊点轻松的|随便聊聊)[。！!？?~～]*")
_ENABLE = re.compile(r"(?:我们)?(?:约定|以后)(?:每天)?睡前(?:说|分享|聊)一件小事[。！!~～]*")
_DISABLE = re.compile(r"(?:取消|不要|停止)(?:我们(?:的)?)?睡前(?:一句小事|小仪式|约定)[。！!~～]*")
_VIEW = re.compile(r"(?:看看|查看)(?:我们(?:的)?)?(?:小约定|小仪式)[。！!？?]*")
_GOODNIGHT = re.compile(r"(?:未名子[，, ]*)?(?:我(?:先)?去睡(?:觉)?了[，, ]*)?晚安(?:[，, ]*未名子)?[。！!~～]*")
_NEGATIVE = re.compile(r"不(?:太|怎么|再|那么)?喜欢|没那么喜欢|讨厌|不想听|别放|不爱")
_MOOD = re.compile(
    r"^(?:(?:今天|现在|刚才)[，, ]*)?(?:我(?:今天|现在)?)?(?:真的|感觉|觉得)?(?:很|好|有点|特别|太)?"
    r"(不累了|不难过了|不开心|累|疲惫|难过|低落|开心|高兴|精神不错|恢复精神|好多了)"
    r"(?:了|啊|呀|呢)?(?:[，,](?:不太想说话|陪我待(?:一)?会儿?|想歇一会儿?))?[。！!~～]*$"
)


def empty_experience() -> dict[str, Any]:
    return {"pace": "", "pace_at": 0.0, "bedtime_enabled": False,
            "bedtime_day": "", "offers": []}


def normalize_experience(value: Any) -> dict[str, Any]:
    result = empty_experience()
    if not isinstance(value, dict):
        return result
    timestamp = value.get("pace_at", 0)
    if (type(timestamp) in (int, float) and math.isfinite(timestamp)
            and value.get("pace") in ("tired", "sad", "bright", "")):
        result.update(pace=value["pace"], pace_at=timestamp)
    result["bedtime_enabled"] = value.get("bedtime_enabled") is True
    day = value.get("bedtime_day", "")
    if isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        result["bedtime_day"] = day
    offers = value.get("offers", [])
    if isinstance(offers, list):
        result["offers"] = [
            {"fragment_id": item["fragment_id"], "day": item["day"]}
            for item in offers if isinstance(item, dict) and isinstance(item.get("fragment_id"), str)
            and isinstance(item.get("day"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["day"])
        ][-80:]
    return result


def experience_pace(state: dict[str, Any], now: float) -> str:
    return state["pace"] if 0 <= now - state["pace_at"] <= 6 * 3600 else ""


def _topics(fragments: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    return [item for item in fragments if item["source"] == "owner.message"
            and item["kind"] in ("music_preference", "shared_interest") and not item.get("muted")
            and 0 <= now - item["updated_at"] <= 90 * 86400
            and not _NEGATIVE.search(item["quote"])]


def prepare_experience(clean: str, state: dict[str, Any], fragments: list[dict[str, Any]],
                       *, quiet: bool, now: float, describe: Any) -> dict[str, Any]:
    """Apply explicit preferences now; return successful-delivery effects separately."""
    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    turn: dict[str, Any] = {"context": "", "response": "", "selected_ids": [], "experience_commit": {}}
    if _ENABLE.fullmatch(clean):
        state["bedtime_enabled"] = True
        turn["response"] = "好，主人。以后你说晚安时，我们从当天留下的小事里挑一句收尾。哪天没有也没关系，不用补交。"
    elif _DISABLE.fullmatch(clean):
        state["bedtime_enabled"] = False
        turn["response"] = "好，睡前的小约定先取消了。我们照自己的节奏相处就好。"
    elif _VIEW.fullmatch(clean):
        turn["response"] = ("我们的小约定：主人说晚安时，留一句当天的小事；没有也可以，每天不用打卡。"
                            if state["bedtime_enabled"] else "目前没有开启小约定。想要的时候，可以约定睡前说一件小事。")
    mood = _MOOD.fullmatch(clean)
    if mood:
        word = mood[1]
        state.update(pace="tired" if word in ("累", "疲惫") else "sad" if word in ("难过", "低落", "不开心")
                     else "bright" if word in ("开心", "高兴") else "", pace_at=now)
    pace = experience_pace(state, now)
    if quiet:
        turn["context"] = "主人选择安静陪伴；只回应当前请求，不主动展开兴趣或追加问题。"
    elif pace in ("tired", "sad"):
        turn["context"] = (
            "【相处节奏】主人近期明确说过自己" + ("疲惫" if pace == "tired" else "难过")
            + "。这是主人的陈述，不是诊断。自然简短地回应，少追问，允许停顿；不强迫解释原因、打卡或完成计划。"
            "本轮明确提出的问题和任务仍应认真回答；当前话语与安全需要优先，不机械删减必要说明。"
        )
    elif pace == "bright":
        turn["context"] = "【相处节奏】主人近期分享了开心的心情，可以自然分享这份高兴；不推定本轮仍开心，当前话语优先。"
    if _TOPIC.fullmatch(clean):
        if quiet:
            turn["response"] = "我在呢，主人。我们还在安静陪伴；想展开聊天时，说可以说话了就好。"
        else:
            topics = _topics(fragments, now)
            offered = {item["fragment_id"] for item in state["offers"] if item["day"] == day}
            available = [item for item in topics if item["fragment_id"] not in offered]
            # Previously unoffered topics first, then oldest offer. Updated statements remain the source.
            history = {item["fragment_id"]: index for index, item in enumerate(state["offers"])}
            available.sort(key=lambda item: (history.get(item["fragment_id"], -1), -item["updated_at"]))
            if available:
                topic = available[0]
                quote = json.dumps(topic["quote"][:120], ensure_ascii=False)
                subject = (f"《{topic['title']}》" if topic["kind"] == "music_preference" or "《" in topic["quote"]
                           else topic["title"])
                turn["response"] = f"最近我想和主人多聊一点{subject}。你之前说过：{quote}。"
                turn["response"] += ("今天不急着展开，先把这个话题放在这里也好。" if pace in ("tired", "sad")
                                     else "我有点好奇，是什么让它留在了主人心里。想说的时候，我们慢慢聊。")
                turn["selected_ids"] = [topic["fragment_id"]]
                turn["experience_commit"] = {"offer_id": topic["fragment_id"], "day": day}
            elif topics:
                turn["response"] = "今天想到的这些话题已经提起过啦，我们先留一点空白。主人想换个方向，或者只待一会儿，都可以。"
            else:
                turn["response"] = "我想先陪主人聊点小小的东西：一首歌、一段故事，或者今天让你停了一下的瞬间。挑一个顺手的就好。"
    elif not quiet and not turn["response"]:
        # Only the current explicit share invites curiosity; old interests aren't injected every turn.
        current = next((item for item in _topics(fragments, now)
                        if item["updated_at"] == now and item["title"] in clean), None)
        if current and pace not in ("tired", "sad"):
            turn["context"] += (
                "\n【兴趣萌芽】可以从主人本轮明确喜欢的内容，表达一项温和的具体好奇。"
                "把它说成想一起了解的话题，不宣称自己已经听过、读完或在线下体验；不直接复制主人的喜好当成自己的定论。"
            )
    if _GOODNIGHT.fullmatch(clean):
        if not quiet and state["bedtime_enabled"] and state["bedtime_day"] != day:
            moments = [item for item in fragments if item["day"] == day and not item.get("muted")
                       and item["updated_at"] <= now]
            owners = [item for item in moments if item["source"] == "owner.message"]
            moment = max(owners or moments, key=lambda item: item["updated_at"], default=None)
            turn["response"] = "晚安，主人。"
            turn["response"] += (describe(moment, 100) + "。这句小事，就留在今天吧。"
                                 if moment else "今天没有留下具体的小事，也不用补。就用这一句晚安收尾吧。")
            turn["response"] += "好好休息，我在这里。"
            turn["experience_commit"] = {"bedtime_day": day}
        else:
            turn["response"] = "晚安，主人。安心休息吧，我在这里。"
    return turn


def complete_experience(state: dict[str, Any], turn: dict[str, Any],
                        fragments: list[dict[str, Any]]) -> bool:
    effects = turn.get("experience_commit", {})
    changed = False
    if effects.get("offer_id") and any(item["fragment_id"] == effects["offer_id"] and not item.get("muted")
                                       for item in fragments):
        record = {"fragment_id": effects["offer_id"], "day": effects["day"]}
        if record not in state["offers"]:
            state["offers"].append(record)
            state["offers"] = state["offers"][-80:]
            changed = True
    if effects.get("bedtime_day") and state["bedtime_enabled"] and state["bedtime_day"] != effects["bedtime_day"]:
        state["bedtime_day"] = effects["bedtime_day"]
        changed = True
    return changed
