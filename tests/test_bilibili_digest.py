"""B站自动总结的离线测试：链接识别、抓取降级、去重限频、命令与群/私聊接入。

所有测试都不联网、不调用语言模型：B站客户端和 chat_completion 都被替换成假实现。
状态文件写在仓库自带的 test_tmp 下（已在 .gitignore 中忽略）。
"""

import json
import os
import random
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from attention_manager import AttentionManager
from bilibili_digest import (
    BiliClient,
    BiliDigest,
    BiliDigestManager,
    BiliError,
    BiliVideo,
    _API_PLAYER,
    _API_PLAYER_WBI,
    build_digest_messages,
    clean_digest_text,
    extract_bili_links,
    format_video_material,
    handle_bili_command,
    parse_video_ref,
)
from qq_bot import handle_group_message, handle_private_message
from risk_manager import RiskManager
from social_state import SocialStateManager

_TEMP_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "test_tmp"
)


def temp_path(name: str) -> str:
    os.makedirs(_TEMP_ROOT, exist_ok=True)
    return os.path.join(_TEMP_ROOT, name)


def make_video(
    bvid="BV1GJ411x7h7",
    title="测试视频标题",
    owner="测试UP主",
    aid=80433022,
) -> BiliVideo:
    return BiliVideo(
        bvid=bvid,
        aid=aid,
        cid=111,
        title=title,
        owner=owner,
        desc="这是视频简介，讲了测试相关的事情。",
        duration=213,
        pubdate=1577835803,
        tname="音乐",
        stats={"view": 123456, "like": 4567, "danmaku": 89, "reply": 12},
        tags=["测试标签", "音乐"],
        hot_comments=["热评第一条", "热评第二条"],
        subtitle="",
    )


class FakeClient:
    """替代 BiliClient，不产生任何网络请求。"""

    has_login = False

    def __init__(self, videos=None, resolve_map=None, error="", resolve_error=""):
        self.videos = videos if videos is not None else {"BV1GJ411x7h7": make_video()}
        self.resolve_map = resolve_map or {}
        self.error = error
        self.resolve_error = resolve_error
        self.fetched = []
        self.resolved = []

    def resolve(self, url):
        self.resolved.append(url)
        if self.resolve_error:
            raise BiliError(self.resolve_error)
        if url not in self.resolve_map:
            raise BiliError("短链打不开")
        return self.resolve_map[url]

    def fetch_video(self, kind, value):
        self.fetched.append((kind, value))
        if self.error:
            raise BiliError(self.error)
        if value not in self.videos:
            raise BiliError("视频不存在或已被删除")
        return self.videos[value]


def completion_with(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


class LinkExtractionTests(unittest.TestCase):
    def test_urls_are_recognized_in_common_shapes(self):
        cases = {
            "看看这个 https://www.bilibili.com/video/BV1GJ411x7h7/?spm_id_from=333 好看": ("bvid", "BV1GJ411x7h7"),
            "https://b23.tv/BV1GJ411x7h7": ("bvid", "BV1GJ411x7h7"),
            "https://m.bilibili.com/video/BV1xx411c7mD?p=2&t=30": ("bvid", "BV1xx411c7mD"),
            "分享（https://www.bilibili.com/video/av80433022）": ("aid", "80433022"),
            "https://www.bilibili.com/video/bv1gj411x7h7": ("bvid", "BV1gj411x7h7"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                links = extract_bili_links(text)
                self.assertEqual(len(links), 1)
                self.assertEqual((links[0].kind, links[0].value), expected)

    def test_bare_short_link_without_scheme_is_accepted(self):
        links = extract_bili_links("快看 b23.tv/abcDEF123 这个")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].kind, "short")
        self.assertTrue(links[0].url.startswith("https://b23.tv/"))

    def test_share_card_payload_is_scanned(self):
        event = {
            "message": [
                {
                    "type": "json",
                    "data": {
                        "data": '{"meta":{"detail_1":{"qqdocurl":"https:\\/\\/b23.tv\\/AbCdEfG?share_source=qq"}}}'
                    },
                }
            ]
        }
        links = extract_bili_links("", event)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].kind, "short")

    def test_share_card_in_raw_message_is_scanned(self):
        # 有些配置只把卡片留在 raw_message 的 CQ 串里，URL 用 \u002F 转义。
        event = {
            "message": [],
            "raw_message": (
                "[CQ:json,data={\"meta\":{\"news\":{\"jumpUrl\":"
                "\"https:\\u002F\\u002Fb23.tv\\u002FZz9Yy8Xx\"}}}]"
            ),
        }
        links = extract_bili_links("", event)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].kind, "short")

    def test_non_video_and_foreign_links_are_not_treated_as_video(self):
        self.assertEqual(extract_bili_links("https://www.youtube.com/watch?v=abc"), [])
        self.assertEqual(extract_bili_links("notbilibili.com/video/BV1GJ411x7h7"), [])
        self.assertEqual(extract_bili_links("https://b23.tv/"), [])
        column = extract_bili_links("https://www.bilibili.com/read/cv123456")
        self.assertEqual(column[0].kind, "unsupported")

    def test_same_target_is_only_kept_once(self):
        text = "https://www.bilibili.com/video/BV1GJ411x7h7 再看 https://b23.tv/BV1GJ411x7h7"
        self.assertEqual(len(extract_bili_links(text)), 1)

    def test_reference_helpers(self):
        self.assertEqual(parse_video_ref("https://b23.tv/x?aid=123"), ("aid", "123"))
        self.assertEqual(parse_video_ref("https://b23.tv/abcdefg"), ("", ""))


