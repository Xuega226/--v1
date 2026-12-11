"""safe_mode 工具执行边界的权限测试（自包含、全 mock、临时目录）。

覆盖：
- 主人允许 / 普通群友拒绝 / 缺失上下文拒绝
- 伪造身份（昵称、gm_name、工具参数）不授予权限
- QQ 群聊跨群拒绝；主人 QQ 私聊只能指定合法纯数字群号
- 微信没有 QQ 群授权；非法群路径在任何副作用前拒绝
- 无副作用工具不受影响；状态查询与属性检定不回归
- 权限上下文在成功/异常后释放，下一轮与并发调用不串用户
- 通用文件工具 read_file/list_files/write_file 不得绕过 trpg 群隔离
- 工具绑定的工作区根别名（junction）下本群读写不误伤，别群仍拒绝
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import uuid
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent import Agent, ToolPermissionContext
from tools import ListFilesTool, ReadFileTool, WriteFileTool

import qq_bot


def _make_temp_dir() -> str:
    root = os.path.join(tempfile.gettempdir(), "tool_permissions_" + uuid.uuid4().hex)
    os.makedirs(root)
    return root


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


def _remove_dir_link(path: str) -> None:
    try:
        if os.path.islink(path):
            os.unlink(path)
        else:
            os.rmdir(path)
    except OSError:
        pass


@contextmanager
def _simulated_file_links(redirects: dict):
    """把 ``redirects`` 中的链接路径在解析层伪装成指向目标的文件链接。

    本机没有创建文件符号链接的权限（WinError 1314），测试改用硬链接让链接
    路径真实共享同一份数据，再在 ``os.path.realpath`` 层把链接重定向到目标
    文件，忠实模拟“game_session.json 是指向另一群的文件链接”。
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


@contextmanager
def _simulated_dir_links(redirects: dict):
    """把目录链接及其子路径在解析层伪装成指向目标的目录链接。

    用于本机无法创建真实 symlink/junction 时，仍忠实模拟“群 123 目录指向
    群 456 目录”或“公共目录别名指向 trpg 根”的解析落点。
    """
    real_realpath = os.path.realpath
    normalized = {}
    for link, target in redirects.items():
        link_abs = os.path.abspath(str(link))
        normalized[os.path.normcase(link_abs)] = (link_abs, os.path.abspath(str(target)))

    def fake_realpath(path, *args, **kwargs):
        try:
            path_abs = os.path.abspath(str(path))
        except (OSError, ValueError, TypeError):
            return real_realpath(path, *args, **kwargs)
        key = os.path.normcase(path_abs)
        for link_key, (link_abs, target) in normalized.items():
            if key == link_key:
                return real_realpath(target)
            if key.startswith(link_key + os.sep):
                remainder = path_abs[len(link_abs) + 1:]
                return real_realpath(os.path.join(target, remainder))
        return real_realpath(path, *args, **kwargs)

    with patch.object(os.path, "realpath", side_effect=fake_realpath):
        yield


def _create_file_link(link: str, target: str):
    """尝试创建文件符号链接，返回 'symlink' 或 None。"""
    try:
        os.symlink(target, link)
        return "symlink"
    except (OSError, NotImplementedError, AttributeError):
        return None


