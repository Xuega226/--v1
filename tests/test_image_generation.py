import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch

import requests

import desktop_agent_core
from desktop_agent_core import DesktopConversation
import qq_adapter
import tools.image_generation as image_generation
from tools.image_generation import ImageGenerationTool


# Fixed node ids for the fixture workflow. They are pinned into the tool module
# for the duration of each test so the test never reads the real .env settings.
CHECKPOINT_NODE = "10"
POSITIVE_NODE = "11"
NEGATIVE_NODE = "12"
SAMPLER_NODE = "21"
SIZE_NODE = "22"
VAE_NODE = "30"
OUTPUT_NODE = "31"

TEST_MAX_EDGE = 1536
TEST_MAX_PIXELS = 1536 * 1024
TEST_MAX_BYTES = 10 * 1024 * 1024

TEST_BASE_URL = "http://comfy.test.invalid"


def _make_temp_dir() -> Path:
    """在 TEMP/TMP 下创建本次用例专属的可写目录。

    不使用 tempfile.mkdtemp/TemporaryDirectory：在 Harness 沙箱里，tempfile
    创建的目录会被加上限制 ACL，之后写文件或建子目录都会被拒绝（WinError 5）。
    这里改用普通目录创建，测试结束由 shutil.rmtree 清理。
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
        root = base / f"image_generation_test_{uuid.uuid4().hex[:12]}"
        try:
            root.mkdir()
            return root
        except FileExistsError:
            continue
    raise RuntimeError(f"无法在 {base} 下创建测试临时目录")


@contextmanager
def temporary_workdir():
    path = _make_temp_dir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def controlled_image_settings():
    """Explicitly control node ids and output limits for the tested tool."""

    with patch.multiple(
        image_generation,
        IMAGE_GEN_POSITIVE_NODE=POSITIVE_NODE,
        IMAGE_GEN_NEGATIVE_NODE=NEGATIVE_NODE,
        IMAGE_GEN_SAMPLER_NODE=SAMPLER_NODE,
        IMAGE_GEN_SIZE_NODE=SIZE_NODE,
        IMAGE_GEN_OUTPUT_NODE=OUTPUT_NODE,
        IMAGE_GEN_MAX_EDGE=TEST_MAX_EDGE,
        IMAGE_GEN_MAX_PIXELS=TEST_MAX_PIXELS,
        IMAGE_GEN_MAX_BYTES=TEST_MAX_BYTES,
    ):
        yield


def minimal_workflow() -> dict:
    """Build a minimal but complete ComfyUI API workflow.

    Every node carries the inputs a real ComfyUI run needs: the two
    CLIPTextEncode nodes take the checkpoint's CLIP output, KSampler receives
    model/conditioning/latent links, and SaveImage consumes decoded images.
    Node links use the API format ``[node_id, output_index]``.
    """

    return {
        CHECKPOINT_NODE: {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "minimal-test-model.safetensors"},
            "_meta": {"title": "Load Checkpoint"},
        },
        POSITIVE_NODE: {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "", "clip": [CHECKPOINT_NODE, 1]},
            "_meta": {"title": "Positive Prompt"},
        },
        NEGATIVE_NODE: {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "", "clip": [CHECKPOINT_NODE, 1]},
            "_meta": {"title": "Negative Prompt"},
        },
        SIZE_NODE: {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 512, "height": 512, "batch_size": 1},
            "_meta": {"title": "Empty Latent Image"},
        },
        SAMPLER_NODE: {
            "class_type": "KSampler",
            "inputs": {
                "seed": 0,
                "steps": 20,
                "cfg": 7.0,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": [CHECKPOINT_NODE, 0],
                "positive": [POSITIVE_NODE, 0],
                "negative": [NEGATIVE_NODE, 0],
                "latent_image": [SIZE_NODE, 0],
            },
            "_meta": {"title": "KSampler"},
        },
        VAE_NODE: {
            "class_type": "VAEDecode",
            "inputs": {"samples": [SAMPLER_NODE, 0], "vae": [CHECKPOINT_NODE, 2]},
            "_meta": {"title": "VAE Decode"},
        },
        OUTPUT_NODE: {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "", "images": [VAE_NODE, 0]},
            "_meta": {"title": "Save Image"},
        },
    }


def validate_api_workflow(workflow: dict) -> None:
    """Raise AssertionError unless the fixture is a self-consistent API graph."""

    if not isinstance(workflow, dict) or not workflow:
        raise AssertionError("工作流必须是非空 JSON 对象")
    for node_id, node in workflow.items():
        if not isinstance(node_id, str) or not node_id:
            raise AssertionError(f"节点 id 必须是非空字符串：{node_id!r}")
        if not isinstance(node, dict):
            raise AssertionError(f"节点 {node_id} 必须是对象")
        if not isinstance(node.get("class_type"), str) or not node["class_type"]:
            raise AssertionError(f"节点 {node_id} 缺少 class_type")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict) or not inputs:
            raise AssertionError(f"节点 {node_id} 缺少 inputs")
        for field, value in inputs.items():
            if not isinstance(value, list):
                continue
            if len(value) != 2:
                raise AssertionError(f"节点 {node_id}.{field} 链接格式无效：{value!r}")
            target, slot = value
            if target not in workflow:
                raise AssertionError(f"节点 {node_id}.{field} 指向不存在的节点 {target!r}")
            if not isinstance(slot, int) or slot < 0:
                raise AssertionError(f"节点 {node_id}.{field} 输出槽无效：{slot!r}")
            source = workflow[target]
            if not isinstance(source.get("class_type"), str):
                raise AssertionError(f"节点 {node_id}.{field} 链接的节点 {target} 无效")
    required = {
        POSITIVE_NODE,
        NEGATIVE_NODE,
        SAMPLER_NODE,
        SIZE_NODE,
        OUTPUT_NODE,
    }
    missing = sorted(required - set(workflow))
    if missing:
        raise AssertionError(f"工作流缺少节点：{', '.join(missing)}")


def write_minimal_workflow(path: Path) -> Path:
    """Write a complete minimal ComfyUI API workflow into the temp directory."""

    workflow = minimal_workflow()
    validate_api_workflow(workflow)
    path.write_text(json.dumps(workflow, ensure_ascii=False), encoding="utf-8")
    return path


class FakeResponse:
    def __init__(self, *, payload=None, content=b"", headers=None):
        self._payload = payload
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class FakeComfySession:
    """Mocked session: every HTTP request stays in-process."""

    def __init__(self, output_node=OUTPUT_NODE):
        self.output_node = output_node
        self.submitted = None
        self.post_calls = []
        self.get_calls = []

    def post(self, url, json, timeout):
        self.post_calls.append({"url": url, "json": json, "timeout": timeout})
        self.submitted = json
        return FakeResponse(payload={"prompt_id": "prompt-test"})

    def get(self, url, params=None, timeout=None):
        self.get_calls.append({"url": url, "params": params})
        if "/history/" in url:
            return FakeResponse(payload={
                "prompt-test": {
                    "outputs": {
                        self.output_node: {
                            "images": [{
                                "filename": "test.png",
                                "subfolder": "",
                                "type": "output",
                            }]
                        }
                    }
                }
            })
        return FakeResponse(
            content=b"\x89PNG\r\n\x1a\nimage-data",
            headers={"Content-Type": "image/png"},
        )


class FlakyComfySession(FakeComfySession):
    """Refuse the first N /prompt calls, as a stopped ComfyUI would."""

    def __init__(self, failures=1):
        super().__init__()
        self.failures = failures
        self.attempts = 0

    def post(self, url, json, timeout):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise requests.exceptions.ConnectionError("connection refused")
        return super().post(url, json, timeout)


class ImageGenerationToolTests(unittest.TestCase):
    def _build_tool(self, *, workflow_file, output_dir, fake, enabled=True):
        return ImageGenerationTool(
            base_url=TEST_BASE_URL,
            workflow_file=str(workflow_file),
            output_dir=str(output_dir),
            enabled=enabled,
            timeout=30,
            poll_interval=0.01,
            session=fake,
        )

    def test_comfy_workflow_is_parameterized_and_result_is_saved(self):
        with temporary_workdir() as temp_path:
            workflow_file = write_minimal_workflow(temp_path / "test_workflow.json")
            output_dir = temp_path / "out"
            fake = FakeComfySession()

            with controlled_image_settings():
                tool = self._build_tool(
                    workflow_file=workflow_file,
                    output_dir=output_dir,
                    fake=fake,
                )
                result = json.loads(tool.execute(
                    prompt="一只坐在窗边的黑猫",
                    negative_prompt="模糊",
                    width=777,
                    height=1024,
                    seed=42,
                ))

            self.assertTrue(result["ok"])
            self.assertEqual(768, result["width"])
            self.assertEqual(1024, result["height"])
            self.assertEqual(42, result["seed"])
            self.assertTrue(Path(result["path"]).is_file())
            self.assertEqual(output_dir.resolve(), Path(result["path"]).parent)
            workflow = fake.submitted["prompt"]
            self.assertEqual("一只坐在窗边的黑猫", workflow[POSITIVE_NODE]["inputs"]["text"])
            self.assertEqual("模糊", workflow[NEGATIVE_NODE]["inputs"]["text"])
            self.assertEqual(42, workflow[SAMPLER_NODE]["inputs"]["seed"])
            self.assertEqual(768, workflow[SIZE_NODE]["inputs"]["width"])
            self.assertEqual(1024, workflow[SIZE_NODE]["inputs"]["height"])
            self.assertEqual(1, workflow[SIZE_NODE]["inputs"]["batch_size"])
            self.assertIn("[CQ:image,file=", result["qq_cq_code"])
            # The submitted workflow must still be a complete, wired API graph:
            # the tool parameterizes the fixture without dropping its links.
            validate_api_workflow(workflow)
            self.assertEqual(
                [CHECKPOINT_NODE, 1], workflow[POSITIVE_NODE]["inputs"]["clip"]
            )
            self.assertEqual(
                [CHECKPOINT_NODE, 1], workflow[NEGATIVE_NODE]["inputs"]["clip"]
            )
            self.assertEqual(20, workflow[SAMPLER_NODE]["inputs"]["steps"])
            self.assertEqual(
                [CHECKPOINT_NODE, 0], workflow[SAMPLER_NODE]["inputs"]["model"]
            )
            self.assertEqual(
                [POSITIVE_NODE, 0], workflow[SAMPLER_NODE]["inputs"]["positive"]
            )
            self.assertEqual(
                [NEGATIVE_NODE, 0], workflow[SAMPLER_NODE]["inputs"]["negative"]
            )
            self.assertEqual(
                [SIZE_NODE, 0], workflow[SAMPLER_NODE]["inputs"]["latent_image"]
            )
            self.assertEqual(
                [SAMPLER_NODE, 0], workflow[VAE_NODE]["inputs"]["samples"]
            )
            self.assertEqual(
                [CHECKPOINT_NODE, 2], workflow[VAE_NODE]["inputs"]["vae"]
            )
            self.assertEqual(
                [VAE_NODE, 0], workflow[OUTPUT_NODE]["inputs"]["images"]
            )

    def test_missing_workflow_returns_error_without_network_or_output(self):
        with temporary_workdir() as temp_path:
            missing_workflow = temp_path / "does-not-exist.json"
            output_dir = temp_path / "out"
            fake = FakeComfySession()

            with controlled_image_settings():
                tool = self._build_tool(
                    workflow_file=missing_workflow,
                    output_dir=output_dir,
                    fake=fake,
                )
                # The tool returns a plain error string; never parse it as JSON.
                result = tool.execute(prompt="黑猫", width=768, height=768, seed=7)

            self.assertIsInstance(result, str)
            self.assertTrue(result.startswith("Error:"))
            self.assertIn("工作流不存在", result)
            self.assertEqual([], fake.post_calls)
            self.assertEqual([], fake.get_calls)
            self.assertFalse(output_dir.exists())
            self.assertEqual([], list(temp_path.glob("zimage_*")))

    def test_disabled_tool_returns_error_without_network_or_output(self):
        with temporary_workdir() as temp_path:
            workflow_file = write_minimal_workflow(temp_path / "test_workflow.json")
            output_dir = temp_path / "out"
            fake = FakeComfySession()

            with controlled_image_settings():
                tool = self._build_tool(
                    workflow_file=workflow_file,
                    output_dir=output_dir,
                    fake=fake,
                    enabled=False,
                )
                # The tool returns a plain error string; never parse it as JSON.
                result = tool.execute(prompt="黑猫", width=768, height=768, seed=7)

            self.assertIsInstance(result, str)
            self.assertTrue(result.startswith("Error:"))
            self.assertIn("未启用", result)
            self.assertEqual([], fake.post_calls)
            self.assertEqual([], fake.get_calls)
            self.assertFalse(output_dir.exists())
            self.assertEqual([], list(temp_path.glob("zimage_*")))

    def test_qq_embeds_only_images_from_generated_output_directory(self):
        with temporary_workdir() as temp_path:
            allowed_dir = temp_path / "allowed"
            other_dir = temp_path / "other"
            allowed_dir.mkdir()
            other_dir.mkdir()
            allowed = allowed_dir / "allowed.png"
            allowed.write_bytes(b"png-data")
            denied = other_dir / "private.png"
            denied.write_bytes(b"private-data")
            with patch.object(qq_adapter, "IMAGE_GEN_OUTPUT_DIR", str(allowed_dir)):
                allowed_segments = [{"type": "image", "data": {"file": str(allowed)}}]
                qq_adapter._embed_remote_images(allowed_segments)
                encoded = allowed_segments[0]["data"]["file"]
                self.assertTrue(encoded.startswith("base64://"))
                self.assertEqual(b"png-data", base64.b64decode(encoded.removeprefix("base64://")))

                denied_segments = [{"type": "image", "data": {"file": str(denied)}}]
                qq_adapter._embed_remote_images(denied_segments)
                self.assertEqual("text", denied_segments[0]["type"])
                self.assertIn("读取失败", denied_segments[0]["data"]["text"])

    def test_desktop_image_event_accepts_only_existing_generated_images(self):
        with temporary_workdir() as temp_path:
            output_dir = temp_path / "out"
            output_dir.mkdir()
            image_path = output_dir / "result.png"
            image_path.write_bytes(b"image")
            output = json.dumps({
                "ok": True,
                "kind": "generated_image",
                "path": str(image_path),
                "prompt_id": "prompt-test",
            })
            with patch.object(desktop_agent_core, "IMAGE_GEN_OUTPUT_DIR", str(output_dir)):
                event = DesktopConversation._generated_image_event(output)
                self.assertEqual("chat.image", event["type"])
                self.assertEqual(str(image_path.resolve()), event["path"])

                outside = temp_path / "outside.png"
                rejected = DesktopConversation._generated_image_event(json.dumps({
                    "ok": True,
                    "kind": "generated_image",
                    "path": str(outside),
                }))
                self.assertIsNone(rejected)


class AutoStartTests(unittest.TestCase):
    """A stopped local ComfyUI is started on demand and the request retried once."""

    def _tool(self, temp_path, *, fake, auto_start=True, home=""):
        return ImageGenerationTool(
            base_url="http://127.0.0.1:8188",
            workflow_file=str(temp_path / "test_workflow.json"),
            output_dir=str(temp_path / "out"),
            enabled=True,
            timeout=30,
            poll_interval=0.01,
            auto_start=auto_start,
            comfyui_home=home,
            start_timeout=30,
            session=fake,
        )

    def test_connection_refused_starts_comfyui_and_retries_once(self):
        with temporary_workdir() as temp_path:
            write_minimal_workflow(temp_path / "test_workflow.json")
            fake = FlakyComfySession()
            with controlled_image_settings():
                tool = self._tool(temp_path, fake=fake)
                with patch.object(
                    tool, "_ensure_server_running", return_value=""
                ) as ensure:
                    result = json.loads(tool.execute(prompt="黑猫", seed=3))

            self.assertTrue(result["ok"])
            self.assertEqual(2, fake.attempts)
            ensure.assert_called_once()

    def test_auto_start_failure_returns_clear_error(self):
        with temporary_workdir() as temp_path:
            write_minimal_workflow(temp_path / "test_workflow.json")
            fake = FlakyComfySession(failures=5)
            with controlled_image_settings():
                tool = self._tool(temp_path, fake=fake)
                with patch.object(
                    tool,
                    "_ensure_server_running",
                    return_value="未找到可自动启动的 ComfyUI",
                ):
                    result = tool.execute(prompt="黑猫", seed=3)

            self.assertTrue(result.startswith("Error: 无法连接 ComfyUI，自动启动失败："))
            self.assertIn("未找到可自动启动的 ComfyUI", result)

    def test_auto_start_disabled_does_not_attempt_a_launch(self):
        with temporary_workdir() as temp_path:
            write_minimal_workflow(temp_path / "test_workflow.json")
            fake = FlakyComfySession(failures=5)
            with controlled_image_settings():
                tool = self._tool(temp_path, fake=fake, auto_start=False)
                with patch.object(tool, "_ensure_server_running") as ensure:
                    result = tool.execute(prompt="黑猫", seed=3)

            self.assertIn("无法连接 ComfyUI", result)
            self.assertNotIn("自动启动失败", result)
            ensure.assert_not_called()

    def test_launch_command_is_hidden_and_targets_the_configured_home(self):
        with temporary_workdir() as temp_path:
            home = temp_path / "portable"
            (home / "python_embeded").mkdir(parents=True)
            (home / "ComfyUI").mkdir()
            python_exe = home / "python_embeded" / "python.exe"
            python_exe.write_bytes(b"")
            main_py = home / "ComfyUI" / "main.py"
            main_py.write_text("", encoding="utf-8")
            tool = self._tool(temp_path, fake=FakeComfySession(), home=str(home))
            tool._launch_log_dir = temp_path / "logs"
            calls = []

            def fake_popen(args, **kwargs):
                calls.append((args, kwargs))

            with patch.object(image_generation.subprocess, "Popen", fake_popen), \
                    patch.object(image_generation.time, "sleep", return_value=None), \
                    patch.object(tool, "_is_server_up", side_effect=[False, True]):
                error = tool._launch_server()

            self.assertEqual("", error)
            self.assertEqual(1, len(calls))
            args, kwargs = calls[0]
            self.assertEqual(str(python_exe), args[0])
            self.assertEqual(str(main_py), args[2])
            self.assertEqual("127.0.0.1", args[args.index("--listen") + 1])
            self.assertEqual("8188", args[args.index("--port") + 1])
            self.assertEqual(str(home), kwargs["cwd"])
            if os.name == "nt":
                self.assertTrue(kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)

    def test_launch_reports_a_missing_portable_home(self):
        with temporary_workdir() as temp_path:
            tool = self._tool(temp_path, fake=FakeComfySession(), home="")
            self.assertIn("IMAGE_GEN_COMFYUI_HOME", tool._launch_server())


class RunCliEventCallbackTests(unittest.TestCase):
    def test_run_cli_forwards_events_to_the_progress_callback(self):
        from agent import Agent

        agent = Agent.__new__(Agent)  # bypass model/tool construction
        agent.messages = []
        events = [
            {"type": "tool_call", "name": "generate_image", "args": {"prompt": "猫"}},
            {"type": "token", "content": "画好啦"},
            {"type": "done"},
        ]
        seen = []
        with patch.object(Agent, "run", return_value=iter(events)):
            result = agent.run_cli("画一只猫", on_event=seen.append)
        self.assertEqual("画好啦", result)
        self.assertEqual(["tool_call", "token", "done"], [event["type"] for event in seen])

    def test_run_cli_survives_a_failing_callback(self):
        from agent import Agent

        agent = Agent.__new__(Agent)
        agent.messages = []

        def exploding_callback(_event):
            raise RuntimeError("callback must never break a reply")

        with patch.object(
            Agent,
            "run",
            return_value=iter([{"type": "token", "content": "ok"}, {"type": "done"}]),
        ):
            result = agent.run_cli("hi", on_event=exploding_callback)
        self.assertEqual("ok", result)


if __name__ == "__main__":
    unittest.main()
