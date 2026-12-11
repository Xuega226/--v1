import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from pathlib import Path

from agent import Agent
from desktop_agent_core import (
    DESKTOP_SYSTEM_PROMPT,
    DesktopConversation,
    DesktopCore,
    DesktopGoalPlanner,
    PipeClient,
    RuntimeStore,
    _SUFFIX_KAOMOJI,
    _atomic_json_write,
)


class RuntimeStoreTests(unittest.TestCase):
    def test_desktop_system_prompt_keeps_shared_identity_and_relationship_voice(self):
        self.assertIn("未名子核心人格卡", DESKTOP_SYSTEM_PROMPT)
        self.assertIn("主人是你最重要的人", DESKTOP_SYSTEM_PROMPT)
        self.assertIn("不要退化成没有关系感的通用客服", DESKTOP_SYSTEM_PROMPT)
        self.assertIn("桌面载体规则", DESKTOP_SYSTEM_PROMPT)
        self.assertIn("这条通道的颜文字密度更高", DESKTOP_SYSTEM_PROMPT)
        self.assertIn("颜文字是你表达情绪的首选", DESKTOP_SYSTEM_PROMPT)
        self.assertNotIn("大多数回复至少自然带一个", DESKTOP_SYSTEM_PROMPT)

    def test_qq_safe_agent_uses_the_same_core_persona_card(self):
        prompt = Agent(safe_mode=True)._system_prompt
        self.assertIn("未名子核心人格卡", prompt)
        self.assertIn("主人是你最重要的人", prompt)
        self.assertIn("颜文字是你表达情绪的首选", prompt)

    def test_proactive_style_validation_keeps_messages_grounded(self):
        care = {"kind": "care_break"}
        self.assertTrue(DesktopCore._valid_proactive_style(care, "主人忙了很久，要不要喝口水休息一下？"))
        self.assertFalse(DesktopCore._valid_proactive_style(care, "我看到你正在写代码，快休息。"))
        self.assertFalse(DesktopCore._valid_proactive_style({"kind": "follow_up"}, "主人今天也很可爱。"))
        suggestion = {
            "kind": "suggestion", "project_id": "p1",
            "title": "高考数学考前冲刺PPT：检查演示文稿的版式、图表和错字",
        }
        self.assertTrue(DesktopCore._valid_proactive_style(
            suggestion, "主人，我整理高考数学考前冲刺PPT时，觉得可以再检查一下版式和错字，喵。"
        ))
        self.assertFalse(DesktopCore._valid_proactive_style(
            suggestion, "主人，项目里有一个下一步建议，可以看看。"
        ))

    def test_proactive_digest_reference_is_answered_from_persisted_children(self):
        reference = {
            "candidate": {"message": "主人，这里积累了两件事情。"},
            "children": [
                {
                    "title": "检查文档结构并整理摘要",
                    "reason": "文档已经生成但尚未校对",
                    "project_id": "p1",
                },
                {
                    "title": "检查演示文稿版式",
                    "reason": "演示文稿尚未质量检查",
                    "project_id": "p2",
                },
            ],
        }
        context, answer = DesktopCore._format_proactive_reference(
            reference, {"p1": "C++ 基础知识文档", "p2": "桌面 Agent 介绍"}
        )
        self.assertIn("这 2 件", answer)
        self.assertIn("「C++ 基础知识文档」项目", answer)
        self.assertIn("「桌面 Agent 介绍」项目", answer)
        self.assertIn("文档已经生成但尚未校对", context)
        self.assertIn("不要说不知道", context)

    @patch("desktop_agent_core.kernel32")
    def test_pipe_send_queues_without_blocking_on_write_file(self, kernel32):
        write_started = __import__("threading").Event()
        allow_write = __import__("threading").Event()

        def blocked_write(*args):
            write_started.set()
            allow_write.wait(1)
            return 0

        kernel32.WriteFile.side_effect = blocked_write
        client = PipeClient(123)
        try:
            self.assertTrue(client.send({"type": "status"}))
            self.assertTrue(write_started.wait(0.5))
            self.assertTrue(client.send({"type": "status", "second": True}))
        finally:
            allow_write.set()
            client.close()

    def test_short_affectionate_gesture_has_immediate_local_response(self):
        response = DesktopConversation._local_gesture_response("摸摸头")
        self.assertIn("主人", response)
        self.assertIn("摸", response)
        self.assertIn("我", response)
        self.assertNotIn("未名子", response)
        self.assertEqual(DesktopConversation._local_gesture_response("帮我分析摸头的含义"), "")

    def test_music_commands_are_parsed_into_deterministic_desktop_actions(self):
        snapshot = {
            "tracks": ["Rain", "Forest Night", "Study Beats"],
            "current_index": 1,
            "is_playing": True,
            "volume": 0.42,
            "repeat_mode": "Sequential",
        }
        cases = {
            "下一首": {"action": "next"},
            "音量调到30%": {"action": "set_volume", "value": 0.3},
            "声音小一点": {"action": "set_volume", "value": 0.32},
            "单曲循环": {"action": "set_repeat", "mode": "RepeatOne"},
            "播放第二首": {"action": "play_index", "index": 1},
            "播放《Study Beats》": {"action": "play_index", "index": 2},
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                command, response = DesktopCore._music_chat_material(text, snapshot)
                self.assertEqual(expected, command)
                self.assertIn("主人", response)

    def test_music_status_and_unrelated_requests_do_not_emit_commands(self):
        snapshot = {
            "tracks": ["Rain", "Forest Night"],
            "current_index": 1,
            "is_playing": False,
            "volume": 0.42,
        }
        command, response = DesktopCore._music_chat_material("现在播放什么歌", snapshot)
        self.assertIsNone(command)
        self.assertIn("Forest Night", response)
        self.assertIn("暂停", response)

        command, response = DesktopCore._music_chat_material("帮我写一个音乐播放器", snapshot)
        self.assertIsNone(command)
        self.assertEqual("", response)

    def test_music_point_request_reports_empty_or_out_of_range_playlist(self):
        command, response = DesktopCore._music_chat_material("播放音乐", {"tracks": []})
        self.assertIsNone(command)
        self.assertIn("播放列表还是空的", response)

        command, response = DesktopCore._music_chat_material(
            "播放第十首", {"tracks": ["A", "B"], "current_index": 0}
        )
        self.assertIsNone(command)
        self.assertIn("只有 2 首", response)

    def test_local_gesture_obeys_expression_rotation(self):
        kaomoji = DesktopConversation._local_gesture_response("摸摸头", "kaomoji")
        gesture = DesktopConversation._local_gesture_response("摸摸头", "gesture")
        plain = DesktopConversation._local_gesture_response("摸摸头", "plain")
        self.assertIn("*/ω＼*", kaomoji)
        self.assertNotIn("喵", kaomoji)
        self.assertIn("猫耳", gesture)
        self.assertNotIn("喵", gesture)
        self.assertNotIn("喵", plain)
        self.assertNotIn("*/ω＼*", plain)

    def test_local_gesture_keeps_first_person_voice(self):
        for gesture_text in ("摸摸头", "抱抱", "拍拍"):
            for expression in ("kaomoji", "meow", "gesture", "plain"):
                with self.subTest(gesture=gesture_text, expression=expression):
                    response = DesktopConversation._local_gesture_response(
                        gesture_text, expression
                    )
                    self.assertTrue(response)
                    self.assertIn("我", response)
                    self.assertNotIn("未名子", response)

    def test_missing_planned_kaomoji_gets_one_stream_safe_suffix(self):
        suffix = DesktopConversation._planned_expression_suffix("主人，我整理好啦。", "kaomoji")
        self.assertIn(suffix, _SUFFIX_KAOMOJI)
        self.assertEqual(
            DesktopConversation._planned_expression_suffix("主人，我整理好啦。", "meow"),
            "",
        )
        self.assertEqual(
            DesktopConversation._planned_expression_suffix("主人，我整理好啦。", "kaomoji"),
            suffix,
        )

    def test_kaomoji_may_stack_but_stops_at_the_limit(self):
        # 只有一个颜文字时允许再堆一个
        one = DesktopConversation._planned_expression_suffix("主人，我整理好啦 (｡･ω･｡)", "kaomoji")
        self.assertIn(one, _SUFFIX_KAOMOJI)
        # 括号里不是颜文字的话不算数（避免把“（三分钟）”当成颜文字）
        self.assertIn(
            DesktopConversation._planned_expression_suffix("主人，等我（三分钟）就好。", "kaomoji"),
            _SUFFIX_KAOMOJI,
        )
        # 已经堆到上限就不要再补
        self.assertEqual(
            DesktopConversation._planned_expression_suffix(
                "主人，我整理好啦 (｡･ω･｡) 真的 (*´▽`*) 好啦 (>_<)", "kaomoji"
            ),
            "",
        )
        self.assertEqual(DesktopConversation._kaomoji_count("主人，我整理好啦。"), 0)
        self.assertEqual(DesktopConversation._kaomoji_count("主人 (｡･ω･｡) (~_~;) (>_<)"), 3)

    def test_planned_kaomoji_suffix_varies_instead_of_repeating_one_face(self):
        suffixes = {
            DesktopConversation._planned_expression_suffix(f"主人，第{index}件事我整理好啦。", "kaomoji")
            for index in range(30)
        }
        self.assertGreater(len(suffixes), 1)
        self.assertTrue(suffixes.issubset(set(_SUFFIX_KAOMOJI)))

    def test_run_lifecycle_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "runtime.db")
            store = RuntimeStore(path)
            run_id = store.begin()
            store.heartbeat(run_id)
            store.event("test.event", "ok")
            store.finish(run_id, "test")

            with closing(sqlite3.connect(path)) as db:
                row = db.execute(
                    "SELECT pid,heartbeat_at,stopped_at,stop_reason FROM core_runs WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                event = db.execute(
                    "SELECT kind,detail FROM runtime_events WHERE kind='test.event'"
                ).fetchone()

            self.assertIsNotNone(row)
            self.assertGreater(row[1], 0)
            self.assertGreater(row[2], 0)
            self.assertEqual(row[3], "test")
            self.assertEqual(event, ("test.event", "ok"))

    def test_atomic_json_write_replaces_complete_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            _atomic_json_write(path, {"value": "第一次"})
            _atomic_json_write(path, {"value": "第二次", "ready": True})
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(payload, {"value": "第二次", "ready": True})
            self.assertFalse(Path(path + ".tmp").exists())

    def test_goal_planner_parses_json_fence_and_ignores_surrounding_text(self):
        value = DesktopGoalPlanner._parse_model_plan(
            '```json\n{"title":"写笔记","steps":[{"kind":"workspace.write_text",'
            '"relative_path":"notes/a.md","content":"A"}]}\n```'
        )
        self.assertEqual(value["title"], "写笔记")
        self.assertEqual(value["steps"][0]["relative_path"], "notes/a.md")

    def test_goal_planner_fallback_keeps_explicit_safe_path_and_content(self):
        value = DesktopGoalPlanner._fallback("创建 notes/rest.md，内容：主人记得休息")
        self.assertEqual(value["steps"][1]["relative_path"], "notes/rest.md")
        self.assertEqual(value["steps"][1]["content"], "主人记得休息")
        self.assertEqual(value["steps"][0]["kind"], "content.prepare")

    def test_goal_planner_fallback_builds_research_workflow_when_sources_are_requested(self):
        value = DesktopGoalPlanner._fallback("搜索 C++ 智能指针资料并写成 notes/pointers.md，附来源")
        self.assertEqual([step["kind"] for step in value["steps"]], [
            "web.research", "document.compose", "workspace.write_text"
        ])
        self.assertEqual(value["steps"][2]["content_from_step"], 2)

    def test_goal_planner_fallback_builds_preview_first_presentation_workflow(self):
        value = DesktopGoalPlanner._fallback("制作一份桌面 Agent 介绍 PPT，保存为 presentations/agent.pptx")
        self.assertEqual([step["kind"] for step in value["steps"]], [
            "presentation.prepare", "workspace.write_presentation"
        ])
        self.assertEqual(value["steps"][0]["template"], "auto_grid")
        self.assertGreaterEqual(len(value["steps"][0]["slides"]), 3)
        self.assertEqual(value["steps"][1]["relative_path"], "presentations/agent.pptx")
        self.assertEqual(value["steps"][1]["source_step_sequence"], 1)

    def test_goal_planner_fallback_adds_image_search_for_visual_presentation(self):
        value = DesktopGoalPlanner._fallback(
            "制作一份带配图的夏日森林 PPT，保存为 presentations/summer.pptx"
        )
        self.assertEqual([step["kind"] for step in value["steps"]], [
            "presentation.image_search", "presentation.prepare", "workspace.write_presentation"
        ])
        self.assertEqual(value["steps"][1]["asset_step_sequence"], 1)
        self.assertEqual(value["steps"][1]["brand_template"], "codex_grid")
        self.assertEqual(value["steps"][2]["source_step_sequence"], 2)


if __name__ == "__main__":
    unittest.main()
