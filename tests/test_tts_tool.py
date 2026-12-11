"""TTS 参考音频路径解析回归测试。

覆盖任务 003 的要求：绝对路径、相对项目根目录、相对 GPT-SoVITS 服务工作目录、
更换当前工作目录、缺失文件，以及原有请求参数、成功输出与服务失败提示。
全部使用临时文件与 mock，不访问真实 TTS 服务。
"""

import os
import re
from pathlib import Path
import shutil
import tempfile
import unittest
import uuid
from unittest.mock import MagicMock, patch

from tools import tts_tool
from tools.tts_tool import TTSTool


PROMPT_TEXT = "这是一段提示文本"


class FakeResponse:
    def __init__(self, *, status_code=200, content=b"RIFF-fake-wav", text=""):
        self.status_code = status_code
        self.content = content
        self.text = text


def make_temp_root() -> Path:
    """在 TEMP/TMP 下创建本次用例专属的可写目录。

    不使用 tempfile.mkdtemp/TemporaryDirectory：在 Harness 沙箱里，tempfile
    创建的目录会被加上限制 ACL，之后连写文件或建子目录都会被拒绝
    （WinError 5）。这里改用普通 os.mkdir 建唯一目录，测试结束由
    shutil.rmtree 清理。
    """
    base = None
    for name in ("TEMP", "TMP"):
        candidate = os.environ.get(name)
        if candidate and Path(candidate).is_dir():
            base = Path(candidate)
            break
    if base is None:
        base = Path(tempfile.gettempdir())
    for _ in range(20):
        root = base / f"tts_tool_test_{uuid.uuid4().hex[:12]}"
        try:
            root.mkdir()
            return root
        except FileExistsError:
            continue
    raise RuntimeError(f"无法在 {base} 下创建测试临时目录")


class TtsToolTestCase(unittest.TestCase):
    def setUp(self):
        self.work = make_temp_root()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.project_root = self.work / "project"
        self.service_dir = self.project_root / "GPT-SoVITS"
        self.service_dir.mkdir(parents=True)
        self.output_dir = self.work / "tts_output"

        # 测试进程切到与项目根目录无关的目录，证明解析不依赖当前工作目录。
        self._old_cwd = os.getcwd()
        self.addCleanup(os.chdir, self._old_cwd)
        os.chdir(self.work)

    def write_ref_audio(self, path: Path, payload: bytes = b"wav-data") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def run_tool(self, ref_audio, *, response=None, text="你好主人", get_effect=None):
        """在受控配置与 mock 下执行 TTS 工具，返回结果与关键 mock。"""
        response = response if response is not None else FakeResponse()
        get_mock = MagicMock(return_value=response)
        if get_effect is not None:
            get_mock = MagicMock(side_effect=get_effect)

        with patch.object(tts_tool, "PROJECT_ROOT", self.project_root), \
                patch.object(tts_tool, "TTS_SERVICE_DIR", self.service_dir), \
                patch.object(tts_tool, "QQ_BOT_TTS_DIR", str(self.output_dir)), \
                patch.object(tts_tool, "GPT_SOVITS_PROMPT_TEXT", PROMPT_TEXT), \
                patch.object(tts_tool, "GPT_SOVITS_REF_AUDIO", ref_audio), \
                patch.object(tts_tool, "gpu_task") as gpu_mock, \
                patch.object(tts_tool.requests, "get", get_mock):
            result = TTSTool().execute(text)
        return result, gpu_mock, get_mock

    @staticmethod
    def sent_params(get_mock):
        return get_mock.call_args.kwargs["params"]


