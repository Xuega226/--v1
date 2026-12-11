"""B站自主巡查的离线测试：候选过滤、挑视频、评论 @ 主人、去重限频、命令与失败降级。

所有测试都不联网、不调用语言模型：B站接口、字幕抓取、评论发送和 chat_completion
都是在模块边界替换的假实现。状态文件写在仓库自带的 test_tmp 下（已在 .gitignore
中忽略），每个测试使用独立目录。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from attention_manager import AttentionManager
from bilibili_digest import BiliError, BiliVideo
from bilibili_watch import (
    BiliWatchAPI,
    BiliWatchError,
    BiliWatchManager,
    WatchCandidate,
    clean_watch_comment,
    handle_bili_watch_command,
    in_allowed_hours,
    parse_allowed_hours,
    parse_cookie_string,
    parse_watch_picks,
)
from qq_bot import handle_group_message
from risk_manager import RiskManager
from social_state import SocialStateManager

_TEMP_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "test_tmp"
)


def temp_path(name: str) -> str:
    os.makedirs(_TEMP_ROOT, exist_ok=True)
    return os.path.join(_TEMP_ROOT, name)


class _FakeResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def make_candidate(
    bvid: str = "BV1GJ411x7h7",
    aid: int = 80433022,
    title: str = "测试视频标题",
    *,
    duration: int = 213,
    pubdate: int | None = None,
    views: int = 123456,
) -> WatchCandidate:
    now = int(time.time())
    return WatchCandidate(
        bvid=bvid,
        aid=aid,
        title=title,
        owner="测试UP主",
        desc="这是视频简介，讲了测试相关的事情。",
        duration=duration,
        pubdate=now - 3600 if pubdate is None else pubdate,
        tname="知识",
        stats={"view": views, "like": 4567, "danmaku": 89, "reply": 12},
    )


def make_video(candidate: WatchCandidate, *, subtitle: str = "这是视频的字幕原文。") -> BiliVideo:
    return BiliVideo(
        bvid=candidate.bvid,
        aid=candidate.aid,
        cid=111,
        title=candidate.title,
        owner=candidate.owner,
        desc=candidate.desc,
        duration=candidate.duration,
        pubdate=candidate.pubdate,
        tname=candidate.tname,
        stats=dict(candidate.stats or {}),
        tags=["测试", "知识"],
        hot_comments=["热评第一条"],
        subtitle=subtitle,
    )


class _FakeWatchAPI:
    has_credentials = True

    def __init__(self, candidates=None, post_error: Exception | None = None):
        self.candidates = list(candidates or [])
        self.post_error = post_error
        self.posts: list[dict] = []

    def fetch_candidates(self, source: str, pool_size: int):
        return list(self.candidates)[:pool_size]

    def post_comment(self, candidate, message, *, owner_mid, owner_name):
        if self.post_error is not None:
            raise self.post_error
        self.posts.append(
            {
                "candidate": candidate,
                "message": message,
                "owner_mid": owner_mid,
                "owner_name": owner_name,
            }
        )
        return {"rpid": 1000 + len(self.posts), "at_verified": True}


class _FakeMaterial:
    def __init__(self, videos: dict[str, BiliVideo] | None = None, error: Exception | None = None):
        self.videos = dict(videos or {})
        self.error = error

    def fetch_video(self, kind: str, value: str) -> BiliVideo:
        if self.error is not None:
            raise self.error
        return self.videos[value]


class _FakeLLM:
    def __init__(self, content: str):
        self.content = content
        self.calls: list[list[dict]] = []

    def __call__(self, messages):
        self.calls.append(messages)
        return self.content


class BiliWatchTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bili_watch_test_")
        self.addCleanup(self._tmp.cleanup)
        self.state_path = os.path.join(self._tmp.name, "bili_watch.json")
        self.report_path = os.path.join(self._tmp.name, "bili_watch_report.jsonl")
        self.now = time.mktime((2026, 10, 22, 20, 0, 0, 0, 0, -1))

    def make_manager(self, api, material, llm, **overrides) -> BiliWatchManager:
        kwargs = dict(
            path=self.state_path,
            report_path=self.report_path,
            enabled=True,
            source="popular",
            pool_size=10,
            max_subtitles=5,
            max_per_round=1,
            daily_max=2,
            check_interval=60,
            min_gap=0,
            allowed_hours="",
            max_chars=220,
            max_age_hours=0,
            min_duration=0,
            max_duration=0,
            min_views=0,
            retention_days=30,
            max_records=200,
            cookie="",
            owner_mid="123456",
            owner_name="主人昵称",
            dry_run=False,
            bot_name="未名子",
            timeout=5,
            api=api,
            material_client=material,
            llm=llm,
            now_fn=lambda: self.now,
        )
        kwargs.update(overrides)
        return BiliWatchManager(**kwargs)

    def report_lines(self) -> list[dict]:
        if not os.path.exists(self.report_path):
            return []
        with open(self.report_path, "r", encoding="utf-8") as file:
            return [json.loads(line) for line in file if line.strip()]


class HelperTests(unittest.TestCase):
    def test_parse_cookie_string(self):
        cookies = parse_cookie_string("SESSDATA=abc%2C123; bili_jct=token; DedeUserID=42")
        self.assertEqual(cookies["SESSDATA"], "abc%2C123")
        self.assertEqual(cookies["bili_jct"], "token")
        self.assertEqual(cookies["DedeUserID"], "42")
        self.assertEqual(parse_cookie_string(""), {})

    def test_allowed_hours(self):
        ranges = parse_allowed_hours("18-23, 12-14，22-2")
        self.assertEqual(ranges, [(18, 23), (12, 14), (22, 2)])
        self.assertEqual(parse_allowed_hours(""), [])
        self.assertEqual(parse_allowed_hours("abc"), [])
        # 空列表 = 全天
        self.assertTrue(in_allowed_hours([], self._at_hour(4)))
        # 普通区间
        self.assertTrue(in_allowed_hours([(18, 23)], self._at_hour(18)))
        self.assertTrue(in_allowed_hours([(18, 23)], self._at_hour(22)))
        self.assertFalse(in_allowed_hours([(18, 23)], self._at_hour(23)))
        self.assertFalse(in_allowed_hours([(18, 23)], self._at_hour(10)))
        # 跨午夜区间
        self.assertTrue(in_allowed_hours([(22, 2)], self._at_hour(23)))
        self.assertTrue(in_allowed_hours([(22, 2)], self._at_hour(1)))
        self.assertFalse(in_allowed_hours([(22, 2)], self._at_hour(12)))

    @staticmethod
    def _at_hour(hour: int) -> float:
        return time.mktime((2026, 10, 22, hour, 0, 0, 0, 0, -1))

    def test_clean_comment_strips_model_at_and_markdown(self):
        text = "**总结**：这个视频讲了测试 `代码` 怎么跑，挺有意思的喵。"
        cleaned = clean_watch_comment(text, max_chars=80)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("`", cleaned)
        self.assertIn("喵", cleaned)
        self.assertFalse(clean_watch_comment("@主人 这是内容", max_chars=80).startswith("@"))
        self.assertNotIn("\n", clean_watch_comment("第一行\n第二行", max_chars=80))
        long_text = "很" * 300
        self.assertLessEqual(len(clean_watch_comment(long_text, max_chars=80)), 80)

    def test_parse_picks_filters_bad_data(self):
        allowed = {"BV1", "BV2"}
        raw = (
            '```json\n{"picks":[{"bvid":"BV1","comment":"值得看喵"},'
            '{"bvid":"BV9","comment":"不存在"},{"bvid":"BV1","comment":"重复"}]}\n```'
        )
        picks = parse_watch_picks(raw, allowed_bvids=allowed, max_picks=3)
        self.assertEqual([item["bvid"] for item in picks], ["BV1"])
        self.assertEqual(parse_watch_picks("not json", allowed_bvids=allowed), [])
        self.assertEqual(
            parse_watch_picks('{"picks":[]}', allowed_bvids=allowed), []
        )
        self.assertEqual(
            parse_watch_picks(
                '{"picks":[{"bvid":"BV1","comment":"a"},{"bvid":"BV2","comment":"b"}]}',
                allowed_bvids=allowed,
                max_picks=1,
            ),
            [{"bvid": "BV1", "comment": "a"}],
        )


class RoundTests(BiliWatchTestBase):
    def test_round_posts_comment_with_owner_at(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM(
            '{"picks":[{"bvid":"BV1GJ411x7h7","comment":"这个视频讲测试讲得很清楚喵。"}]}'
        )
        manager = self.make_manager(api, material, llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["posted"], 1)
        self.assertEqual(len(api.posts), 1)
        post = api.posts[0]
        self.assertTrue(post["message"].startswith("@主人昵称 "))
        self.assertEqual(post["owner_mid"], "123456")
        self.assertEqual(post["owner_name"], "主人昵称")
        # 候选与结果都要写进报告
        lines = self.report_lines()
        self.assertTrue(lines)
        self.assertEqual(lines[-1]["picks"][0]["bvid"], candidate.bvid)
        # 看过记录落盘，状态里能看到
        self.assertIn(candidate.bvid, manager._state["seen"])

    def test_round_records_state_and_dedupes_same_video(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        manager = self.make_manager(api, material, llm)

        first = manager.run_round(force=True, now=self.now)
        second = manager.run_round(force=True, now=self.now + 60)

        self.assertEqual(first["posted"], 1)
        self.assertEqual(second["posted"], 0)
        self.assertEqual(len(api.posts), 1)
        self.assertEqual(manager.status()["comments_total"], 1)
        self.assertEqual(manager.status()["seen"], 1)

    def test_duplicate_candidate_in_same_round_only_once(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate, candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        manager = self.make_manager(api, material, llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertEqual(result["posted"], 1)
        self.assertEqual(len(api.posts), 1)

    def test_no_subtitle_is_skipped_and_marked(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate, subtitle="")})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"x"}]}')
        manager = self.make_manager(api, material, llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertEqual(result["posted"], 0)
        self.assertEqual(api.posts, [])
        self.assertEqual(llm.calls, [])
        self.assertEqual(manager._state["seen"][candidate.bvid]["result"], "no_subtitle")

    def test_material_fetch_failure_does_not_abort_round(self):
        bad = make_candidate(bvid="BV1bad", aid=1)
        good = make_candidate(bvid="BV1good", aid=2)
        api = _FakeWatchAPI([bad, good])
        material = _FakeMaterial({good.bvid: make_video(good)})

        original = material.fetch_video

        def fetch(kind, value):
            if value == bad.bvid:
                raise BiliError("视频不存在或已被删除")
            return original(kind, value)

        material.fetch_video = fetch
        llm = _FakeLLM('{"picks":[{"bvid":"BV1good","comment":"这个不错喵"}]}')
        manager = self.make_manager(api, material, llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertEqual(result["posted"], 1)
        self.assertEqual(len(api.posts), 1)
        # 抓取失败的视频不标记已看，下一轮还能再试
        self.assertNotIn(bad.bvid, manager._state["seen"])

    def test_llm_failure_sends_nothing(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})

        def broken_llm(messages):
            raise RuntimeError("boom")

        manager = self.make_manager(api, material, broken_llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertFalse(result["ok"])
        self.assertEqual(api.posts, [])
        self.assertEqual(result["picks"], [])

    def test_bad_llm_json_sends_nothing(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        manager = self.make_manager(api, material, _FakeLLM("随便说说，不是 JSON"))

        result = manager.run_round(force=True, now=self.now)

        self.assertTrue(result["ok"])
        self.assertEqual(result["posted"], 0)
        self.assertEqual(api.posts, [])
        # 模型没挑中时，读过的候选也记录为 skipped，避免重复读字幕
        self.assertEqual(manager._state["seen"][candidate.bvid]["result"], "skipped")

    def test_post_failure_is_reported_and_counted(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate], post_error=BiliWatchError("B站风控暂时拦住了请求"))
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        manager = self.make_manager(api, material, llm)

        result = manager.run_round(force=True, now=self.now)

        self.assertEqual(result["posted"], 0)
        self.assertEqual(result["picks"][0]["result"], "failed")
        self.assertIn("风控", result["picks"][0]["error"])
        self.assertEqual(manager.status()["failed"], 1)
        self.assertEqual(manager._state["seen"][candidate.bvid]["result"], "failed")
        self.assertTrue(self.report_lines())

    def test_dry_run_never_posts(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        manager = self.make_manager(api, material, llm, dry_run=True)

        result = manager.run_round(force=True, dry_run=True, now=self.now)

        self.assertTrue(result["dry_run"])
        self.assertEqual(result["posted"], 0)
        self.assertEqual(api.posts, [])
        self.assertEqual(result["picks"][0]["result"], "dry_run")
        self.assertIn("主人昵称", result["picks"][0]["comment"])
        # 预览不消耗“已看”名额
        self.assertEqual(manager._state["seen"], {})

    def test_round_excludes_old_short_and_low_view_videos(self):
        recent = make_candidate(bvid="BV1new", aid=1)
        old = make_candidate(bvid="BV1old", aid=2, pubdate=int(self.now) - 400 * 3600)
        short = make_candidate(bvid="BV1short", aid=3, duration=10)
        low_view = make_candidate(bvid="BV1low", aid=4, views=10)
        api = _FakeWatchAPI([recent, old, short, low_view])
        material = _FakeMaterial(
            {
                item.bvid: make_video(item)
                for item in (recent, old, short, low_view)
            }
        )
        llm = _FakeLLM('{"picks":[{"bvid":"BV1new","comment":"这个不错喵"}]}')
        manager = self.make_manager(
            api,
            material,
            llm,
            max_age_hours=72,
            min_duration=60,
            max_duration=1800,
            min_views=1000,
        )

        result = manager.run_round(force=True, now=self.now)

        self.assertEqual(result["posted"], 1)
        self.assertEqual(api.posts[0]["candidate"].bvid, "BV1new")


class GateAndCommandTests(BiliWatchTestBase):
    def _manager(self, **overrides):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        return self.make_manager(api, material, llm, **overrides), api

    def test_tick_respects_allowed_hours(self):
        manager, api = self._manager(allowed_hours="18-23")
        morning = time.mktime((2026, 10, 22, 9, 0, 0, 0, 0, -1))
        result = manager.tick(now=morning)
        self.assertFalse(result["ok"])
        self.assertIn("运行时段", result["reason"])
        self.assertEqual(api.posts, [])

    def test_tick_respects_daily_limit(self):
        manager, api = self._manager(daily_max=1, allowed_hours="")
        first = manager.run_round(force=True, now=self.now)
        self.assertEqual(first["posted"], 1)
        result = manager.tick(now=self.now + 60)
        self.assertFalse(result["ok"])
        self.assertIn("上限", result["reason"])
        self.assertEqual(len(api.posts), 1)

    def test_manual_run_ignores_time_window(self):
        manager, api = self._manager(allowed_hours="18-23", daily_max=1)
        morning = time.mktime((2026, 10, 22, 9, 0, 0, 0, 0, -1))
        result = manager.run_round(force=True, now=morning)
        self.assertEqual(result["posted"], 1)
        self.assertEqual(len(api.posts), 1)

    def test_manual_run_respects_daily_max(self):
        manager, api = self._manager(daily_max=1, allowed_hours="")
        first = manager.run_round(force=True, now=self.now)
        self.assertEqual(first["posted"], 1)
        second = manager.run_round(force=True, now=self.now + 60)
        self.assertFalse(second["ok"])
        self.assertIn("上限", second["reason"])
        self.assertEqual(len(api.posts), 1)

    def test_disabled_never_runs(self):
        manager, api = self._manager(enabled=False)
        result = manager.run_round(force=True, now=self.now)
        self.assertFalse(result["ok"])
        self.assertEqual(api.posts, [])

    def test_unconfigured_never_posts(self):
        manager, api = self._manager(owner_mid="", owner_name="")

        class _NoCredsAPI(_FakeWatchAPI):
            has_credentials = False

        manager.api = _NoCredsAPI([make_candidate()])
        result = manager.run_round(force=True, now=self.now)
        self.assertFalse(result["ok"])
        self.assertEqual(api.posts, [])

    def test_status_text(self):
        manager, _api = self._manager()
        text = manager.format_status()
        self.assertIn("B站自主巡查", text)
        self.assertIn("热门榜", text)
        self.assertIn("主人昵称", text)
        self.assertIn("每天最多 2 条", text)
        self.assertIn("来源 热门榜", manager.startup_status())

    def test_commands(self):
        manager, api = self._manager(enabled=False)
        self.assertIsNone(handle_bili_watch_command(manager, "看看视频", is_creator=True))
        self.assertIn("只有主人", handle_bili_watch_command(manager, "/bili watch status", is_creator=False))
        self.assertIn("已开启", handle_bili_watch_command(manager, "/bili watch on", is_creator=True))
        self.assertTrue(manager.enabled)
        self.assertIn("已关闭", handle_bili_watch_command(manager, "/bili watch off", is_creator=True))
        self.assertFalse(manager.enabled)
        self.assertIn("用法", handle_bili_watch_command(manager, "/bili watch oops", is_creator=True))
        manager.set_enabled(True)
        result = handle_bili_watch_command(manager, "/bili watch run", is_creator=True)
        self.assertIn("发了 1 条评论", result)
        reset = handle_bili_watch_command(manager, "/bili watch reset", is_creator=True)
        self.assertIn("已清空", reset)
        self.assertEqual(manager._state["seen"], {})
        dry = handle_bili_watch_command(manager, "/bili watch dry", is_creator=True)
        self.assertIn("预览", dry)

    def test_state_restored_after_restart(self):
        candidate = make_candidate()
        api = _FakeWatchAPI([candidate])
        material = _FakeMaterial({candidate.bvid: make_video(candidate)})
        llm = _FakeLLM('{"picks":[{"bvid":"BV1GJ411x7h7","comment":"值得一看喵"}]}')
        manager = self.make_manager(api, material, llm)
        manager.run_round(force=True, now=self.now)

        api2 = _FakeWatchAPI([candidate])
        manager2 = self.make_manager(api2, material, llm)
        result = manager2.run_round(force=True, now=self.now + 60)

        self.assertEqual(result["posted"], 0)
        self.assertEqual(api2.posts, [])


class APIRequestTests(unittest.TestCase):
    def make_api(self, cookie: str = "SESSDATA=sess; bili_jct=csrf-token; DedeUserID=42") -> BiliWatchAPI:
        return BiliWatchAPI(cookie=cookie, timeout=5)

    def test_credentials_require_sessdata_and_jct(self):
        self.assertTrue(self.make_api().has_credentials)
        self.assertFalse(self.make_api("SESSDATA=sess").has_credentials)
        self.assertFalse(self.make_api("bili_jct=csrf").has_credentials)

    def test_popular_candidates_are_parsed(self):
        api = self.make_api("")
        payload = {
            "code": 0,
            "data": {
                "list": [
                    {
                        "bvid": "BV1xx411c7mD",
                        "aid": 80433022,
                        "title": "热门视频",
                        "desc": "简介",
                        "duration": 300,
                        "pubdate": 1700000000,
                        "owner": {"name": "UP主"},
                        "stat": {"view": 100000, "like": 5000},
                        "tname": "知识",
                    }
                ]
            },
        }
        with patch.object(api._session, "get", return_value=_FakeResponse(payload)) as mocked:
            candidates = api.fetch_candidates("popular", 5)
        self.assertEqual(len(candidates), 1)
        item = candidates[0]
        self.assertEqual(item.bvid, "BV1xx411c7mD")
        self.assertEqual(item.aid, 80433022)
        self.assertEqual(item.owner, "UP主")
        self.assertEqual(item.stats["view"], 100000)
        self.assertIn("api.bilibili.com", mocked.call_args.args[0])

    def test_ranking_candidates_are_parsed(self):
        api = self.make_api("")
        payload = {
            "code": 0,
            "data": {"list": [{"bvid": "BV1ranking", "aid": 9, "title": "榜单视频", "owner": {"name": "UP"}}]},
        }
        with patch.object(api._session, "get", return_value=_FakeResponse(payload)):
            candidates = api.fetch_candidates("ranking", 5)
        self.assertEqual(candidates[0].bvid, "BV1ranking")

    def test_post_comment_payload_contains_at_mapping(self):
        api = self.make_api()
        candidate = make_candidate()
        receipt_payload = {
            "code": 0,
            "data": {
                "rpid": 98765,
                "reply": {
                    "rpid": 98765,
                    "content": {"members": [{"mid": "123456", "uname": "主人昵称"}]},
                },
            },
        }
        with patch.object(api._session, "post", return_value=_FakeResponse(receipt_payload)) as mocked:
            receipt = api.post_comment(
                candidate, "@主人昵称 这个视频讲得不错喵", owner_mid="123456", owner_name="主人昵称"
            )
        self.assertEqual(receipt["rpid"], 98765)
        self.assertTrue(receipt["at_verified"])
        data = mocked.call_args.kwargs["data"]
        self.assertEqual(data["type"], "1")
        self.assertEqual(data["oid"], str(candidate.aid))
        self.assertEqual(data["csrf"], "csrf-token")
        self.assertEqual(json.loads(data["at_name_to_mid"]), {"主人昵称": "123456"})
        self.assertIn("api.bilibili.com", mocked.call_args.args[0])

    def test_post_comment_maps_risk_control_error(self):
        api = self.make_api()
        with patch.object(
            api._session, "post", return_value=_FakeResponse({"code": 12015, "message": "验证码"})
        ):
            with self.assertRaises(BiliWatchError) as ctx:
                api.post_comment(make_candidate(), "@主人 内容", owner_mid="1", owner_name="主人")
        self.assertIn("验证码", str(ctx.exception))

    def test_post_comment_requires_credentials(self):
        api = self.make_api("SESSDATA=only")
        with self.assertRaises(BiliWatchError):
            api.post_comment(make_candidate(), "@主人 内容", owner_mid="1", owner_name="主人")


class _FakeWatchManager:
    """只验证 qq_bot 的命令转发，不触碰真实巡查逻辑。"""

    def __init__(self):
        self.calls = []

    def format_status(self):
        self.calls.append("status")
        return "巡查状态文本"

    def set_enabled(self, value):
        self.calls.append(("enabled", value))

    def run_round(self, *, force=False, dry_run=False):
        self.calls.append(("run", force, dry_run))
        return {"ok": True, "posted": 0, "dry_run": dry_run, "picks": [], "reason": "测试"}

    def reset(self):
        self.calls.append("reset")


class _FakeWorldBooks:
    @staticmethod
    def retrieve(**kwargs):
        return SimpleNamespace(
            prompt="", warnings=[], hard_rules=[], exact_entries=[], semantic_entries=[]
        )

    @staticmethod
    def handle_command(group_id, text, is_creator):
        return False, ""


class _FakeAdapter:
    self_id = "999"

    def __init__(self):
        self.sent = []

    @staticmethod
    def is_at_bot(event):
        return bool(event.get("_at_bot"))

    @staticmethod
    def is_reply_to_bot(event):
        return False

    def send_group_msg(self, group_id, message):
        self.sent.append((str(group_id), message))

    def send_private_msg(self, user_id, message):
        pass


class GroupCommandIntegrationTests(unittest.TestCase):
    """/bili watch 命令要真的从 QQ 群聊入口转进巡查管理器。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bili_watch_cmd_")
        self.addCleanup(self._tmp.cleanup)
        self.risks = RiskManager(os.path.join(self._tmp.name, "risk.json"), threshold=3)
        self.social = SocialStateManager(os.path.join(self._tmp.name, "social.json"))

    def _run(self, text, watch, adapter, at_bot=True):
        event = {
            "message_id": "m-1",
            "message": [{"type": "text", "data": {"text": text}}],
            "sender": {"nickname": "主人"},
            "_at_bot": at_bot,
        }
        with patch("qq_bot.QQ_BOT_CREATOR_ID", "100"):
            handle_group_message(
                1,
                100,
                text,
                event,
                adapter=adapter,
                sessions=SimpleNamespace(),
                risks=self.risks,
                attention=AttentionManager("未名子", cooldown=1),
                social=self.social,
                worldbooks=_FakeWorldBooks(),
                visions=object(),
                bili=None,
                bili_watch=watch,
            )

    def test_group_watch_status_is_routed(self):
        adapter = _FakeAdapter()
        watch = _FakeWatchManager()

        self._run("/bili watch status", watch, adapter)

        self.assertEqual(watch.calls, ["status"])
        self.assertEqual(len(adapter.sent), 1)
        self.assertIn("巡查状态文本", adapter.sent[0][1])
        self.assertIn("[CQ:at,qq=100]", adapter.sent[0][1])

    def test_group_watch_on_is_routed(self):
        adapter = _FakeAdapter()
        watch = _FakeWatchManager()

        self._run("/bili watch on", watch, adapter)

        self.assertIn(("enabled", True), watch.calls)
        self.assertIn("已开启", adapter.sent[0][1])


if __name__ == "__main__":
    unittest.main()
