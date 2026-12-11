"""联网搜索工具 — web_fetch + web_search。

web_fetch: 抓取网页内容（DeepSeek 官方 Fetch 优先，失败回退本地 HTML 解析）
web_search: 调用搜索引擎（DeepSeek 官方 Search 优先，失败回退 bing_html /
            Bing API / Brave / SearXNG / DuckDuckGo）

为什么有 bing_html：DuckDuckGo 与公共 SearXNG 实例在部分网络（例如中国大陆）会被
直接重置连接（ConnectionResetError 10054），而 cn.bing.com 可达。默认配置是 "auto"，
按可达性依次回退，所以单点被墙不会让"联网"整条链路不可用。

安全措施：
- SSRF 防护：拒绝内网/保留 IP
- DNS 重绑定防护：检查所有解析 IP
- 协议白名单：仅 http/https
- 超时 + 响应大小限制
- HTML 正文提取（stdlib html.parser）
"""

import html as html_module
import ipaddress
import re
import socket
import urllib.parse
from html.parser import HTMLParser

import requests

from .base import Tool

# ── SSRF 防护：要阻止的 IP 段 ──────────────────────────────
_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("100.64.0.0/10"),     # CGNAT
    ipaddress.ip_network("198.18.0.0/15"),     # Benchmark
    ipaddress.ip_network("::1/128"),           # IPv6 loopback
    ipaddress.ip_network("fe80::/10"),         # IPv6 link-local
    ipaddress.ip_network("fc00::/7"),          # IPv6 unique local
]

_FETCH_TIMEOUT = 8  # 秒
_MAX_RESPONSE_BYTES = 100 * 1024  # 100KB