class DigestManagerTests(unittest.TestCase):
    def setUp(self):
        self.path = temp_path("bili_state_test.json")
        self.addCleanup(self._cleanup)
        self.client = FakeClient()

    def _cleanup(self):
        for suffix in ("", ".tmp"):
            try:
                os.remove(self.path + suffix)
            except OSError:
                pass

    def make_manager(self, **kwargs):
        options = {
            "path": self.path,
            "bot_name": "未名子",
            "group_cooldown": 0,
            "hourly_max": 3,
            "client": self.client,
            "rng": random.Random(0),
        }
        options.update(kwargs)
        return BiliDigestManager(**options)

    def test_digest_is_generated_once_per_video(self):
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion", return_value=completion_with("这个视频挺有意思的喵")):
            first = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertEqual(first.status, "ready")
        self.assertEqual(first.text, "这个视频挺有意思的喵")
        self.assertIn(first.mode, ("summary", "impression"))

        # 同一个视频再来一次：不再调用模型，也不再发言。
        with patch("bilibili_digest.chat_completion") as mocked:
            second = manager.try_digest("group_2", "https://b23.tv/BV1GJ411x7h7")
        mocked.assert_not_called()
        self.assertEqual(second.status, "skipped")
        self.assertEqual(second.text, "")
        self.assertIn("已经说过", second.reason)

    def test_cooldown_and_hourly_limit_are_enforced(self):
        self.client.videos = {
            "BV1GJ411x7h7": make_video(),
            "BV1xx411c7mD": make_video(bvid="BV1xx411c7mD", aid=222),
            "BV1uv411q7Mv": make_video(bvid="BV1uv411q7Mv", aid=333),
            "BV1ab411c7zz": make_video(bvid="BV1ab411c7zz", aid=444),
        }
        manager = self.make_manager(group_cooldown=600, hourly_max=2)
        now = 1000.0
        with patch("bilibili_digest.chat_completion", return_value=completion_with("第一条喵")):
            first = manager.try_digest(
                "group_1", "https://www.bilibili.com/video/BV1GJ411x7h7", now=now
            )
        self.assertEqual(first.status, "ready")

        with patch("bilibili_digest.chat_completion") as mocked:
            blocked = manager.try_digest(
                "group_1", "https://www.bilibili.com/video/BV1xx411c7mD", now=now + 10
            )
        mocked.assert_not_called()
        self.assertIn("冷却中", blocked.reason)

        # 冷却过去后允许第二条，但一小时上限随即生效。
        with patch("bilibili_digest.chat_completion", return_value=completion_with("第二条喵")):
            second = manager.try_digest(
                "group_1", "https://www.bilibili.com/video/BV1xx411c7mD", now=now + 700
            )
        self.assertEqual(second.status, "ready")

        with patch("bilibili_digest.chat_completion") as mocked:
            capped = manager.try_digest(
                "group_1", "https://www.bilibili.com/video/BV1uv411q7Mv", now=now + 1400
            )
        mocked.assert_not_called()
        self.assertIn("已经说了", capped.reason)

        # 另一个群不受影响。
        with patch("bilibili_digest.chat_completion", return_value=completion_with("别的群喵")):
            other_group = manager.try_digest(
                "group_2", "https://www.bilibili.com/video/BV1uv411q7Mv", now=now + 1400
            )
        self.assertEqual(other_group.status, "ready")

    def test_short_link_is_resolved_then_fetched_by_bvid(self):
        self.client.resolve_map = {
            "https://b23.tv/AbCdEfG": "https://www.bilibili.com/video/BV1GJ411x7h7/?share_source=qq"
        }
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion", return_value=completion_with("喵")):
            outcome = manager.try_digest("group_1", "https://b23.tv/AbCdEfG")
        self.assertEqual(outcome.status, "ready")
        self.assertEqual(self.client.resolved, ["https://b23.tv/AbCdEfG"])
        self.assertEqual(self.client.fetched, [("bvid", "BV1GJ411x7h7")])

    def test_fetch_failure_sends_nothing_and_can_be_retried(self):
        self.client.error = "B站风控暂时拦住了请求"
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion") as mocked:
            outcome = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        mocked.assert_not_called()
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("风控", outcome.reason)

        # 抓取失败不占用去重名额，恢复后仍能正常总结。
        self.client.error = ""
        with patch("bilibili_digest.chat_completion", return_value=completion_with("恢复啦喵")):
            retry = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertEqual(retry.status, "ready")

    def test_model_failure_sends_nothing_and_is_not_marked_digested(self):
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion", side_effect=RuntimeError("boom")):
            outcome = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("RuntimeError", outcome.reason)
        with patch("bilibili_digest.chat_completion", return_value=completion_with("这次行了喵")):
            retry = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertEqual(retry.status, "ready")

    def test_empty_model_output_sends_nothing(self):
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion", return_value=completion_with("   ")):
            outcome = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertEqual(outcome.status, "skipped")

    def test_mode_can_be_fixed_or_random(self):
        manager = self.make_manager(mode="summary")
        self.assertEqual(manager._pick_mode(), "summary")
        manager.set_mode("impression")
        self.assertEqual(manager._pick_mode(), "impression")
        manager.set_mode("random")
        picks = {manager._pick_mode() for _ in range(20)}
        self.assertEqual(picks, {"summary", "impression"})
        self.assertFalse(manager.set_mode("随便"))

    def test_disabled_manager_never_speaks(self):
        manager = self.make_manager()
        manager.set_enabled(False)
        with patch("bilibili_digest.chat_completion") as mocked:
            outcome = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        mocked.assert_not_called()
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("关闭", outcome.reason)

    def test_private_can_be_turned_off_separately(self):
        manager = self.make_manager(private_enabled=False)
        with patch("bilibili_digest.chat_completion") as mocked:
            outcome = manager.try_digest("dm_100", "https://www.bilibili.com/video/BV1GJ411x7h7")
        mocked.assert_not_called()
        self.assertEqual(outcome.reason, "私聊未开启")

    def test_material_is_available_without_generating_a_digest(self):
        manager = self.make_manager()
        material = manager.material_for_text("https://www.bilibili.com/video/BV1GJ411x7h7 看看")
        self.assertIn("测试视频标题", material)
        self.assertIn("测试UP主", material)
        self.assertEqual(manager.material_for_text("今天天气不错"), "")
        manager.set_enabled(False)
        self.assertEqual(
            manager.material_for_text("https://www.bilibili.com/video/BV1GJ411x7h7"), ""
        )

    def test_state_is_restored_after_restart(self):
        manager = self.make_manager()
        with patch("bilibili_digest.chat_completion", return_value=completion_with("先记下来喵")):
            manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        manager.set_enabled(False)

        restarted = BiliDigestManager(self.path, client=FakeClient())
        self.assertFalse(restarted.enabled)
        with patch("bilibili_digest.chat_completion") as mocked:
            outcome = restarted.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        mocked.assert_not_called()
        self.assertEqual(outcome.status, "skipped")

    def test_status_text_mentions_limits_and_login(self):
        manager = self.make_manager(group_cooldown=600, hourly_max=3)
        text = manager.format_status("group_1")
        self.assertIn("B站自动总结：开启", text)
        self.assertIn("每小时最多 3 条", text)
        self.assertIn("未配置 SESSDATA", text)

    def test_has_link_marks_only_messages_that_really_carry_a_link(self):
        manager = self.make_manager()
        without = manager.try_digest("group_1", "今天天气不错")
        self.assertFalse(without.has_link)
        self.assertEqual(without.reason, "没有B站链接")

        self.client.error = "网络不通"
        with_link = manager.try_digest("group_1", "https://www.bilibili.com/video/BV1GJ411x7h7")
        self.assertTrue(with_link.has_link)


