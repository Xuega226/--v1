import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from desktop_agent_core import DesktopConversation
from desktop_history import bound_desktop_history


class DesktopHistoryTests(unittest.TestCase):
    def test_many_local_exchanges_are_bounded_and_recent_pairs_remain(self):
        system = {"role": "system", "content": "稳定人格与原有摘要"}
        messages = [system]
        for index in range(1000):
            messages.extend(({"role": "user", "content": f"晚安{index}"},
                             {"role": "assistant", "content": f"主人晚安{index}"}))
        result = bound_desktop_history(messages)
        self.assertLessEqual(len(result), 80)
        self.assertIs(result[0], system)
        self.assertEqual("user", result[1]["role"])
        self.assertEqual("主人晚安999", result[-1]["content"])
        self.assertEqual(2001, len(messages))

    def test_tool_exchanges_never_split_at_history_boundary(self):
        messages = [{"role": "system", "content": "人格"}]
        for index in range(30):
            messages.extend([
                {"role": "user", "content": f"查询{index}"},
                {"role": "assistant", "content": None,
                 "tool_calls": [{"id": f"call-{index}", "function": {"name": "search", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"call-{index}", "content": "结果"},
                {"role": "assistant", "content": "查询完成"},
            ])
        result = bound_desktop_history(messages, max_messages=12)
        self.assertEqual("user", result[1]["role"])
        calls = {call["id"] for message in result for call in message.get("tool_calls", [])}
        results = {message["tool_call_id"] for message in result if message["role"] == "tool"}
        self.assertEqual(calls, results)
        self.assertLessEqual(len(result), 12)

    def test_character_budget_preserves_complete_recent_rounds(self):
        messages = [{"role": "system", "content": "人格"}]
        for index in range(20):
            messages.extend(({"role": "user", "content": "询问" * 100},
                             {"role": "assistant", "content": str(index) + "回答" * 100}))
        result = bound_desktop_history(messages, max_characters=1500)
        self.assertLessEqual(sum(len(json.dumps(item, ensure_ascii=False)) for item in result[1:]), 1500)
        self.assertEqual("user", result[1]["role"])
        self.assertTrue(result[-1]["content"].startswith("19"))

    def test_huge_latest_tool_turn_keeps_owner_and_final_text_with_marked_elision(self):
        messages = [{"role": "system", "content": "人格"},
                    {"role": "user", "content": "提问" * 3000},
                    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "结果" * 10000},
                    {"role": "assistant", "content": "回答" * 3000}]
        result = bound_desktop_history(messages, max_characters=1000)
        self.assertEqual(["system", "user", "assistant"], [item["role"] for item in result])
        self.assertTrue(any("省略" in item.get("content", "") for item in result))
        self.assertLessEqual(sum(len(json.dumps(item, ensure_ascii=False)) for item in result[1:]), 1000)
        self.assertEqual(20000, len(messages[3]["content"]))

    def test_no_model_or_repair_work_changes_a_small_normal_conversation(self):
        messages = [{"role": "system", "content": "人格"}, {"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "主人好"}]
        self.assertEqual(messages, bound_desktop_history(messages))
        self.assertEqual([], bound_desktop_history([]))

    def test_huge_tool_output_elision_is_marked_even_when_final_text_fits(self):
        messages = [{"role": "system", "content": "人格"},
                    {"role": "user", "content": "查询"},
                    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "结果" * 10000},
                    {"role": "assistant", "content": "完成"}]
        result = bound_desktop_history(messages, max_characters=1000)
        self.assertEqual(["system", "user", "assistant"], [item["role"] for item in result])
        self.assertIn("中间步骤已省略", result[-1]["content"])

    def test_save_session_trims_memory_and_disk_consistently(self):
        with tempfile.TemporaryDirectory() as root:
            conversation = DesktopConversation.__new__(DesktopConversation)
            conversation.session_file = str(Path(root) / "session.json")
            messages = [{"role": "system", "content": "人格"}]
            for index in range(60):
                messages.extend(({"role": "user", "content": str(index)},
                                 {"role": "assistant", "content": "本地回复"}))
            conversation.agent = SimpleNamespace(messages=messages, _system_prompt="人格")
            conversation._save_session()
            saved = json.loads(Path(conversation.session_file).read_text(encoding="utf-8"))["messages"]
            self.assertEqual(saved, conversation.agent.messages)
            self.assertLessEqual(len(saved), 80)
            conversation._load_session()
            self.assertEqual(saved, conversation.agent.messages)

    def test_orphan_tool_results_are_removed_when_no_caller_is_retained(self):
        messages = [{"role": "system", "content": "人格"},
                    {"role": "tool", "tool_call_id": "missing", "content": "结果"},
                    {"role": "user", "content": "你好"}, {"role": "assistant", "content": "主人好"}]
        self.assertFalse(any(item["role"] == "tool" for item in bound_desktop_history(messages)))

    def test_save_restores_missing_prompt_in_memory_and_disk(self):
        with tempfile.TemporaryDirectory() as root:
            conversation = DesktopConversation.__new__(DesktopConversation)
            conversation.session_file = str(Path(root) / "session.json")
            conversation.agent = SimpleNamespace(messages=[{"role": "user", "content": "你好"}],
                                                 _system_prompt="稳定人格")
            conversation._save_session()
            saved = json.loads(Path(conversation.session_file).read_text(encoding="utf-8"))["messages"]
            self.assertEqual(saved, conversation.agent.messages)
            self.assertEqual("稳定人格", saved[0]["content"])

    def test_large_structured_payload_is_bounded_without_orphaning_tools(self):
        messages = [{"role": "system", "content": "人格"},
                    {"role": "user", "content": [{"type": "image", "data": "x" * 50000}]},
                    {"role": "assistant", "content": "图像说明"}]
        result = bound_desktop_history(messages, max_characters=256)
        self.assertIn("省略", result[1]["content"])
        self.assertEqual("图像说明", result[-1]["content"])


if __name__ == "__main__":
    unittest.main()
