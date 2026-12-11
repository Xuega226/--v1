import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from diary import DiaryManager, local_day
import diary
import qq_bot


class DiaryExtractionTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, "diary.db")
        self.diary = DiaryManager(self.path, significance_threshold=0.45)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_major_life_events_are_captured(self):
        cases = [
            ("明天要考研复试了，好紧张", "exam"),
            ("我下个月要搬到新房子住了", "family"),
            ("我们分手了，昨天刚吵完", "relationship"),
            ("我爸上周做了手术，现在还在住院", "health"),
            ("我拿到offer了！下周一入职", "career"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                found = self.diary.extract(text)
                self.assertTrue(found, f"未抽取出重大事项: {text}")
                self.assertEqual(expected, found[0]["category"])

    def test_small_talk_is_not_recorded(self):
        for text in ("哈哈哈哈这个图好搞笑", "在吗", "今天午饭吃的什么", "?",
                     "我先去写代码了"):
            with self.subTest(text=text):
                self.assertEqual([], self.diary.extract(text))

    def test_one_thought_is_one_entry(self):
        found = self.diary.extract("我拿到offer了！下周一入职")
        self.assertEqual(1, len(found), "同一句话里的同一类事件不应拆成多条")

    def test_explicit_date_is_used_as_archive_day(self):
        modern_year = local_day()[:4]
        stored = self.diary.observe_message(
            text=f"{modern_year}年9月20日是我的生日，你要记得",
            subject_id="10001",
            scope_id="private_10001",
            is_owner=True,
            surface="private",
        )
        self.assertEqual(1, len(stored))
        self.assertEqual(f"{modern_year}-09-20", stored[0]["day"])

    def test_replay_of_same_event_is_idempotent(self):
        args = {
            "text": "明天要考研复试了",
            "subject_id": "10001",
            "scope_id": "private_10001",
            "is_owner": True,
            "surface": "private",
        }
        self.assertEqual(1, len(self.diary.observe_message(**args)))
        self.assertEqual([], self.diary.observe_message(**args))
        self.assertEqual(1, self.diary.stats()["total"])

    def test_group_idle_chat_is_private_and_hidden_from_group_context(self):
        stored = self.diary.observe_message(
            text="我下周要出差去上海三天",
            subject_id="20002",
            scope_id="group_910863509",
            nickname="某群友",
            is_owner=False,
            surface="group",
        )
        self.assertEqual(["private"], [item["privacy"] for item in stored])

        group_view = self.diary.context(scope_id="group_910863509", include_private=False)
        self.assertNotIn("出差", group_view)

        private_view = self.diary.context(scope_id="group_910863509", include_private=True)
        self.assertIn("出差", private_view)

    def test_owner_records_are_visible_in_group_context(self):
        self.diary.observe_message(
            text="我明天要体检",
            subject_id=qq_bot.QQ_BOT_CREATOR_ID,
            scope_id="group_910863509",
            nickname="主人",
            is_owner=True,
            surface="group",
        )
        group_view = self.diary.context(scope_id="group_910863509", include_private=False)
        self.assertIn("体检", group_view)
        self.assertIn(local_day(), group_view)

    def test_manual_entry_query_and_forget(self):
        entry = self.diary.record(
            summary="今天搬进了新家",
            subject_id="self",
            category="family",
            significance=0.9,
            day=local_day(),
            pinned=True,
        )
        self.assertIsNotNone(entry)
        self.assertEqual([entry["entry_id"]],
                         [item["entry_id"] for item in self.diary.day(local_day())])

        self.assertIsNone(self.diary.record(
            summary="今天搬进了新家",
            subject_id="self",
            category="family",
            day=local_day(),
            pinned=True,
        ))
        self.assertTrue(self.diary.forget(entry["entry_id"]))
        self.assertEqual([], self.diary.day(local_day()))

    def test_search_and_anniversary(self):
        self.diary.record(summary="去年今天完成了第一次马拉松",
                          subject_id="self", day="2025-09-13", significance=0.85)
        self.assertEqual(1, len(self.diary.search("马拉松")))
        context = self.diary.context(now=1789296505.0)
        self.assertIn("往年今天", context)

    def test_stats_and_export(self):
        self.diary.record(summary="第一条", subject_id="self", day="2026-09-01")
        self.diary.record(summary="第二条", subject_id="self", day="2026-09-02")
        stats = self.diary.stats()
        self.assertEqual(2, stats["total"])
        self.assertEqual(2, stats["days"])
        self.assertEqual("2026-09-01", stats["first_day"])

        export_path = os.path.join(self.tempdir.name, "export.json")
        report = self.diary.export(export_path)
        self.assertEqual(2, report["entries"])
        self.assertEqual(2, report["days"])
        self.assertTrue(os.path.isfile(export_path))


class DiaryCommandTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.diary = DiaryManager(os.path.join(self.tempdir.name, "diary.db"))
        self.replies = []

    def tearDown(self):
        self.tempdir.cleanup()

    def reply(self, message):
        self.replies.append(message)

    def run_command(self, text, *, is_creator=True):
        handled = qq_bot.handle_diary_command(
            10001, text, reply=self.reply, is_creator=is_creator,
            diary=self.diary, scope_id="private_10001", surface="private",
        )
        return handled

    def test_non_diary_text_is_not_handled(self):
        self.assertFalse(self.run_command("今天天气不错"))

    def test_add_today_and_stats(self):
        self.assertTrue(self.run_command("/日记 添加 今天完成了答辩"))
        self.assertIn("已记进", self.replies[-1])
        self.assertTrue(self.run_command("/日记"))
        self.assertIn("答辩", self.replies[-1])
        self.assertTrue(self.run_command("/日记 统计"))
        self.assertIn("共 1 条", self.replies[-1])

    def test_add_with_explicit_date(self):
        self.run_command("/日记 添加 2026-05-04 搬进新家")
        self.assertTrue(self.run_command("/日记 日期 2026-05-04"))
        self.assertIn("搬进新家", self.replies[-1])

    def test_search_reports_miss(self):
        self.run_command("/日记 搜索 不存在的关键词")
        self.assertIn("没有找到", self.replies[-1])

    def test_group_member_cannot_write(self):
        self.assertTrue(self.run_command("/日记 添加 偷偷写一条", is_creator=False))
        self.assertIn("只有主人", self.replies[-1])
        self.assertEqual(0, self.diary.stats()["total"])

    def test_usage_is_shown_for_unknown_action(self):
        self.run_command("/日记 随便什么")
        self.assertIn("日记用法", self.replies[-1])


class DiaryConnectionReleaseTests(unittest.TestCase):
    """连接释放回归：manager 存活时不依赖 gc，数据库也应立即可移动/删除。

    旧实现用 ``with self._connect() as connection`` 依赖 SQLite 事务上下文，
    而事务上下文只 commit/rollback、不 close；连接句柄要等对象回收才释放。
    这里在 manager 仍存活、也不强制 gc 的前提下操作真实临时数据库。
    """

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, "diary.db")
        self.diary = DiaryManager(self.path, significance_threshold=0.45)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_database_can_be_moved_after_operations_while_manager_alive(self):
        self.assertIsNotNone(self.diary.record(
            summary="连接释放回归：今天搬进新家",
            subject_id="self",
            category="family",
            significance=0.9,
            day=local_day(),
        ))
        self.assertEqual(1, self.diary.stats()["total"])
        self.assertEqual(1, len(self.diary.search("连接释放")))

        moved = os.path.join(self.tempdir.name, "moved.db")
        # 仍有连接未关闭时，Windows 上这里会抛 PermissionError（WinError32）。
        os.replace(self.path, moved)
        self.assertTrue(os.path.isfile(moved))
        self.assertFalse(os.path.exists(self.path))

    def test_database_can_be_deleted_after_operations_while_manager_alive(self):
        self.diary.record(summary="连接释放回归：今天要体检", subject_id="self", day=local_day())
        self.diary.stats()
        os.remove(self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_operations_close_every_connection_without_gc(self):
        real_connect = sqlite3.connect
        created = []
        closed = []

        class RecordingConnection(sqlite3.Connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                created.append(self)

            def close(self):
                if self not in closed:
                    closed.append(self)
                super().close()

        def recording_connect(*args, **kwargs):
            kwargs["factory"] = RecordingConnection
            return real_connect(*args, **kwargs)

        with mock.patch.object(diary.sqlite3, "connect", recording_connect):
            self.diary.record(summary="连接释放回归：显式关闭", subject_id="self", day=local_day())
            self.diary.stats()
            self.diary.search("连接释放")

        self.assertTrue(created, "回归未触发任何数据库连接")
        self.assertEqual(len(created), len(closed), "存在未显式关闭的日记数据库连接")

    def test_exception_path_releases_connection_while_traceback_alive(self):
        def boom(connection):
            raise RuntimeError("模拟写入后失败")

        self.diary._trim = boom
        caught_traceback = None
        try:
            self.diary.record(
                summary="连接释放回归：异常写入回滚",
                subject_id="self",
                day=local_day(),
            )
        except RuntimeError as exc:
            # 故意保留 traceback：旧实现中 record 栈帧里的连接会因此存活，
            # 移动数据库就会在 Windows 上失败。（assertRaises 会清空
            # __traceback__，所以这里手动捕获。）
            caught_traceback = exc.__traceback__

        self.assertIsNotNone(caught_traceback, "异常路径未被触发")
        moved = os.path.join(self.tempdir.name, "moved.db")
        os.replace(self.path, moved)
        self.assertTrue(os.path.isfile(moved))

        reopened = DiaryManager(moved)
        self.assertEqual(0, reopened.stats()["total"], "异常写入未回滚")

    def test_connection_setting_failure_closes_connection(self):
        connection = mock.MagicMock()
        connection.execute.side_effect = RuntimeError("PRAGMA busy_timeout 失败")
        with mock.patch.object(diary.sqlite3, "connect", return_value=connection):
            with self.assertRaises(RuntimeError):
                self.diary._initialize()
        connection.close.assert_called_once()

    def test_initialization_failure_closes_connection(self):
        connection = mock.MagicMock()
        connection.execute.side_effect = [None, RuntimeError("PRAGMA journal_mode 失败")]
        with mock.patch.object(diary.sqlite3, "connect", return_value=connection):
            with self.assertRaises(RuntimeError):
                self.diary._initialize()
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