class RefAudioResolutionTests(TtsToolTestCase):
    def test_absolute_ref_audio_is_sent_as_existing_absolute_path(self):
        ref = self.write_ref_audio(self.work / "voice" / "ref.wav")
        self.assertNotEqual(os.getcwd(), str(self.project_root))

        result, _, get_mock = self.run_tool(str(ref))

        self.assertNotIn("Error", result)
        params = self.sent_params(get_mock)
        self.assertEqual(str(ref.resolve()), params["ref_audio_path"])
        self.assertTrue(os.path.isabs(params["ref_audio_path"]))
        self.assertTrue(Path(params["ref_audio_path"]).is_file())

    def test_ref_audio_relative_to_project_root_resolves_despite_other_cwd(self):
        ref = self.write_ref_audio(self.project_root / "reference" / "voice.wav")

        result, _, get_mock = self.run_tool(os.path.join("reference", "voice.wav"))

        self.assertNotIn("Error", result)
        params = self.sent_params(get_mock)
        self.assertEqual(str(ref.resolve()), params["ref_audio_path"])
        self.assertTrue(Path(params["ref_audio_path"]).is_file())

    def test_ref_audio_relative_to_tts_service_dir_resolves(self):
        ref = self.write_ref_audio(self.service_dir / "参考音频" / "voice.wav")

        result, _, get_mock = self.run_tool("参考音频/voice.wav")

        self.assertNotIn("Error", result)
        params = self.sent_params(get_mock)
        self.assertEqual(str(ref.resolve()), params["ref_audio_path"])

    def test_changing_cwd_does_not_change_resolved_path(self):
        ref = self.write_ref_audio(self.project_root / "reference" / "voice.wav")
        other_cwd = self.work / "elsewhere"
        other_cwd.mkdir()

        _, _, first_get = self.run_tool("reference/voice.wav")
        os.chdir(other_cwd)
        _, _, second_get = self.run_tool("reference/voice.wav")

        first = self.sent_params(first_get)["ref_audio_path"]
        second = self.sent_params(second_get)["ref_audio_path"]
        self.assertEqual(first, second)
        self.assertEqual(str(ref.resolve()), first)

    def test_missing_absolute_ref_audio_skips_gpu_and_request(self):
        missing = self.project_root / "nowhere" / "voice.wav"

        result, gpu_mock, get_mock = self.run_tool(str(missing))

        gpu_mock.assert_not_called()
        get_mock.assert_not_called()
        self.assertIn("GPT_SOVITS_REF_AUDIO", result)
        self.assertIn(str(missing), result)
        self.assertIn("参考音频不存在", result)

    def test_missing_relative_ref_audio_lists_project_and_service_locations(self):
        result, gpu_mock, get_mock = self.run_tool("missing/voice.wav")

        gpu_mock.assert_not_called()
        get_mock.assert_not_called()
        self.assertIn(str(self.project_root / "missing" / "voice.wav"), result)
        self.assertIn(str(self.service_dir / "missing" / "voice.wav"), result)


class TtsBehaviorTests(TtsToolTestCase):
    def test_success_keeps_request_params_and_returns_cq_record_path(self):
        ref = self.write_ref_audio(self.work / "ref.wav")
        response = FakeResponse(status_code=200, content=b"RIFF-data")

        result, gpu_mock, get_mock = self.run_tool(str(ref), response=response)

        gpu_mock.assert_called_once()
        self.assertEqual("语音生成", gpu_mock.call_args.args[0])
        self.assertEqual(300, gpu_mock.call_args.kwargs["wait_seconds"])

        self.assertTrue(get_mock.call_args.args[0].endswith("/tts"))
        params = self.sent_params(get_mock)
        self.assertEqual("你好主人", params["text"])
        self.assertEqual("zh", params["text_lang"])
        self.assertEqual(str(ref.resolve()), params["ref_audio_path"])
        self.assertEqual(PROMPT_TEXT, params["prompt_text"])
        self.assertEqual("zh", params["prompt_lang"])
        self.assertEqual("cut1", params["text_split_method"])
        self.assertEqual("wav", params["media_type"])
        self.assertEqual(300, get_mock.call_args.kwargs["timeout"])

        self.assertIn("语音已生成", result)
        match = re.search(r"\[CQ:record,file=(.+?)\]", result)
        self.assertIsNotNone(match)
        output_path = Path(match.group(1))
        self.assertTrue(output_path.is_absolute())
        self.assertTrue(output_path.is_file())
        self.assertEqual(b"RIFF-data", output_path.read_bytes())
        self.assertTrue(str(output_path).startswith(str(self.output_dir)))

    def test_service_error_is_reported_with_response_text(self):
        ref = self.write_ref_audio(self.work / "ref.wav")

        result, _, get_mock = self.run_tool(
            str(ref), response=FakeResponse(status_code=500, text="model not ready")
        )

        self.assertIn("TTS 生成失败", result)
        self.assertIn("model not ready", result)
        self.assertEqual(str(ref.resolve()), self.sent_params(get_mock)["ref_audio_path"])

    def test_http_exception_is_reported_as_service_unavailable(self):
        ref = self.write_ref_audio(self.work / "ref.wav")

        result, _, get_mock = self.run_tool(
            str(ref), get_effect=RuntimeError("connection refused")
        )

        get_mock.assert_called_once()
        self.assertIn("TTS 服务不可用", result)
        self.assertIn("connection refused", result)

    def test_unconfigured_returns_existing_message_without_any_call(self):
        result, gpu_mock, get_mock = self.run_tool("")

        self.assertIn("语音克隆未配置", result)
        gpu_mock.assert_not_called()
        get_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
