"""搜索策略回归：在 Agent -> llm.chat_completion -> SDK create 边界验证。"""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import llm
from agent import Agent, requires_web_search


SEARCH_MARKER = "外部搜索结果"


def _chunk(*, content=None, tool_calls=None, reasoning_content=None):
    delta = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning_content=reasoning_content,
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tool_call(*, index=0, call_id="call-1", name="web_fetch", arguments="{}"):
    function = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(
        index=index,
        type="function",
        id=call_id,
        function=function,
    )


def _text_stream(text, reasoning_content=None):
    chunks = []
    if reasoning_content:
        chunks.append(_chunk(reasoning_content=reasoning_content))
    chunks.append(_chunk(content=text))
    return iter(chunks)


def _recording_create(streams, require_reasoning_for_tool_calls=False):
    """替换 SDK create：快照每次请求的消息，避免后续 append 污染断言。

    可选按 DeepSeek thinking mode 契约校验工具历史：带 tool_calls 的
    assistant 消息必须有 reasoning_content，且 tool 消息必须配对。
    这能让 mock 像真实 API 一样拒绝不合法的合成工具历史。
    """
    calls = []
    queue = list(streams)

    def create(**kwargs):
        messages = kwargs.get("messages") or []
        valid_tool_call_ids = set()
        for message in messages:
            if message.get("role") == "assistant":
                tool_calls = message.get("tool_calls") or []
                if (
                    require_reasoning_for_tool_calls
                    and tool_calls
                    and "reasoning_content" not in message
                ):
                    raise AssertionError(
                        "thinking mode tool history missing reasoning_content"
                    )
                valid_tool_call_ids.update(
                    call.get("id") for call in tool_calls if call.get("id")
                )
            elif message.get("role") == "tool":
                if message.get("tool_call_id") not in valid_tool_call_ids:
                    raise AssertionError(
                        "tool message without matching assistant tool call"
                    )
        calls.append(
            {
                "messages": copy.deepcopy(messages),
                "kwargs": {key: value for key, value in kwargs.items() if key != "messages"},
            }
        )
        if not queue:
            raise AssertionError("unexpected extra SDK create call")
        return queue.pop(0)

    return create, calls


def _assistant_with_tool(messages, tool_name):
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            if call["function"]["name"] == tool_name:
                return message
    return None


class SearchDetectionTests(unittest.TestCase):
    def test_explicit_search_request_requires_web_search(self):
        self.assertTrue(requires_web_search("【主人】说：帮我搜索一下今日新闻"))
        self.assertTrue(requires_web_search("【主人】说：搜索 OpenAI"))

    def test_fresh_information_requires_web_search(self):
        self.assertTrue(requires_web_search("【主人】说：现在谁是美国总统？"))
        self.assertTrue(requires_web_search("【主人】说：最新的模型版本是什么？"))

    def test_stable_question_does_not_require_web_search(self):
        self.assertFalse(requires_web_search("【主人】说：水的化学式是什么？"))
        self.assertFalse(requires_web_search("【群友】说：我搜索房间里的线索"))


