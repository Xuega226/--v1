"""Mock-only regression tests for QQ voice (record) delivery.

No network, no real NapCat, no TTS service: ``_ws_send_wait`` and ``_ws_send``
are replaced with fakes that record the OneBot actions the adapter emits.
"""

from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import qq_adapter
from config import QQ_MSG_MAX_LEN
from qq_adapter import QQAdapter
from qq_bot import _voice_delivery_failed


VOICE_PATH = r"F:\agent_unnameko\tts_output\tts_74eecc54.wav"


def ok_result(message_id=1):
    return {"status": "ok", "retcode": 0, "data": {"message_id": message_id}}


def fail_result(msg="等待 NapCat 回执超时（60 秒）"):
    return {"status": "failed", "retcode": -1, "msg": msg}


class FakeTransport:
    """Collects the OneBot actions the adapter would send."""

    def __init__(self, wait_results=None, send_ok=True):
        self.actions = []  # every awaited action: (payload, timeout)
        self.sent = []  # every fire-and-forget action
        self.wait_results = list(wait_results or [])
        self.send_ok = send_ok

    def wait(self, payload, timeout=20):
        self.actions.append((payload, timeout))
        if self.wait_results:
            nxt = self.wait_results.pop(0)
            return nxt(payload) if callable(nxt) else nxt
        return ok_result()

    def send(self, payload):
        self.sent.append(payload)
        return self.send_ok