def _is_ip_blocked(host: str) -> bool:
    """解析 host 的所有 IP 地址，任一命中黑名单即拒绝。"""
    try:
        ips = socket.getaddrinfo(host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        return True  # 解析失败就拒绝

    for info in ips:
        addr = ipaddress.ip_address(info[4][0])
        for net in _BLOCKED_NETWORKS:
            if addr in net:
                return True
    return False


def _validate_url(raw_url: str) -> tuple[str, str] | tuple[None, str]:
    """校验 URL 合法性，返回 (normalized_url, error_reason)。"""
    # 1. 补齐协议
    if not raw_url.startswith(("http://", "https://")):
        raw_url = "https://" + raw_url

    # 2. 解析
    try:
        parsed = urllib.parse.urlparse(raw_url)
    except Exception:
        return None, f"URL 解析失败: {raw_url}"

    # 3. 协议白名单
    if parsed.scheme not in ("http", "https"):
        return None, f"不支持的协议: {parsed.scheme}"

    # 4. 必须有 host
    if not parsed.hostname:
        return None, "URL 缺少主机名"

    # 5. 检查 IP
    if _is_ip_blocked(parsed.hostname):
        return None, f"禁止访问该地址: {parsed.hostname}"

    return urllib.parse.urlunparse(parsed), ""


# ── HTML → 文本提取 ──────────────────────────────────────
class _TextExtractor(HTMLParser):
    """从 HTML 中提取可读文本，跳过脚本/样式等标签。"""

    SKIP_TAGS = {"script", "style", "noscript", "head", "nav", "footer", "iframe", "svg"}

    def __init__(self):
        super().__init__()
        self._parts = []
        self._depth = 0  # skip 标签嵌套深度

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP_TAGS:
            self._depth += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP_TAGS and self._depth > 0:
            self._depth -= 1

    def handle_data(self, data):
        if self._depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = " ".join("".join(self._parts).split())
        return raw


def _extract_text(html: str, url: str) -> str:
    """从 HTML 字符串提取正文。"""
    # 尝试找 <body>
    body_match = re.search(r"<body[^>]*>(.*)</body>", html, re.I | re.DOTALL)
    if body_match:
        html = body_match.group(1)

    extractor = _TextExtractor()
    try:
        extractor.feed(html)
    except Exception:
        pass
    text = extractor.get_text()

    # 如果提取结果太短，可能是 SPAs 或纯 JSON，退回前 3000 字符
    if len(text) < 50:
        text = html[:3000]

    text = text.strip()
    if not text:
        return "(该页面无可提取的文字内容)"
    return text


def _fetch_via_deepseek(url: str, api_key: str, base_url: str) -> tuple[str, str]:
    """调用 DeepSeek 官方 Fetch API，返回 (标题, Markdown 正文)。

    计费按成功请求：每 1000 次 5 元；失败/空正文不计费。
    """
    resp = requests.post(
        f"{base_url}/v1/tools/fetch",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={"url": url},
        timeout=45,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("Fetch 接口返回格式异常")
    return str(data.get("title") or ""), str(data.get("content") or "")


# ── 工具类 ───────────────────────────────────────────────
class WebFetchTool(Tool):
    """抓取网页内容并提取文字摘要。"""

    name = "web_fetch"
    description = (
        "抓取指定网页 URL 的内容，提取纯文本摘要后返回。"
        "适用于：查看网页文章、获取在线文档内容、查阅资料。"
        "注意：这是只读操作，不会修改任何文件。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "要抓取的网页 URL（http 或 https）",
            }
        },
        "required": ["url"],
    }

    def execute(self, url: str) -> str:
        # 1. URL 校验
        clean_url, error = _validate_url(url)
        if error:
            return f"[web_fetch] 安全拒绝 — {error}"

        # 1.5 优先使用 DeepSeek 官方 Fetch（Markdown 正文，复杂页面更干净）；
        #     失败时按配置回退到本地 HTML 解析。
        from config import (
            WEB_FETCH_ENGINE,
            DEEPSEEK_SEARCH_API_KEY,
            DEEPSEEK_SEARCH_BASE_URL,
        )

        fetch_engine = (WEB_FETCH_ENGINE or "auto").lower()
        deepseek_note = ""
        if fetch_engine == "deepseek" and not DEEPSEEK_SEARCH_API_KEY:
            return "[web_fetch] WEB_FETCH_ENGINE=deepseek，但未配置 DEEPSEEK_SEARCH_API_KEY / DEEPSEEK_API_KEY"
        if fetch_engine in ("auto", "deepseek"):
            fetch_error = ""
            try:
                title, content = _fetch_via_deepseek(
                    clean_url, DEEPSEEK_SEARCH_API_KEY, DEEPSEEK_SEARCH_BASE_URL
                )
                content = content.strip()
                if content:
                    if len(content) > 3500:
                        content = content[:3500] + "\n…（内容过长，已截断前3500字符）"
                    return (
                        "[网页内容开始]\n"
                        f"来源: {clean_url}\n"
                        f"引擎: DeepSeek Fetch · {title or '（无标题）'}\n"
                        "---\n"
                        f"{content}\n"
                        "[网页内容结束]"
                    )
                fetch_error = "返回空正文"
            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else "?"
                fetch_error = f"HTTP {status}"
            except requests.exceptions.RequestException as exc:
                fetch_error = type(exc).__name__
            except (ValueError, KeyError) as exc:
                fetch_error = f"响应异常 {type(exc).__name__}"
            if fetch_error:
                deepseek_note = f"（DeepSeek Fetch 失败: {fetch_error}，已回退本地抓取）"
                print(f"[web_fetch] DeepSeek Fetch 失败，回退本地: {clean_url} — {fetch_error}")
                if fetch_engine == "deepseek":
                    return f"[web_fetch] DeepSeek Fetch 失败：{fetch_error}"

        # 2. 发起请求
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; QQBot/1.0; +https://github.com/onebot)"
            ),
            "Accept": "text/html, text/plain, application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
        }

        try:
            resp = requests.get(
                clean_url,
                headers=headers,
                timeout=_FETCH_TIMEOUT,
                allow_redirects=True,
                stream=True,
            )
        except requests.exceptions.Timeout:
            return f"[web_fetch] 请求超时（>{_FETCH_TIMEOUT}s）: {clean_url}"
        except requests.exceptions.ConnectionError:
            return f"[web_fetch] 无法连接: {clean_url}"
        except requests.exceptions.TooManyRedirects:
            return f"[web_fetch] 重定向次数过多: {clean_url}"
        except requests.exceptions.RequestException as e:
            return f"[web_fetch] 请求失败: {e}"

        # 3. 检查最终 URL（重定向后）是否有问题
        final_parsed = urllib.parse.urlparse(resp.url)
        if _is_ip_blocked(final_parsed.hostname or ""):
            return f"[web_fetch] 安全拒绝 — 重定向到禁止地址: {final_parsed.hostname}"

        # 4. 检查 Content-Type - 只处理文本类
        content_type = resp.headers.get("Content-Type", "")
        if not any(t in content_type.lower() for t in ("text/", "application/json", "application/xml")):
            return (
                f"[web_fetch] 不支持的内容类型: {content_type}。"
                f"请尝试其它方式查看该页面。"
            )

        # 5. 读取响应体（限制大小）
        chunks = []
        total = 0
        try:
            for chunk in resp.iter_content(chunk_size=8192, decode_unicode=False):
                if chunk:
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > _MAX_RESPONSE_BYTES:
                        break
        except requests.exceptions.RequestException:
            pass

        try:
            html = b"".join(chunks).decode("utf-8", errors="replace")
        except Exception:
            html = b"".join(chunks).decode("latin-1", errors="replace")

        truncated = total > _MAX_RESPONSE_BYTES

        # 6. 提取正文
        text = _extract_text(html, clean_url)
        if len(text) > 3000:
            text = text[:3000] + "\n…（内容过长，已截断前3000字符）"

        status_line = f"HTTP {resp.status_code} · {total} 字节"
        if truncated:
            status_line += "（已截断）"
        if deepseek_note:
            status_line += " · " + deepseek_note

        # 用清晰标记包裹网页内容，降低 prompt injection 风险
        return (
            f"[网页内容开始]\n"
            f"来源: {clean_url}\n"
            f"状态: {status_line}\n"
            f"---\n"
            f"{text}\n"
            f"[网页内容结束]"
        )


