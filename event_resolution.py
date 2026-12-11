"""Conservative, shared recognition of explicit updates to pending events.

Completion means the event ended, never that an exam was passed. Ambiguous
references and hypothetical/negative statements deliberately leave plans open.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class EventResolution:
    index: int
    status: str
    evidence: str


_TOPICS = (
    ("教资", r"教资|教师资格(?:证)?"),
    ("驾照", r"驾照|驾考|科目[一二三四]"),
    ("考研", r"考研|研究生考试"),
    ("高考", r"高考"),
    ("四六级", r"[四六]级"),
    ("作业", r"作业"),
    ("报告", r"报告"),
    ("论文", r"论文"),
    ("面试", r"面试"),
    ("答辩", r"答辩"),
    ("比赛", r"比赛"),
)
_DONE = re.compile(r"考完|做完|写完|完成|交了|交完|提交了|解决了|弄好了|结束了|已经好了")
_CANCEL = re.compile(r"取消了|不考了|不做了|放弃了")
_UNCERTAIN = re.compile(
    r"[?？吗么]|没|未|"
    r"不(?:是|算|确定|知道)|别|不要|如果|假如|要是|等我|等到|希望|争取|准备|"
    r"打算|计划|预计|应该|可能|大概|差点|快要|快考完|快做完|快完成|才能|以后|之后|"
    r"明天|后天|下周|下次|到时候|等.*(?:考完|完成|做完)|"
    r"一半|一部分|一科|部分|差一点|快结束|快写完|即将|就要|"
    r"朋友|同学|同事|姐姐|妹妹|哥哥|弟弟|她|他|你|[“”\"「」]"
)


def _topics(text: str) -> set[str]:
    return {key for key, pattern in _TOPICS if re.search(pattern, text)}


def _stages(text: str) -> set[str]:
    return set(re.findall(r"笔试|面试|科目[一二三四]|四级|六级", text))


def resolve_events(text: str, pending: list[str], *, contextual_index: int | None = None) -> list[EventResolution]:
    """Match explicit clauses against old plans; indices refer to ``pending``.

    A topic-free reply is accepted only for a supplied active conversation
    context, or a unique exam when the speaker explicitly says they finished it.
    """
    found: dict[int, EventResolution] = {}
    for clause in re.split(r"[，,。！!；;\n]", str(text or "")[:500]):
        clause = clause.strip()
        if not clause or _UNCERTAIN.search(clause):
            continue
        outcome = "abandoned" if _CANCEL.search(clause) else "resolved" if _DONE.search(clause) else ""
        if not outcome:
            continue
        topics = _topics(clause)
        stages = _stages(clause)
        if topics & {"教资", "驾照", "考研", "高考", "四六级"} and re.search(r"报名|复习|备考|练习|模拟|要考完", clause):
            continue
        if topics:
            # Only accept first-person/event-subject wording, never e.g.
            # "小明考完教资了" as a claim about the current speaker.
            start = re.sub(r"^(?:(?:我|我的|今天|昨天|刚刚|已经|终于|刚|也|已|这次|本次|早就|早已|都|顺利|的|考完|完成|做完|写完|交了|交完|提交了|解决了|弄好了|结束了|取消了|不考了|不做了|放弃了|了))+", "", clause)
            if not any(re.match(pattern, start) for _, pattern in _TOPICS):
                continue
        matches = []
        for index, old in enumerate(pending):
            old_topics = _topics(old)
            old_stages = _stages(old)
            # A partial stage does not complete an unspecified whole exam.
            if stages != old_stages and (stages or old_stages):
                continue
            if topics:
                if topics == old_topics:
                    matches.append(index)
            elif re.search(r"^(?:我)?(?:今天|刚刚|已经|终于|都|早就|早已|刚|也|已)*考完(?:试)?了$", clause):
                if re.search(r"考试|教资|教师资格|驾照|驾考|考研|高考|[四六]级", old):
                    matches.append(index)
            elif index == contextual_index and re.fullmatch(
                r"(?:我)?(?:已经|终于|都|早就|早已|顺利|刚刚|今天|刚|也|已)*(?:完成|做完|写完|交了|交完|解决了|弄好了|结束了|已经好了|算了|不做了|取消了|放弃了)(?:了)?", clause
            ):
                matches.append(index)
        # More than one old plan may represent separate exam attempts; do not guess.
        if len(matches) == 1:
            index = matches[0]
            found[index] = EventResolution(index, outcome, clause)
    return list(found.values())
