"""Generate images through a local ComfyUI workflow."""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid

import requests

from config import (
    IMAGE_GEN_AUTO_START,
    IMAGE_GEN_COMFYUI_HOME,
    IMAGE_GEN_COMFYUI_URL,
    IMAGE_GEN_ENABLED,
    IMAGE_GEN_MAX_BYTES,
    IMAGE_GEN_MAX_EDGE,
    IMAGE_GEN_MAX_PIXELS,
    IMAGE_GEN_NEGATIVE_NODE,
    IMAGE_GEN_OUTPUT_DIR,
    IMAGE_GEN_OUTPUT_NODE,
    IMAGE_GEN_POSITIVE_NODE,
    IMAGE_GEN_QUEUE_WAIT,
    IMAGE_GEN_SAMPLER_NODE,
    IMAGE_GEN_SIZE_NODE,
    IMAGE_GEN_START_TIMEOUT,
    IMAGE_GEN_TIMEOUT,
    IMAGE_GEN_WORKFLOW_FILE,
)
from tools.base import Tool


_GENERATION_LOCK = threading.Lock()
# Only one caller may spawn ComfyUI; the others wait for the same server.
_START_LOCK = threading.Lock()
_START_FAILED_AT = 0.0
_START_FAILED_COOLDOWN = 60.0
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_LAUNCH_LOG_DIR = _PROJECT_ROOT / "tools" / "logs"


def _resolve_project_path(value: str) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else _PROJECT_ROOT / path).resolve()


