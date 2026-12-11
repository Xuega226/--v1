"""Bound desktop short-term history without splitting tool exchanges or model calls."""

from __future__ import annotations

import json
from typing import Any

from memory import _repair_messages


def _cost(messages: list[dict[str, Any]]) -> int:
    return sum(len(json.dumps(item, ensure_ascii=False, default=str)) for item in messages)


def bound_desktop_history(messages: list[dict[str, Any]], *, max_messages: int = 80,
                          max_characters: int = 64000) -> list[dict[str, Any]]:
    """Keep stable system instructions and newest complete owner turns.

    The character budget covers serialized conversational records, excluding
    stable system instructions. Huge individual turns keep their owner/final
    text with explicitly marked elision, never orphan tool results.
    """
    if max_messages < 4 or max_characters < 256:
        raise ValueError("桌面历史预算过小")
    prefix = []
    index = 0
    while index < len(messages) and messages[index].get("role") == "system":
        prefix.append(messages[index])
        index += 1
    groups: list[list[dict[str, Any]]] = []
    for item in messages[index:]:
        if item.get("role") == "user" or not groups:
            groups.append([])
        groups[-1].append(item)
    kept: list[list[dict[str, Any]]] = []
    count, cost = len(prefix), 0
    for group in reversed(groups):
        size = _cost(group)
        if kept and (count + len(group) > max_messages or cost + size > max_characters):
            break
        kept.append(group)
        count += len(group)
        cost += size
    body = [item for group in reversed(kept) for item in group]
    if len(body) + len(prefix) > max_messages or _cost(body) > max_characters:
        newest = groups[-1] if groups else []
        user = next((item for item in newest if item.get("role") == "user"), None)
        final = next((item for item in reversed(newest) if item.get("role") == "assistant"
                      and not item.get("tool_calls")), None)
        body = [{"role": item["role"], "content": item.get("content") if isinstance(item.get("content"), str)
                 else "[非文本内容超过短期历史预算，已省略]"} for item in (user, final) if item]
        if body and len(newest) > len(body):
            body[-1]["content"] += "\n[超过短期历史预算的中间步骤已省略]"
        while _cost(body) > max_characters:
            largest = max(body, key=lambda item: len(item["content"]))
            content = largest["content"]
            largest["content"] = content[:len(content) // 2] + "\n[超过短期历史预算的内容已省略]"
    return prefix + _repair_messages(body)