# ═══════════════════════════════════════════════════════════
# 搜索引擎 API 工具
# ═══════════════════════════════════════════════════════════

_SEARCH_TIMEOUT = 10  # 秒


def _search_via_deepseek(query: str, count: int, api_key: str, base_url: str) -> list[dict]:
    """调用 DeepSeek 官方 Search API（自研搜索引擎，按成功请求计费）。"""
    resp = requests.post(
        f"{base_url}/v1/tools/search",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={"query": query, "count": max(1, min(count, 50))},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    results = []
    for item in (data.get("results") or [])[:count]:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("snippet", ""),
                "summary": item.get("summary", ""),
                "date": item.get("date") or "",
                "authority": item.get("authority"),
                "rerank_score": item.get("rerank_score"),
                "site_name": item.get("site_name") or "",
            }
        )
    return results


def _search_via_bing(query: str, count: int, api_key: str, endpoint: str) -> list[dict]:
    """通过 Bing Search API v7 搜索。"""
    headers = {
        "Ocp-Apim-Subscription-Key": api_key,
        "Accept-Language": "zh-CN",
    }
    params = {
        "q": query,
        "count": count,
        "mkt": "zh-CN",
        "textFormat": "Raw",
    }
    resp = requests.get(
        endpoint,
        headers=headers,
        params=params,
        timeout=_SEARCH_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()

    results = []
    for item in data.get("webPages", {}).get("value", [])[:count]:
        results.append({
            "title": item.get("name", ""),
            "url": item.get("url", ""),
            "snippet": item.get("snippet", ""),
        })
    return results


def _search_via_brave(query: str, count: int, api_key: str) -> list[dict]:
    """通过 Brave Search API 搜索。"""
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "X-Subscription-Token": api_key,
    }
    params = {
        "q": query,
        "count": min(count, 20),
        "search_lang": "zh",
    }
    resp = requests.get(
        "https://api.search.brave.com/res/v1/web/search",
        headers=headers,
        params=params,
        timeout=_SEARCH_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()

    results = []
    for item in data.get("web", {}).get("results", [])[:count]:
        results.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("description", ""),
        })
    return results


