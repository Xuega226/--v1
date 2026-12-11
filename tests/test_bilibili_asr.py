"""B站无字幕视频本地转写器的轻量测试（不加载真实 Whisper 模型、不联网）。"""

import os
import tempfile
import unittest

from bilibili_asr import AudioTranscriber


class AudioTranscriberTests(unittest.TestCase):
    def test_available_requires_model_bin(self):
        with tempfile.TemporaryDirectory(prefix="asr_test_") as directory:
            transcriber = AudioTranscriber(directory)
            self.assertFalse(transcriber.available)
            self.assertIn("未找到", transcriber.describe())

            with open(os.path.join(directory, "model.bin"), "wb") as file:
                file.write(b"fake")
            self.assertTrue(transcriber.available)
            self.assertIn("模型待加载", transcriber.describe())

    def test_missing_model_returns_empty_instead_of_raising(self):
        with tempfile.TemporaryDirectory(prefix="asr_test_") as directory:
            transcriber = AudioTranscriber(directory)
            self.assertEqual(
                transcriber.transcribe_url("https://example.com/audio.m4s"), ""
            )

    def test_text_clean_and_clip(self):
        self.assertEqual(AudioTranscriber._clean("  第一行\n第二行  "), "第一行 第二行")
        text = "好" * 30 + "。" + "坏" * 30
        clipped = AudioTranscriber._clip(text, 40)
        self.assertLessEqual(len(clipped), 40)
        self.assertTrue(clipped.endswith("。"))
        # 截断点附近没有标点时补省略号
        clipped = AudioTranscriber._clip("啊" * 100, 40)
        self.assertEqual(len(clipped), 40)
        self.assertTrue(clipped.endswith("…"))

    def test_relative_model_dir_resolves_to_project_root(self):
        transcriber = AudioTranscriber("./whisper_models/small")
        self.assertTrue(os.path.isabs(transcriber.model_dir))
        self.assertTrue(transcriber.available)


if __name__ == "__main__":
    unittest.main()