class ImageGenerationTool(Tool):
    """Submit a parameterized API workflow to ComfyUI and download its image."""

    def __init__(
        self,
        *,
        base_url: str = IMAGE_GEN_COMFYUI_URL,
        workflow_file: str = IMAGE_GEN_WORKFLOW_FILE,
        output_dir: str = IMAGE_GEN_OUTPUT_DIR,
        enabled: bool = IMAGE_GEN_ENABLED,
        timeout: int = IMAGE_GEN_TIMEOUT,
        poll_interval: float = 1.0,
        auto_start: bool = IMAGE_GEN_AUTO_START,
        comfyui_home: str = IMAGE_GEN_COMFYUI_HOME,
        start_timeout: int = IMAGE_GEN_START_TIMEOUT,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.workflow_file = _resolve_project_path(workflow_file)
        self.output_dir = _resolve_project_path(output_dir)
        self.enabled = bool(enabled)
        self.timeout = max(10, int(timeout))
        self.poll_interval = max(0.01, float(poll_interval))
        self.auto_start = bool(auto_start)
        self.comfyui_home = str(comfyui_home or "").strip()
        self.start_timeout = max(30, int(start_timeout))
        self.session = session or requests.Session()
        self._launch_log_dir = _LAUNCH_LOG_DIR

    def _server_address(self) -> tuple[str, int]:
        parsed = urllib.parse.urlparse(self.base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return host, port

    def _is_server_up(self, timeout: float = 2.0) -> bool:
        host, port = self._server_address()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def _portable_paths(self) -> tuple[Path, Path] | None:
        if not self.comfyui_home:
            return None
        home = Path(self.comfyui_home).expanduser()
        python_exe = home / "python_embeded" / "python.exe"
        main_py = home / "ComfyUI" / "main.py"
        if python_exe.is_file() and main_py.is_file():
            return python_exe, main_py
        return None

    def _launch_server(self) -> str:
        """Spawn the local portable ComfyUI hidden; return "" once it accepts connections."""
        paths = self._portable_paths()
        if paths is None:
            return (
                "未找到可自动启动的 ComfyUI：请把 .env 的 IMAGE_GEN_COMFYUI_HOME 指向"
                "便携版根目录（里面有 python_embeded\\python.exe 和 ComfyUI\\main.py）"
            )
        python_exe, main_py = paths
        host, port = self._server_address()
        args = [
            str(python_exe),
            "-s",
            str(main_py),
            "--listen",
            host,
            "--port",
            str(port),
            "--preview-method",
            "none",
        ]
        env = dict(os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        stdout_handle = None
        stderr_handle = None
        try:
            self._launch_log_dir.mkdir(parents=True, exist_ok=True)
            stdout_handle = open(self._launch_log_dir / "comfyui.out.log", "ab")
            stderr_handle = open(self._launch_log_dir / "comfyui.err.log", "ab")
        except OSError:
            for handle in (stdout_handle, stderr_handle):
                if handle is not None:
                    handle.close()
            stdout_handle = stderr_handle = None
        try:
            subprocess.Popen(
                args,
                cwd=str(Path(self.comfyui_home).expanduser()),
                env=env,
                stdout=stdout_handle or subprocess.DEVNULL,
                stderr=stderr_handle or subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
            )
        except OSError as exc:
            return f"启动 ComfyUI 失败：{exc}"
        finally:
            for handle in (stdout_handle, stderr_handle):
                if handle is not None:
                    handle.close()
        deadline = time.monotonic() + self.start_timeout
        while time.monotonic() < deadline:
            if self._is_server_up(timeout=1.0):
                return ""
            time.sleep(1.0)
        return f"等待 ComfyUI 就绪超时（{self.start_timeout} 秒）"

    def _ensure_server_running(self) -> str:
        """Start ComfyUI at most once per cooldown; return "" when it is reachable."""
        global _START_FAILED_AT
        with _START_LOCK:
            if self._is_server_up():
                return ""
            if time.monotonic() - _START_FAILED_AT < _START_FAILED_COOLDOWN:
                return "ComfyUI 刚启动失败过，请稍后再试或手动启动"
            print(
                "[ImageGeneration] ComfyUI 未响应，正在自动启动："
                f"{self.comfyui_home or '(未配置 IMAGE_GEN_COMFYUI_HOME)'}"
            )
            error = self._launch_server()
            if error:
                _START_FAILED_AT = time.monotonic()
                print(f"[ImageGeneration] 自动启动失败：{error}")
            else:
                print("[ImageGeneration] ComfyUI 已就绪")
            return error

    def _submit_workflow(self, workflow: dict) -> str:
        response = self.session.post(
            f"{self.base_url}/prompt",
            json={"prompt": workflow, "client_id": uuid.uuid4().hex},
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        prompt_id = str(payload.get("prompt_id", ""))
        if not prompt_id:
            detail = payload.get("error") or payload.get("node_errors") or payload
            raise RuntimeError(f"ComfyUI 拒绝了工作流：{detail}")
        return prompt_id

    @property
    def name(self) -> str:
        return "generate_image"

    @property
    def description(self) -> str:
        return (
            "使用本机 ComfyUI 的 Z-Image 模型生成一张新图片。"
            "当用户说画、生成、绘制、设计一张图片时使用；搜索现成图片或表情包不要使用。"
            "成功结果包含 path、qq_cq_code 和 prompt_id。QQ 回复必须原样插入 qq_cq_code；"
            "桌面端只需自然说明图片已生成，不要输出本地路径或 CQ 码。"
        )

    @property
    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "完整、具体的图片生成提示词，可使用中文或英文。",
                    "minLength": 1,
                    "maxLength": 3000,
                },
                "negative_prompt": {
                    "type": "string",
                    "description": "不希望出现的内容；不确定时可省略。",
                    "maxLength": 1200,
                },
                "width": {
                    "type": "integer",
                    "description": "图片宽度，建议 768 或 1024。",
                    "minimum": 512,
                    "maximum": IMAGE_GEN_MAX_EDGE,
                    "default": 1024,
                },
                "height": {
                    "type": "integer",
                    "description": "图片高度，建议 768 或 1024。",
                    "minimum": 512,
                    "maximum": IMAGE_GEN_MAX_EDGE,
                    "default": 1024,
                },
                "seed": {
                    "type": "integer",
                    "description": "随机种子；省略或传 -1 时自动随机。",
                    "minimum": -1,
                    "maximum": 999999999999999,
                    "default": -1,
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        }

    @staticmethod
    def _rounded_dimension(value: int) -> int:
        return max(512, min(IMAGE_GEN_MAX_EDGE, (int(value) // 64) * 64))

    def _load_workflow(self) -> dict:
        if not self.workflow_file.is_file():
            raise FileNotFoundError(f"ComfyUI API 工作流不存在：{self.workflow_file}")
        with self.workflow_file.open("r", encoding="utf-8") as handle:
            workflow = json.load(handle)
        if not isinstance(workflow, dict):
            raise ValueError("ComfyUI API 工作流格式无效")
        return workflow

    def _prepare_workflow(
        self,
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        seed: int,
    ) -> dict:
        workflow = deepcopy(self._load_workflow())
        required = {
            IMAGE_GEN_POSITIVE_NODE,
            IMAGE_GEN_NEGATIVE_NODE,
            IMAGE_GEN_SAMPLER_NODE,
            IMAGE_GEN_SIZE_NODE,
            IMAGE_GEN_OUTPUT_NODE,
        }
        missing = sorted(node for node in required if node not in workflow)
        if missing:
            raise ValueError(f"ComfyUI 工作流缺少节点：{', '.join(missing)}")
        workflow[IMAGE_GEN_POSITIVE_NODE]["inputs"]["text"] = prompt
        workflow[IMAGE_GEN_NEGATIVE_NODE]["inputs"]["text"] = negative_prompt
        workflow[IMAGE_GEN_SAMPLER_NODE]["inputs"]["seed"] = seed
        workflow[IMAGE_GEN_SIZE_NODE]["inputs"]["width"] = width
        workflow[IMAGE_GEN_SIZE_NODE]["inputs"]["height"] = height
        workflow[IMAGE_GEN_SIZE_NODE]["inputs"]["batch_size"] = 1
        workflow[IMAGE_GEN_OUTPUT_NODE]["inputs"]["filename_prefix"] = "Unnameko_ZImage"
        return workflow

    @staticmethod
    def _execution_error(record: dict) -> str:
        status = record.get("status", {}) if isinstance(record, dict) else {}
        if status.get("status_str") != "error":
            return ""
        messages = status.get("messages", [])
        for item in reversed(messages if isinstance(messages, list) else []):
            if isinstance(item, (list, tuple)) and len(item) > 1 and isinstance(item[1], dict):
                detail = item[1].get("exception_message") or item[1].get("exception_type")
                if detail:
                    return str(detail)
        return "ComfyUI 执行工作流失败"

    def _wait_for_image(self, prompt_id: str, deadline: float) -> dict:
        while time.monotonic() < deadline:
            response = self.session.get(
                f"{self.base_url}/history/{prompt_id}", timeout=15
            )
            response.raise_for_status()
            payload = response.json()
            record = payload.get(prompt_id) if isinstance(payload, dict) else None
            if isinstance(record, dict):
                error = self._execution_error(record)
                if error:
                    raise RuntimeError(error)
                outputs = record.get("outputs", {})
                preferred = outputs.get(IMAGE_GEN_OUTPUT_NODE, {}) if isinstance(outputs, dict) else {}
                candidates = preferred.get("images", []) if isinstance(preferred, dict) else []
                if not candidates and isinstance(outputs, dict):
                    candidates = [
                        image
                        for output in outputs.values()
                        if isinstance(output, dict)
                        for image in output.get("images", [])
                        if isinstance(image, dict)
                    ]
                if candidates and isinstance(candidates[0], dict):
                    return candidates[0]
            time.sleep(self.poll_interval)
        raise TimeoutError(f"ComfyUI 生图超过 {self.timeout} 秒仍未完成")

    def _download_image(self, image: dict) -> Path:
        filename = str(image.get("filename", ""))
        if not filename:
            raise RuntimeError("ComfyUI 返回结果中没有图片文件名")
        response = self.session.get(
            f"{self.base_url}/view",
            params={
                "filename": filename,
                "subfolder": str(image.get("subfolder", "")),
                "type": str(image.get("type", "output")),
            },
            timeout=30,
        )
        response.raise_for_status()
        image_bytes = response.content
        if not image_bytes:
            raise RuntimeError("ComfyUI 返回了空图片")
        if len(image_bytes) > IMAGE_GEN_MAX_BYTES:
            raise RuntimeError(f"生成图片超过 {IMAGE_GEN_MAX_BYTES // 1024 // 1024} MB")
        content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].lower()
        suffixes = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
        suffix = suffixes.get(content_type, Path(filename).suffix.lower())
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise RuntimeError(f"ComfyUI 返回的不是受支持的图片：{content_type or suffix}")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / f"zimage_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}{suffix}"
        with target.open("wb") as handle:
            handle.write(image_bytes)
        return target.resolve()

    def execute(
        self,
        prompt: str,
        negative_prompt: str = "blurry, low quality, distorted, bad anatomy, watermark",
        width: int = 1024,
        height: int = 1024,
        seed: int = -1,
    ) -> str:
        if not self.enabled:
            return "Error: ComfyUI 生图功能未启用"
        clean_prompt = " ".join(str(prompt or "").split()).strip()
        if not clean_prompt:
            return "Error: 生图提示词不能为空"
        if len(clean_prompt) > 3000:
            return "Error: 生图提示词不能超过 3000 个字符"
        clean_negative = " ".join(str(negative_prompt or "").split()).strip()[:1200]
        width = self._rounded_dimension(width)
        height = self._rounded_dimension(height)
        if width * height > IMAGE_GEN_MAX_PIXELS:
            return f"Error: 图片像素过大，最多允许 {IMAGE_GEN_MAX_PIXELS} 像素"
        seed = int(seed)
        if seed < 0:
            seed = secrets.randbelow(999999999999999)

        if not _GENERATION_LOCK.acquire(timeout=max(1, IMAGE_GEN_QUEUE_WAIT)):
            return "Error: 另一张图片仍在生成，请稍后再试"
        try:
            workflow = self._prepare_workflow(
                clean_prompt, clean_negative, width, height, seed
            )
            try:
                prompt_id = self._submit_workflow(workflow)
            except requests.ConnectionError:
                # The local service is not running: start it once, then retry.
                if not self.auto_start:
                    raise
                start_error = self._ensure_server_running()
                if start_error:
                    return f"Error: 无法连接 ComfyUI，自动启动失败：{start_error}"
                prompt_id = self._submit_workflow(workflow)
            deadline = time.monotonic() + self.timeout
            image = self._wait_for_image(prompt_id, deadline)
            target = self._download_image(image)
            cq_path = target.as_posix()
            return json.dumps(
                {
                    "ok": True,
                    "kind": "generated_image",
                    "path": str(target),
                    "qq_cq_code": f"[CQ:image,file={cq_path}]",
                    "prompt_id": prompt_id,
                    "width": width,
                    "height": height,
                    "seed": seed,
                    "instruction": "QQ 回复原样插入 qq_cq_code；桌面回复不要显示路径或 CQ 码。",
                },
                ensure_ascii=False,
            )
        except requests.RequestException as exc:
            return f"Error: 无法连接 ComfyUI：{exc}"
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            return f"Error: {exc}"
        finally:
            _GENERATION_LOCK.release()