def _search_via_duckduckgo(query: str, count: int) -> list[dict]:
    """通过 DuckDuckGo HTML 端点搜索（免费、无需 API Key、无需注册）。

    使用传统的 HTML 搜索结果页（非 Instant Answer API），
    结果质量接近正常搜索引擎。
    """
    params = {
        "q": query,
        "kl": "cn-zh",  # 中文区域偏好
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    resp = requests.get(
        "https://html.duckduckgo.com/html/",
        params=params,
        headers=headers,
        timeout=_SEARCH_TIMEOUT,
    )
    resp.raise_for_status()
    html = resp.text

    # 解析 HTML 结果
    # 结果链接: class="result__a" href="..."
    # 摘要: class="result__snippet"
    link_pattern = re.compile(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        re.DOTALL,
    )
    snippet_pattern = re.compile(
        r'class="result__snippet"[^>]*>(.*?)</a>',
        re.DOTALL,
    )

    raw_links = link_pattern.findall(html)
    raw_snippets = snippet_pattern.findall(html)

    results = []
    for i, (raw_url, raw_title) in enumerate(raw_links[:count]):
        # 清理标题中的 HTML 标签
        title = re.sub(r"<[^>]+>", "", raw_title).strip()
        # 不转义 HTML 实体
        title = title.replace("&#x27;", "'").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')

        # 从 DuckDuckGo 重定向 URL 中提取真实 URL
        real_url = raw_url
        redirect_match = re.search(r"uddg=([^&]+)", raw_url)
        if redirect_match:
            real_url = urllib.parse.unquote(redirect_match.group(1))

        # 获取对应的摘要
        snippet = ""
        if i < len(raw_snippets):
            snippet = re.sub(r"<[^>]+>", "", raw_snippets[i]).strip()
            snippet = snippet.replace("&#x27;", "'").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')

        if title:
            results.append({
                "title": title,
                "url": real_url,
                "snippet": snippet,
            })

    return results


def _search_via_bing_html(query: str, count: int) -> list[dict]:
    """通过 cn.bing.com 的 HTML 结果页搜索（免费、无需 API Key）。

    存在的理由：实测在部分网络下 DuckDuckGo 与公共 SearXNG 会被重置连接
    （ConnectionResetError 10054），而 cn.bing.com 正常返回。Bing 的 HTML 结构比
    DuckDuckGo 稳定（结果都在 <li class="b_algo"> 里），所以这个后端比 DuckDuckGo
    那个更不容易碎。
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    resp = requests.get(
        "https://cn.bing.com/search",
        params={"q": query, "count": max(count, 10)},
        headers=headers,
        timeout=_SEARCH_TIMEOUT,
    )
    resp.raise_for_status()
    html = resp.text

    results = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, re.DOTALL):
        link = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.DOTALL)
        if not link:
            continue
        url = html_module.unescape(link.group(1)).strip()
        title = html_module.unescape(re.sub(r"<[^>]+>", "", link.group(2))).strip()
        snippet_match = re.search(r'<p[^>]*>(.*?)</p>', block, re.DOTALL)
        snippet = ""
        if snippet_match:
            snippet = html_module.unescape(re.sub(r"<[^>]+>", "", snippet_match.group(1))).strip()
        # Bing wraps some links in its own redirector; keep only real http(s) targets.
        if title and url.startswith("http"):
            results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= count:
            break

    return results


# 公共 SearXNG 实例列表（无需注册，零配置）
# 来源: https://searx.space/ — 自动筛选了在线且支持 JSON API 的实例
_SEARXNG_PUBLIC_INSTANCES = [
    "https://searx.be",
    "https://search.sapti.me",
    "https://searx.tiekoetter.com",
    "https://searx.si",
    "https://search.bus-hit.me",
    "https://searx.daetalytica.com",
    "https://searx.fmac.xyz",
    "https://search.canine.tools",
    "https://search.rowie.at",
    "https://ooglester.com",
]


def _search_via_searxng(query: str, count: int, base_url: str) -> list[dict]:
    """通过 SearXNG 实例搜索。base_url 为空时自动尝试公共实例。"""
    params = {
        "q": query,
        "format": "json",
        "categories": "general",
        "language": "zh-CN",
    }

    urls_to_try: list[str] = []
    if base_url:
        urls_to_try.append(base_url.rstrip("/"))
    else:
        urls_to_try.extend(_SEARXNG_PUBLIC_INSTANCES)

    last_error = ""
    for instance_url in urls_to_try:
        search_url = instance_url.rstrip("/") + "/search"
        try:
            resp = requests.get(
                search_url,
                params=params,
                timeout=_SEARCH_TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()

            results = []
            for item in data.get("results", [])[:count]:
                results.append({
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("content", item.get("snippet", "")),
                })
            if results:
                # 把成功的实例 URL 也记录在结果中，方便调试
                return results
            last_error = f"{instance_url} 返回空结果"
        except requests.exceptions.Timeout:
            last_error = f"{instance_url} 超时"
            continue
        except requests.exceptions.ConnectionError:
            last_error = f"{instance_url} 无法连接"
            continue
        except requests.exceptions.HTTPError as e:
            last_error = f"{instance_url} HTTP {e.response.status_code if e.response else '?'}"
            continue
        except Exception as e:
            last_error = f"{instance_url} {e}"
            continue

    raise RuntimeError(f"所有 SearXNG 实例均不可用（最后错误: {last_error}）")


class WebSearchTool(Tool):
    """调用搜索引擎 API 搜索网页，返回结构化结果。"""

    name = "web_search"
    description = (
        "使用搜索引擎搜索网页，返回标题、URL、摘要（含发布时间和站点）。"
        "适用于：查找最新资讯、搜索未知知识、获取实时信息。"
        "支持站内限定、按时间过滤等语法：site:github.com、after:2026、lang:zh、\"精确短语\"。"
        "返回结果后，可调用 web_fetch 进一步阅读感兴趣的页面。"
        "注意：这是只读操作，不会修改任何文件。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "搜索关键词，支持搜索引擎语法（引号精确匹配、site:限定站点等）",
            },
            "count": {
                "type": "integer",
                "description": "期望返回的结果数量，默认 5，最大 10",
                "default": 5,
            },
        },
        "required": ["query"],
    }

    def execute(self, query: str, count: int = 5) -> str:
        from config import (
            SEARCH_API_TYPE,
            DEEPSEEK_SEARCH_API_KEY,
            DEEPSEEK_SEARCH_BASE_URL,
            BING_SEARCH_API_KEY,
            BING_SEARCH_ENDPOINT,
            BRAVE_SEARCH_API_KEY,
            SEARXNG_URL,
            SEARCH_RESULT_COUNT,
        )

        count = min(max(count, 1), 10)
        count = count or SEARCH_RESULT_COUNT

        # 默认 "auto"：DeepSeek 官方搜索优先（有 Key 时），失败再按可达性回退到免费后端。
        # 单点被墙（实测 DuckDuckGo 与公共 SearXNG 在部分网络下直接 10054）或接口
        # 报错都不应该让"联网"整条链路不可用。
        api_type = (SEARCH_API_TYPE or "auto").lower()

        def _deepseek() -> list[dict]:
            if not DEEPSEEK_SEARCH_API_KEY:
                raise RuntimeError("未配置 DEEPSEEK_SEARCH_API_KEY / DEEPSEEK_API_KEY")
            return _search_via_deepseek(
                query, count, DEEPSEEK_SEARCH_API_KEY, DEEPSEEK_SEARCH_BASE_URL
            )

        def _bing_api() -> list[dict]:
            if not BING_SEARCH_API_KEY:
                raise RuntimeError("未配置 BING_SEARCH_API_KEY")
            return _search_via_bing(query, count, BING_SEARCH_API_KEY, BING_SEARCH_ENDPOINT)

        def _brave() -> list[dict]:
            if not BRAVE_SEARCH_API_KEY:
                raise RuntimeError("未配置 BRAVE_SEARCH_API_KEY")
            return _search_via_brave(query, count, BRAVE_SEARCH_API_KEY)

        def _searxng() -> list[dict]:
            return _search_via_searxng(query, count, SEARXNG_URL)

        def _ddg() -> list[dict]:
            return _search_via_duckduckgo(query, count)

        def _bing_html() -> list[dict]:
            return _search_via_bing_html(query, count)

        by_type = {
            "deepseek": [("deepseek", _deepseek)],
            "bing": [("bing-api", _bing_api)],
            "brave": [("brave", _brave)],
            "searxng": [("searxng", _searxng)],
            "duckduckgo": [("duckduckgo", _ddg)],
            "bing_html": [("bing-html", _bing_html)],
        }
        if api_type == "auto":
            chain = []
            if DEEPSEEK_SEARCH_API_KEY:
                chain.append(("deepseek", _deepseek))
            chain.append(("bing-html", _bing_html))
            if BING_SEARCH_API_KEY:
                chain.append(("bing-api", _bing_api))
            if BRAVE_SEARCH_API_KEY:
                chain.append(("brave", _brave))
            chain += [("duckduckgo", _ddg), ("searxng", _searxng)]
        elif api_type in by_type:
            chain = by_type[api_type]
        else:
            return (
                f"[web_search] 未知的搜索引擎类型: {api_type}。"
                f"请在 .env 中设置 SEARCH_API_TYPE 为 auto/deepseek/bing_html/bing/brave/searxng/duckduckgo"
            )

        results = []
        attempts = []
        engine_used = api_type
        for name, run in chain:
            try:
                results = run() or []
                if results:
                    engine_used = name
                    break
                attempts.append(f"{name}: 无结果")
            except requests.exceptions.Timeout:
                attempts.append(f"{name}: 超时 (>{_SEARCH_TIMEOUT}s)")
            except requests.exceptions.HTTPError as e:
                status = e.response.status_code if e.response is not None else "?"
                attempts.append(f"{name}: HTTP {status}")
            except requests.exceptions.RequestException as e:
                attempts.append(f"{name}: {type(e).__name__}")
            except RuntimeError as e:
                attempts.append(f"{name}: {e}")

        if not results and len(attempts) > 1:
            # Every backend failed: name them all, because "联网不可用" without the
            # reason is what makes this impossible to diagnose from chat.
            return (
                f"[web_search] 所有搜索后端都失败了（{query}）:\n"
                + "\n".join("  - " + a for a in attempts)
                + "\n可设 SEARCH_API_TYPE 指定后端，或配置 BING_SEARCH_API_KEY / BRAVE_SEARCH_API_KEY。"
            )

        if not results:
            return f"[web_search] 搜索「{query}」未找到结果，请尝试更换关键词。"

        # 格式化输出（DeepSeek 结果额外带发布时间/权威度/长摘要，方便模型判断时效与可信度）
        lines = [
            f"[搜索结果] 关键词: {query} · 引擎: {engine_used} · 共 {len(results)} 条",
            "─" * 50,
        ]
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. {r['title']}")
            lines.append(f"   URL: {r['url']}")
            meta = []
            date = str(r.get("date") or "")[:10]
            if date:
                meta.append(f"时间: {date}")
            authority = r.get("authority")
            if authority not in (None, "", -1):
                meta.append(f"权威度: {authority}")
            site_name = str(r.get("site_name") or "")
            if site_name:
                meta.append(f"站点: {site_name}")
            if meta:
                lines.append("   " + " · ".join(meta))
            body = str(r.get("summary") or r.get("snippet") or "").strip()
            if body:
                lines.append(f"   摘要: {body[:500]}")
            lines.append("")

        return "\n".join(lines)