class SearchPolicyAgentBoundaryTests(unittest.TestCase):
    def _run_with_search(
        self,
        *,
        user_input,
        history_input=None,
        streams,
        search_result,
        permission_context=None,
    ):
        agent = Agent(safe_mode=True)
        create, calls = _recording_create(streams)
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(
                agent.tool_map["web_search"],
                "execute",
                return_value=search_result,
            ) as search,
        ):
            events = list(
                agent.run(
                    user_input,
                    history_input=history_input,
                    permission_context=permission_context,
                )
            )
        return agent, calls, search, events

    def test_original_sentence_searches_before_model_and_marks_external_context(self):
        failure = "[web_search] 所有搜索后端都失败了（websearch不可用吗？）"
        agent, calls, search, events = self._run_with_search(
            user_input="websearch不可用吗？",
            streams=[_text_stream("我实际查过了，搜索确实失败了喵")],
            search_result=failure,
        )

        search.assert_called_once_with(query="websearch不可用吗？")
        self.assertEqual([event["type"] for event in events[:2]], ["tool_call", "tool_result"])
        self.assertEqual(events[0]["name"], "web_search")
        self.assertEqual(events[1]["output"], failure)
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(
            [event["content"] for event in events if event["type"] == "token"],
            ["我实际查过了，搜索确实失败了喵"],
        )

        self.assertEqual(len(calls), 1)
        request = calls[0]
        self.assertNotIn("tool_choice", request["kwargs"])
        self.assertNotIn("thinking", request["kwargs"])
        self.assertNotIn("extra_body", request["kwargs"])

        messages = request["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        user_content = messages[1]["content"]
        self.assertIn("websearch不可用吗？", user_content)
        self.assertIn(failure, user_content)
        self.assertIn(SEARCH_MARKER, user_content)
        self.assertNotIn("tool_calls", messages[1])
        self.assertFalse(any(message.get("role") == "tool" for message in messages))

        # 搜索上下文同时进入持久历史，后续轮次仍可用。
        self.assertEqual(
            [message["role"] for message in agent.messages],
            ["system", "user", "assistant"],
        )
        self.assertIn(SEARCH_MARKER, agent.messages[1]["content"])
        self.assertIn(failure, agent.messages[1]["content"])

    def test_explicit_search_success_reaches_answer_chain(self):
        result = "[搜索结果] 关键词：今日新闻 · 共 1 条：今日要闻"
        agent, calls, search, events = self._run_with_search(
            user_input="【主人】说：帮我搜索一下今日新闻",
            history_input="【主人】说：帮我搜索一下今日新闻",
            streams=[_text_stream("查到了，今天要闻是……喵")],
            search_result=result,
        )

        self.assertEqual(search.call_args.kwargs["query"], "今日新闻")
        self.assertIn(result, calls[0]["messages"][-1]["content"])
        self.assertIn(SEARCH_MARKER, calls[0]["messages"][-1]["content"])
        self.assertEqual(
            [event["content"] for event in events if event["type"] == "token"],
            ["查到了，今天要闻是……喵"],
        )
        self.assertFalse(
            any(message.get("role") == "tool" for message in calls[0]["messages"])
        )

    def test_qq_and_wechat_identity_wrappers_do_not_leak_into_presearch_query(self):
        cases = [
            (
                "qq_group_owner",
                "【当前要回应的消息】\n"
                "【群聊123456】【主人】主人猫(ID:10001) 说：帮我搜索一下今日新闻",
                "【群聊123456】【主人】主人猫(ID:10001) 说：帮我搜索一下今日新闻",
                "今日新闻",
            ),
            (
                "qq_group_member",
                "【群聊123456】【群友】测试群友(ID:20002) 说：查一下今天的天气",
                "【群聊123456】【群友】测试群友(ID:20002) 说：查一下今天的天气",
                "今天的天气",
            ),
            (
                "qq_private_owner",
                "【主人】说：帮我搜索一下今日新闻",
                None,
                "今日新闻",
            ),
            (
                "qq_private_member",
                "【群友】说：帮我搜索一下今日新闻",
                None,
                "今日新闻",
            ),
            (
                "wechat_owner",
                "【主人】说：帮我搜索一下今日新闻",
                None,
                "今日新闻",
            ),
            (
                "wechat_user",
                "【用户】wxid_test_user 说：帮我搜索一下今日新闻",
                None,
                "今日新闻",
            ),
            (
                "qq_group_body_keeps_quotes_and_said_text",
                "【群聊123456】【群友】测试群友(ID:20002) 说："
                "帮我搜一下“今天说：天气怎么样”",
                "【群聊123456】【群友】测试群友(ID:20002) 说："
                "帮我搜一下“今天说：天气怎么样”",
                "“今天说：天气怎么样”",
            ),
        ]
        for name, user_input, history_input, expected in cases:
            with self.subTest(name=name):
                _agent, _calls, search, _events = self._run_with_search(
                    user_input=user_input,
                    history_input=history_input,
                    streams=[_text_stream("查到了喵")],
                    search_result="[搜索结果] 公开摘要",
                )
                query = search.call_args.kwargs["query"]
                self.assertEqual(query, expected)
                for leaked in ("ID:", "群聊", "主人猫", "测试群友", "wxid_test_user"):
                    self.assertNotIn(leaked, query)

    def test_fresh_question_searches_with_its_own_text(self):
        agent, calls, search, events = self._run_with_search(
            user_input="【当前要回应的消息】\n【主人】说：现在谁是美国总统？",
            streams=[_text_stream("现任总统是……喵")],
            search_result="[搜索结果] 现任总统",
        )

        self.assertEqual(search.call_args.kwargs["query"], "现在谁是美国总统？")
        self.assertIn("[搜索结果] 现任总统", calls[0]["messages"][-1]["content"])
        self.assertIn(SEARCH_MARKER, calls[0]["messages"][-1]["content"])

    def test_stable_question_does_not_force_search(self):
        agent, calls, search, events = self._run_with_search(
            user_input="【主人】说：水的化学式是什么？",
            streams=[_text_stream("H₂O 喵")],
            search_result="不应被使用",
        )

        search.assert_not_called()
        self.assertEqual([message["role"] for message in calls[0]["messages"]], ["system", "user"])
        self.assertNotIn(SEARCH_MARKER, calls[0]["messages"][-1]["content"])
        self.assertNotIn("tool_choice", calls[0]["kwargs"])
        self.assertEqual(
            [event["content"] for event in events if event["type"] == "token"],
            ["H₂O 喵"],
        )

    def test_autonomous_tool_call_keeps_presearch_visible_and_reasoning_contract(self):
        search_result = "[搜索结果] 官网公告"
        fetch_result = "[网页内容] 官方说明"
        first = iter(
            [
                _chunk(
                    reasoning_content="先看看官网",
                    tool_calls=[
                        _tool_call(
                            call_id="call-fetch",
                            name="web_fetch",
                            arguments='{"url":"https://example.com"}',
                        )
                    ],
                )
            ]
        )
        second = _text_stream("官网写的是这样的喵", reasoning_content="整理答案")
        agent = Agent(safe_mode=True)
        create, calls = _recording_create(
            [first, second],
            require_reasoning_for_tool_calls=True,
        )
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(
                agent.tool_map["web_search"],
                "execute",
                return_value=search_result,
            ),
            patch.object(
                agent.tool_map["web_fetch"],
                "execute",
                return_value=fetch_result,
            ),
        ):
            events = list(agent.run("帮我搜索一下官网最新公告"))

        # 同一轮后续工具请求中，预搜索结果仍然可见。
        self.assertEqual(
            [message["role"] for message in calls[1]["messages"]],
            ["system", "user", "assistant", "tool"],
        )
        self.assertIn(SEARCH_MARKER, calls[1]["messages"][1]["content"])
        self.assertIn(search_result, calls[1]["messages"][1]["content"])

        fetch_assistant = _assistant_with_tool(calls[1]["messages"], "web_fetch")
        self.assertIsNotNone(fetch_assistant)
        self.assertEqual(fetch_assistant["reasoning_content"], "先看看官网")
        self.assertEqual(calls[1]["messages"][3]["tool_call_id"], "call-fetch")
        self.assertEqual(calls[1]["messages"][3]["content"], fetch_result)

        # 预搜索没有伪造 assistant tool_calls / reasoning_content。
        self.assertIsNone(_assistant_with_tool(calls[1]["messages"], "web_search"))
        self.assertFalse(
            any(message.get("role") == "tool" and "官网公告" in message["content"]
                for message in calls[1]["messages"])
        )

        # 思考内容只回传，不作为 token 展示。
        token_contents = [event["content"] for event in events if event["type"] == "token"]
        self.assertEqual(token_contents, ["官网写的是这样的喵"])
        self.assertNotIn("先看看官网", token_contents)
        self.assertNotIn("整理答案", token_contents)

        # 历史中的纯文本答复也保留实际收到的 reasoning_content。
        self.assertEqual(agent.messages[-1]["role"], "assistant")
        self.assertEqual(agent.messages[-1]["content"], "官网写的是这样的喵")
        self.assertEqual(agent.messages[-1]["reasoning_content"], "整理答案")

    def test_stable_question_can_still_call_tools_autonomously(self):
        first = iter(
            [
                _chunk(
                    tool_calls=[
                        _tool_call(
                            call_id="call-search",
                            name="web_search",
                            arguments='{"query":"H2O"}',
                        )
                    ],
                )
            ]
        )
        second = _text_stream("查到水的资料了喵")
        agent = Agent(safe_mode=True)
        create, calls = _recording_create([first, second])
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(
                agent.tool_map["web_search"],
                "execute",
                return_value="[搜索结果] 水",
            ) as search,
        ):
            list(agent.run("【主人】说：水的化学式是什么？"))

        # 普通问题不预搜索，但模型自主发起的工具调用仍正常执行。
        search.assert_called_once_with(query="H2O")
        self.assertEqual(
            [message["role"] for message in calls[1]["messages"]],
            ["system", "user", "assistant", "tool"],
        )
        assistant = _assistant_with_tool(calls[1]["messages"], "web_search")
        self.assertIsNotNone(assistant)
        self.assertNotIn("reasoning_content", assistant)

    def test_model_tool_call_without_reasoning_is_not_fabricated(self):
        fetch_result = "[网页内容] 官方说明"
        first = iter(
            [
                _chunk(
                    tool_calls=[
                        _tool_call(
                            call_id="call-fetch",
                            name="web_fetch",
                            arguments='{"url":"https://example.com"}',
                        )
                    ],
                )
            ]
        )
        second = _text_stream("查完了喵")
        agent = Agent(safe_mode=True)
        create, calls = _recording_create([first, second])
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(agent.tool_map["web_search"], "execute", return_value="[搜索结果] 官网"),
            patch.object(agent.tool_map["web_fetch"], "execute", return_value=fetch_result),
        ):
            list(agent.run("帮我搜索一下官网最新公告"))

        fetch_assistant = _assistant_with_tool(calls[1]["messages"], "web_fetch")
        self.assertIsNotNone(fetch_assistant)
        self.assertNotIn("reasoning_content", fetch_assistant)
        self.assertNotIn("reasoning_content", agent.messages[-1])

    def test_two_consecutive_explicit_searches_keep_valid_history(self):
        first_result = "[搜索结果] 今日新闻：第一条"
        second_result = "[搜索结果] 明日天气：晴"
        agent = Agent(safe_mode=True)
        create, calls = _recording_create(
            [
                _text_stream("第一次答复喵"),
                _text_stream("第二次答复喵"),
            ]
        )
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(
                agent.tool_map["web_search"],
                "execute",
                side_effect=[first_result, second_result],
            ) as search,
        ):
            list(agent.run("帮我搜索一下今日新闻"))
            list(agent.run("帮我搜索一下明日天气"))

        self.assertEqual(
            [call.kwargs["query"] for call in search.call_args_list],
            ["今日新闻", "明日天气"],
        )
        # 第一次请求的快照不因第二轮 append 而改变。
        self.assertEqual(
            [message["role"] for message in calls[0]["messages"]],
            ["system", "user"],
        )
        self.assertNotIn("明日天气", calls[0]["messages"][1]["content"])

        second_request = calls[1]["messages"]
        self.assertEqual(
            [message["role"] for message in second_request],
            ["system", "user", "assistant", "user"],
        )
        self.assertIn(first_result, second_request[1]["content"])
        self.assertIn(SEARCH_MARKER, second_request[1]["content"])
        self.assertIn(second_result, second_request[3]["content"])
        self.assertIn(SEARCH_MARKER, second_request[3]["content"])
        self.assertNotIn("tool_calls", second_request[2])
        self.assertFalse(any(message.get("role") == "tool" for message in second_request))
        for message in second_request:
            if message.get("role") == "assistant":
                self.assertNotIn("tool_calls", message)

        # 持久历史同样保留两轮的外部搜索上下文。
        self.assertEqual(
            [message["role"] for message in agent.messages],
            ["system", "user", "assistant", "user", "assistant"],
        )
        self.assertIn(first_result, agent.messages[1]["content"])
        self.assertIn(second_result, agent.messages[3]["content"])
        self.assertFalse(any(message.get("role") == "tool" for message in agent.messages))

    def test_history_input_background_keeps_search_context_in_request_and_history(self):
        history_input = "【主人】说：帮我搜索一下今日新闻"
        user_input = "【群聊12345】最近群聊背景\n【当前要回应的消息】\n" + history_input
        result = "[搜索结果] 今日新闻：第一条"
        agent, calls, search, events = self._run_with_search(
            user_input=user_input,
            history_input=history_input,
            streams=[_text_stream("查到了喵")],
            search_result=result,
        )

        self.assertEqual(search.call_args.kwargs["query"], "今日新闻")
        request_user = calls[0]["messages"][-1]["content"]
        self.assertIn("最近群聊背景", request_user)
        self.assertIn(result, request_user)
        self.assertIn(SEARCH_MARKER, request_user)

        history_user = agent.messages[-2]["content"]
        self.assertIn(history_input, history_user)
        self.assertIn(result, history_user)
        self.assertIn(SEARCH_MARKER, history_user)
        self.assertNotIn("最近群聊背景", history_user)

    def test_historical_reasoning_content_is_preserved_across_turns(self):
        agent = Agent(safe_mode=True)
        create, calls = _recording_create(
            [
                _text_stream("H₂O 喵", reasoning_content="第一轮推理"),
                _text_stream("查到了喵", reasoning_content="第二轮推理"),
            ]
        )
        with (
            patch.object(llm.client.chat.completions, "create", side_effect=create),
            patch.object(agent.tool_map["web_search"], "execute", return_value="[搜索结果] 今日新闻"),
        ):
            list(agent.run("【主人】说：水的化学式是什么？"))
            list(agent.run("帮我搜索一下今日新闻"))

        second_request = calls[1]["messages"]
        self.assertEqual(
            [message["role"] for message in second_request],
            ["system", "user", "assistant", "user"],
        )
        self.assertEqual(second_request[2]["reasoning_content"], "第一轮推理")
        self.assertNotIn("tool_calls", second_request[2])
        self.assertIn(SEARCH_MARKER, second_request[3]["content"])


if __name__ == "__main__":
    unittest.main()