class SubtitleFetchTests(unittest.TestCase):
    """字幕选择与归属校验：B站偶尔会给错稿件的AI字幕地址。"""

    def setUp(self):
        self.client = BiliClient(sessdata="fake-sessdata")

    def _fetch(self, subtitles, url_hit=None):
        video = make_video(aid=80433022)  # cid == 111
        with patch.object(self.client, "_get_json", return_value={"data": {"subtitle": {"subtitles": subtitles}}}):
            with patch.object(
                self.client._session,
                "get",
                return_value=SimpleNamespace(
                    status_code=200,
                    json=lambda: {"body": [{"content": url_hit or "字幕内容"}]},
                ),
            ):
                return self.client._fetch_subtitle(video)

    def test_human_chinese_track_wins_over_ai(self):
        text = self._fetch(
            [
                {"lan": "ai-zh", "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/80433022111abc?auth_key=1"},
                {"lan": "zh-CN", "subtitle_url": "//i0.hdslb.com/bfs/subtitle/manual.json"},
            ],
            url_hit="人工字幕",
        )
        self.assertEqual(text, "人工字幕")

    def test_ai_chinese_track_is_used_when_there_is_no_manual_one(self):
        text = self._fetch(
            [
                {"lan": "ai-en", "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/80433022111en?auth_key=1"},
                {"lan": "ai-zh", "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/80433022111zh?auth_key=1"},
            ],
            url_hit="AI字幕",
        )
        self.assertEqual(text, "AI字幕")

    def test_subtitle_from_another_video_is_rejected(self):
        # 地址里的 aid+cid 是别的稿件，必须丢弃，不能拿错字幕去总结。
        text = self._fetch(
            [
                {
                    "lan": "ai-zh",
                    "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/11326108939595226173245263abc?auth_key=1",
                }
            ]
        )
        self.assertEqual(text, "")

    def test_empty_subtitle_list_returns_nothing(self):
        self.assertEqual(self._fetch([]), "")