class AdapterVoiceDeliveryTests(unittest.TestCase):
    def make_adapter(self, wait_results=None, send_ok=True):
        adapter = QQAdapter()
        transport = FakeTransport(wait_results, send_ok)
        adapter._ws_send_wait = transport.wait
        adapter._ws_send = transport.send
        return adapter, transport

    def message_types(self, payload):
        return [seg["type"] for seg in payload["params"]["message"]]

    def assert_record_never_mixed(self, transport):
        for payload, _timeout in transport.actions:
            types = self.message_types(payload)
            if "record" in types:
                self.assertEqual(types, ["record"])
                self.assertEqual(len(payload["params"]["message"]), 1)

    # ── 群聊 ──────────────────────────────────────────────

    def test_group_text_and_voice_sends_voice_as_independent_action(self):
        adapter, transport = self.make_adapter()
        text = f"主人听我说喵[CQ:record,file={VOICE_PATH}]"

        result = adapter.send_group_msg(111, text)

        self.assertTrue(result["ok"])
        self.assertEqual(result["voice_total"], 1)
        self.assertEqual(result["voice_sent"], 1)
        self.assertEqual(result["voice_failed"], 0)
        self.assertEqual([p["action"] for p, _ in transport.actions], ["send_group_msg"] * 2)
        voice = transport.actions[0][0]
        self.assertEqual(voice["params"]["group_id"], 111)
        self.assertEqual(
            voice["params"]["message"],
            [{"type": "record", "data": {"file": VOICE_PATH}}],
        )
        plain = transport.actions[1][0]
        self.assertEqual(self.message_types(plain), ["text"])
        self.assertEqual(plain["params"]["message"][0]["data"]["text"], "主人听我说喵")
        self.assert_record_never_mixed(transport)

    def test_group_voice_failure_skips_accompanying_text(self):
        adapter, transport = self.make_adapter(wait_results=[fail_result()])
        text = f"主人听我说喵[CQ:record,file={VOICE_PATH}]"

        result = adapter.send_group_msg(111, text)

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_failed"], 1)
        self.assertTrue(result["text_skipped"])
        self.assertEqual(len(transport.actions), 1)  # 文字没有被发送
        self.assertEqual(len(transport.sent), 0)
        self.assertTrue(result["errors"])
        self.assertIn(VOICE_PATH, result["errors"][0])

    def test_group_pure_voice_success(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_group_msg(222, f"[CQ:record,file={VOICE_PATH}]")

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(
            transport.actions[0][0]["params"]["message"],
            [{"type": "record", "data": {"file": VOICE_PATH}}],
        )

    def test_group_pure_voice_failure_is_reported(self):
        adapter, transport = self.make_adapter(wait_results=[fail_result("NapCat 返回空回执")])

        result = adapter.send_group_msg(222, f"[CQ:record,file={VOICE_PATH}]")

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_failed"], 1)
        self.assertFalse(result["text_skipped"])  # 没有附带文字
        self.assertEqual(len(transport.actions), 1)
        self.assertIn("NapCat 返回空回执", result["errors"][0])

    def test_group_no_voice_keeps_single_action_with_reply_and_at(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_group_msg(333, "[CQ:reply,id=9] [CQ:at,qq=42] 你好喵")

        self.assertTrue(result["ok"])
        self.assertEqual(result["voice_total"], 0)
        self.assertEqual(len(transport.actions), 1)
        types = self.message_types(transport.actions[0][0])
        self.assertIn("reply", types)
        self.assertIn("at", types)
        self.assertNotIn("record", types)

    def test_group_image_regression_uses_one_action(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_group_msg(444, "看图[CQ:image,file=base64://QUJD]")

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        self.assertIn("image", self.message_types(transport.actions[0][0]))

    def test_group_long_text_still_splits(self):
        adapter, transport = self.make_adapter()
        text = "喵" * (QQ_MSG_MAX_LEN + 500)

        with patch("qq_adapter.time.sleep"):
            result = adapter.send_group_msg(555, text)

        self.assertTrue(result["ok"])
        self.assertGreater(len(transport.actions), 1)
        for payload, _timeout in transport.actions:
            chunk = payload["params"]["message"][0]["data"]["text"]
            self.assertLessEqual(len(chunk), QQ_MSG_MAX_LEN)

    def test_group_reply_at_with_voice_does_not_send_bare_reply(self):
        adapter, transport = self.make_adapter()
        text = f"[CQ:reply,id=9] [CQ:at,qq=42] [CQ:record,file={VOICE_PATH}]"

        result = adapter.send_group_msg(666, text)

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(
            transport.actions[0][0]["params"]["message"],
            [{"type": "record", "data": {"file": VOICE_PATH}}],
        )

    def test_group_multiple_records_each_get_own_action(self):
        adapter, transport = self.make_adapter()
        other = r"F:\agent_unnameko\tts_output\tts_other.wav"
        text = f"[CQ:record,file={VOICE_PATH}][CQ:record,file={other}]"

        result = adapter.send_group_msg(777, text)

        self.assertTrue(result["ok"])
        self.assertEqual(result["voice_total"], 2)
        self.assertEqual(result["voice_sent"], 2)
        self.assertEqual(len(transport.actions), 2)
        files = [p["params"]["message"][0]["data"]["file"] for p, _ in transport.actions]
        self.assertEqual(files, [VOICE_PATH, other])

    def test_group_cross_chunk_voice_failure_skips_all_text(self):
        """文字在前一分段、语音在后一分段时，语音失败不得先漏出文字。"""
        adapter, transport = self.make_adapter(wait_results=[fail_result()])
        text = ("喵" * (QQ_MSG_MAX_LEN + 500)) + f"[CQ:record,file={VOICE_PATH}]"

        with patch("qq_adapter.time.sleep"):
            result = adapter.send_group_msg(999, text)

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_failed"], 1)
        self.assertTrue(result["text_skipped"])
        # 整条回复只有语音 action 被发出，分段文字在回执核查失败后被跳过。
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(self.message_types(transport.actions[0][0]), ["record"])
        self.assertEqual(len(transport.sent), 0)

    def test_group_cross_chunk_voice_receipt_precedes_text(self):
        adapter, transport = self.make_adapter()
        text = ("喵" * (QQ_MSG_MAX_LEN + 500)) + f"[CQ:record,file={VOICE_PATH}]"

        with patch("qq_adapter.time.sleep"):
            result = adapter.send_group_msg(999, text)

        self.assertTrue(result["ok"])
        self.assertEqual(result["voice_sent"], 1)
        # 第一个 action 必须是语音，其余分段文字只能在回执核查之后发送。
        self.assertEqual(self.message_types(transport.actions[0][0]), ["record"])
        text_actions = [payload for payload, _timeout in transport.actions[1:]]
        self.assertTrue(text_actions)
        for payload in text_actions:
            self.assertNotIn("record", self.message_types(payload))

    def test_group_voice_receipt_without_retcode_is_failure(self):
        """status == ok 但缺少 retcode 的回执结果不确定，按失败处理。"""
        adapter, transport = self.make_adapter(
            wait_results=[{"status": "ok", "data": {"message_id": 7}}]
        )

        result = adapter.send_group_msg(1010, f"[CQ:record,file={VOICE_PATH}]")

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_sent"], 0)
        self.assertEqual(result["voice_failed"], 1)
        self.assertTrue(result["errors"])

    def test_group_voice_receipt_nonzero_retcode_is_failure(self):
        adapter, transport = self.make_adapter(
            wait_results=[{"status": "ok", "retcode": 100, "data": {}}]
        )

        result = adapter.send_group_msg(1011, f"[CQ:record,file={VOICE_PATH}]")

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_sent"], 0)
        self.assertEqual(result["voice_failed"], 1)

    # ── 私聊 ──────────────────────────────────────────────

    def test_private_text_and_voice_voice_first_then_text(self):
        adapter, transport = self.make_adapter()
        text = f"主人听我说喵[CQ:record,file={VOICE_PATH}]"

        result = adapter.send_private_msg(10001, text)

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        voice = transport.actions[0][0]
        self.assertEqual(voice["action"], "send_private_msg")
        self.assertEqual(voice["params"]["user_id"], 10001)
        self.assertEqual(
            voice["params"]["message"],
            [{"type": "record", "data": {"file": VOICE_PATH}}],
        )
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(transport.sent[0]["params"]["message"][0]["data"]["text"], "主人听我说喵")

    def test_private_voice_failure_skips_accompanying_text(self):
        adapter, transport = self.make_adapter(wait_results=[fail_result()])

        result = adapter.send_private_msg(
            10001, f"主人听我说喵[CQ:record,file={VOICE_PATH}]"
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_failed"], 1)
        self.assertTrue(result["text_skipped"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(len(transport.sent), 0)

    def test_private_cross_chunk_voice_failure_skips_all_text(self):
        adapter, transport = self.make_adapter(wait_results=[fail_result()])
        text = ("喵" * (QQ_MSG_MAX_LEN + 500)) + f"[CQ:record,file={VOICE_PATH}]"

        with patch("qq_adapter.time.sleep"):
            result = adapter.send_private_msg(10001, text)

        self.assertFalse(result["ok"])
        self.assertEqual(result["voice_failed"], 1)
        self.assertTrue(result["text_skipped"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(len(transport.sent), 0)

    def test_private_pure_voice_waits_for_receipt(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_private_msg(10001, f"[CQ:record,file={VOICE_PATH}]")

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(transport.actions[0][1], qq_adapter._VOICE_SEND_TIMEOUT)
        self.assertEqual(len(transport.sent), 0)

    def test_private_no_voice_keeps_fire_and_forget(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_private_msg(10001, "只是文字喵")

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(len(transport.actions), 0)
        self.assertEqual(transport.sent[0]["action"], "send_private_msg")

    def test_private_image_regression_waits_for_ack(self):
        adapter, transport = self.make_adapter()

        result = adapter.send_private_msg(10001, "看图[CQ:image,file=base64://QUJD]")

        self.assertTrue(result["ok"])
        self.assertEqual(len(transport.actions), 1)
        self.assertEqual(len(transport.sent), 0)

    def test_private_voice_fire_and_forget_failure_is_surfaced(self):
        adapter, transport = self.make_adapter(send_ok=False)

        result = adapter.send_private_msg(10001, "只是文字喵")

        self.assertFalse(result["ok"])
        self.assertFalse(result["text_ok"])

    def test_reliable_proactive_dm_rejects_voice_segment(self):
        adapter, transport = self.make_adapter()

        receipt = adapter.send_private_msg_reliable(1, f"[CQ:record,file={VOICE_PATH}]")

        self.assertFalse(receipt["ok"])
        self.assertIn("语音", receipt["error"])
        self.assertEqual(len(transport.actions), 0)
        self.assertEqual(len(transport.sent), 0)

    def test_absolute_path_is_passed_verbatim(self):
        adapter, transport = self.make_adapter()
        spaced = r"D:\目录 带空格\tts 输出.wav"

        adapter.send_group_msg(888, f"[CQ:record,file={spaced}]")

        self.assertEqual(
            transport.actions[0][0]["params"]["message"][0]["data"]["file"], spaced
        )


class VoiceReceiptGateTests(unittest.TestCase):
    """A voice send counts as success only on an explicit status/retcode pair."""

    def test_receipt_requires_explicit_ok_status_and_zero_retcode(self):
        self.assertTrue(qq_adapter._voice_receipt_ok({"status": "ok", "retcode": 0}))
        # 缺少 retcode：结果不确定，不能算成功。
        self.assertFalse(qq_adapter._voice_receipt_ok({"status": "ok"}))
        self.assertFalse(qq_adapter._voice_receipt_ok({"retcode": 0}))
        self.assertFalse(qq_adapter._voice_receipt_ok({"status": "failed", "retcode": -1}))
        self.assertFalse(qq_adapter._voice_receipt_ok(None))


class VoiceAccountingGateTests(unittest.TestCase):
    """The qq_bot helper must only treat explicit voice problems as failure."""

    def test_gate_distinguishes_voice_failure_from_success_and_legacy_none(self):
        self.assertFalse(_voice_delivery_failed(None))
        self.assertFalse(_voice_delivery_failed({"voice_failed": 0, "text_skipped": False}))
        self.assertTrue(_voice_delivery_failed({"voice_failed": 1, "text_skipped": True}))
        self.assertTrue(_voice_delivery_failed({"voice_failed": 0, "text_skipped": True}))


class GroupVoiceAccountingTests(unittest.TestCase):
    """A failed voice reply must not be recorded as a complete successful reply."""

    def setUp(self):
        import qq_bot

        self.qq_bot = qq_bot
        self.adapter = Mock(self_id="bot")
        self.adapter.is_at_bot.return_value = False
        self.adapter.is_reply_to_bot.return_value = False
        self.adapter.collect_event_images.return_value = []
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
        self.patchers = [
            patch.object(qq_bot, "QQ_BOT_CREATOR_ID", "owner"),
            patch.object(qq_bot, "TRIGGER_PREFIXES", ["未名子"]),
            patch.object(qq_bot, "is_trpg_active", return_value=False),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def send_group_reply(self, delivery):
        self.adapter.send_group_msg.return_value = delivery
        self.sessions.get.return_value.run_cli.return_value = (
            f"听我说喵[CQ:record,file={VOICE_PATH}]"
        )
        self.qq_bot.handle_group_message(
            123, "owner", "你好", {"message": [{"type": "text", "data": {"text": "你好"}}],
                                   "sender": {}},
            self.adapter, self.sessions, self.risks, self.attention, self.social,
            self.world, self.visions,
        )

    def test_voice_failure_is_not_recorded_as_reply_success(self):
        self.send_group_reply({
            "ok": False, "voice_total": 1, "voice_sent": 0, "voice_failed": 1,
            "text_ok": True, "text_skipped": True, "errors": ["语音未送达"],
        })

        self.adapter.send_group_msg.assert_called_once()
        self.social.record_reply.assert_not_called()
        self.attention.mark_bot_reply.assert_not_called()

    def test_voice_success_records_reply(self):
        self.send_group_reply({
            "ok": True, "voice_total": 1, "voice_sent": 1, "voice_failed": 0,
            "text_ok": True, "text_skipped": False, "errors": [],
        })

        self.social.record_reply.assert_called_once()
        self.attention.mark_bot_reply.assert_called_once()


if __name__ == "__main__":
    unittest.main()
