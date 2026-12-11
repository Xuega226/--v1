import os
import uuid
from pathlib import Path

import requests
from tools.base import Tool
from config import QQ_BOT_TTS_DIR, GPT_SOVITS_API, GPT_SOVITS_REF_AUDIO, GPT_SOVITS_PROMPT_TEXT
from gpu_coordinator import gpu_task


# 由本文件位置推导项目根目录与 TTS 服务工作目录，解析结果不依赖调用进程的
# 当前工作目录。GPT-SoVITS 的两个启动入口（start_tts.bat 与
# module/Unnameko/Private/Actions.ps1）都会先切到 <项目根>\GPT-SoVITS 再启动
# api_v2.py，而机器人由 watchdog 以 <项目根> 为工作目录启动，所以配置里的
# 相对路径必须在这里解析成绝对路径再发给 /tts。
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TTS_SERVICE_DIR = PROJECT_ROOT / "GPT-SoVITS"


def _clean_ref_audio_value(configured) -> str:
    raw = str(configured or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    return raw


def ref_audio_candidates(configured):
    """按“绝对路径 → 项目根目录 → TTS 服务工作目录”列出候选路径。"""
    path = Path(_clean_ref_audio_value(configured)).expanduser()
    if path.is_absolute():
        return [path]
    return [PROJECT_ROOT / path, TTS_SERVICE_DIR / path]


def resolve_ref_audio_path(configured):
    """把 GPT_SOVITS_REF_AUDIO 解析成 TTS 服务可访问的绝对路径。

    绝对配置原样核对；相对配置先按项目根目录、再按 GPT-SoVITS 服务工作目录
    查找现有文件，返回统一为绝对路径。找不到现有文件时返回 None。
    """
    for candidate in ref_audio_candidates(configured):
        if candidate.is_file():
            return candidate.resolve()
    return None


def _missing_ref_audio_message(configured) -> str:
    original = _clean_ref_audio_value(configured)
    checked = "\n".join(f"  - {candidate}" for candidate in ref_audio_candidates(original))
    return (
        f"Error: 参考音频不存在。配置项 GPT_SOVITS_REF_AUDIO 的原配置路径为: {original}\n"
        f"已检查以下位置：\n{checked}\n"
        "请把参考音频放到上述任一位置，或在 .env 中把 GPT_SOVITS_REF_AUDIO "
        "改成指向现有文件的绝对路径后重试。"
    )


class TTSTool(Tool):
    name = "tts"
    description = "把要说给对方听的回答转成语音文件。适合用 QQ 语音（record）回复时调用：先组织好真正要回答的内容，再把它作为 text 传入，不要复述用户的问题。生成后请在回复中用 [CQ:record,file=绝对路径] 发送。"
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "要转换成语音的回答内容，应当是你要说给对方听的话本身。用户请求语音回答或测试语音功能时，传回答而不是用户问题原句或其改写；只有用户明确要求朗读、复述、配音其文字时才传那段文字原文。",
            },
        },
        "required": ["text"],
    }

    def execute(self, text: str) -> str:
        if not GPT_SOVITS_REF_AUDIO or not GPT_SOVITS_PROMPT_TEXT:
            return "Error: 语音克隆未配置，请在 .env 中设置 GPT_SOVITS_REF_AUDIO 和 GPT_SOVITS_PROMPT_TEXT"

        ref_audio_path = resolve_ref_audio_path(GPT_SOVITS_REF_AUDIO)
        if ref_audio_path is None:
            return _missing_ref_audio_message(GPT_SOVITS_REF_AUDIO)

        os.makedirs(QQ_BOT_TTS_DIR, exist_ok=True)
        filename = f"tts_{uuid.uuid4().hex[:8]}.wav"
        output_path = os.path.abspath(os.path.join(QQ_BOT_TTS_DIR, filename))

        try:
            with gpu_task("语音生成", wait_seconds=300):
                resp = requests.get(
                    f"{GPT_SOVITS_API}/tts",
                    params={
                        "text": text,
                        "text_lang": "zh",
                        "ref_audio_path": str(ref_audio_path),
                        "prompt_text": GPT_SOVITS_PROMPT_TEXT,
                        "prompt_lang": "zh",
                        "text_split_method": "cut1",
                        "media_type": "wav",
                    },
                    timeout=300,
                )

            if resp.status_code == 200:
                with open(output_path, "wb") as f:
                    f.write(resp.content)
                return (
                    f"语音已生成: {filename}\n"
                    f"请在回复中发送: [CQ:record,file={output_path}]\n"
                    f"文字内容: {text}"
                )
            else:
                return f"Error: TTS 生成失败: {resp.text[:200]}"
        except Exception as e:
            return f"Error: TTS 服务不可用: {e}"
