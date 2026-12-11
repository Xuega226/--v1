"""Exercise real message handlers without network, model calls or QQ sends."""

from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import qq_bot
from vision_manager import VisionAnalysis


class VisionRoutingTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Mock(self_id="bot")
        self.adapter.is_at_bot.return_value = False
        self.adapter.is_reply_to_bot.return_value = False
        self.adapter.collect_event_images.return_value = [{"file": "image-id"}]
        self.sessions = Mock()
        self.sessions.session_lock.return_value = nullcontext()
        self.sessions.get.return_value.run_cli.return_value = ""
        self.risks = Mock(threshold=3)
        self.attention = Mock()
        self.attention.consider.return_value = SimpleNamespace(
            should_reply=True, direct=True, proactive=False, score=100,
            reason="test", context="", delay=0,
        )
        self.social = Mock()
        self.social.observe_message.return_value = SimpleNamespace(
            attention_bonus=0, same_user_chain=1, presence="正常", prompt="",
        )
        self.world = Mock()
        self.world.handle_command.return_value = (False, "")
        self.world.retrieve.return_value = SimpleNamespace(prompt="", warnings=[])
        self.visions = Mock()
        self.visions.analyze.return_value = VisionAnalysis(
            prompt="【图片识别】截图中写着测试原文", description="截图中写着测试原文",
        )
        self.patchers = [
            patch.object(qq_bot, "QQ_BOT_CREATOR_ID", "owner"),
            patch.object(qq_bot, "TRIGGER_PREFIXES", ["未名子"]),
            patch.object(qq_bot, "is_trpg_active", return_value=False),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def group(self, text, segments=None, **extra):
        event = {"message": segments if segments is not None else [
            {"type": "image", "data": {"file": "image-id"}},
        ], "sender": {}, **extra}
        qq_bot.handle_group_message(
            123, "owner", text, event, self.adapter, self.sessions, self.risks,
            self.attention, self.social, self.world, self.visions,
        )

    def assert_image_reached_chat(self):
        self.visions.analyze.assert_called_once()
        self.assertIn("截图中写着测试原文", self.sessions.get.return_value.run_cli.call_args.args[0])

    def test_bot_name_prefix_is_not_lost_after_cleaning(self):
        self.group("未名子 这段话如何")
        self.assertTrue(self.attention.consider.call_args.kwargs["explicit_trigger"])
        self.assert_image_reached_chat()

    def test_ordinary_caption_on_accepted_message_still_reads_image(self):
        self.group("这个也太离谱了")
        self.assert_image_reached_chat()

    def test_original_sharp_comment_caption(self):
        self.group("@未名子 锐评一下这段话")
        self.assert_image_reached_chat()

    def test_merged_wakeup_keeps_image(self):
        self.group("这段话如何", _batch_direct_trigger=True)
        self.assert_image_reached_chat()

    def test_replied_image_on_accepted_message_is_read(self):
        self.group("这段话如何", [{"type": "reply", "data": {"id": "42"}}])
        self.assert_image_reached_chat()

    def test_ignored_group_message_does_not_download_or_analyze(self):
        self.attention.consider.return_value.should_reply = False
        self.group("这个也太离谱了")
        self.visions.analyze.assert_not_called()
        self.adapter.collect_event_images.assert_not_called()

    def test_failed_image_with_caption_does_not_silently_become_text_chat(self):
        self.visions.analyze.return_value = VisionAnalysis(warnings=["fixture error"])
        self.group("锐评一下这段话")
        self.sessions.get.return_value.run_cli.assert_not_called()
        self.assertIn("图片已收到", self.adapter.send_group_msg.call_args.args[1])
        self.assertNotIn("fixture error", self.adapter.send_group_msg.call_args.args[1])

    def test_plain_text_reply_does_not_call_vision(self):
        self.adapter.collect_event_images.return_value = []
        self.group("这段话如何", [{"type": "reply", "data": {"id": "42"}}])
        self.visions.analyze.assert_not_called()
        self.sessions.get.return_value.run_cli.assert_called_once()

    def test_private_image_failure_with_caption_is_explicit(self):
        self.visions.analyze.return_value = VisionAnalysis(warnings=["fixture error"])
        qq_bot.handle_private_message(
            "owner", "锐评一下这段话", {"message": [{"type": "image", "data": {"file": "image-id"}}]},
            self.adapter, self.sessions, self.world, self.visions,
        )
        self.sessions.get.return_value.run_cli.assert_not_called()
        self.assertIn("图片已收到", self.adapter.send_private_msg.call_args.args[1])
