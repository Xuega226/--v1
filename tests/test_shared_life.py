from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from activity_ledger import ActivityLedger
from desktop_agent_core import DesktopConversation, DesktopCore
from desktop_proactive import DesktopProactiveManager
from shared_life import SharedLifeManager


class SharedLifeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "shared.json"
        self.now = datetime(2026, 10, 5, 19, 0).timestamp()
        self.manager = SharedLifeManager(str(self.path), "owner")

    def tearDown(self):
        self.temp.cleanup()

    def tell(self, text, offset=0, event_id=""):
        return self.manager.prepare_turn(text, now=self.now + offset, event_id=event_id)

    def play(self, title="Rain", offset=0, playing=True):
        self.manager.observe_music({"tracks": [title], "current_index": 0, "is_playing": playing}, now=self.now + offset)

    def test_actual_music_preference_has_source_quote_and_time(self):
        self.play()
        self.tell("这首歌我最近很喜欢", 1, "like")
        state = self.manager.snapshot()
        self.assertEqual(2, len(state["fragments"]))
        preference = state["fragments"][-1]
        self.assertEqual("Rain", preference["title"])
        self.assertEqual("owner.message", preference["source"])
        self.assertEqual("这首歌我最近很喜欢", preference["quote"])
        self.assertEqual("like", preference["source_event_id"])
        self.assertEqual(self.now + 1, preference["updated_at"])
        recap = self.tell("回顾今天", 2)["response"]
        self.assertIn("关于《Rain》", recap)
        self.assertNotIn("我听", recap)

    def test_play_command_does_not_confirm_playback(self):
        self.tell("播放《Rain》")
        self.assertEqual([], self.manager.snapshot()["fragments"])
        self.play(playing=False)
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_stale_or_restarted_player_does_not_bind_this_song(self):
        self.play()
        self.tell("这首歌我喜欢", 121)
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))
        restarted = SharedLifeManager(str(self.path), "owner")
        restarted.prepare_turn("这首歌我喜欢", now=self.now + 1)
        self.assertEqual(1, len(restarted.snapshot()["fragments"]))

    def test_this_song_does_not_pull_a_different_previous_preference(self):
        self.play("Rain")
        self.tell("这首歌我很喜欢", 1)
        self.play("Forest", 2)
        result = self.tell("这首歌的旋律很特别", 3)
        self.assertNotIn("Rain", result["context"])
        stale = self.tell("这首歌听着很舒服", 123)
        self.assertEqual("", stale["context"])

    def test_player_heartbeats_are_not_new_events_or_disk_writes(self):
        self.play()
        with patch("shared_life.atomic_write_json") as writer:
            for index in range(1, 50):
                self.play(offset=index)
            writer.assert_not_called()
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))

    def test_music_change_and_new_day_are_actual_distinct_events(self):
        self.play()
        self.play("Forest", 1)
        self.play("Rain", 86400)
        self.assertEqual(3, len(self.manager.snapshot()["fragments"]))

    def test_player_only_memory_can_be_recalled_without_claiming_hearing(self):
        self.play()
        result = self.tell("还记得之前放的那首歌吗", 1)
        self.assertIn("Rain", result["context"])
        self.assertIn("desktop.player", result["context"])
        self.assertIn("只证明播放器状态", result["context"])
        self.assertNotIn("我听", self.tell("回顾今天", 2)["response"])

    def test_invalid_player_input_is_not_confirmed(self):
        for value in ({"tracks": ["Rain"], "current_index": True, "is_playing": True},
                      {"tracks": ["Rain"], "current_index": 0, "is_playing": "false"},
                      {"tracks": [""], "current_index": 0, "is_playing": True}):
            self.manager.observe_music(value, now=self.now)
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_daily_share_persists_across_restart(self):
        self.tell("今天去了公园，看到了一只橘猫", event_id="park")
        restarted = SharedLifeManager(str(self.path), "owner")
        result = restarted.prepare_turn("还记得那只橘猫吗", now=self.now + 100)
        self.assertIn("橘猫", result["context"])
        self.assertIn("2026-10-05", result["context"])
        self.assertEqual(1, len(restarted.snapshot()["fragments"]))

    def test_replay_is_idempotent_even_for_clear_control(self):
        self.tell("清空共同片段", event_id="clear")
        self.tell("今天我很开心", 1, "new")
        self.tell("清空共同片段", 2, "clear")
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))
        self.tell("今天我很开心", 3, "new")
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))

    def test_hypothetical_questions_work_and_credentials_are_not_memories(self):
        for index, text in enumerate(("如果我喜欢听《Rain》怎么办", "我喜欢《Rain》吗？", "今天帮我实现代码",
                                      "今天我想告诉你 api_key=abcdefghijk", "假设我回来了", "例如安静陪我")):
            self.tell(text, index)
        self.assertEqual([], self.manager.snapshot()["fragments"])
        self.assertFalse(self.manager.quiet)

    def test_quoted_or_reported_controls_do_not_change_our_conversation(self):
        self.tell("今天朋友对我说安静陪我")
        self.assertFalse(self.manager.quiet)
        self.tell("安静陪我", 1)
        self.tell("今天朋友对我说可以说话了", 2)
        self.assertTrue(self.manager.quiet)

    def test_return_with_a_new_question_is_not_replaced_by_a_greeting(self):
        self.tell("今天我看到了一只橘猫")
        self.tell("我先离开一会", 1)
        result = self.tell("我回来了，橘猫为什么喜欢纸箱？", 2)
        self.assertEqual("", result["response"])
        self.assertIn("橘猫", result["context"])

    def test_compound_companion_commands_do_not_discard_current_questions(self):
        self.tell("今天我看到了一只橘猫")
        quiet = self.tell("安静陪我，橘猫为什么喜欢纸箱？", 1)
        self.assertEqual("", quiet["response"])
        self.assertIn("安静陪伴", quiet["context"])
        self.assertTrue(self.manager.quiet)
        question = self.tell("我先离开一会，帮我解释刚才的问题", 2)
        self.assertEqual("", question["response"])
        changed = self.tell("换个话题，说说雨天为什么让人放松", 3)
        self.assertEqual("", changed["response"])
        self.assertIn("新问题", changed["context"])
        polite = self.tell("安静陪我好吗？", 4)
        self.assertTrue(polite["response"])

    def test_positive_preference_can_be_corrected_without_old_context(self):
        self.tell("我喜欢听《Rain》")
        self.tell("我现在不喜欢听《Rain》了", 1)
        result = self.tell("还记得《Rain》吗", 2)
        self.assertIn("不喜欢", result["context"])
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))

    def test_related_context_is_offered_once_unless_explicitly_requested(self):
        self.tell("今天我去了公园，看到橘猫")
        first = self.tell("那只橘猫很可爱", 1)
        self.assertTrue(first["context"])
        self.manager.complete_turn(first, succeeded=True, now=self.now + 2)
        self.assertEqual("", self.tell("那只橘猫很可爱", 3)["context"])
        self.assertTrue(self.tell("还记得那只橘猫吗", 4)["context"])

    def test_failed_response_does_not_consume_context(self):
        self.tell("今天我去了公园，看到橘猫")
        first = self.tell("那只橘猫很可爱", 1)
        self.manager.complete_turn(first, succeeded=False, now=self.now + 2)
        self.assertTrue(self.tell("那只橘猫很可爱", 3)["context"])

    def test_unknown_named_subject_does_not_invent_recollection(self):
        self.tell("我喜欢听《Rain》")
        self.assertEqual("", self.tell("还记得《Unknown》吗", 1)["context"])

    def test_unrelated_message_does_not_receive_old_story(self):
        self.tell("今天我去了公园，看到橘猫")
        self.assertEqual("", self.tell("现在几点了", 1)["context"])

    def test_leave_return_continuation_and_repeat_return(self):
        self.tell("今天我去了公园，看到橘猫，回来再聊", 0)
        self.tell("我先离开一会", 1)
        result = self.tell("我回来了", 2)
        self.assertIn("橘猫", result["response"])
        self.manager.complete_turn(result, succeeded=True, now=self.now + 3)
        again = self.tell("我回来了", 4)
        self.assertNotIn("橘猫", again["response"])
        self.assertIn("橘猫", self.tell("接着聊", 5)["context"])

    def test_latest_updated_preference_is_the_topic_after_coming_back(self):
        self.tell("我喜欢听《Rain》")
        self.tell("今天我看到了橘猫", 1)
        self.tell("我现在更喜欢听《Rain》了", 2)
        self.tell("我先离开一会", 3)
        self.assertIn("Rain", self.tell("我回来了", 4)["response"])

    def test_change_subject_can_put_down_a_just_shared_topic(self):
        self.tell("今天我看到了橘猫")
        self.tell("换个话题", 1)
        self.assertEqual("", self.tell("橘猫很可爱", 2)["context"])

    def test_quiet_survives_restart_and_resumes_only_when_asked(self):
        self.tell("今天我去了公园，看到橘猫")
        self.tell("安静陪我", 1)
        self.assertTrue(self.manager.quiet)
        self.manager = SharedLifeManager(str(self.path), "owner")
        self.assertTrue(self.manager.quiet)
        self.assertIn("安静陪伴", self.tell("橘猫很可爱", 2)["context"])
        self.assertEqual([], self.tell("橘猫很可爱", 3)["selected_ids"])
        self.tell("可以说话了", 4)
        self.assertFalse(self.manager.quiet)
        self.assertTrue(self.tell("橘猫很可爱", 5)["selected_ids"])

    def test_dismissed_topic_does_not_keep_being_suggested(self):
        self.tell("我喜欢听《Rain》")
        self.tell("别再提《Rain》了", 1)
        self.assertEqual("", self.tell("这首歌的旋律很特别", 2)["context"])
        self.assertNotIn("Rain", self.tell("回顾今天", 3)["response"])

    def test_recap_contains_only_today_observed_fragments(self):
        self.tell("今天我去了公园，看到橘猫")
        tomorrow = self.now + 86400
        self.manager.prepare_turn("今天我去散步了", now=tomorrow)
        result = self.manager.prepare_turn("回顾今天", now=tomorrow + 1)
        self.assertIn("散步", result["response"])
        self.assertNotIn("橘猫", result["response"])

    def test_explicit_yesterday_query_uses_actual_date(self):
        self.tell("今天我看到了橘猫")
        self.tell("今天我去散步了", 86400)
        result = self.tell("昨天聊了什么", 86401)
        self.assertIn("橘猫", result["context"])
        self.assertNotIn("散步", result["context"])

    def test_empty_recap_does_not_fill_in_a_day(self):
        result = self.tell("回顾今天")
        self.assertIn("还没有", result["response"])
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_forget_and_inspect_are_explicit_and_scoped(self):
        self.tell("今天我去散步了")
        self.assertIn("散步", self.tell("看看共同片段", 1)["response"])
        response = self.tell("清空共同片段", 2)["response"]
        self.assertIn("聊天历史", response)
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_owner_file_isolation_never_loads_or_overwrites_other_owner(self):
        self.tell("今天我去散步了")
        original = self.path.read_bytes()
        other = SharedLifeManager(str(self.path), "other-owner")
        self.assertEqual([], other.snapshot()["fragments"])
        with self.assertRaises(ValueError):
            other.prepare_turn("今天我吃饭了", now=self.now)
        self.assertEqual(original, self.path.read_bytes())

    def test_bad_state_shape_recovers_without_treating_it_as_facts(self):
        self.path.write_text(json.dumps({"owner_id": "owner", "fragments": "bad", "seen_events": []}), encoding="utf-8")
        manager = SharedLifeManager(str(self.path), "owner")
        self.assertEqual([], manager.snapshot()["fragments"])
        manager.prepare_turn("今天我去散步了", now=self.now)
        self.assertEqual(1, len(manager.snapshot()["fragments"]))

    def test_storage_bounds_and_private_ledger(self):
        ledger = ActivityLedger(str(self.root / "ledger.db"))
        self.manager = SharedLifeManager(str(self.path), "owner", ledger=ledger)
        for index in range(150):
            self.tell(f"今天我分享第{index}件小事", index, f"id-{index}")
        state = self.manager.snapshot()
        self.assertEqual(80, len(state["fragments"]))
        self.assertEqual(128, len(state["seen_events"]))
        self.assertEqual(32, len(state["turn_cache"]))
        self.assertEqual([], ledger.public_candidates())
        self.assertTrue(all(not item["shareable"] and item["privacy"] == "relationship" for item in ledger.recent()))


class SharedLifeDesktopIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 10, 5, 19).timestamp()
        self.manager = SharedLifeManager(str(self.root / "life.json"), "owner")

    def tearDown(self):
        self.temp.cleanup()

    def conversation(self):
        conversation = DesktopConversation.__new__(DesktopConversation)
        conversation.owner_id, conversation.scope_id = "owner", "desktop:owner"
        conversation._lock = threading.Lock()
        conversation.shared_life = self.manager
        conversation.ledger = MagicMock()
        conversation.life = MagicMock()
        conversation.life.observe_event.return_value = {"mood": "平静"}
        conversation.life.context.return_value = "生活上下文"
        conversation.memory = MagicMock()
        conversation.memory.retrieve.return_value = SimpleNamespace(prompt="记忆上下文")
        conversation.behavior = MagicMock()
        conversation.behavior.plan_response.return_value = SimpleNamespace(prompt="表达上下文", expression="", plan_id="p1")
        conversation.agent = SimpleNamespace(messages=[])
        conversation._save_session = MagicMock()
        return conversation

    def test_chat_passes_grounded_context_then_commits_only_on_success(self):
        self.manager.prepare_turn("今天我去了公园，看到橘猫", now=self.now)
        conversation = self.conversation()
        inputs = []

        def model_run(model_input, clean, emit, parts, **kwargs):
            inputs.append(model_input)
            parts.append("主人，那只橘猫是什么样的呀？")

        conversation._run_model = model_run
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", "test-only"), patch("desktop_agent_core.time.time", return_value=self.now + 1):
            conversation.chat("橘猫很可爱", lambda _event: None, event_id="request1")
        self.assertIn("共同生活片段", inputs[0])
        self.assertIn("橘猫", inputs[0])
        self.assertTrue(self.manager.snapshot()["fragments"][0]["offered_at"])
        conversation._run_model = MagicMock(side_effect=RuntimeError("local fake failure"))
        self.manager.prepare_turn("今天我去看了樱花", now=self.now + 2)
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", "test-only"), patch("desktop_agent_core.time.time", return_value=self.now + 3):
            with self.assertRaises(RuntimeError):
                conversation.chat("樱花好漂亮", lambda _event: None, event_id="request2")
        self.assertEqual(0, self.manager.snapshot()["fragments"][-1]["offered_at"])

    def test_local_recap_and_quiet_do_not_call_model_or_require_api_key(self):
        self.manager.prepare_turn("今天我去看了樱花", now=self.now)
        conversation = self.conversation()
        conversation._run_model = MagicMock(side_effect=AssertionError("不能访问模型"))
        events = []
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", ""), patch("desktop_agent_core.time.time", return_value=self.now + 1):
            conversation.chat("回顾今天", events.append, event_id="recap")
            conversation.chat("安静陪我", events.append, event_id="quiet")
            conversation.chat("可以说话了", events.append, event_id="resume")
        self.assertTrue(any("樱花" in item["content"] for item in events))
        self.assertFalse(self.manager.quiet)
        conversation._run_model.assert_not_called()

    def test_unconfigured_model_still_explains_unavailable_free_chat(self):
        conversation = self.conversation()
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", ""):
            with self.assertRaisesRegex(RuntimeError, "尚未配置"):
                conversation.chat("我们随便聊聊", lambda _event: None)

    def test_pipe_player_event_uses_actual_index_and_strict_playing_flag(self):
        core = DesktopCore.__new__(DesktopCore)
        core._music_lock = threading.RLock()
        core.conversation = SimpleNamespace(shared_life=self.manager)
        core._music_snapshot = {}
        client = MagicMock()
        core._handle(client, {"type": "music.snapshot", "tracks": ["", "Rain"], "current_index": 0, "is_playing": True})
        self.assertEqual([], self.manager.snapshot()["fragments"])
        core._handle(client, {"type": "music.snapshot", "tracks": ["Rain"], "current_index": 0, "is_playing": "false"})
        self.assertEqual([], self.manager.snapshot()["fragments"])
        core._handle(client, {"type": "music.snapshot", "tracks": ["Rain"], "current_index": 0, "is_playing": True})
        self.assertEqual("Rain", self.manager.snapshot()["fragments"][0]["title"])
        client.send.assert_not_called()

    def test_invalid_or_truncated_playlist_index_never_becomes_a_different_song(self):
        core = DesktopCore.__new__(DesktopCore)
        core._music_lock = threading.RLock()
        core.conversation = SimpleNamespace(shared_life=self.manager)
        for tracks, index in ((["Rain"], 999), (["Rain", "Forest"], True), ([f"Track-{i}" for i in range(501)], 500)):
            core._handle(MagicMock(), {"type": "music.snapshot", "tracks": tracks, "current_index": index, "is_playing": True})
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_natural_quiet_suppresses_existing_proactive_without_spending_budget(self):
        manager = DesktopProactiveManager(str(self.root / "proactive.json"))
        manager.submit(kind="suggestion", title="本地候选", message="测试消息", reason="模拟场景", now=self.now)
        paused = manager.note_presence(visible=True, full_screen=False, idle_seconds=0, now=self.now + 1, companion_quiet=True)
        self.assertIsNone(paused)
        self.assertEqual(0, manager.status(self.now + 1)["used_today"])
        self.assertTrue(any("安静陪伴" in item for item in manager.status(self.now + 1)["suppression_reasons"]))
        resumed = manager.note_presence(visible=True, full_screen=False, idle_seconds=0, now=self.now + 2, companion_quiet=False)
        self.assertIsNotNone(resumed)

    def test_core_presence_forwards_quiet_state(self):
        core = DesktopCore.__new__(DesktopCore)
        core.conversation = SimpleNamespace(shared_life=self.manager)
        core.proactive = MagicMock()
        core.proactive.note_presence.return_value = None
        self.manager.prepare_turn("安静陪我", now=self.now)
        core._handle(MagicMock(), {"type": "presence.pulse"})
        self.assertTrue(core.proactive.note_presence.call_args.kwargs["companion_quiet"])

    def test_in_flight_proactive_is_held_then_resumes_once(self):
        core = DesktopCore.__new__(DesktopCore)
        core.conversation = SimpleNamespace(shared_life=self.manager)
        core.proactive = DesktopProactiveManager(str(self.root / "proactive.json"))
        core.proactive.submit(kind="suggestion", title="本地候选", message="测试消息", reason="模拟场景", now=self.now)
        candidate = core.proactive.tick(visible=True, full_screen=False, idle_seconds=0, now=self.now + 1)
        self.assertIsNotNone(candidate)
        self.manager.prepare_turn("安静陪我", now=self.now + 2)
        client = MagicMock()
        core._deliver_proactive(client, candidate)
        client.send.assert_not_called()
        held = core.proactive.recoverable_prompt(self.now + 3)
        self.assertEqual("queued", held["delivery_status"])
        self.assertTrue(held["companion_held"])
        self.manager.prepare_turn("可以说话了", now=self.now + 4)

        class LocalThread:
            def __init__(self, target, args, **kwargs):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with patch("desktop_agent_core.threading.Thread", LocalThread), patch("desktop_agent_core.DEEPSEEK_API_KEY", ""), patch("desktop_agent_core.time.time", return_value=self.now + 5):
            core._handle(client, {"type": "presence.pulse"})
            core._handle(client, {"type": "presence.pulse"})
        prompts = [item for item in client.send.call_args_list if item.args[0]["type"] == "proactive.prompt"]
        self.assertEqual(1, len(prompts))

    def test_shared_context_persist_failure_does_not_skip_behavior_cleanup(self):
        conversation = self.conversation()
        conversation._run_model = MagicMock()
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", "test-only"), patch.object(self.manager, "complete_turn", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                conversation.chat("安静陪我", lambda _event: None)
        conversation.behavior.complete.assert_called_once()


if __name__ == "__main__":
    unittest.main()