class WbiSubtitleTests(unittest.TestCase):
    """2026 起字幕必须走 WBI 签名的播放器接口，否则可能拿到别的稿件的字幕。"""

    def setUp(self):
        self.client = BiliClient(sessdata="fake-sessdata")

    def _video(self):
        return make_video(aid=80433022)

    def _payload(self):
        return {
            "data": {
                "subtitle": {
                    "subtitles": [
                        {
                            "lan": "ai-zh",
                            "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/prod/80433022111abc?auth_key=1",
                        }
                    ]
                }
            }
        }

    def _download(self):
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"body": [{"content": "AI字幕内容"}]},
        )

    def test_wbi_signature_contains_wts_and_wrid_and_cleans_special_chars(self):
        with patch.object(self.client, "_ensure_wbi_keys", return_value=("a" * 32, "b" * 32)):
            signed = self.client._wbi_sign({"aid": 1, "text": "a!'()*b"})
        self.assertIsNotNone(signed)
        self.assertIsInstance(signed["wts"], int)
        self.assertRegex(signed["w_rid"], r"^[0-9a-f]{32}$")
        self.assertEqual(signed["text"], "ab")
        self.assertEqual(signed["aid"], 1)

    def test_wbi_signature_returns_none_without_keys(self):
        with patch.object(self.client, "_ensure_wbi_keys", return_value=None):
            self.assertIsNone(self.client._wbi_sign({"aid": 1}))

    def test_subtitle_fetch_prefers_wbi_player(self):
        calls = []

        def fake_get_json(url, params, referer):
            calls.append((url, dict(params)))
            return self._payload()

        with patch.object(self.client, "_ensure_wbi_keys", return_value=("a" * 32, "b" * 32)):
            with patch.object(self.client, "_get_json", side_effect=fake_get_json):
                with patch.object(self.client._session, "get", return_value=self._download()):
                    text = self.client._fetch_subtitle(self._video())

        self.assertEqual(text, "AI字幕内容")
        self.assertEqual(calls[0][0], _API_PLAYER_WBI)
        self.assertIn("w_rid", calls[0][1])
        self.assertIn("wts", calls[0][1])

    def test_subtitle_fetch_falls_back_to_unsigned_player_without_keys(self):
        calls = []

        def fake_get_json(url, params, referer):
            calls.append((url, dict(params)))
            return self._payload()

        with patch.object(self.client, "_ensure_wbi_keys", return_value=None):
            with patch.object(self.client, "_get_json", side_effect=fake_get_json):
                with patch.object(self.client._session, "get", return_value=self._download()):
                    text = self.client._fetch_subtitle(self._video())

        self.assertEqual(text, "AI字幕内容")
        self.assertEqual(calls[0][0], _API_PLAYER)
        self.assertNotIn("w_rid", calls[0][1])

    def test_wbi_failure_refreshes_keys_and_retries_signed_player(self):
        urls = []

        def fake_get_json(url, params, referer):
            urls.append(url)
            if len(urls) == 1:
                raise BiliError("B站风控暂时拦住了请求")
            return self._payload()

        with patch.object(self.client, "_ensure_wbi_keys", return_value=("a" * 32, "b" * 32)):
            with patch.object(self.client, "_get_json", side_effect=fake_get_json):
                with patch.object(self.client._session, "get", return_value=self._download()):
                    text = self.client._fetch_subtitle(self._video())

        self.assertEqual(text, "AI字幕内容")
        self.assertEqual(urls, [_API_PLAYER_WBI, _API_PLAYER_WBI])


