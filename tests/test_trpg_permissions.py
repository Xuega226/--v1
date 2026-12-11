"""tools/trpg_tools.py 群号校验与团务路径边界测试（自包含、临时目录、无网络）。

覆盖：
- 群号必须是纯数字；父目录、绝对路径、UNC、路径拼接一律拒绝
- trpg 根目录或群目录是 symlink/junction 逃逸时拒绝
- 所有 TRPG 入口都在读写/建目录前拒绝，且不产生文件系统副作用
- 合法群号的读写正常；只读操作不建目录；属性检定不修改状态
- is_trpg_active 对非法群号不读取任何文件
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from unittest.mock import patch

from tools.trpg_tools import (
    AttributeCheckTool,
    CombatInitiativeTool,
    CreateCharacterTool,
    DeleteCharacterTool,
    GameSessionTool,
    ListCharactersTool,
    NextTurnTool,
    RandomTRPGTableTool,
    TRPG_PERMISSION_DENIED,
    UpdateCharacterTool,
    ViewCharacterTool,
    group_file_path,
    is_plain_group_id,
    is_trpg_active,
    resolve_group_dir,
    resolve_group_file,
)


def _make_temp_dir() -> str:
    """在 TEMP 下创建默认权限的唯一目录（沙箱可能拒绝 0o700）。"""
    root = os.path.join(tempfile.gettempdir(), "trpg_permissions_" + uuid.uuid4().hex)
    os.makedirs(root)
    return root


def _remove_link(path: str) -> None:
    try:
        if os.path.islink(path):
            os.unlink(path)
        else:
            os.rmdir(path)
    except OSError:
        pass


def _create_dir_link(link: str, target: str):
    """尝试创建目录链接，返回 'symlink' / 'junction' / None。"""
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except (OSError, NotImplementedError, AttributeError):
        pass
    if os.name != "nt":
        return None
    try:
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", link, target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    if completed.returncode == 0 and os.path.exists(link):
        return "junction"
    return None


@contextmanager
def _simulated_file_links(redirects: dict):
    """把 ``redirects`` 中的链接路径在解析层伪装成指向目标的文件链接。

    本机没有创建文件符号链接的权限（WinError 1314），测试改用硬链接让链接
    路径真实共享同一份数据，再在 ``os.path.realpath`` 层把链接重定向到目标
    文件，忠实模拟“文件链接指向另一群”的真实解析结果。
    """
    real_realpath = os.path.realpath
    normalized = {
        os.path.normcase(os.path.abspath(str(link))): os.path.abspath(str(target))
        for link, target in redirects.items()
    }

    def fake_realpath(path, *args, **kwargs):
        try:
            key = os.path.normcase(os.path.abspath(str(path)))
        except (OSError, ValueError, TypeError):
            return real_realpath(path, *args, **kwargs)
        target = normalized.get(key)
        if target is not None:
            return real_realpath(target)
        return real_realpath(path, *args, **kwargs)

    with patch.object(os.path, "realpath", side_effect=fake_realpath):
        yield


ILLEGAL_GROUP_IDS = [
    "../evil",
    "..\\evil",
    "123/../../evil",
    "123\\..\\..\\evil",
    "C:\\Windows",
    "\\\\server\\share",
    "abc",
    "",
    "  ",
    "12 3",
    "１２３",  # 全角数字不是 ASCII 纯数字
    None,
    True,
]


class GroupIdValidationTests(unittest.TestCase):
    def test_plain_group_id_accepts_only_ascii_digits(self):
        for value in ("1", "123456", 987, " 456 "):
            with self.subTest(value=value):
                self.assertTrue(is_plain_group_id(value))
        for value in ILLEGAL_GROUP_IDS:
            with self.subTest(value=value):
                self.assertFalse(is_plain_group_id(value))

    def test_resolve_group_dir_rejects_illegal_ids(self):
        root = _make_temp_dir()
        try:
            for value in ILLEGAL_GROUP_IDS:
                with self.subTest(value=value):
                    self.assertEqual(resolve_group_dir(root, value), "")
            self.assertFalse(os.path.exists(os.path.join(root, "trpg")))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_resolve_group_dir_returns_path_without_creating_it(self):
        root = _make_temp_dir()
        try:
            resolved = resolve_group_dir(root, "123")
            self.assertTrue(resolved)
            self.assertTrue(resolved.endswith(os.path.join("trpg", "123")))
            self.assertFalse(os.path.exists(os.path.join(root, "trpg")))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TrpgPathBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.outside = os.path.join(self.tmp_root, "outside")
        os.makedirs(self.ws)
        os.makedirs(self.outside)
        with open(os.path.join(self.outside, "secret.json"), "w", encoding="utf-8") as handle:
            handle.write("{}")
        self._links = []

    def tearDown(self):
        for link in self._links:
            _remove_link(link)
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _make_link(self, link: str, target: str):
        kind = _create_dir_link(link, target)
        if kind:
            self._links.append(link)
        return kind

    def all_entry_points(self):
        return [
            (CreateCharacterTool(self.ws), {"group_id": "999", "name": "x"}),
            (ViewCharacterTool(self.ws), {"group_id": "999", "name": "x"}),
            (ListCharactersTool(self.ws), {"group_id": "999"}),
            (AttributeCheckTool(self.ws), {"group_id": "999", "character": "x", "attribute": "STR"}),
            (UpdateCharacterTool(self.ws), {"group_id": "999", "character": "x", "hp_delta": -1}),
            (DeleteCharacterTool(self.ws), {"group_id": "999", "name": "x"}),
            (CombatInitiativeTool(self.ws), {"group_id": "999", "characters": "x"}),
            (NextTurnTool(self.ws), {"group_id": "999"}),
            (GameSessionTool(self.ws), {"group_id": "999", "action": "start"}),
            (GameSessionTool(self.ws), {"group_id": "999", "action": "status"}),
        ]

    def test_every_entry_point_rejects_illegal_group_id_without_side_effects(self):
        for tool, args in self.all_entry_points():
            for group_id in ("../evil", "..\\evil", "C:\\evil", "123/../evil", "abc"):
                with self.subTest(tool=tool.name, group_id=group_id):
                    call_args = dict(args)
                    call_args["group_id"] = group_id
                    result = tool.execute(**call_args)
                    self.assertEqual(result, TRPG_PERMISSION_DENIED)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp_root, "evil")))

    def test_valid_group_writes_only_inside_authorized_dir(self):
        created = CreateCharacterTool(self.ws).execute(group_id="123", name="阿猫")
        self.assertIn("创建成功", created)
        char_path = os.path.join(self.ws, "trpg", "123", "characters", "阿猫.json")
        self.assertTrue(os.path.isfile(char_path))

        started = GameSessionTool(self.ws).execute(group_id="123", action="start")
        self.assertIn("跑团开始", started)
        session_path = os.path.join(self.ws, "trpg", "123", "game_session.json")
        self.assertTrue(os.path.isfile(session_path))
        self.assertFalse(os.path.exists(os.path.join(self.outside, "123")))

    def test_read_only_operations_do_not_create_directories(self):
        listed = ListCharactersTool(self.ws).execute(group_id="555")
        self.assertIn("还没有角色", listed)
        status = GameSessionTool(self.ws).execute(group_id="555", action="status")
        self.assertIn("跑团", status)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))

    def test_attribute_check_does_not_modify_state(self):
        CreateCharacterTool(self.ws).execute(group_id="123", name="阿猫")
        char_path = os.path.join(self.ws, "trpg", "123", "characters", "阿猫.json")
        with open(char_path, encoding="utf-8") as handle:
            before = handle.read()

        result = AttributeCheckTool(self.ws).execute(
            group_id="123", character="阿猫", attribute="STR"
        )
        self.assertIn("检定", result)

        with open(char_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)
        self.assertFalse(
            os.path.exists(os.path.join(self.ws, "trpg", "123", "game_session.json"))
        )

    def test_random_table_needs_no_group_and_stays_available(self):
        result = RandomTRPGTableTool().execute(type="encounter")
        self.assertIn("随机遭遇", result)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))

    def test_trpg_root_link_escape_is_rejected(self):
        link = os.path.join(self.ws, "trpg")
        if self._make_link(link, self.outside) is None:
            self.skipTest("当前环境无法创建 Windows symlink/junction")
        self.assertEqual(resolve_group_dir(self.ws, "123"), "")
        result = CreateCharacterTool(self.ws).execute(group_id="123", name="逃逸")
        self.assertEqual(result, TRPG_PERMISSION_DENIED)
        self.assertFalse(os.path.exists(os.path.join(self.outside, "123")))

    def test_group_dir_link_escape_is_rejected(self):
        trpg_root = os.path.join(self.ws, "trpg")
        os.makedirs(trpg_root)
        link = os.path.join(trpg_root, "12345")
        if self._make_link(link, self.outside) is None:
            self.skipTest("当前环境无法创建 Windows symlink/junction")
        self.assertEqual(resolve_group_dir(self.ws, "12345"), "")
        result = CreateCharacterTool(self.ws).execute(group_id="12345", name="逃逸")
        self.assertEqual(result, TRPG_PERMISSION_DENIED)
        self.assertFalse(os.path.exists(os.path.join(self.outside, "逃逸.json")))
        self.assertFalse(os.path.exists(os.path.join(self.outside, "characters")))

    def test_characters_dir_link_escape_is_rejected(self):
        group_dir = os.path.join(self.ws, "trpg", "321")
        os.makedirs(group_dir)
        link = os.path.join(group_dir, "characters")
        if self._make_link(link, self.outside) is None:
            self.skipTest("当前环境无法创建 Windows symlink/junction")
        result = CreateCharacterTool(self.ws).execute(group_id="321", name="逃逸")
        self.assertEqual(result, TRPG_PERMISSION_DENIED)
        self.assertFalse(os.path.exists(os.path.join(self.outside, "逃逸.json")))

    def test_is_trpg_active_ignores_illegal_group_ids(self):
        for group_id in ("../evil", "C:\\evil", "abc", None):
            with self.subTest(group_id=group_id):
                self.assertFalse(is_trpg_active(self.ws, group_id))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))

    def test_is_trpg_active_reads_only_authorized_group(self):
        started = GameSessionTool(self.ws).execute(group_id="123", action="start")
        self.assertIn("跑团开始", started)
        self.assertTrue(is_trpg_active(self.ws, "123"))
        self.assertTrue(is_trpg_active(self.ws, 123))
        self.assertFalse(is_trpg_active(self.ws, "456"))

    def test_path_like_character_name_cannot_escape(self):
        CreateCharacterTool(self.ws).execute(group_id="123", name="阿猫")
        result = ViewCharacterTool(self.ws).execute(
            group_id="123", name="../../outside/secret"
        )
        # 名字里的分隔符被替换，只在群目录内查找，不会读到外部文件。
        self.assertIn("找不到角色", result)
        self.assertFalse(os.path.exists(os.path.join(self.outside, "secret.json.json")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp_root, "outside", "secret")))


class CrossGroupLinkTests(unittest.TestCase):
    """群目录链接到同一团务根内另一群时必须拒绝（Codex 补充验收场景）。"""

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.trpg_root = os.path.join(self.ws, "trpg")
        self.group456 = os.path.join(self.trpg_root, "456")
        self.char_dir456 = os.path.join(self.group456, "characters")
        os.makedirs(self.char_dir456)

        # 群 456 的真实角色与团务标记，用于确认链接没有被当作群 123 读取或改写。
        self.marker_char = os.path.join(self.char_dir456, "阿456.json")
        with open(self.marker_char, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "name": "阿456", "player": "群456的玩家", "system": "coc7",
                    "attributes": {"STR": 60}, "derived": {"HP": 10, "max_hp": 10},
                    "skills": {}, "inventory": [], "notes": "群456标记",
                },
                handle, ensure_ascii=False,
            )
        self.marker_session = os.path.join(self.group456, "game_session.json")
        with open(self.marker_session, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "group_id": "456", "active": True, "phase": "exploration",
                    "scene": "群456的密室", "round_number": 3,
                    "turn_order": [], "npcs": [],
                },
                handle, ensure_ascii=False,
            )

        self._links = []
        self.link = os.path.join(self.trpg_root, "123")
        self.link_kind = _create_dir_link(self.link, self.group456)
        if self.link_kind:
            self._links.append(self.link)

    def tearDown(self):
        for link in self._links:
            _remove_link(link)
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _require_link(self):
        if not self.link_kind:
            self.skipTest("当前环境无法创建 Windows symlink/junction")

    def _markers(self) -> dict:
        snapshot = {}
        for path in (self.marker_char, self.marker_session):
            with open(path, "rb") as handle:
                snapshot[path] = handle.read()
        return snapshot

    def test_resolve_group_dir_rejects_link_to_sibling_group(self):
        self._require_link()
        self.assertEqual(resolve_group_dir(self.ws, "123"), "")
        # 被链接到的群 456 本身仍可正常使用，说明拒绝只针对伪造的群 123。
        self.assertTrue(resolve_group_dir(self.ws, "456"))
        self.assertIn("阿456", ListCharactersTool(self.ws).execute(group_id="456"))
        self.assertIn(
            "群456的密室",
            GameSessionTool(self.ws).execute(group_id="456", action="status"),
        )

    def test_is_trpg_active_rejects_link_to_sibling_group(self):
        self._require_link()
        self.assertFalse(is_trpg_active(self.ws, "123"))
        self.assertTrue(is_trpg_active(self.ws, "456"))

    def test_every_entry_point_rejects_link_to_sibling_group_without_side_effects(self):
        self._require_link()
        before_markers = self._markers()
        before_listing = sorted(os.listdir(self.group456))

        cases = [
            (CreateCharacterTool(self.ws), {"group_id": "123", "name": "越群"}),
            (ViewCharacterTool(self.ws), {"group_id": "123", "name": "阿456"}),
            (ListCharactersTool(self.ws), {"group_id": "123"}),
            (AttributeCheckTool(self.ws), {
                "group_id": "123", "character": "阿456", "attribute": "STR",
            }),
            (UpdateCharacterTool(self.ws), {
                "group_id": "123", "character": "阿456", "hp_delta": -5,
            }),
            (DeleteCharacterTool(self.ws), {"group_id": "123", "name": "阿456"}),
            (CombatInitiativeTool(self.ws), {"group_id": "123", "characters": "阿456"}),
            (NextTurnTool(self.ws), {"group_id": "123"}),
            (GameSessionTool(self.ws), {"group_id": "123", "action": "start"}),
            (GameSessionTool(self.ws), {"group_id": "123", "action": "status"}),
            (GameSessionTool(self.ws), {
                "group_id": "123", "action": "set_scene", "scene": "越群",
            }),
            (GameSessionTool(self.ws), {"group_id": "123", "action": "pause"}),
            (GameSessionTool(self.ws), {"group_id": "123", "action": "end"}),
        ]
        for tool, args in cases:
            with self.subTest(tool=tool.name, action=args.get("action", "")):
                self.assertEqual(tool.execute(**args), TRPG_PERMISSION_DENIED)

        # 拒绝发生在任何读写之前：群 456 的文件、目录列表都没有变化。
        self.assertEqual(self._markers(), before_markers)
        self.assertEqual(sorted(os.listdir(self.group456)), before_listing)

    def test_characters_dir_link_to_sibling_group_is_rejected(self):
        # 另一个更隐蔽的形态：群目录正常，characters 链接到同一根内的另一群。
        os.makedirs(os.path.join(self.trpg_root, "321"))
        link = os.path.join(self.trpg_root, "321", "characters")
        if _create_dir_link(link, self.char_dir456) is None:
            self.skipTest("当前环境无法创建 Windows symlink/junction")
        self._links.append(link)
        before_markers = self._markers()
        before_listing = sorted(os.listdir(self.group456))

        for tool, args in (
            (ListCharactersTool(self.ws), {"group_id": "321"}),
            (ViewCharacterTool(self.ws), {"group_id": "321", "name": "阿456"}),
            (AttributeCheckTool(self.ws), {
                "group_id": "321", "character": "阿456", "attribute": "STR",
            }),
            (UpdateCharacterTool(self.ws), {
                "group_id": "321", "character": "阿456", "hp_delta": -5,
            }),
            (DeleteCharacterTool(self.ws), {"group_id": "321", "name": "阿456"}),
            (CreateCharacterTool(self.ws), {"group_id": "321", "name": "越群"}),
        ):
            with self.subTest(tool=tool.name):
                self.assertEqual(tool.execute(**args), TRPG_PERMISSION_DENIED)

        self.assertEqual(self._markers(), before_markers)
        self.assertEqual(sorted(os.listdir(self.group456)), before_listing)


class CrossGroupFileLinkTests(unittest.TestCase):
    """单个文件链接指向同根下另一群时必须拒绝（Codex 返工要求）。

    群目录和 characters 目录都正常，只有某个 ``.json`` 文件是指向另一群的
    文件链接：角色列表不得读取它，团务读写也不得落到另一群；同群合法文件
    仍应正常可用。
    """

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.trpg_root = os.path.join(self.ws, "trpg")
        self.group123 = os.path.join(self.trpg_root, "123")
        self.char_dir123 = os.path.join(self.group123, "characters")
        self.group456 = os.path.join(self.trpg_root, "456")
        self.char_dir456 = os.path.join(self.group456, "characters")
        os.makedirs(self.char_dir123)
        os.makedirs(self.char_dir456)

        # 群 456 的真实角色与团务状态，用标记内容确认没有被跨群读取或改写。
        self.marker_char = os.path.join(self.char_dir456, "阿456.json")
        self._write_json(self.marker_char, {
            "name": "阿456", "player": "群456的玩家", "system": "coc7",
            "attributes": {"STR": 60}, "derived": {"HP": 10, "max_hp": 10},
            "skills": {}, "inventory": [], "notes": "群456标记",
        })
        self.marker_session = os.path.join(self.group456, "game_session.json")
        self._write_json(self.marker_session, {
            "group_id": "456", "active": True, "phase": "exploration",
            "scene": "群456的密室", "round_number": 3, "turn_order": [], "npcs": [],
        })

        # 群 123 自己的合法角色，用于确认校验不会误伤正常文件。
        self.real_char = os.path.join(self.char_dir123, "阿123.json")
        self._write_json(self.real_char, {
            "name": "阿123", "player": "群123的玩家", "system": "coc7",
            "attributes": {"STR": 50}, "derived": {"HP": 10, "max_hp": 10},
            "skills": {}, "inventory": [], "notes": "",
        })

        # 指向群 456 的“文件链接”：硬链接承载真实数据，realpath 模拟链接解析。
        self.char_link = os.path.join(self.char_dir123, "evil.json")
        self.session_link = os.path.join(self.group123, "game_session.json")
        self._redirects = {}
        if self._hard_link(self.marker_char, self.char_link):
            self._redirects[self.char_link] = self.marker_char
        if self._hard_link(self.marker_session, self.session_link):
            self._redirects[self.session_link] = self.marker_session

    def tearDown(self):
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    @staticmethod
    def _write_json(path, payload):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

    @staticmethod
    def _hard_link(source, dest):
        try:
            os.link(source, dest)
            return True
        except OSError:
            return False

    def _require_links(self):
        if self.char_link not in self._redirects or self.session_link not in self._redirects:
            self.skipTest("当前环境无法创建文件级链接模拟所需的硬链接")

    def _markers(self):
        snapshot = {}
        for path in (self.marker_char, self.marker_session):
            with open(path, "rb") as handle:
                snapshot[path] = handle.read()
        return snapshot

    def test_character_file_link_is_not_listed_or_read(self):
        self._require_links()
        before = self._markers()
        with _simulated_file_links(self._redirects):
            # 链接路径真实暴露群 456 的角色数据，说明拒绝确实来自权限校验。
            with open(self.char_link, encoding="utf-8") as handle:
                self.assertIn("阿456", handle.read())
            self.assertEqual(group_file_path(self.char_dir123, "evil.json"), "")
            listing = ListCharactersTool(self.ws).execute(group_id="123")
            self.assertIn("阿123", listing)
            self.assertNotIn("阿456", listing)
            for result in (
                ViewCharacterTool(self.ws).execute(group_id="123", name="evil"),
                AttributeCheckTool(self.ws).execute(
                    group_id="123", character="evil", attribute="STR"
                ),
                UpdateCharacterTool(self.ws).execute(
                    group_id="123", character="evil", hp_delta=-5
                ),
                DeleteCharacterTool(self.ws).execute(group_id="123", name="evil"),
            ):
                self.assertIn("找不到角色", result)
            # 群 456 自己的角色仍可正常读取，说明拒绝只针对伪造的跨群链接。
            self.assertIn("阿456", ListCharactersTool(self.ws).execute(group_id="456"))
        self.assertEqual(self._markers(), before)

    def test_game_session_file_link_is_not_read_or_written(self):
        self._require_links()
        before = self._markers()
        with _simulated_file_links(self._redirects):
            # 链接路径真实暴露群 456 的团务状态，说明拒绝确实来自权限校验。
            with open(self.session_link, encoding="utf-8") as handle:
                self.assertIn("群456的密室", handle.read())
            self.assertEqual(resolve_group_file(self.ws, "123", "game_session.json"), "")
            self.assertFalse(is_trpg_active(self.ws, "123"))
            status = GameSessionTool(self.ws).execute(group_id="123", action="status")
            self.assertNotIn("群456的密室", status)
            # 尝试修改团务：群 456 的状态文件不得被写入。
            GameSessionTool(self.ws).execute(
                group_id="123", action="set_scene", scene="越群场景"
            )
            other_status = GameSessionTool(self.ws).execute(group_id="456", action="status")
            self.assertIn("群456的密室", other_status)
            self.assertNotIn("越群场景", other_status)
        self.assertEqual(self._markers(), before)

    def test_legitimate_files_are_unaffected_by_file_link_guard(self):
        self._require_links()
        with _simulated_file_links(self._redirects):
            self.assertIn(
                "创建成功",
                CreateCharacterTool(self.ws).execute(group_id="123", name="阿新"),
            )
            self.assertIn(
                "跑团开始",
                GameSessionTool(self.ws).execute(group_id="789", action="start"),
            )
            self.assertIn(
                "团务状态",
                GameSessionTool(self.ws).execute(group_id="789", action="status"),
            )
        self.assertTrue(os.path.isfile(os.path.join(self.char_dir123, "阿新.json")))
        self.assertTrue(
            os.path.isfile(os.path.join(self.trpg_root, "789", "game_session.json"))
        )


if __name__ == "__main__":
    unittest.main()
