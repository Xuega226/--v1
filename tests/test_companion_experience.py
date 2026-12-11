from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from companion_experience import normalize_experience
from desktop_agent_core import DesktopConversation
from shared_life import SharedLifeManager


class CompanionExperienceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "life.json"
        self.now = datetime(2026, 10, 5, 20).timestamp()
        self.manager = SharedLifeManager(str(self.path), "owner")

    def tell(self, text, offset=0, event_id=""):
        return self.manager.prepare_turn(text, now=self.now + offset, event_id=event_id)

    def finish(self, turn, offset=10, succeeded=True):
        self.manager.complete_turn(turn, now=self.now + offset, succeeded=succeeded)

    def restart(self):
        self.manager = SharedLifeManager(str(self.path), "owner")

    def test_cold_start_curiosity_does_not_invent_preferences_or_experiences(self):
        result = self.tell("你最近想聊什么")
        self.assertIn("一首歌", result["response"])
        self.assertEqual([], result["selected_ids"])
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_only_player_history_is_not_a_personal_interest(self):
        self.manager.observe_music({"tracks": ["Rain"], "current_index": 0, "is_playing": True}, now=self.now)
        self.assertNotIn("Rain", self.tell("你喜欢什么", 1)["response"])

    def test_explicit_share_seeds_grounded_curiosity_in_normal_model_context(self):
        turn = self.tell("我喜欢《夏目友人帐》")
        self.assertEqual("", turn["response"])
        self.assertIn("兴趣萌芽", turn["context"])
        result = self.tell("你最近对什么感兴趣", 1)
        self.assertIn("夏目友人帐", result["response"])
        self.assertIn("你之前说过", result["response"])
        self.assertNotIn("读完", result["response"])

    def test_everyday_interest_and_correction(self):
        self.tell("我喜欢雨天，因为空气很清新")
        self.assertIn("雨天", self.tell("你最近想聊什么", 1)["response"])
        self.tell("我现在不喜欢雨天了", 2)
        self.assertNotIn("雨天", self.tell("你最近想聊什么", 3)["response"])
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))

    def test_curiosity_rotates_successful_offers_and_persists(self):
        self.tell("我喜欢听《Rain》")
        self.tell("我喜欢《夏目友人帐》", 1)
        first = self.tell("你最近想聊什么", 2)
        self.assertIn("夏目友人帐", first["response"])
        self.finish(first, 3)
        self.restart()
        second = self.tell("你最近想聊什么", 4)
        self.assertIn("Rain", second["response"])
        self.finish(second, 5)
        third = self.tell("随便聊聊", 6)
        self.assertIn("留一点空白", third["response"])
        self.assertEqual([], third["selected_ids"])
        self.assertTrue(self.tell("你最近想聊什么", 86401)["selected_ids"])

    def test_failure_and_replayed_completion_do_not_lose_or_duplicate_offer(self):
        self.tell("我喜欢听《Rain》")
        first = self.tell("你最近想聊什么", 1, "ask")
        self.finish(first, 2, succeeded=False)
        self.assertIn("Rain", self.tell("随便聊聊", 3)["response"])
        self.finish(first, 4)
        self.finish(self.tell("你最近想聊什么", 5, "ask"), 6)
        self.assertEqual(1, len(self.manager.snapshot()["experience"]["offers"]))

    def test_negative_correction_and_dismissal_remove_topics(self):
        self.tell("我喜欢听《Rain》")
        self.tell("我不喜欢听《Rain》了", 1)
        self.assertNotIn("Rain", self.tell("你最近想聊什么", 2)["response"])
        self.tell("我喜欢听《Forest》", 3)
        self.tell("别再提《Forest》了", 4)
        self.assertNotIn("Forest", self.tell("你最近想聊什么", 5)["response"])

    def test_muted_everyday_topic_is_not_reintroduced(self):
        self.tell("我喜欢散步")
        first = self.tell("你最近想聊什么", 1)
        self.finish(first, 2)
        self.tell("换个话题", 3)
        self.assertNotIn("散步", self.tell("你最近想聊什么", 4)["response"])

    def test_expired_interests_do_not_return_in_curiosity(self):
        self.tell("我喜欢听《Rain》")
        self.assertNotIn("Rain", self.tell("你最近想聊什么", 91 * 86400)["response"])

    def test_topic_request_with_question_is_not_replaced_by_local_response(self):
        self.tell("我喜欢雨天")
        result = self.tell("你最近想聊什么，顺便解释雨天为什么凉快？", 1)
        self.assertEqual("", result["response"])

    def test_hypothetical_reported_or_secret_input_does_not_set_ritual_or_pace(self):
        for index, text in enumerate(("如果我们约定睡前说一件小事", "朋友说我今天好累", "我今天好累吗？",
                                      "我们约定睡前说一件小事，顺便 api_key=abcdefghi", "例如我今天很难过")):
            self.tell(text, index)
        experience = self.manager.snapshot()["experience"]
        self.assertFalse(experience["bedtime_enabled"])
        self.assertEqual("", experience["pace"])

    def test_low_energy_pace_persists_and_expires_without_rewriting_actual_task(self):
        self.tell("今天我好累")
        self.restart()
        result = self.tell("帮我解释这个程序", 1)
        self.assertEqual("", result["response"])
        self.assertIn("少追问", result["context"])
        self.assertIn("任务仍应认真回答", result["context"])
        self.assertNotIn("相处节奏", self.tell("帮我解释这个程序", 6 * 3600 + 1)["context"])

    def test_new_mood_overrides_old_pace(self):
        self.tell("今天我有点难过")
        self.assertIn("难过", self.tell("我们聊聊吧", 1)["context"])
        self.tell("我现在好多了", 2)
        self.assertNotIn("相处节奏", self.tell("我们聊聊吧", 3)["context"])
        self.tell("今天我很开心", 4)
        self.assertIn("高兴", self.tell("我们聊聊吧", 5)["context"])

    def test_natural_short_mood_and_companion_phrases(self):
        self.tell("今天好累啊")
        self.assertIn("少追问", self.tell("我们聊聊吧", 1)["context"])
        self.tell("我现在不累了", 2)
        self.assertNotIn("相处节奏", self.tell("我们聊聊吧", 3)["context"])
        self.tell("今天我有点难过，陪我待会", 4)
        self.assertIn("难过", self.tell("我们聊聊吧", 5)["context"])
        self.tell("我今天不难过了", 6)
        self.assertNotIn("相处节奏", self.tell("我们聊聊吧", 7)["context"])

    def test_mood_question_and_third_party_quote_do_not_overwrite_current_pace(self):
        self.tell("我很开心")
        for index, text in enumerate(("难过是什么感觉？", "今天朋友有点难过", "今天好累啊吗？", "他说今天好累啊")):
            self.tell(text, index + 1)
        self.assertEqual("bright", self.manager.snapshot()["experience"]["pace"])

    def test_tired_return_does_not_reopen_pending_story_or_ask_question(self):
        self.tell("今天我在公园看到了一只橘猫")
        self.tell("我先离开一会", 1)
        self.tell("今天我好累", 2)
        returned = self.tell("我回来了", 3)
        self.assertNotIn("？", returned["response"])
        self.assertEqual([], returned["selected_ids"])
        self.assertIn("橘猫", self.tell("接着聊", 4)["context"])

    def test_quiet_has_priority_and_curiosity_does_not_resume_it(self):
        self.tell("我喜欢雨天")
        self.tell("安静陪我", 1)
        result = self.tell("随便聊聊", 2)
        self.assertTrue(self.manager.quiet)
        self.assertNotIn("雨天", result["response"])
        self.assertEqual([], result["selected_ids"])
        self.tell("可以说话了", 3)
        self.assertIn("雨天", self.tell("随便聊聊", 4)["response"])

    def test_low_energy_curiosity_does_not_ask_for_an_explanation(self):
        self.tell("我喜欢散步")
        self.tell("今天我好累", 1)
        result = self.tell("你最近想聊什么", 2)
        self.assertIn("不急着展开", result["response"])
        self.assertNotIn("是什么", result["response"])

    def test_ritual_opt_in_and_cancel_survive_restart(self):
        self.assertNotIn("小事", self.tell("晚安")["response"])
        self.tell("我们约定睡前说一件小事", 1)
        self.restart()
        self.assertIn("不用打卡", self.tell("看看我们的小约定", 2)["response"])
        self.tell("取消睡前小仪式", 3)
        self.restart()
        self.assertIn("没有开启", self.tell("看看我们的小约定", 4)["response"])
        self.assertNotIn("小事", self.tell("晚安", 5)["response"])

    def test_bedtime_uses_real_today_owner_share_once_and_no_new_fragment(self):
        self.tell("我们约定睡前说一件小事")
        self.tell("今天我去了公园，看到橘猫", 1)
        bedtime = self.tell("晚安", 2)
        self.assertIn("橘猫", bedtime["response"])
        self.assertIn("你和我说过", bedtime["response"])
        self.assertEqual(1, len(self.manager.snapshot()["fragments"]))
        self.finish(bedtime, 3)
        self.restart()
        self.assertNotIn("橘猫", self.tell("晚安", 4)["response"])
        self.assertNotIn("橘猫", self.tell("晚安", 86401)["response"])

    def test_bedtime_failure_can_retry_and_replay_does_not_reset_day(self):
        self.tell("我们约定睡前说一件小事")
        self.tell("今天我看到橘猫", 1)
        first = self.tell("晚安", 2, "night")
        self.finish(first, 3, succeeded=False)
        self.assertIn("橘猫", self.tell("晚安", 4)["response"])
        self.finish(first, 5)
        self.tell("我们约定睡前说一件小事", 6)
        self.assertNotIn("橘猫", self.tell("晚安", 7)["response"])
        self.finish(first, 8)
        self.assertEqual("2026-10-05", self.manager.snapshot()["experience"]["bedtime_day"])

    def test_empty_bedtime_leaves_no_fake_day(self):
        self.tell("我们约定睡前说一件小事")
        result = self.tell("晚安", 1)
        self.assertIn("没有留下", result["response"])
        self.assertEqual([], self.manager.snapshot()["fragments"])

    def test_player_only_bedtime_preserves_source(self):
        self.tell("我们约定睡前说一件小事")
        self.manager.observe_music({"tracks": ["Rain"], "current_index": 0, "is_playing": True}, now=self.now + 1)
        result = self.tell("晚安", 2)
        self.assertIn("播放器", result["response"])
        self.assertNotIn("我听", result["response"])

    def test_quiet_does_not_consume_or_expand_ritual(self):
        self.tell("我们约定睡前说一件小事")
        self.tell("今天我看到了橘猫", 1)
        self.tell("安静陪我", 2)
        bedtime = self.tell("晚安", 3)
        self.finish(bedtime, 4)
        self.assertNotIn("橘猫", bedtime["response"])
        self.assertEqual("", self.manager.snapshot()["experience"]["bedtime_day"])
        self.tell("可以说话了", 5)
        self.assertIn("橘猫", self.tell("晚安", 6)["response"])

    def test_compound_goodnight_keeps_new_question(self):
        self.tell("我们约定睡前说一件小事")
        result = self.tell("晚安，明天出门要带伞吗？", 1)
        self.assertEqual("", result["response"])

    def test_clear_resets_new_state_but_replayed_control_does_not_erase_new_data(self):
        self.tell("我们约定睡前说一件小事", 0, "enable")
        self.tell("取消睡前小仪式", 1, "cancel")
        self.tell("我们约定睡前说一件小事", 2, "enable")
        self.assertFalse(self.manager.snapshot()["experience"]["bedtime_enabled"])
        self.tell("今天我好累", 3)
        self.tell("清空共同片段", 4, "clear")
        self.assertEqual("", self.manager.snapshot()["experience"]["pace"])
        self.tell("我们约定睡前说一件小事", 5)
        self.tell("清空共同片段", 6, "clear")
        self.assertTrue(self.manager.snapshot()["experience"]["bedtime_enabled"])

    def test_v1_migration_preserves_old_fragments_quiet_and_pending(self):
        self.tell("今天我看到橘猫")
        self.tell("我先离开一会", 1)
        self.tell("安静陪我", 2)
        before = self.manager.snapshot()
        before.pop("experience")
        before["version"] = 1
        self.path.write_text(json.dumps(before, ensure_ascii=False), encoding="utf-8")
        self.restart()
        after = self.manager.snapshot()
        self.assertEqual(2, after["version"])
        self.assertEqual(before["fragments"], after["fragments"])
        self.assertEqual(before["pending_topic_id"], after["pending_topic_id"])
        self.assertTrue(self.manager.quiet)
        self.tell("可以说话了", 3)
        self.assertIn("橘猫", self.tell("接着聊", 4)["context"])

    def test_bad_experience_fields_are_ignored_and_offers_bounded(self):
        result = normalize_experience({"pace": "tired", "pace_at": float("nan"), "bedtime_enabled": "false",
                                       "bedtime_day": 123, "offers": [None, {"fragment_id": 3, "day": "bad"}]})
        self.assertEqual("", result["pace"])
        self.assertFalse(result["bedtime_enabled"])
        self.assertEqual([], result["offers"])
        self.tell("我喜欢雨天")
        for index in range(90):
            turn = self.tell("你最近想聊什么", index * 86400 + 1)
            self.finish(turn, index * 86400 + 2)
        self.assertEqual(80, len(self.manager.snapshot()["experience"]["offers"]))

    def test_foreign_owner_does_not_load_ritual_and_cannot_overwrite(self):
        self.tell("我们约定睡前说一件小事")
        original = self.path.read_bytes()
        other = SharedLifeManager(str(self.path), "other")
        self.assertFalse(other.snapshot()["experience"]["bedtime_enabled"])
        with self.assertRaises(ValueError):
            other.prepare_turn("我们约定睡前说一件小事", now=self.now)
        self.assertEqual(original, self.path.read_bytes())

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
        conversation.memory.retrieve.return_value = SimpleNamespace(prompt="")
        conversation.behavior = MagicMock()
        conversation.behavior.plan_response.return_value = SimpleNamespace(prompt="", expression="", plan_id="p1")
        conversation.agent = SimpleNamespace(messages=[])
        conversation._save_session = MagicMock()
        return conversation

    def test_desktop_local_interests_and_ritual_use_existing_chat_without_model(self):
        self.tell("我喜欢雨天")
        conversation = self.conversation()
        conversation._run_model = MagicMock(side_effect=AssertionError("不能调用模型"))
        events = []
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", ""), patch("desktop_agent_core.time.time", return_value=self.now + 1):
            conversation.chat("你最近想聊什么", events.append, event_id="ask")
            conversation.chat("我们约定睡前说一件小事", events.append, event_id="enable")
            conversation.chat("晚安", events.append, event_id="night")
        self.assertEqual(3, len(events))
        self.assertIn("雨天", events[0]["content"])
        self.assertIn("雨天", events[2]["content"])
        self.assertEqual("2026-10-05", self.manager.snapshot()["experience"]["bedtime_day"])
        self.assertEqual(1, len(self.manager.snapshot()["experience"]["offers"]))
        conversation._run_model.assert_not_called()

    def test_desktop_model_receives_pace_and_failed_delivery_does_not_consume_ritual(self):
        self.tell("今天我好累")
        self.tell("我们约定睡前说一件小事", 1)
        conversation = self.conversation()
        inputs = []

        def model_run(model_input, clean, emit, parts, **kwargs):
            inputs.append(model_input)
            parts.append("主人，我在这里。")

        conversation._run_model = model_run
        with patch("desktop_agent_core.DEEPSEEK_API_KEY", "test-only"), patch("desktop_agent_core.time.time", return_value=self.now + 2):
            conversation.chat("帮我解释这个程序", lambda _event: None, event_id="task")
            with self.assertRaises(RuntimeError):
                conversation.chat("晚安", MagicMock(side_effect=RuntimeError("delivery failed")), event_id="night")
        self.assertIn("少追问", inputs[0])
        self.assertIn("帮我解释这个程序", inputs[0])
        self.assertEqual("", self.manager.snapshot()["experience"]["bedtime_day"])


if __name__ == "__main__":
    unittest.main()
