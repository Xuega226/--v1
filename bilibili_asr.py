#!/usr/bin/env python3
"""B站视频本地语音转写 —— 给没有 B站字幕的视频做内容兜底。

很多视频没有人工 CC、也没有 B站 AI 字幕（实测热门视频里也常见），这时摘要
只能看标题/简介，容易变成“简介总结”。本模块在**没有字幕**时下载视频音频，
用本机 faster-whisper 模型转写成文字，再交给正常总结提示词使用。

设计边界：
    - 依赖与模型已随项目提供（`whisper_models/small` 是 CTranslate2 格式），
      没有新增 pip 依赖；`faster_whisper` 只在真正需要转写时才导入。
    - 默认只转写前 `max_seconds` 秒（默认 600 秒），避免长视频拖慢 QQ 回复。
    - 模型加载失败、下载失败、转写异常都只返回空字符串，静默退回标题/简介，
      绝不影响原有的分享回复链路。
    - 转写结果只作为模型素材，不直接发到群里；可能包含识别错字。
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time

import requests

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class AudioTranscriber:
    """懒加载的本地语音转写器；失败时全部降级为空文本。"""

    def __init__(
        self,
        model_dir: str,
        *,
        device: str = "auto",
        compute_type: str = "",
        max_seconds: int = 600,
        max_chars: int = 4000,
        timeout: int = 120,
    ):
        model_dir = str(model_dir or "").strip()
        if model_dir and not os.path.isabs(model_dir):
            model_dir = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), model_dir
            )
        self.model_dir = model_dir
        self.device = str(device or "auto").strip().lower()
        self.compute_type = str(compute_type or "").strip()
        self.max_seconds = max(30, int(max_seconds))
        self.max_chars = max(200, int(max_chars))
        self.timeout = max(10, int(timeout))
        self._model = None
        self._loaded_device = ""
        self._model_lock = threading.Lock()
        self._run_lock = threading.Lock()

    @property
    def available(self) -> bool:
        if not self.model_dir or not os.path.isdir(self.model_dir):
            return False
        return os.path.isfile(os.path.join(self.model_dir, "model.bin"))

    def describe(self) -> str:
        if not self.available:
            return "未找到本地 Whisper 模型"
        if self._loaded_device:
            return self._loaded_device
        return "模型待加载"

    # ── 模型 ──

    def _load_model(self):
        if self._model is not None:
            return self._model
        if not self.available:
            raise RuntimeError(f"Whisper 模型目录不可用：{self.model_dir}")
        with self._model_lock:
            if self._model is not None:
                return self._model
            from faster_whisper import WhisperModel

            attempts: list[tuple[str, str]] = []
            if self.device in ("auto", "cuda"):
                attempts.append(("cuda", self.compute_type or "float16"))
            if self.device in ("auto", "cpu"):
                attempts.append(("cpu", self.compute_type or "int8"))
            if self.device not in ("auto", "cuda", "cpu"):
                attempts.append((self.device, self.compute_type or "int8"))
            errors: list[str] = []
            for device, compute_type in attempts:
                try:
                    print(f"[BiliASR] 正在加载 Whisper 模型（{device}/{compute_type}）…")
                    model = WhisperModel(
                        self.model_dir, device=device, compute_type=compute_type
                    )
                    self._model = model
                    self._loaded_device = f"{device}/{compute_type}"
                    print(f"[BiliASR] Whisper 模型已加载：{self._loaded_device}")
                    return model
                except Exception as exc:  # noqa: BLE001 - 换下一个设备再试
                    errors.append(f"{device}/{compute_type}: {type(exc).__name__}")
                    print(f"[BiliASR] 模型加载失败（{device}/{compute_type}）：{exc}")
            raise RuntimeError("Whisper 模型加载失败：" + "；".join(errors))

    # ── 转写 ──

    def transcribe_url(
        self,
        audio_url: str,
        *,
        referer: str = "",
        session: requests.Session | None = None,
    ) -> str:
        """下载音频并转写；任何失败都返回空字符串。"""
        if not audio_url:
            return ""
        if not self.available:
            print("[BiliASR] 没有可用的本地 Whisper 模型，跳过转写")
            return ""
        tmpdir = tempfile.mkdtemp(prefix="bili_asr_")
        path = os.path.join(tmpdir, "audio.m4s")
        try:
            headers = {
                "User-Agent": _USER_AGENT,
                "Referer": referer or "https://www.bilibili.com/",
            }
            getter = session.get if session is not None else requests.get
            response = getter(audio_url, headers=headers, timeout=self.timeout)
            if response.status_code != 200:
                print(f"[BiliASR] 音频下载失败：HTTP {response.status_code}")
                return ""
            with open(path, "wb") as file:
                file.write(response.content)
            return self.transcribe_file(path)
        except requests.RequestException as exc:
            print(f"[BiliASR] 音频下载失败：{type(exc).__name__}")
            return ""
        except Exception as exc:  # noqa: BLE001 - 转写失败不影响主链路
            print(f"[BiliASR] 转写异常：{type(exc).__name__}: {exc}")
            return ""
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def transcribe_file(self, path: str) -> str:
        """转写本地音频文件；返回清理后的文本（可能被截断）。"""
        if not path or not os.path.isfile(path):
            return ""
        with self._run_lock:
            model = self._load_model()
            from faster_whisper import decode_audio

            started = time.time()
            audio = decode_audio(path, sampling_rate=16000)
            limit = self.max_seconds * 16000
            if len(audio) > limit:
                audio = audio[:limit]
            segments, _info = model.transcribe(
                audio,
                language="zh",
                vad_filter=True,
                beam_size=1,
                condition_on_previous_text=False,
            )
            raw = " ".join(str(segment.text or "") for segment in segments)
            text = self._clip(self._clean(raw), self.max_chars)
            print(
                f"[BiliASR] 转写完成：{len(audio) / 16000:.0f}s 音频，"
                f"{len(text)} 字，用时 {time.time() - started:.1f}s"
            )
            return text

    # ── 文本处理 ──

    @staticmethod
    def _clean(text: str) -> str:
        return re.sub(r"\s+", " ", str(text or "")).strip()

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        window = text[:limit]
        cut = max(window.rfind(mark) for mark in "。！？!?；;")
        if cut >= limit // 2:
            return window[: cut + 1].strip()
        return window[: max(1, limit - 1)].rstrip() + "…"