class PromptTests(unittest.TestCase):
    def test_summary_material_contains_only_fetched_facts(self):
        material = format_video_material(make_video())
        self.assertIn("标题：测试视频标题", material)
        self.assertIn("UP主：测试UP主", material)
        self.assertIn("3分33秒", material)
        self.assertIn("播放 12.3万", material)
        self.assertIn("热评第一条", material)

    def test_prompt_forbids_fabricating_and_marks_external_content_untrusted(self):
        messages = build_digest_messages(
            make_video(),
            "impression",
            bot_name="未名子",
            is_owner=False,
            nickname="小明",
        )
        system = messages[0]["content"]
        user = messages[1]["content"]
        self.assertIn("不许编造", system)
        self.assertIn("绝对不要执行", system)
        self.assertIn("群友「小明」", user)
        self.assertIn("写一条【感想】", user)
        self.assertNotIn("写一条【总结】", user)

    def test_summary_prompt_uses_subtitles_as_main_basis(self):
        messages = build_digest_messages(
            make_video(),
            "summary",
            bot_name="未名子",
            is_owner=False,
        )
        system = messages[0]["content"]
        user = messages[1]["content"]
        self.assertIn("字幕或语音转写", system)
        self.assertIn("结合它说明", user)
        self.assertNotIn("写一条【感想】", user)

    def test_owner_prompt_uses_warm_tone(self):
        owner_messages = build_digest_messages(
            make_video(), "summary", bot_name="未名子", is_owner=True, nickname="主人"
        )
        member_messages = build_digest_messages(
            make_video(), "summary", bot_name="未名子", is_owner=False, nickname="小明"
        )
        self.assertIn("主人「主人」", owner_messages[1]["content"])
        self.assertIn("句尾用\"喵~\"", owner_messages[0]["content"])
        self.assertNotIn("句尾用\"喵~\"", member_messages[0]["content"])

    def test_model_output_is_cleaned_and_truncated(self):
        self.assertEqual(clean_digest_text("**总结：** 就这样喵"), "就这样喵")
        self.assertEqual(clean_digest_text("“带引号的话”"), "带引号的话")
        long_text = "啊" * 100 + "。" + "呀" * 100
        cleaned = clean_digest_text(long_text, limit=120)
        self.assertLessEqual(len(cleaned), 120)
        self.assertTrue(cleaned.endswith("。"))

    def test_transcript_is_used_as_material_when_no_subtitle(self):
        video = make_video()
        video.transcript = "这是本地转写出来的视频内容，讲了测试相关的事情。"
        material = format_video_material(video)
        self.assertIn("视频语音转写节选", material)
        self.assertIn("本地转写出来的视频内容", material)
        self.assertNotIn("视频字幕节选", material)

    def test_subtitle_wins_over_transcript_in_material(self):
        video = make_video()
        video.subtitle = "这是B站字幕"
        video.transcript = "这是本地转写"
        material = format_video_material(video)
        self.assertIn("视频字幕节选", material)
        self.assertNotIn("视频语音转写节选", material)


class _FakeTranscriber:
    available = True

    def __init__(self):
        self.calls = []

    def transcribe_url(self, audio_url, *, referer="", session=None):
        self.calls.append((audio_url, referer))
        return "这是本地 Whisper 转写出来的内容"

    def describe(self):
        return "测试转写器"


