"""Bounded, local Markdown checks. No network, model calls or source writes."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit


CHECKS = ["一级标题", "标题层级", "同父章节重复标题", "空章节",
          "本地链接目标", "文内标题锚点", "显式引用链接"]
LIMITATIONS = [
    "未检查外部网址是否在线，也未读取链接文件的内容或核验跨文件锚点。",
    "未执行事实核验、语义校对、错字检查或自动修订。",
    "支持常用 ATX/Setext 标题、单行内联链接及显式引用链接；不覆盖完整 Markdown 方言、HTML 链接或跨行链接。",
    "文内锚点按常用标题 slug 规则检查；自定义 HTML 锚点及渲染器专属规则不在范围内。",
]
_PRIVATE_PARTS = {".git", ".harness", ".venv", "node_modules", "agent_sessions",
                  "qq_sessions", "wechat_sessions", "qq_workspace", "wechat_workspace",
                  "models", "model", "credentials"}


def resolve_workspace_file(workspace: Path, relative: str) -> Path:
    """Resolve before opening/statting; never probe outside or private paths."""
    clean = str(relative).replace("\\", "/")
    if not clean or clean.startswith("/") or re.match(r"^[a-zA-Z]:", clean):
        raise ValueError("必须使用工作区相对路径")
    root = workspace.resolve()
    candidate = root / clean
    target = candidate.resolve()
    if not target.is_relative_to(root):
        raise ValueError("路径超出工作区")
    for parts in (Path(clean).parts, target.relative_to(root).parts):
        if any(part.lower() in _PRIVATE_PARTS or part.lower().startswith(".env") for part in parts):
            raise ValueError("私密或运行数据路径不在检查范围内")
    return target


def _visible_lines(text: str) -> list[str]:
    """Mask examples without changing line numbers or character positions."""
    result = []
    fence = ""
    fence_length = 0
    in_comment = False
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence and len(marker[1]) >= fence_length and not marker[2].strip():
                fence = ""
            result.append(" " * len(line))
            continue
        if marker and not in_comment:
            fence, fence_length = marker[1][0], len(marker[1])
            result.append(" " * len(line))
            continue
        if line.startswith(("    ", "\t")) and not in_comment:
            result.append(" " * len(line))
            continue
        chars = list(line)
        offset = 0
        while offset < len(line):
            start = offset if in_comment else line.find("<!--", offset)
            if start < 0:
                break
            end = line.find("-->", start + (0 if in_comment else 4))
            stop = len(line) if end < 0 else end + 3
            chars[start:stop] = " " * (stop - start)
            in_comment = end < 0
            offset = stop
        visible = "".join(chars)
        # Pair equal delimiter runs in linear time, including unmatched input.
        runs = list(re.finditer(r"`+", visible))
        next_run: dict[int, int] = {}
        following: dict[int, int] = {}
        for index in range(len(runs) - 1, -1, -1):
            size = len(runs[index][0])
            if size in following:
                next_run[index] = following[size]
            following[size] = index
        index = 0
        while index < len(runs):
            end_index = next_run.get(index)
            if end_index is None:
                index += 1
                continue
            start, stop = runs[index].start(), runs[end_index].end()
            chars[start:stop] = " " * (stop - start)
            index = end_index + 1
        result.append("".join(chars))
    return result


def _plain_heading(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`]+", "", value)).strip()


def _slug(value: str) -> str:
    value = _plain_heading(value).lower()
    return "".join(ch for ch in value if ch.isalnum() or ch in " _-").replace(" ", "-")


def _closing(line: str, start: int, opening: str, closing: str) -> int:
    depth = 1
    escaped = False
    for index in range(start + 1, len(line)):
        char = line[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if not depth:
                return index
    return -1


def _destination(value: str) -> str | None:
    value = value.strip()
    if value.startswith("<"):
        end = value.find(">")
        return value[1:end] if end >= 0 else None
    # A single optional title follows the destination; nested () are already balanced.
    match = re.fullmatch(r'(\S*)(?:\s+(?:"[^"]*"|\x27[^\x27]*\x27|\([^)]*\)))?', value)
    return re.sub(r"\\([\\()\[\] ])", r"\1", match[1]) if match else None


def inspect_markdown(text: str, relative_path: str, workspace: Path,
                     required_sections: Iterable[str] = ()) -> dict[str, Any]:
    """Inspect a caller-authorized full snapshot; report facts with source lines."""
    original = text.splitlines()
    visible = _visible_lines(text)
    findings: list[dict[str, Any]] = []
    total_findings = 0

    def add(code: str, line: int, message: str, suggestion: str) -> None:
        nonlocal total_findings
        total_findings += 1
        if len(findings) < 100:
            findings.append({"code": code, "line": line, "message": message,
                             "evidence": original[line - 1].strip()[:200] if 0 < line <= len(original) else "",
                             "suggestion": suggestion})

    headings = []
    heading_lines: set[int] = set()
    for index, line in enumerate(visible):
        match = re.match(r"^ {0,3}(#{1,6})(?:\s+|$)(.*)$", line)
        if match:
            # Keep inline code in the title; it was masked only for link detection.
            raw = re.sub(r"^ {0,3}#{1,6}\s*", "", original[index])
            raw = re.sub(r"<!--.*?(?:-->|$)", "", raw)
            title = re.sub(r"\s+#+\s*$", "", raw).strip()
            headings.append((index + 1, len(match[1]), _plain_heading(title)))
            heading_lines.add(index + 1)
        elif index and re.fullmatch(r" {0,3}(?:=+|-+)\s*", line) and visible[index - 1].strip() and index not in heading_lines:
            # A list item or blockquote is not a Setext paragraph.
            if not re.match(r"^\s*(?:[-+*] |\d+[.)] |>)", visible[index - 1]):
                headings.append((index, 1 if "=" in line else 2, _plain_heading(original[index - 1])))
                heading_lines.update((index, index + 1))
    if not any(level == 1 for _, level, _ in headings):
        add("missing_title", 1, "没有一级标题", "为文档添加明确的一级标题。")
    stack: list[tuple[int, int]] = []
    seen: dict[tuple[int, str], int] = {}
    anchors: set[str] = set()
    for number, (line, level, title) in enumerate(headings):
        previous_level = headings[number - 1][1] if number else 0
        if level > previous_level + 1:
            add("heading_jump", line, f"标题层级从 {previous_level} 跳到 {level}", "补齐层级或调整标题级别。")
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent = stack[-1][1] if stack else 0
        key = (parent, title.casefold())
        if key in seen:
            add("duplicate_heading", line, f"同父章节标题重复，首次在第 {seen[key]} 行", "区分章节标题，或合并重复章节。")
        seen[key] = line
        stack.append((level, line))
        slug = _slug(title)
        anchor, suffix = slug, 0
        while anchor in anchors:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        anchors.add(anchor)
        next_heading = headings[number + 1] if number + 1 < len(headings) else None
        end = next_heading[0] if next_heading else len(visible) + 1
        # Child headings or actual code examples count as content in the section.
        body = original[line:end - 1]
        if (level != 1 and not (next_heading and next_heading[1] > level)
                and not any(value.strip() and not re.fullmatch(r"\s*[-=]+\s*", value) for value in body)):
            add("empty_section", line, f"章节“{title}”没有内容", "补充内容或移除空章节。")
    titles = {title.casefold() for _, _, title in headings}
    required = [_plain_heading(str(item)) for item in required_sections if str(item).strip()][:30]
    for title in required:
        if title.casefold() not in titles:
            add("missing_section", 1, f"缺少约定章节“{title}”", "按项目明确的章节约定补充，或调整该约定。")

    definitions: dict[str, str] = {}
    definition_lines = set()
    for index, line in enumerate(visible):
        definition = re.match(r"^ {0,3}\[([^\]]+)\]:\s*(.*)$", line)
        if definition:
            dest = _destination(definition[2])
            if dest is not None:
                definitions.setdefault(" ".join(definition[1].split()).casefold(), dest)
                definition_lines.add(index + 1)
    links_seen = 0
    limited = False
    for index, line in enumerate(visible):
        if index + 1 in definition_lines:
            continue
        cursor = 0
        while cursor < len(line):
            start = line.find("[", cursor)
            if start < 0:
                break
            escapes = len(line[:start]) - len(line[:start].rstrip("\\"))
            end = _closing(line, start, "[", "]")
            if end < 0:
                break
            cursor = end + 1 if end >= 0 else start + 1
            if escapes % 2 or end < 0 or end + 1 >= len(line):
                continue
            dest = None
            if line[end + 1] == "(":
                stop = _closing(line, end + 1, "(", ")")
                if stop < 0:
                    break
                dest = _destination(line[end + 2:stop])
                cursor = stop + 1
            elif line[end + 1] == "[":
                stop = line.find("]", end + 2)
                if stop >= 0:
                    label = line[end + 2:stop] or line[start + 1:end]
                    dest = definitions.get(" ".join(label.split()).casefold())
                    cursor = stop + 1
                    if dest is None:
                        add("undefined_reference", index + 1, f"引用链接 [{label[:80]}] 没有定义", "添加对应链接定义或改为内联链接。")
            if dest is None:
                continue
            links_seen += 1
            if links_seen > 1000:
                limited = True
                break
            try:
                parsed = urlsplit(dest)
            except ValueError:
                add("invalid_link", index + 1, "链接地址无法解析", "核对链接地址格式。")
                continue
            if parsed.scheme or parsed.netloc or dest.startswith("//"):
                continue
            local, fragment = unquote(parsed.path), unquote(parsed.fragment)
            if local:
                try:
                    doc = resolve_workspace_file(workspace, relative_path)
                    target_relative = (doc.parent.relative_to(workspace.resolve()) / local).as_posix()
                    target = resolve_workspace_file(workspace, target_relative)
                    if not target.exists():
                        add("missing_local_target", index + 1, f"本地链接目标不存在：{local[:120]}", "修正相对路径或补充目标文件。")
                        continue
                    if target != doc:
                        continue
                except (OSError, ValueError):
                    add("unchecked_local_target", index + 1, "本地链接目标越界、受保护或无法检查", "使用工作区内可访问的公开文件，并人工确认目标。")
                    continue
            if fragment and fragment not in anchors:
                add("missing_anchor", index + 1, f"文内标题锚点不存在：#{fragment[:120]}", "核对标题及对应锚点；自定义锚点需人工确认。")
        if limited:
            break
    limitations = list(LIMITATIONS)
    if not required:
        limitations.append("未提供约定章节，不推断应该有哪些章节。")
    if limited:
        limitations.append("链接超过 1000 项，后续链接未检查。")
    if total_findings > len(findings):
        limitations.append(f"共发现 {total_findings} 项问题，只展示前 {len(findings)} 项。")
    return {"status": "checked", "path": relative_path, "findings": findings,
            "finding_count": total_findings, "line_count": len(original),
            "coverage": "partial" if limited else "full", "checks": CHECKS + (["约定章节"] if required else []),
            "limitations": limitations,
            "summary": f"发现 {total_findings} 项待核对问题" if total_findings else
                       ("已检查部分未发现问题；检查未完成" if limited else "未发现所检查的问题")}
