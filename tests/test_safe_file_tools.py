"""三种安全文件工具（SafeReadFileTool/SafeWriteFileTool/SafeListFilesTool）的边界测试。

自包含测试：只使用临时目录与 mock，不接触真实业务数据、不启停服务。
"""

import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

from agent import SafeListFilesTool, SafeReadFileTool, SafeWriteFileTool
from tools import ListFilesTool, ReadFileTool, WriteFileTool


def _make_temp_dir() -> str:
    """在 TEMP 下创建一个默认权限的唯一临时目录。

    某些受限环境（含本仓库的 Harness 沙箱）会拒绝写入 tempfile.mkdtemp
    生成的 0o700 目录，因此这里显式使用默认权限创建。
    """
    root = os.path.join(tempfile.gettempdir(), "safe_file_tools_" + uuid.uuid4().hex)
    os.makedirs(root)
    return root


def _write_text(path: str, content: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _remove_link(path: str) -> None:
    try:
        if os.path.islink(path):
            os.unlink(path)
        else:
            os.rmdir(path)
    except OSError:
        pass


def _create_dir_link(link: str, target: str):
    """尝试创建指向目录的真实链接，返回 'symlink' / 'junction' / None。"""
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


class SafeFileToolBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp_root = _make_temp_dir()
        self._links = []
        self.ws = os.path.join(self.tmp_root, "ws")
        self.sibling = os.path.join(self.tmp_root, "ws_sibling")
        self.outside = os.path.join(self.tmp_root, "outside")
        os.makedirs(self.ws)
        os.makedirs(self.sibling)
        os.makedirs(self.outside)
        _write_text(os.path.join(self.ws, "inside.txt"), "inside")
        _write_text(os.path.join(self.sibling, "sibling.txt"), "sibling")
        _write_text(os.path.join(self.outside, "secret.txt"), "secret")
        self.read_tool = SafeReadFileTool(self.ws)
        self.write_tool = SafeWriteFileTool(self.ws)
        self.list_tool = SafeListFilesTool(self.ws)

    def tearDown(self):
        for link in self._links:
            _remove_link(link)
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _make_link(self, link: str, target: str):
        kind = _create_dir_link(link, target)
        if kind:
            self._links.append(link)
        return kind

    def _assert_denied_and_no_base_call(self, call):
        """越界调用必须返回拒绝信息、不触达任何真实基类工具。"""
        patchers = [
            patch.object(ReadFileTool, "execute"),
            patch.object(WriteFileTool, "execute"),
            patch.object(ListFilesTool, "execute"),
        ]
        mocks = [patcher.start() for patcher in patchers]
        try:
            result = call()
        finally:
            for patcher in reversed(patchers):
                patcher.stop()
        self.assertIn("越权访问", result)
        for mock in mocks:
            mock.assert_not_called()
        return result

    # ---- 合法路径 -------------------------------------------------------

    def test_absolute_paths_inside_workspace_are_allowed(self):
        result = self.read_tool.execute(os.path.join(self.ws, "inside.txt"))
        self.assertNotIn("越权访问", result)
        self.assertIn("inside", result)

        nested = os.path.join(self.ws, "a", "b", "new.txt")
        write_result = self.write_tool.execute(nested, "hello nested")
        self.assertNotIn("越权访问", write_result)
        self.assertTrue(os.path.isfile(nested))
        self.assertEqual(_read_text(nested), "hello nested")

        sub_dir = os.path.join(self.ws, "a")
        listing = self.list_tool.execute(sub_dir)
        self.assertNotIn("越权访问", listing)
        self.assertIn("b", listing)

    def test_safe_new_nested_file_is_created(self):
        result = self.write_tool.execute(os.path.join(self.ws, "x", "y", "z.txt"), "data")
        self.assertNotIn("越权访问", result)
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "x", "y", "z.txt")))
        self.assertIn("z.txt", self.read_tool.execute(os.path.join(self.ws, "x", "y", "z.txt")))

    def test_relative_paths_follow_process_cwd(self):
        original_cwd = os.getcwd()
        try:
            os.chdir(self.ws)
            read_tool = SafeReadFileTool(".")
            write_tool = SafeWriteFileTool(".")
            list_tool = SafeListFilesTool(".")
            self.assertIn("inside", read_tool.execute("inside.txt"))
            self.assertNotIn("越权访问", read_tool.execute(os.path.join(".", "inside.txt")))
            self.assertNotIn("越权访问", write_tool.execute(os.path.join("nested", "rel.txt"), "rel"))
            self.assertTrue(os.path.isfile(os.path.join(self.ws, "nested", "rel.txt")))
            self.assertIn("inside.txt", list_tool.execute("."))
            self.assertIn("nested", list_tool.execute("."))
        finally:
            os.chdir(original_cwd)

    def test_workspace_itself_is_allowed_and_base_handles_directory_error(self):
        listing = self.list_tool.execute(self.ws)
        self.assertNotIn("越权访问", listing)
        self.assertIn("inside.txt", listing)

        read_result = self.read_tool.execute(self.ws)
        self.assertNotIn("越权访问", read_result)
        self.assertTrue(read_result.startswith("Error:"))

        write_result = self.write_tool.execute(self.ws, "x")
        self.assertNotIn("越权访问", write_result)
        self.assertTrue(write_result.startswith("Error:"))

    @unittest.skipUnless(os.name == "nt", "Windows 大小写兼容检查")
    def test_case_insensitive_path_is_allowed_on_windows(self):
        upper_path = os.path.join(self.ws.upper(), "INSIDE.TXT")
        result = self.read_tool.execute(upper_path)
        self.assertNotIn("越权访问", result)
        self.assertIn("inside", result)

    def test_base_receives_the_same_resolved_path(self):
        target = os.path.join(self.ws, "sub", "new.txt")
        resolved = os.path.realpath(os.path.abspath(target))
        with patch.object(WriteFileTool, "execute", return_value="ok") as base:
            result = self.write_tool.execute(target, "data")
        self.assertEqual(result, "ok")
        base.assert_called_once_with(resolved, "data")

    # ---- 越界路径 -------------------------------------------------------

    def test_same_prefix_sibling_directory_is_rejected(self):
        self._assert_denied_and_no_base_call(
            lambda: self.read_tool.execute(os.path.join(self.sibling, "sibling.txt"))
        )
        self._assert_denied_and_no_base_call(
            lambda: self.write_tool.execute(os.path.join(self.sibling, "evil.txt"), "x")
        )
        self._assert_denied_and_no_base_call(lambda: self.list_tool.execute(self.sibling))
        self.assertFalse(os.path.exists(os.path.join(self.sibling, "evil.txt")))
        self.assertEqual(_read_text(os.path.join(self.sibling, "sibling.txt")), "sibling")

    def test_parent_directory_escape_is_rejected(self):
        self._assert_denied_and_no_base_call(
            lambda: self.read_tool.execute(os.path.join(self.ws, "..", "outside", "secret.txt"))
        )
        escaped = os.path.join(self.ws, "..", "escaped.txt")
        self._assert_denied_and_no_base_call(
            lambda: self.write_tool.execute(escaped, "x")
        )
        self._assert_denied_and_no_base_call(
            lambda: self.list_tool.execute(os.path.join(self.ws, "..", "outside"))
        )
        self.assertFalse(os.path.exists(os.path.join(self.tmp_root, "escaped.txt")))

    def test_relative_parent_escape_is_rejected(self):
        original_cwd = os.getcwd()
        try:
            os.chdir(self.ws)
            read_tool = SafeReadFileTool(".")
            self._assert_denied_and_no_base_call(
                lambda: read_tool.execute(os.path.join("..", "outside", "secret.txt"))
            )
        finally:
            os.chdir(original_cwd)

    @unittest.skipUnless(os.name == "nt", "不同盘符检查仅在 Windows 上有意义")
    def test_different_drive_is_rejected(self):
        current_drive = os.path.splitdrive(self.ws)[0].upper()
        other_letter = next(
            letter for letter in "ZYXWVU" if not current_drive.startswith(letter)
        )
        other = os.path.join(other_letter + ":\\", "outside", "secret.txt")
        self._assert_denied_and_no_base_call(
            lambda: self.read_tool.execute(other)
        )
        self._assert_denied_and_no_base_call(
            lambda: self.write_tool.execute(
                os.path.join(other_letter + ":\\", "evil.txt"), "x"
            )
        )

    def test_unresolvable_path_is_rejected(self):
        """realpath 无法解析时必须拒绝，而不是放行。"""
        with patch("agent.os.path.realpath", side_effect=OSError("resolve failed")):
            self._assert_denied_and_no_base_call(
                lambda: self.read_tool.execute(os.path.join(self.ws, "inside.txt"))
            )

    def test_invalid_path_is_rejected(self):
        self._assert_denied_and_no_base_call(lambda: self.read_tool.execute("bad\0name"))

    # ---- 链接 / junction 逃逸 -------------------------------------------

    def test_real_link_escape_is_rejected(self):
        link = os.path.join(self.ws, "link_dir")
        kind = self._make_link(link, self.outside)
        if kind is None:
            self.skipTest(
                "当前环境无法创建真实 Windows symlink/junction（权限不足）；"
                "真实链接用例跳过，逃逸判定由 test_simulated_link_resolution_escape_is_rejected 覆盖"
            )
        self._assert_denied_and_no_base_call(
            lambda: self.read_tool.execute(os.path.join(link, "secret.txt"))
        )
        self._assert_denied_and_no_base_call(
            lambda: self.write_tool.execute(os.path.join(link, "evil.txt"), "x")
        )
        self.assertFalse(os.path.exists(os.path.join(self.outside, "evil.txt")))
        # 链接本身位于工作区内，但真实目标在工作区外，仍必须拒绝。
        self.assertTrue(os.path.exists(link))

    def test_simulated_link_resolution_escape_is_rejected(self):
        """用可执行的解析模拟覆盖真实链接用例（symlink 不可创建时仍运行）。"""
        link = os.path.join(self.ws, "sim_link")
        real_realpath = os.path.realpath
        link_key = os.path.normcase(link)

        def fake_realpath(path, *args, **kwargs):
            resolved = real_realpath(path, *args, **kwargs)
            key = os.path.normcase(resolved)
            if key == link_key:
                return self.outside
            if key.startswith(link_key + os.sep):
                return os.path.join(self.outside, resolved[len(link):].lstrip("\\/"))
            return resolved

        with patch("agent.os.path.realpath", side_effect=fake_realpath):
            read_tool = SafeReadFileTool(self.ws)
            write_tool = SafeWriteFileTool(self.ws)
            # 同一模拟下，工作区内的合法路径仍然放行，避免误伤。
            self.assertNotIn(
                "越权访问",
                read_tool.execute(os.path.join(self.ws, "inside.txt")),
            )
            self._assert_denied_and_no_base_call(
                lambda: read_tool.execute(os.path.join(link, "secret.txt"))
            )
            self._assert_denied_and_no_base_call(
                lambda: write_tool.execute(os.path.join(link, "evil.txt"), "x")
            )
        self.assertFalse(os.path.exists(os.path.join(self.outside, "evil.txt")))


if __name__ == "__main__":
    unittest.main()