def _chunk(*, content=None, tool_calls=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tool_call(name, arguments, call_id="call-1"):
    function = SimpleNamespace(name=name, arguments=json.dumps(arguments, ensure_ascii=False))
    return SimpleNamespace(index=0, type="function", id=call_id, function=function)


def _chat_returning_tool(name, arguments):
    """每次调用时：本轮第一次返回工具调用，之后返回普通文本。"""
    calls = {"count": 0}

    def fake_chat_completion(messages, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return iter([_chunk(tool_calls=[_tool_call(name, arguments)])])
        return iter([_chunk(content="本轮结束喵")])

    return fake_chat_completion


def _tool_outputs(events):
    return [event["output"] for event in events if event.get("type") == "tool_result"]


DENIED = "权限不足"
MISSING = "缺少可信身份"


class ToolPermissionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        os.makedirs(self.ws)
        self.agent = Agent(safe_mode=True, workspace_dir=self.ws)
        self.owner_group = ToolPermissionContext.qq_group(
            user_id="10001", group_id=123, is_owner=True
        )
        self.member_group = ToolPermissionContext.qq_group(
            user_id="20002", group_id=123, is_owner=False
        )
        self.owner_private = ToolPermissionContext.qq_private(user_id="10001", is_owner=True)
        self.member_private = ToolPermissionContext.qq_private(user_id="20002", is_owner=False)
        self.wechat_owner = ToolPermissionContext.wechat_private(user_id="wx-owner", is_owner=True)
        self.wechat_member = ToolPermissionContext.wechat_private(user_id="wx-user", is_owner=False)

    def tearDown(self):
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def run_tool(self, name, args, context=None):
        return self.agent._execute_tool(name, args, context)

    def char_file(self, group_id, name):
        return os.path.join(self.ws, "trpg", str(group_id), "characters", f"{name}.json")

    # ── 主人允许 ────────────────────────────────────────────────

    def test_owner_group_can_create_update_and_write_file(self):
        created = self.run_tool(
            "trpg_create_character", {"group_id": "123", "name": "阿猫"}, self.owner_group
        )
        self.assertNotIn(DENIED, created)
        self.assertIn("创建成功", created)
        self.assertTrue(os.path.isfile(self.char_file(123, "阿猫")))

        updated = self.run_tool(
            "trpg_update_character",
            {"group_id": "123", "character": "阿猫", "hp_delta": -3},
            self.owner_group,
        )
        self.assertNotIn(DENIED, updated)
        self.assertIn("更新完成", updated)

        target = os.path.join(self.ws, "owner_note.txt")
        written = self.run_tool("write_file", {"path": target, "content": "hi"}, self.owner_group)
        self.assertNotIn(DENIED, written)
        self.assertTrue(os.path.isfile(target))

    def test_owner_private_can_start_game_for_explicit_group(self):
        result = self.run_tool(
            "trpg_game_session",
            {"group_id": "456", "action": "start", "gm_name": "主人"},
            self.owner_private,
        )
        self.assertNotIn(DENIED, result)
        self.assertIn("跑团开始", result)
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "trpg", "456", "game_session.json")))

    def test_optional_owner_only_image_generation(self):
        """IMAGE_GEN_OWNER_ONLY gates the GPU-heavy draw tool without touching others."""
        import agent as agent_module
        from agent import check_tool_permission

        args = {"prompt": "一只猫"}
        with patch.object(agent_module, "IMAGE_GEN_OWNER_ONLY", True):
            self.assertEqual(
                "", check_tool_permission("generate_image", args, self.owner_group, safe_mode=True)
            )
            self.assertEqual(
                "", check_tool_permission("generate_image", args, self.owner_private, safe_mode=True)
            )
            self.assertIn(
                DENIED,
                check_tool_permission("generate_image", args, self.member_group, safe_mode=True),
            )
            self.assertIn(
                MISSING,
                check_tool_permission("generate_image", args, None, safe_mode=True),
            )
        with patch.object(agent_module, "IMAGE_GEN_OWNER_ONLY", False):
            self.assertEqual(
                "", check_tool_permission("generate_image", args, self.member_group, safe_mode=True)
            )

    # ── 普通群友拒绝 ────────────────────────────────────────────

    def test_member_group_cannot_mutate_anything(self):
        # 先由主人准备一张角色卡和团务文件，确保拒绝不是因为“找不到角色”。
        self.run_tool(
            "trpg_create_character", {"group_id": "123", "name": "阿猫"}, self.owner_group
        )
        self.run_tool(
            "trpg_game_session", {"group_id": "123", "action": "start"}, self.owner_group
        )
        before = {
            path: os.path.getmtime(os.path.join(root, path))
            for root, _dirs, files in os.walk(os.path.join(self.ws, "trpg"))
            for path in files
        }

        cases = [
            ("trpg_create_character", {"group_id": "123", "name": "坏角色"}),
            ("trpg_update_character", {"group_id": "123", "character": "阿猫", "hp_delta": -1}),
            ("trpg_delete_character", {"group_id": "123", "name": "阿猫"}),
            ("trpg_initiative", {"group_id": "123", "characters": "阿猫"}),
            ("trpg_next_turn", {"group_id": "123"}),
            ("trpg_game_session", {"group_id": "123", "action": "start"}),
            ("trpg_game_session", {"group_id": "123", "action": "set_scene", "scene": "地牢"}),
            ("trpg_game_session", {"group_id": "123", "action": "add_npc", "npc_name": "哥布林"}),
            ("trpg_game_session", {"group_id": "123", "action": "update_npc", "npc_name": "哥布林"}),
            ("trpg_game_session", {"group_id": "123", "action": "end_combat"}),
            ("trpg_game_session", {"group_id": "123", "action": "pause"}),
            ("trpg_game_session", {"group_id": "123", "action": "resume"}),
            ("trpg_game_session", {"group_id": "123", "action": "end"}),
        ]
        for name, args in cases:
            with self.subTest(tool=name, action=args.get("action", "")):
                result = self.run_tool(name, args, self.member_group)
                self.assertIn(DENIED, result)

        self.assertFalse(os.path.exists(self.char_file(123, "坏角色")))
        after = {
            path: os.path.getmtime(os.path.join(root, path))
            for root, _dirs, files in os.walk(os.path.join(self.ws, "trpg"))
            for path in files
        }
        self.assertEqual(before, after)

    def test_member_group_cannot_write_file(self):
        target = os.path.join(self.ws, "member_evil.txt")
        result = self.run_tool("write_file", {"path": target, "content": "x"}, self.member_group)
        self.assertIn(DENIED, result)
        self.assertFalse(os.path.exists(target))

    # ── 缺失上下文 ──────────────────────────────────────────────

    def test_missing_context_denies_writes_and_trpg_mutations(self):
        created = self.agent._execute_tool(
            "trpg_create_character", {"group_id": "123", "name": "无上下文"}
        )
        self.assertIn(MISSING, created)
        self.assertFalse(os.path.exists(self.char_file(123, "无上下文")))

        write = self.agent._execute_tool(
            "write_file", {"path": os.path.join(self.ws, "no_ctx.txt"), "content": "x"}
        )
        self.assertIn(MISSING, write)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "no_ctx.txt")))

        read = self.agent._execute_tool("trpg_list_characters", {"group_id": "123"})
        self.assertIn(MISSING, read)

    def test_missing_context_keeps_side_effect_free_tools(self):
        dice = self.agent._execute_tool("roll_dice", {"sides": 6}, None)
        self.assertNotIn(DENIED, dice)
        self.assertNotIn(MISSING, dice)

        table = self.agent._execute_tool("trpg_random_table", {"type": "encounter"}, None)
        self.assertNotIn(DENIED, table)
        self.assertNotIn(MISSING, table)

        listing = self.agent._execute_tool("list_files", {"path": self.ws}, None)
        self.assertNotIn(DENIED, listing)

    def test_non_safe_mode_cli_keeps_working_without_context(self):
        # 非 safe_mode 的 CLI 工具使用进程工作目录，这里只做只读调用，
        # 不写入仓库；写文件仍验证在临时目录内可用。
        cli_agent = Agent(safe_mode=False, workspace_dir=self.ws)
        listed = cli_agent._execute_tool("trpg_list_characters", {"group_id": "789"})
        self.assertNotIn(DENIED, listed)
        self.assertNotIn(MISSING, listed)

        target = os.path.join(self.ws, "cli_note.txt")
        written = cli_agent._execute_tool("write_file", {"path": target, "content": "hi"})
        self.assertNotIn(DENIED, written)
        self.assertTrue(os.path.isfile(target))

    # ── 伪造身份与跨群 ──────────────────────────────────────────

    def test_forged_identity_arguments_do_not_grant_permissions(self):
        # 群友把 gm_name 伪装成主人、把参数写成主人专属内容都不算授权。
        result = self.run_tool(
            "trpg_game_session",
            {"group_id": "123", "action": "start", "gm_name": "主人"},
            self.member_group,
        )
        self.assertIn(DENIED, result)
        self.assertFalse(os.path.isfile(os.path.join(self.ws, "trpg", "123", "game_session.json")))

        forged = ToolPermissionContext.qq_group(user_id="20002", group_id=123, is_owner=False)
        self.assertFalse(forged.is_owner)

    def test_cross_group_is_rejected_in_group_surface(self):
        # 主人自己也只能操作当前群，不能借工具参数跳去别的群。
        for context in (self.owner_group, self.member_group):
            with self.subTest(owner=context.is_owner):
                read = self.run_tool("trpg_list_characters", {"group_id": "999"}, context)
                self.assertIn(DENIED, read)
                write = self.run_tool(
                    "trpg_create_character", {"group_id": "999", "name": "跨群"}, context
                )
                self.assertIn(DENIED, write)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg", "999")))

    def test_member_private_cannot_touch_qq_trpg(self):
        result = self.run_tool(
            "trpg_game_session", {"group_id": "123", "action": "status"}, self.member_private
        )
        self.assertIn(DENIED, result)

    def test_wechat_has_no_qq_group_authorization(self):
        read = self.run_tool("trpg_list_characters", {"group_id": "123"}, self.wechat_owner)
        self.assertIn(DENIED, read)
        status = self.run_tool(
            "trpg_game_session", {"group_id": "123", "action": "status"}, self.wechat_member
        )
        self.assertIn(DENIED, status)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))

        # 微信主人仍可写文件，微信普通用户不行。
        allowed = self.run_tool(
            "write_file",
            {"path": os.path.join(self.ws, "wx_owner.txt"), "content": "hi"},
            self.wechat_owner,
        )
        self.assertNotIn(DENIED, allowed)
        denied = self.run_tool(
            "write_file",
            {"path": os.path.join(self.ws, "wx_member.txt"), "content": "hi"},
            self.wechat_member,
        )
        self.assertIn(DENIED, denied)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "wx_member.txt")))

    # ── 非法群路径无副作用 ──────────────────────────────────────

    def test_illegal_group_id_is_rejected_without_side_effects(self):
        illegal_ids = ["../evil", "..\\evil", "C:\\evil", "123/../../evil", "abc", "", "-1"]
        for group_id in illegal_ids:
            with self.subTest(group_id=group_id):
                result = self.run_tool(
                    "trpg_create_character",
                    {"group_id": group_id, "name": "坏"},
                    self.owner_group,
                )
                self.assertIn(DENIED, result)
                status = self.run_tool(
                    "trpg_game_session", {"group_id": group_id, "action": "start"},
                    self.owner_group,
                )
                self.assertIn(DENIED, status)
        self.assertFalse(os.path.exists(os.path.join(self.tmp_root, "evil")))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "trpg")))

    # ── 读操作与检定不回归 ──────────────────────────────────────

    def test_member_can_read_own_group_and_make_stateless_check(self):
        self.run_tool(
            "trpg_create_character", {"group_id": "123", "name": "阿猫"}, self.owner_group
        )
        self.run_tool(
            "trpg_game_session", {"group_id": "123", "action": "start"}, self.owner_group
        )

        listed = self.run_tool("trpg_list_characters", {"group_id": "123"}, self.member_group)
        self.assertNotIn(DENIED, listed)
        self.assertIn("阿猫", listed)

        viewed = self.run_tool(
            "trpg_view_character", {"group_id": "123", "name": "阿猫"}, self.member_group
        )
        self.assertNotIn(DENIED, viewed)
        self.assertIn("阿猫", viewed)

        checked = self.run_tool(
            "trpg_attribute_check",
            {"group_id": "123", "character": "阿猫", "attribute": "STR"},
            self.member_group,
        )
        self.assertNotIn(DENIED, checked)
        self.assertIn("检定", checked)

        status = self.run_tool(
            "trpg_game_session", {"group_id": "123", "action": "status"}, self.member_group
        )
        self.assertNotIn(DENIED, status)
        self.assertIn("团务状态", status)

    # ── 上下文释放与隔离 ────────────────────────────────────────

    def test_context_is_released_after_success_and_exception(self):
        self.run_tool(
            "trpg_create_character", {"group_id": "123", "name": "甲"}, self.owner_group
        )
        with patch.object(
            self.agent.tool_map["trpg_create_character"], "execute",
            side_effect=RuntimeError("boom"),
        ):
            failed = self.run_tool(
                "trpg_create_character", {"group_id": "123", "name": "乙"}, self.owner_group
            )
        self.assertIn("boom", failed)

        # 异常之后的调用不再持有任何上一轮权限。
        after = self.run_tool("trpg_create_character", {"group_id": "123", "name": "丙"})
        self.assertIn(MISSING, after)
        self.assertFalse(os.path.exists(self.char_file(123, "丙")))

    def test_next_round_does_not_inherit_previous_context(self):
        args = {"group_id": "123", "name": "轮次"}
        with patch("agent.chat_completion", side_effect=_chat_returning_tool(
            "trpg_create_character", args
        )):
            first = list(self.agent.run("帮阿猫建卡", permission_context=self.owner_group))
        self.assertNotIn(DENIED, _tool_outputs(first)[0])
        self.assertTrue(os.path.isfile(self.char_file(123, "轮次")))

        # 权限上下文不属于聊天历史：既不写入 messages，也不会被持久化。
        dumped = json.dumps(self.agent.messages, ensure_ascii=False)
        self.assertNotIn("is_owner", dumped)
        self.assertNotIn("ToolPermissionContext", dumped)
        self.assertNotIn("permission_context", dumped)
        for message in self.agent.messages:
            self.assertIn(message.get("role"), {"system", "user", "assistant", "tool"})

        second_args = {"group_id": "123", "name": "第二轮"}
        with patch("agent.chat_completion", side_effect=_chat_returning_tool(
            "trpg_create_character", second_args
        )):
            second = list(self.agent.run("再建一个"))
        self.assertIn(MISSING, _tool_outputs(second)[0])

    def test_concurrent_contexts_do_not_cross_users(self):
        # 先建好群目录，避免并发建目录本身干扰“上下文隔离”这一被测目标。
        os.makedirs(os.path.join(self.ws, "trpg", "123", "characters"))
        outcomes = {}
        errors = []
        barrier = threading.Barrier(40)

        def owner_worker(index):
            barrier.wait()
            try:
                outcomes[("owner", index)] = self.run_tool(
                    "trpg_create_character",
                    {"group_id": "123", "name": f"并发{index}"},
                    self.owner_group,
                )
            except Exception as exc:  # pragma: no cover - 记录线程异常
                errors.append(exc)

        def member_worker(index):
            barrier.wait()
            try:
                outcomes[("member", index)] = self.run_tool(
                    "trpg_create_character",
                    {"group_id": "123", "name": f"越权{index}"},
                    self.member_group,
                )
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = []
        for index in range(20):
            threads.append(threading.Thread(target=owner_worker, args=(index,)))
            threads.append(threading.Thread(target=member_worker, args=(index,)))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        for index in range(20):
            self.assertNotIn(DENIED, outcomes[("owner", index)])
            self.assertIn(DENIED, outcomes[("member", index)])
        self.assertFalse(os.path.exists(self.char_file(123, "越权0")))