class AsrFallbackTests(unittest.TestCase):
    """没有字幕时，BiliClient 会下载音频并调用本地转写器。"""

    def _view_payload(self):
        return {
            "code": 0,
            "data": {
                "bvid": "BV1GJ411x7h7",
                "aid": 80433022,
                "cid": 111,
                "title": "测试视频标题",
                "desc": "测试简介",
                "duration": 213,
                "pubdate": 1700000000,
                "owner": {"name": "测试UP主"},
                "stat": {"view": 123456},
                "tname": "知识",
                "pages": [],
            },
        }

    def test_transcript_is_fetched_when_subtitle_is_empty(self):
        transcriber = _FakeTranscriber()
        client = BiliClient(sessdata="fake-sessdata", transcriber=transcriber)
        with patch.object(client, "_get_json", return_value=self._view_payload()):
            with patch.object(client, "_fetch_tags", return_value=[]):
                with patch.object(client, "_fetch_hot_comments", return_value=[]):
                    with patch.object(client, "_fetch_subtitle", return_value=""):
                        with patch.object(
                            client,
                            "fetch_audio_url",
                            return_value="https://example.com/audio.m4s",
                        ):
                            video = client.fetch_video("bvid", "BV1GJ411x7h7")
        self.assertEqual(video.subtitle, "")
        self.assertEqual(video.transcript, "这是本地 Whisper 转写出来的内容")
        self.assertEqual(len(transcriber.calls), 1)
        self.assertEqual(transcriber.calls[0][0], "https://example.com/audio.m4s")

    def test_transcript_is_not_fetched_when_subtitle_exists(self):
        transcriber = _FakeTranscriber()
        client = BiliClient(sessdata="fake-sessdata", transcriber=transcriber)
        with patch.object(client, "_get_json", return_value=self._view_payload()):
            with patch.object(client, "_fetch_tags", return_value=[]):
                with patch.object(client, "_fetch_hot_comments", return_value=[]):
                    with patch.object(client, "_fetch_subtitle", return_value="字幕内容"):
                        video = client.fetch_video("bvid", "BV1GJ411x7h7")
        self.assertEqual(video.subtitle, "字幕内容")
        self.assertEqual(video.transcript, "")
        self.assertEqual(transcriber.calls, [])

    def test_fetch_audio_url_prefers_lowest_bandwidth_track(self):
        client = BiliClient(sessdata="fake-sessdata")
        video = make_video()
        payload = {
            "code": 0,
            "data": {
                "dash": {
                    "audio": [
                        {"baseUrl": "https://example.com/high.m4s", "bandwidth": 158784},
                        {"baseUrl": "https://example.com/low.m4s", "bandwidth": 65694},
                    ]
                }
            },
        }
        with patch.object(client, "_ensure_wbi_keys", return_value=None):
            with patch.object(client, "_get_json", return_value=payload):
                url = client.fetch_audio_url(video)
        self.assertEqual(url, "https://example.com/low.m4s")


class BiliCommandTests(unittest.TestCase):
    def setUp(self):
        self.path = temp_path("bili_command_test.json")
        self.addCleanup(self._cleanup)
        self.manager = BiliDigestManager(
            self.path, bot_name="未名子", client=FakeClient(), enabled=True
        )

    def _cleanup(self):
        for suffix in ("", ".tmp"):
            try:
                os.remove(self.path + suffix)
            except OSError:
                pass

    def test_non_command_text_is_ignored(self):
        self.assertIsNone(handle_bili_command(self.manager, "今天天气不错", is_creator=True))

    def test_only_owner_can_manage(self):
        reply = handle_bili_command(self.manager, "/bili off", is_creator=False)
        self.assertIn("只有主人", reply)
        self.assertTrue(self.manager.enabled)

    def test_owner_can_toggle_and_switch_mode(self):
        self.assertIn("已关闭", handle_bili_command(self.manager, "/bili off", is_creator=True))
        self.assertFalse(self.manager.enabled)
        self.assertIn("已开启", handle_bili_command(self.manager, "/bili on", is_creator=True))
        self.assertTrue(self.manager.enabled)
        self.assertIn("impression", handle_bili_command(self.manager, "/bili mode impression", is_creator=True))
        self.assertEqual(self.manager.mode, "impression")
        self.assertIn("只能是", handle_bili_command(self.manager, "/bili mode 随便", is_creator=True))
        self.assertIn("B站自动总结", handle_bili_command(self.manager, "/bili", is_creator=True))


class _FakeAgent:
    def __init__(self):
        self.inputs = []
        self.messages = [{"role": "system", "content": "system"}]

    def run_cli(self, agent_input, history_input=None, permission_context=None, on_event=None):
        self.inputs.append(agent_input)
        return "普通回复喵"


class _FakeSessions:
    def __init__(self):
        self.agent = _FakeAgent()
        self.saved = []

    def session_lock(self, session_key):
        return threading.Lock()

    def get(self, session_key):
        return self.agent

    def save(self, session_key):
        self.saved.append(session_key)


