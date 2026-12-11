import unittest
from unittest.mock import patch

import httpx
import openai

import llm


def _response(status_code):
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    return httpx.Response(status_code, request=request)


def _status_error(error_type, status_code, message="api error"):
    return error_type(
        message,
        response=_response(status_code),
        body={"error": {"message": message}},
    )


class ChatCompletionRequestTests(unittest.TestCase):
    def test_compatible_request_omits_named_tool_choice_and_keeps_thinking(self):
        sentinel = object()
        schema = {
            "type": "function",
            "function": {"name": "web_search", "parameters": {"type": "object"}},
        }
        with patch.object(llm.client.chat.completions, "create", return_value=sentinel) as create:
            result = llm.chat_completion(
                [{"role": "user", "content": "你好"}],
                tools=[schema],
                stream=True,
                tool_choice=None,
            )

        self.assertIs(result, sentinel)
        kwargs = create.call_args.kwargs
        self.assertNotIn("tool_choice", kwargs)
        self.assertNotIn("thinking", kwargs)
        self.assertNotIn("extra_body", kwargs)
        self.assertTrue(kwargs["stream"])
        self.assertEqual(kwargs["tools"], [schema])

    def test_tool_history_and_reasoning_content_are_sent_verbatim(self):
        sentinel = object()
        schema = {
            "type": "function",
            "function": {"name": "web_fetch", "parameters": {"type": "object"}},
        }
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "外部搜索结果在用户消息里"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "真实收到的推理",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "web_fetch", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": "工具结果"},
        ]
        with patch.object(llm.client.chat.completions, "create", return_value=sentinel) as create:
            result = llm.chat_completion(messages, tools=[schema], stream=False)

        self.assertIs(result, sentinel)
        sent_messages = create.call_args.kwargs["messages"]
        self.assertEqual(sent_messages, messages)
        self.assertEqual(sent_messages[2]["reasoning_content"], "真实收到的推理")
        self.assertEqual(sent_messages[3]["tool_call_id"], "call-1")


class ChatCompletionRetryTests(unittest.TestCase):
    def test_bad_request_raises_immediately_without_retry(self):
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = _status_error(
                openai.BadRequestError,
                400,
                "Thinking mode does not support this tool_choice",
            )
            with self.assertRaises(openai.BadRequestError):
                llm.chat_completion([{"role": "user", "content": "搜索一下"}])

        self.assertEqual(create.call_count, 1)
        sleep.assert_not_called()

    def test_authentication_error_raises_immediately_without_retry(self):
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = _status_error(openai.AuthenticationError, 401)
            with self.assertRaises(openai.AuthenticationError):
                llm.chat_completion([{"role": "user", "content": "你好"}])

        self.assertEqual(create.call_count, 1)
        sleep.assert_not_called()

    def test_unprocessable_tool_arguments_raise_immediately_without_retry(self):
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = _status_error(
                openai.UnprocessableEntityError,
                422,
                "tool arguments invalid",
            )
            with self.assertRaises(openai.UnprocessableEntityError):
                llm.chat_completion([{"role": "user", "content": "搜索一下"}])

        self.assertEqual(create.call_count, 1)
        sleep.assert_not_called()

    def test_rate_limit_is_retried_then_succeeds(self):
        sentinel = object()
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = [
                _status_error(openai.RateLimitError, 429, "rate limited"),
                sentinel,
            ]
            result = llm.chat_completion([{"role": "user", "content": "你好"}])

        self.assertIs(result, sentinel)
        self.assertEqual(create.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_server_error_is_retried(self):
        sentinel = object()
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep"),
        ):
            create.side_effect = [
                _status_error(openai.InternalServerError, 500, "server error"),
                sentinel,
            ]
            result = llm.chat_completion([{"role": "user", "content": "你好"}])

        self.assertIs(result, sentinel)
        self.assertEqual(create.call_count, 2)

    def test_connection_error_retry_is_bounded(self):
        request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = openai.APIConnectionError(request=request)
            with self.assertRaises(openai.APIConnectionError):
                llm.chat_completion(
                    [{"role": "user", "content": "你好"}],
                    max_retries=3,
                )

        self.assertEqual(create.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_non_api_exception_is_not_retried(self):
        with (
            patch.object(llm.client.chat.completions, "create") as create,
            patch.object(llm.time, "sleep") as sleep,
        ):
            create.side_effect = ValueError("bad payload")
            with self.assertRaises(ValueError):
                llm.chat_completion([{"role": "user", "content": "你好"}])

        self.assertEqual(create.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