class QQDirectTrpgCommandTests(unittest.TestCase):
    """QQ 跑团管理直达命令必须核验真实调用者是配置主人。"""

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.group_dir = os.path.join(self.ws, "trpg", "123")
        os.makedirs(self.group_dir)

        self.adapter = Mock(self_id="bot")
        self.adapter.is_at_bot.return_value = True
        self.adapter.is_reply_to_bot.return_value = False
        self.adapter.collect_event_images.return_value = []
        self.sessions = Mock()
        self.sessions.session_lock.return_value = nullcontext()
        self.sessions.get.return_value.run_cli.return_value = ""
        self.risks = Mock(threshold=3)
        self.risks.is_blocked.return_value = False
        self.risks.assess.return_value = []
        self.risks.get.return_value = {"count": 0, "stage": "normal"}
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
        self.visions = Mock()

        self.patchers = [
            patch.object(qq_bot, "QQ_BOT_CREATOR_ID", "owner"),
            patch.object(qq_bot, "QQ_WORKSPACE_DIR", self.ws),
            patch.object(qq_bot, "TRIGGER_PREFIXES", ["未名子"]),
            patch.object(qq_bot, "is_trpg_active", return_value=True),
            patch.object(qq_bot, "resolve_group_dir", return_value=self.group_dir),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def write_session(self, **overrides):
        state = {
            "group_id": "123",
            "active": True,
            "phase": "exploration",
            "scene": "旧仓库",
            "round_number": 2,
            "gm_name": "主人",
        }
        state.update(overrides)
        path = os.path.join(self.group_dir, "game_session.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        return path

    def read_session(self):
        path = os.path.join(self.group_dir, "game_session.json")
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def call(self, user_id, text):
        event = {
            "message_id": "m1",
            "message": [{"type": "text", "data": {"text": text}}],
            "sender": {"nickname": "某人"},
        }
        qq_bot.handle_group_message(
            123, user_id, text, event,
            adapter=self.adapter, sessions=self.sessions, risks=self.risks,
            attention=self.attention, social=self.social, worldbooks=self.world,
            visions=self.visions,
        )

    def sent_texts(self):
        return [call.args[1] for call in self.adapter.send_group_msg.call_args_list]

    def test_non_owner_endgame_pause_resume_are_rejected(self):
        for command in ("/结团", "/pausegame", "/resumegame", "/继续"):
            with self.subTest(command=command):
                self.adapter.send_group_msg.reset_mock()
                self.write_session()
                self.call("20002", command)
                self.assertTrue(
                    any("只有主人" in text for text in self.sent_texts()),
                    self.sent_texts(),
                )
                self.sessions.reset.assert_not_called()
                self.assertTrue(self.read_session()["active"])

    def test_owner_endgame_keeps_existing_behavior(self):
        self.write_session()
        self.call("owner", "/结团")
        state = self.read_session()
        self.assertFalse(state["active"])
        self.assertEqual(state["phase"], "idle")
        self.sessions.reset.assert_called_once_with("group_123")
        self.assertTrue(any("跑团结团" in text for text in self.sent_texts()))

    def test_owner_pause_and_resume_keep_existing_behavior(self):
        self.write_session()
        self.call("owner", "/暂停")
        self.assertEqual(self.read_session()["phase"], "paused")
        self.assertFalse(self.read_session()["active"])

        self.call("owner", "/继续")
        resumed = self.read_session()
        self.assertTrue(resumed["active"])
        self.assertEqual(resumed["phase"], "exploration")


class QQCrossGroupDirectCommandTests(unittest.TestCase):
    """QQ 团务直达命令不得经同一团务根内的群目录链接访问另一群。

    这里刻意不 mock ``is_trpg_active`` / ``resolve_group_dir``，使用真实实现，
    验证群 123 -> 群 456 的目录链接在直达命令路径上同样被拒绝。
    """

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.trpg_root = os.path.join(self.ws, "trpg")
        self.group456 = os.path.join(self.trpg_root, "456")
        os.makedirs(self.group456)
        self.session_path = os.path.join(self.group456, "game_session.json")
        self._write_session()

        self.link = os.path.join(self.trpg_root, "123")
        self.link_kind = _create_dir_link(self.link, self.group456)
        self._links = [self.link] if self.link_kind else []

        self.adapter = Mock(self_id="bot")
        self.adapter.is_at_bot.return_value = True
        self.adapter.is_reply_to_bot.return_value = False
        self.adapter.collect_event_images.return_value = []
        self.sessions = Mock()
        self.sessions.session_lock.return_value = nullcontext()
        self.sessions.get.return_value.run_cli.return_value = ""
        self.risks = Mock(threshold=3)
        self.risks.is_blocked.return_value = False
        self.risks.assess.return_value = []
        self.risks.get.return_value = {"count": 0, "stage": "normal"}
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
        self.visions = Mock()

        self.patchers = [
            patch.object(qq_bot, "QQ_BOT_CREATOR_ID", "owner"),
            patch.object(qq_bot, "QQ_WORKSPACE_DIR", self.ws),
            patch.object(qq_bot, "TRIGGER_PREFIXES", ["未名子"]),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        for link in self._links:
            _remove_dir_link(link)
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _require_link(self):
        if not self.link_kind:
            self.skipTest("当前环境无法创建 Windows symlink/junction")

    def _write_session(self):
        state = {
            "group_id": "456",
            "active": True,
            "phase": "exploration",
            "scene": "群456的密室",
            "round_number": 3,
            "gm_name": "群456的GM",
        }
        with open(self.session_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)

    def _session_bytes(self):
        with open(self.session_path, "rb") as handle:
            return handle.read()

    def call(self, user_id, text):
        event = {
            "message_id": "m1",
            "message": [{"type": "text", "data": {"text": text}}],
            "sender": {"nickname": "某人"},
        }
        qq_bot.handle_group_message(
            123, user_id, text, event,
            adapter=self.adapter, sessions=self.sessions, risks=self.risks,
            attention=self.attention, social=self.social, worldbooks=self.world,
            visions=self.visions,
        )

    def sent_texts(self):
        return [call.args[1] for call in self.adapter.send_group_msg.call_args_list]

    def test_owner_endgame_and_pause_via_cross_group_link_do_not_touch_other_group(self):
        self._require_link()
        before = self._session_bytes()

        self.call("owner", "/结团")
        self.assertEqual(self._session_bytes(), before)
        self.assertTrue(
            any("当前没有进行中的跑团" in text for text in self.sent_texts()),
            self.sent_texts(),
        )
        self.sessions.reset.assert_not_called()

        self.adapter.send_group_msg.reset_mock()
        self.call("owner", "/暂停")
        self.assertEqual(self._session_bytes(), before)
        self.assertTrue(
            any("当前没有进行中的跑团" in text for text in self.sent_texts()),
            self.sent_texts(),
        )
        self.sessions.reset.assert_not_called()


class QQCrossGroupFileLinkTests(unittest.TestCase):
    """QQ 团务直达命令不得跟随指向另一群的文件链接（Codex 返工要求）。

    本机无法创建文件符号链接（WinError 1314），测试用硬链接让链接路径真实
    共享群 456 的状态文件，并在 ``os.path.realpath`` 层重定向，忠实模拟
    “game_session.json 是指向群 456 的文件链接”。
    """

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self.ws = os.path.join(self.tmp_root, "ws")
        self.trpg_root = os.path.join(self.ws, "trpg")
        self.group123 = os.path.join(self.trpg_root, "123")
        self.group456 = os.path.join(self.trpg_root, "456")
        os.makedirs(self.group123)
        os.makedirs(self.group456)
        self.session456 = os.path.join(self.group456, "game_session.json")
        self.session_link = os.path.join(self.group123, "game_session.json")
        # 先写出群 456 的真实状态文件，再建立共享同一份数据的“文件链接”。
        self._write_session(self.session456)
        self.link_ok = self._hard_link(self.session456, self.session_link)
        self.redirects = {self.session_link: self.session456} if self.link_ok else {}

        self.adapter = Mock(self_id="bot")
        self.adapter.is_at_bot.return_value = True
        self.adapter.is_reply_to_bot.return_value = False
        self.adapter.collect_event_images.return_value = []
        self.sessions = Mock()
        self.sessions.session_lock.return_value = nullcontext()
        self.sessions.get.return_value.run_cli.return_value = ""
        self.risks = Mock(threshold=3)
        self.risks.is_blocked.return_value = False
        self.risks.assess.return_value = []
        self.risks.get.return_value = {"count": 0, "stage": "normal"}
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
        self.visions = Mock()

        self.patchers = [
            patch.object(qq_bot, "QQ_BOT_CREATOR_ID", "owner"),
            patch.object(qq_bot, "QQ_WORKSPACE_DIR", self.ws),
            patch.object(qq_bot, "TRIGGER_PREFIXES", ["未名子"]),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    @staticmethod
    def _hard_link(source, dest):
        try:
            os.link(source, dest)
            return True
        except OSError:
            return False

    def _require_link(self):
        if not self.link_ok:
            self.skipTest("当前环境无法创建文件级链接模拟所需的硬链接")

    def _write_session(self, path, **state):
        payload = {
            "group_id": "456", "active": True, "phase": "exploration",
            "scene": "群456的密室", "round_number": 3, "gm_name": "群456的GM",
            "turn_order": [], "npcs": [],
        }
        payload.update(state)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

    def _bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def call(self, user_id, text, group_id=123):
        event = {
            "message_id": "m1",
            "message": [{"type": "text", "data": {"text": text}}],
            "sender": {"nickname": "某人"},
        }
        qq_bot.handle_group_message(
            group_id, user_id, text, event,
            adapter=self.adapter, sessions=self.sessions, risks=self.risks,
            attention=self.attention, social=self.social, worldbooks=self.world,
            visions=self.visions,
        )

    def sent_texts(self):
        return [call.args[1] for call in self.adapter.send_group_msg.call_args_list]

    def test_owner_continue_does_not_follow_session_file_link(self):
        self._require_link()
        self._write_session(
            self.session456, active=False, phase="paused",
            phase_before_pause="exploration", scene="群456的密室",
        )
        before = self._bytes(self.session456)
        with _simulated_file_links(self.redirects):
            # 链接路径真实共享群 456 的状态文件，否则本用例不具区分度。
            with open(self.session_link, encoding="utf-8") as handle:
                self.assertIn("群456的密室", handle.read())
            self.call("owner", "/继续")
        self.assertEqual(self._bytes(self.session456), before)
        self.assertTrue(
            any("当前没有暂停中的跑团" in text for text in self.sent_texts()),
            self.sent_texts(),
        )
        self.sessions.reset.assert_not_called()

    def test_owner_direct_commands_do_not_follow_session_file_link(self):
        self._require_link()
        cases = [
            ("/结团", {"active": True, "phase": "exploration"}),
            ("/暂停", {"active": True, "phase": "exploration"}),
            ("/继续", {
                "active": False, "phase": "paused",
                "phase_before_pause": "exploration",
            }),
        ]
        for command, state in cases:
            with self.subTest(command=command):
                self.adapter.send_group_msg.reset_mock()
                self.sessions.reset.reset_mock()
                self._write_session(self.session456, scene="群456的密室", **state)
                before = self._bytes(self.session456)
                # is_trpg_active 的真实实现已拒绝文件链接；这里强制为 True，
                # 验证命令分支自身也会在打开文件前再次校验真实落点。
                with _simulated_file_links(self.redirects):
                    with patch.object(qq_bot, "is_trpg_active", return_value=True):
                        self.call("owner", command)
                self.assertEqual(self._bytes(self.session456), before)
                self.assertTrue(
                    any("当前没有" in text for text in self.sent_texts()),
                    self.sent_texts(),
                )
                self.sessions.reset.assert_not_called()

    def test_legitimate_owner_continue_still_works(self):
        self._require_link()
        group789 = os.path.join(self.trpg_root, "789")
        os.makedirs(group789)
        session = os.path.join(group789, "game_session.json")
        self._write_session(
            session, group_id="789", active=False, phase="paused",
            phase_before_pause="exploration", scene="群789的场景",
        )
        with _simulated_file_links(self.redirects):
            self.call("owner", "/继续", group_id=789)
        with open(session, encoding="utf-8") as handle:
            state = json.load(handle)
        self.assertTrue(state["active"])
        self.assertEqual(state["phase"], "exploration")
        self.assertEqual(state["scene"], "群789的场景")


class GenericFileToolGroupIsolationTests(unittest.TestCase):
    """safe_mode 通用文件工具不得绕过 QQ 跑团群隔离（任务 008）。

    覆盖 read_file / list_files / write_file 三种工具、绝对与 cwd 相对路径、
    当前群与别群、群聊主人不能跨群、主人私聊允许、无上下文/微信/普通私聊
    拒绝、trpg 根枚举、同前缀伪装，以及目录与文件链接（真实可用时运行真实
    链接，否则以解析模拟覆盖）。另覆盖工具绑定的工作区根本身为合法
    junction 别名时，绝对与 cwd 相对路径下本群读取不误伤、别群仍拒绝，
    同时保留工作区内公共别名与跨群链接的拒绝规则。

    边界说明：检查与执行之间仍存在 TOCTOU 窗口，本任务只堵住通用文件工具
    的跨群路径访问，不宣称实现完整的恶意本机文件沙箱。
    """

    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self._links = []
        self.ws = os.path.join(self.tmp_root, "ws")
        self.trpg_root = os.path.join(self.ws, "trpg")
        self.group123 = os.path.join(self.trpg_root, "123")
        self.group456 = os.path.join(self.trpg_root, "456")
        os.makedirs(self.group123)
        os.makedirs(self.group456)
        self.session123 = os.path.join(self.group123, "game_session.json")
        self.session456 = os.path.join(self.group456, "game_session.json")
        self._write_json(self.session123, {"group_id": "123", "scene": "群123的营地"})
        self._write_json(self.session456, {"group_id": "456", "scene": "群456的密室"})
        self.public_file = os.path.join(self.ws, "public.txt")
        self._write_text(self.public_file, "公开内容")
        self.prefix_dir = os.path.join(self.ws, "trpg_public")
        os.makedirs(self.prefix_dir)
        self._write_text(os.path.join(self.prefix_dir, "note.txt"), "同前缀伪装")

        self.agent = Agent(safe_mode=True, workspace_dir=self.ws)
        self.owner_group = ToolPermissionContext.qq_group(
            user_id="10001", group_id=123, is_owner=True
        )
        self.member_group = ToolPermissionContext.qq_group(
            user_id="20002", group_id=123, is_owner=False
        )
        self.owner_private = ToolPermissionContext.qq_private(user_id="10001", is_owner=True)
        self.member_private = ToolPermissionContext.qq_private(user_id="20002", is_owner=False)
        self.wechat_owner = ToolPermissionContext.wechat_private(user_id="wx-owner", is_owner=True)
        self.wechat_member = ToolPermissionContext.wechat_private(user_id="wx-user", is_owner=False)

    def tearDown(self):
        for link in self._links:
            _remove_dir_link(link)
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def run_tool(self, name, args, context=None):
        return self.agent._execute_tool(name, args, context)

    @staticmethod
    def _write_json(path, payload):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

    @staticmethod
    def _write_text(path, text):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def _read_text(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    @staticmethod
    def _bytes(path):
        with open(path, "rb") as handle:
            return handle.read()

    # ── 群聊跨群拒绝 ────────────────────────────────────────────

    def test_group_surface_cannot_touch_other_group(self):
        before = self._bytes(self.session456)
        for context in (self.owner_group, self.member_group):
            with self.subTest(owner=context.is_owner):
                read = self.run_tool("read_file", {"path": self.session456}, context)
                self.assertIn(DENIED, read)
                self.assertNotIn("群456的密室", read)

                listing = self.run_tool("list_files", {"path": self.group456}, context)
                self.assertIn(DENIED, listing)
                self.assertNotIn("game_session.json", listing)

                written = self.run_tool(
                    "write_file",
                    {"path": os.path.join(self.group456, "evil.txt"), "content": "x"},
                    context,
                )
                self.assertIn(DENIED, written)
        self.assertEqual(self._bytes(self.session456), before)
        self.assertFalse(os.path.exists(os.path.join(self.group456, "evil.txt")))

    def test_group_surface_can_read_own_group_and_owner_can_manage_it(self):
        read = self.run_tool("read_file", {"path": self.session123}, self.member_group)
        self.assertNotIn(DENIED, read)
        self.assertIn("群123的营地", read)

        listing = self.run_tool("list_files", {"path": self.group123}, self.member_group)
        self.assertNotIn(DENIED, listing)
        self.assertIn("game_session.json", listing)

        member_write = self.run_tool(
            "write_file",
            {"path": os.path.join(self.group123, "member.txt"), "content": "x"},
            self.member_group,
        )
        self.assertIn(DENIED, member_write)
        self.assertFalse(os.path.exists(os.path.join(self.group123, "member.txt")))

        owner_write = self.run_tool(
            "write_file",
            {"path": os.path.join(self.group123, "owner.txt"), "content": "ok"},
            self.owner_group,
        )
        self.assertNotIn(DENIED, owner_write)
        self.assertTrue(os.path.isfile(os.path.join(self.group123, "owner.txt")))

    def test_owner_private_can_manage_group_data(self):
        read = self.run_tool("read_file", {"path": self.session456}, self.owner_private)
        self.assertNotIn(DENIED, read)
        self.assertIn("群456的密室", read)

        listing = self.run_tool("list_files", {"path": self.group456}, self.owner_private)
        self.assertNotIn(DENIED, listing)
        self.assertIn("game_session.json", listing)

        target = os.path.join(self.group456, "managed.txt")
        written = self.run_tool("write_file", {"path": target, "content": "m"}, self.owner_private)
        self.assertNotIn(DENIED, written)
        self.assertTrue(os.path.isfile(target))

    # ── 缺上下文 / 微信 / 普通私聊拒绝 ──────────────────────────

    def test_missing_context_wechat_and_member_private_are_denied(self):
        for context in (None, self.wechat_owner, self.wechat_member, self.member_private):
            with self.subTest(context=context):
                read = self.run_tool("read_file", {"path": self.session123}, context)
                self.assertIn(DENIED, read)
                self.assertNotIn("群123的营地", read)

                listing = self.run_tool("list_files", {"path": self.group123}, context)
                self.assertIn(DENIED, listing)

                written = self.run_tool(
                    "write_file",
                    {"path": os.path.join(self.group123, "blocked.txt"), "content": "x"},
                    context,
                )
                self.assertIn(DENIED, written)
        self.assertFalse(os.path.exists(os.path.join(self.group123, "blocked.txt")))

        missing = self.run_tool("read_file", {"path": self.session123}, None)
        self.assertIn(MISSING, missing)

        # 无上下文时普通非 TRPG 文件与无副作用工具保持兼容。
        public = self.run_tool("read_file", {"path": self.public_file}, None)
        self.assertNotIn(DENIED, public)
        self.assertIn("公开内容", public)
        listing = self.run_tool("list_files", {"path": self.ws}, None)
        self.assertNotIn(DENIED, listing)
        dice = self.run_tool("roll_dice", {"sides": 6}, None)
        self.assertNotIn(DENIED, dice)

    def test_trpg_root_enumeration_is_rejected(self):
        for context in (self.owner_group, self.member_group, self.owner_private):
            with self.subTest(context=context):
                listing = self.run_tool("list_files", {"path": self.trpg_root}, context)
                self.assertIn(DENIED, listing)
                self.assertNotIn("123", listing)
                self.assertNotIn("456", listing)
                read = self.run_tool("read_file", {"path": self.trpg_root}, context)
                self.assertIn(DENIED, read)

    def test_same_prefix_masquerade_is_not_treated_as_trpg(self):
        read = self.run_tool(
            "read_file", {"path": os.path.join(self.prefix_dir, "note.txt")}, None
        )
        self.assertNotIn(DENIED, read)
        self.assertIn("同前缀伪装", read)

        listing = self.run_tool("list_files", {"path": self.prefix_dir}, self.member_group)
        self.assertNotIn(DENIED, listing)
        self.assertIn("note.txt", listing)

    # ── cwd 相对路径 ────────────────────────────────────────────

    def test_relative_paths_follow_process_cwd(self):
        original_cwd = os.getcwd()
        try:
            os.chdir(self.ws)
            own = self.run_tool(
                "read_file",
                {"path": os.path.join("trpg", "123", "game_session.json")},
                self.member_group,
            )
            self.assertNotIn(DENIED, own)
            self.assertIn("群123的营地", own)

            cross = self.run_tool(
                "read_file",
                {"path": os.path.join("trpg", "456", "game_session.json")},
                self.member_group,
            )
            self.assertIn(DENIED, cross)

            listing = self.run_tool(
                "list_files", {"path": os.path.join("trpg", "456")}, self.owner_group
            )
            self.assertIn(DENIED, listing)

            before = self._bytes(self.session456)
            written = self.run_tool(
                "write_file",
                {"path": os.path.join("trpg", "456", "rel_evil.txt"), "content": "x"},
                self.owner_group,
            )
            self.assertIn(DENIED, written)
            self.assertEqual(self._bytes(self.session456), before)
            self.assertFalse(os.path.exists(os.path.join(self.group456, "rel_evil.txt")))
        finally:
            os.chdir(original_cwd)

    # ── 拒绝不得触达基类或产生副作用 ────────────────────────────

    def test_rejection_does_not_touch_base_tools_or_create_dirs(self):
        target = os.path.join(self.group456, "nested", "evil.txt")
        before = self._bytes(self.session456)
        with patch.object(ReadFileTool, "execute") as base_read, \
                patch.object(WriteFileTool, "execute") as base_write, \
                patch.object(ListFilesTool, "execute") as base_list:
            self.assertIn(
                DENIED, self.run_tool("read_file", {"path": self.session456}, self.member_group)
            )
            self.assertIn(
                DENIED, self.run_tool("list_files", {"path": self.group456}, self.member_group)
            )
            self.assertIn(
                DENIED,
                self.run_tool(
                    "write_file", {"path": target, "content": "x"}, self.owner_group
                ),
            )
            base_read.assert_not_called()
            base_write.assert_not_called()
            base_list.assert_not_called()
        self.assertEqual(self._bytes(self.session456), before)
        self.assertFalse(os.path.exists(os.path.join(self.group456, "nested")))

    # ── 真实目录链接（junction/symlink）─────────────────────────

    def test_real_cross_group_directory_link_is_rejected(self):
        ws = os.path.join(self.tmp_root, "link_ws")
        group456 = os.path.join(ws, "trpg", "456")
        os.makedirs(group456)
        session = os.path.join(group456, "game_session.json")
        self._write_json(session, {"group_id": "456", "scene": "群456链接密室"})
        link = os.path.join(ws, "trpg", "123")
        kind = _create_dir_link(link, group456)
        if not kind:
            self.skipTest("当前环境无法创建真实 Windows symlink/junction")
        self._links.append(link)

        agent = Agent(safe_mode=True, workspace_dir=ws)
        before = self._bytes(session)
        read = agent._execute_tool(
            "read_file", {"path": os.path.join(link, "game_session.json")}, self.member_group
        )
        self.assertIn(DENIED, read)
        self.assertNotIn("群456链接密室", read)
        listing = agent._execute_tool("list_files", {"path": link}, self.member_group)
        self.assertIn(DENIED, listing)
        written = agent._execute_tool(
            "write_file", {"path": os.path.join(link, "evil.txt"), "content": "x"},
            self.owner_group,
        )
        self.assertIn(DENIED, written)
        self.assertEqual(self._bytes(session), before)
        self.assertFalse(os.path.exists(os.path.join(group456, "evil.txt")))

    def test_simulated_cross_group_directory_link_is_rejected(self):
        with _simulated_dir_links({self.group123: self.group456}):
            self.assertEqual(
                os.path.realpath(self.session123), os.path.realpath(self.session456)
            )
            read = self.run_tool("read_file", {"path": self.session123}, self.member_group)
            self.assertIn(DENIED, read)
            self.assertNotIn("群456的密室", read)
            listing = self.run_tool("list_files", {"path": self.group123}, self.member_group)
            self.assertIn(DENIED, listing)

            before = self._bytes(self.session456)
            written = self.run_tool(
                "write_file",
                {"path": os.path.join(self.group123, "evil.txt"), "content": "x"},
                self.owner_group,
            )
            self.assertIn(DENIED, written)
            self.assertEqual(self._bytes(self.session456), before)

    def test_simulated_cross_group_file_link_is_rejected(self):
        link = os.path.join(self.group123, "session_copy.json")
        try:
            os.link(self.session456, link)
        except OSError:
            self.skipTest("当前环境无法创建文件级链接模拟所需的硬链接")
        with _simulated_file_links({link: self.session456}):
            # 链接路径真实共享群 456 的状态文件，用例才有区分度。
            self.assertIn("群456的密室", self._read_text(link))
            read = self.run_tool("read_file", {"path": link}, self.member_group)
            self.assertIn(DENIED, read)
            self.assertNotIn("群456的密室", read)

            before = self._bytes(self.session456)
            written = self.run_tool(
                "write_file", {"path": link, "content": "{}"}, self.owner_group
            )
            self.assertIn(DENIED, written)
            self.assertEqual(self._bytes(self.session456), before)

    def test_real_cross_group_file_link_is_rejected(self):
        link = os.path.join(self.group123, "session_symlink.json")
        kind = _create_file_link(link, self.session456)
        if not kind:
            self.skipTest("当前环境无法创建文件符号链接（WinError 1314 等权限限制）")
        read = self.run_tool("read_file", {"path": link}, self.member_group)
        self.assertIn(DENIED, read)
        self.assertNotIn("群456的密室", read)
        before = self._bytes(self.session456)
        written = self.run_tool("write_file", {"path": link, "content": "{}"}, self.owner_group)
        self.assertIn(DENIED, written)
        self.assertEqual(self._bytes(self.session456), before)

    def test_public_directory_alias_to_trpg_is_rejected(self):
        alias = os.path.join(self.ws, "public_alias")
        kind = _create_dir_link(alias, self.trpg_root)
        if not kind:
            self.skipTest("当前环境无法创建真实 Windows symlink/junction")
        self._links.append(alias)
        read = self.run_tool(
            "read_file", {"path": os.path.join(alias, "456", "game_session.json")},
            self.member_group,
        )
        self.assertIn(DENIED, read)
        self.assertNotIn("群456的密室", read)
        listing = self.run_tool("list_files", {"path": os.path.join(alias, "456")},
                                self.owner_private)
        self.assertIn(DENIED, listing)
        missing = self.run_tool(
            "read_file", {"path": os.path.join(alias, "123", "game_session.json")}, None
        )
        self.assertIn(DENIED, missing)

    def test_simulated_public_alias_to_trpg_is_rejected(self):
        alias = os.path.join(self.ws, "public_alias_sim")
        os.makedirs(alias)
        with _simulated_dir_links({alias: self.trpg_root}):
            self.assertEqual(
                os.path.realpath(os.path.join(alias, "456", "game_session.json")),
                os.path.realpath(self.session456),
            )
            read = self.run_tool(
                "read_file", {"path": os.path.join(alias, "456", "game_session.json")},
                self.member_group,
            )
            self.assertIn(DENIED, read)
            self.assertNotIn("群456的密室", read)
            listing = self.run_tool("list_files", {"path": os.path.join(alias, "456")},
                                    self.owner_private)
            self.assertIn(DENIED, listing)

    # ── 工具绑定的工作区根别名（junction）───────────────────────

    def test_authorized_workspace_root_alias_allows_own_group(self):
        """工具实际绑定的工作区根是合法 junction 别名时，本群访问不误伤。

        对应 Codex 验收意见：授权工作区根本身通过合法 junction 绑定，请求路径
        保留别名写法，词法归属必须按工具绑定的别名根判定，否则本群读取会被
        误判为跨群；别群与公共内部别名仍须拒绝。
        """
        alias = os.path.join(self.tmp_root, "authorized_ws")
        kind = _create_dir_link(alias, self.ws)
        if not kind:
            self.skipTest("当前环境无法创建真实 Windows symlink/junction")
        self._links.append(alias)
        agent = Agent(safe_mode=True, workspace_dir=alias)

        read = agent._execute_tool(
            "read_file", {"path": os.path.join(alias, "trpg", "123", "game_session.json")},
            self.member_group,
        )
        self.assertNotIn(DENIED, read)
        self.assertIn("群123的营地", read)

        listing = agent._execute_tool(
            "list_files", {"path": os.path.join(alias, "trpg", "123")}, self.member_group
        )
        self.assertNotIn(DENIED, listing)
        self.assertIn("game_session.json", listing)

        # 别名根下的别群仍拒绝，且无任何文件系统副作用。
        before = self._bytes(self.session456)
        cross_read = agent._execute_tool(
            "read_file", {"path": os.path.join(alias, "trpg", "456", "game_session.json")},
            self.member_group,
        )
        self.assertIn(DENIED, cross_read)
        self.assertNotIn("群456的密室", cross_read)
        cross_list = agent._execute_tool(
            "list_files", {"path": os.path.join(alias, "trpg", "456")}, self.owner_group
        )
        self.assertIn(DENIED, cross_list)
        cross_write = agent._execute_tool(
            "write_file",
            {"path": os.path.join(alias, "trpg", "456", "alias_evil.txt"), "content": "x"},
            self.owner_group,
        )
        self.assertIn(DENIED, cross_write)
        self.assertEqual(self._bytes(self.session456), before)
        self.assertFalse(os.path.exists(os.path.join(self.group456, "alias_evil.txt")))

    def test_authorized_workspace_root_alias_relative_path_allows_own_group(self):
        alias = os.path.join(self.tmp_root, "authorized_ws_rel")
        kind = _create_dir_link(alias, self.ws)
        if not kind:
            self.skipTest("当前环境无法创建真实 Windows symlink/junction")
        self._links.append(alias)
        agent = Agent(safe_mode=True, workspace_dir=alias)
        original_cwd = os.getcwd()
        try:
            os.chdir(alias)
            read = agent._execute_tool(
                "read_file",
                {"path": os.path.join("trpg", "123", "game_session.json")},
                self.member_group,
            )
            self.assertNotIn(DENIED, read)
            self.assertIn("群123的营地", read)

            listing = agent._execute_tool(
                "list_files", {"path": os.path.join("trpg", "123")}, self.member_group
            )
            self.assertNotIn(DENIED, listing)
            self.assertIn("game_session.json", listing)

            cross = agent._execute_tool(
                "read_file",
                {"path": os.path.join("trpg", "456", "game_session.json")},
                self.member_group,
            )
            self.assertIn(DENIED, cross)
        finally:
            os.chdir(original_cwd)

    def test_simulated_authorized_workspace_root_alias_is_supported(self):
        """无真实链接权限时，用解析模拟覆盖同一条授权根别名路径。"""
        alias = os.path.join(self.tmp_root, "authorized_ws_sim")
        os.makedirs(alias)
        with _simulated_dir_links({alias: self.ws}):
            agent = Agent(safe_mode=True, workspace_dir=alias)
            read = agent._execute_tool(
                "read_file",
                {"path": os.path.join(alias, "trpg", "123", "game_session.json")},
                self.member_group,
            )
            self.assertNotIn(DENIED, read)
            self.assertIn("群123的营地", read)

            listing = agent._execute_tool(
                "list_files", {"path": os.path.join(alias, "trpg", "123")},
                self.member_group,
            )
            self.assertNotIn(DENIED, listing)
            self.assertIn("game_session.json", listing)

            cross = agent._execute_tool(
                "read_file",
                {"path": os.path.join(alias, "trpg", "456", "game_session.json")},
                self.member_group,
            )
            self.assertIn(DENIED, cross)
            self.assertNotIn("群456的密室", cross)


if __name__ == "__main__":
    unittest.main()