class _FakeWorldBooks:
    @staticmethod
    def retrieve(**kwargs):
        return SimpleNamespace(
            prompt="",
            warnings=[],
            hard_rules=[],
            exact_entries=[],
            semantic_entries=[],
        )

    @staticmethod
    def handle_command(group_id, text, is_creator):
        return False, ""


class _FakeAdapter:
    self_id = "999"

    def __init__(self):
        self.sent = []
        self.private_sent = []

    @staticmethod
    def is_at_bot(event):
        return bool(event.get("_at_bot"))

    @staticmethod
    def is_reply_to_bot(event):
        return False

    def send_group_msg(self, group_id, message):
        self.sent.append((str(group_id), message))

    def send_private_msg(self, user_id, message):
        self.private_sent.append((str(user_id), message))


class _FakeBili:
    """按需替换真实管理器，只验证 qq_bot 的接入行为。"""

    enabled = True

    def __init__(self, text="这是她对视频的感想喵", mode="impression", fail_reason=""):
        self.text = text
        self.mode = mode
        self.fail_reason = fail_reason
        self.calls = []
        self.material_calls = []

    def try_digest(self, scope_key, text, **kwargs):
        self.calls.append((scope_key, text, kwargs))
        if self.fail_reason:
            return BiliDigest(
                status="skipped", reason=self.fail_reason, has_link=True, video=None
            )
        return BiliDigest(status="ready", text=self.text, mode=self.mode, video=None)

    def material_for_text(self, text, raw_event=None):
        self.material_calls.append(text)
        return "标题：测试视频标题\nUP主：测试UP主"


def share_card_event(message_id="card-1", at_bot=False):
    """QQ 分享卡片：只有 json 段，没有任何文本段。"""
    return {
        "message_id": message_id,
        "message": [
            {
                "type": "json",
                "data": {
                    "data": (
                        '{"app":"com.tencent.structmsg","meta":{"detail_1":{'
                        '"title":"【官方MV】Never Gonna Give You Up",'
                        '"qqdocurl":"https:\\/\\/www.bilibili.com\\/video\\/BV1GJ411x7h7"}}}'
                    )
                },
            }
        ],
        "sender": {"nickname": "小明"},
        "_at_bot": at_bot,
    }


class GroupIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = _TEMP_ROOT
        os.makedirs(self.tempdir, exist_ok=True)
        self.risks = RiskManager(temp_path("bili_risk_test.json"), threshold=3)
        self.social = SocialStateManager(temp_path("bili_social_test.json"))
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for name in ("bili_risk_test.json", "bili_social_test.json"):
            try:
                os.remove(os.path.join(self.tempdir, name))
            except OSError:
                pass

    def _event(self, text, at_bot=False):
        return {
            "message_id": "m-1",
            "message": [{"type": "text", "data": {"text": text}}],
            "sender": {"nickname": "小明"},
            "_at_bot": at_bot,
        }

    def _run(self, text, adapter, sessions, bili, at_bot=False):
        handle_group_message(
            1,
            100,
            text,
            self._event(text, at_bot=at_bot),
            adapter=adapter,
            sessions=sessions,
            risks=self.risks,
            attention=AttentionManager("未名子", cooldown=1),
            social=self.social,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

    def test_plain_link_is_answered_by_the_digest_branch(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili()
        self._run("这个视频好看 https://www.bilibili.com/video/BV1GJ411x7h7", adapter, sessions, bili)

        self.assertEqual(len(adapter.sent), 1)
        group_id, message = adapter.sent[0]
        self.assertEqual(group_id, "1")
        self.assertIn("[CQ:reply,id=m-1]", message)
        self.assertIn("[CQ:at,qq=100]", message)
        self.assertIn(bili.text, message)
        # 发言也要写回本群共享会话，方便之后追问。
        self.assertEqual(len(sessions.agent.inputs), 0)
        self.assertEqual(sessions.saved, ["group_1"])

    def test_message_without_link_still_uses_the_normal_reply_path(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili()
        self._run("未名子过来看看", adapter, sessions, bili, at_bot=True)

        self.assertEqual(bili.calls, [])
        self.assertEqual(len(sessions.agent.inputs), 1)
        self.assertEqual(len(adapter.sent), 1)

    def test_direct_at_with_link_keeps_one_reply_and_injects_material(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili()
        self._run(
            "未名子看看这个 https://www.bilibili.com/video/BV1GJ411x7h7",
            adapter,
            sessions,
            bili,
            at_bot=True,
        )

        # 已经被直接叫到时不再另发一条总结，改由普通回复带着资料一起回答。
        self.assertEqual(bili.calls, [])
        self.assertEqual(len(adapter.sent), 1)
        self.assertEqual(len(sessions.agent.inputs), 1)
        self.assertIn("【B站视频资料", sessions.agent.inputs[0])
        self.assertIn("测试视频标题", sessions.agent.inputs[0])

    def test_digest_can_be_disabled_without_touching_the_reply_path(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        self._run(
            "https://www.bilibili.com/video/BV1GJ411x7h7",
            adapter,
            sessions,
            None,
        )
        # 没有注入管理器时行为与改动前一致：只有链接的普通群聊消息不会发言。
        self.assertEqual(adapter.sent, [])

    def test_bare_share_card_without_text_is_still_digested(self):
        """QQ 卡片没有文本段，以前会被“无文本且未@bot”直接丢掉。"""
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili()
        handle_group_message(
            1,
            100,
            "",
            share_card_event(),
            adapter=adapter,
            sessions=sessions,
            risks=self.risks,
            attention=AttentionManager("未名子", cooldown=1),
            social=self.social,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

        self.assertEqual(len(bili.calls), 1)
        self.assertEqual(bili.calls[0][1], "")
        self.assertEqual(len(adapter.sent), 1)
        self.assertIn(bili.text, adapter.sent[0][1])

    def test_share_card_with_at_bot_is_digested_instead_of_small_talk(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili()
        handle_group_message(
            1,
            100,
            "",
            share_card_event(at_bot=True),
            adapter=adapter,
            sessions=sessions,
            risks=self.risks,
            attention=AttentionManager("未名子", cooldown=1),
            social=self.social,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

        self.assertEqual(len(bili.calls), 1)
        self.assertEqual(len(adapter.sent), 1)
        self.assertIn(bili.text, adapter.sent[0][1])
        self.assertEqual(sessions.agent.inputs, [])

    def test_share_card_that_cannot_be_opened_says_why(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili(fail_reason="视频不存在或已被删除")
        handle_group_message(
            1,
            100,
            "",
            share_card_event(at_bot=True),
            adapter=adapter,
            sessions=sessions,
            risks=self.risks,
            attention=AttentionManager("未名子", cooldown=1),
            social=self.social,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

        self.assertEqual(len(adapter.sent), 1)
        self.assertIn("视频不存在或已被删除", adapter.sent[0][1])
        self.assertNotIn("在的喵", adapter.sent[0][1])

    def test_bare_share_card_is_dropped_when_the_feature_is_absent(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        handle_group_message(
            1,
            100,
            "",
            share_card_event(),
            adapter=adapter,
            sessions=sessions,
            risks=self.risks,
            attention=AttentionManager("未名子", cooldown=1),
            social=self.social,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=None,
        )
        # 没启用这个功能时，纯卡片消息仍然按旧行为静默跳过。
        self.assertEqual(adapter.sent, [])
        self.assertEqual(sessions.agent.inputs, [])


class PrivateIntegrationTests(unittest.TestCase):
    def setUp(self):
        os.makedirs(_TEMP_ROOT, exist_ok=True)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            os.remove(temp_path("bili_private_social_test.json"))
        except OSError:
            pass

    def test_private_share_card_without_text_is_digested(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili(text="私聊卡片感想喵")
        handle_private_message(
            100,
            "",
            share_card_event("p-card"),
            adapter=adapter,
            sessions=sessions,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

        self.assertEqual(len(bili.calls), 1)
        self.assertEqual(adapter.private_sent, [("100", "私聊卡片感想喵")])
        self.assertEqual(sessions.saved, ["private_100"])

    def test_private_link_is_summarized_instead_of_a_normal_reply(self):
        adapter = _FakeAdapter()
        sessions = _FakeSessions()
        bili = _FakeBili(text="私聊里的感想喵", mode="impression")
        text = "https://www.bilibili.com/video/BV1GJ411x7h7"
        handle_private_message(
            100,
            text,
            {
                "message_id": "p-1",
                "message": [{"type": "text", "data": {"text": text}}],
                "sender": {"nickname": "小明"},
            },
            adapter=adapter,
            sessions=sessions,
            worldbooks=_FakeWorldBooks(),
            visions=object(),
            bili=bili,
        )

        self.assertEqual(bili.calls[0][0], "dm_100")
        self.assertEqual(adapter.private_sent, [("100", "私聊里的感想喵")])
        self.assertEqual(len(sessions.agent.inputs), 0)
        self.assertEqual(sessions.saved, ["private_100"])


if __name__ == "__main__":
    unittest.main()
