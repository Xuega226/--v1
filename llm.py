import time
import openai
from config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    MAX_TOKENS,
    TEMPERATURE,
)

client = openai.OpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url=DEEPSEEK_BASE_URL,
    timeout=30.0,
)


def _is_retryable_api_error(error: openai.APIError) -> bool:
    """只重试暂时性错误；确定性 400/401/403/404/422 立即抛出。"""
    if isinstance(
        error,
        (openai.RateLimitError, openai.APIConnectionError, openai.APITimeoutError),
    ):
        return True
    if isinstance(error, openai.InternalServerError):
        return True
    if isinstance(error, openai.APIStatusError):
        status = getattr(error, "status_code", None)
        return isinstance(status, int) and 500 <= status < 600
    return False


def chat_completion(messages, tools=None, stream=True, max_retries=3, tool_choice=None):
    """
    调用 DeepSeek API，自动重试。

    Args:
        messages: 消息列表
        tools: 工具 schema 列表
        stream: 是否流式返回
        max_retries: 最大尝试次数（仅对暂时性错误生效）
        tool_choice: 工具选择策略；留空时由模型自主决定

    Returns:
        stream=True  → 迭代器
        stream=False → Completion 对象
    """
    kwargs = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
        "stream": stream,
    }
    if tools:
        kwargs["tools"] = tools
    if tool_choice is not None:
        kwargs["tool_choice"] = tool_choice

    attempts = max(1, int(max_retries))
    for attempt in range(attempts):
        try:
            return client.chat.completions.create(**kwargs)
        except openai.APIError as e:
            # 工具参数拒绝等确定性错误重试也不会成功，立即抛出。
            if not _is_retryable_api_error(e) or attempt >= attempts - 1:
                raise
            wait = 2**attempt
            print(f"\n[API 错误，{wait}s 后重试…] {e}")
            time.sleep(wait)
        except Exception as e:
            raise e
