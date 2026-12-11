from io import BytesIO
from pathlib import Path
import itertools
import shutil
import unittest

from PIL import Image

from qq_adapter import QQAdapter, extract_image_segments, extract_reply_id
from vision_manager import VisionManager

# 用仓库内的临时目录，避免受系统 %TEMP% 与受限 ACL 的策略影响。
_TEMP_ROOT = Path(__file__).resolve().parent.parent / "test_tmp"
_COUNTER = itertools.count()


class FakeAdapter:
    def __init__(self, image_path: str):
        self.image_path = image_path
        self.get_image_calls = 0

    def get_image(self, file_id: str) -> dict:
        self.get_image_calls += 1
        return {"file": self.image_path} if file_id == "qq-file-id" else {}


class FakeVisionManager(VisionManager):
    """把读图接口替换成本地桩，专注验证缓存与编排逻辑。"""

    def __init__(self, root: Path, max_images: int = 3):
        super().__init__(
            cache_db=str(root / "vision.db"),
            cache_dir=str(root / "cache"),
            api_key="test-key",
            base_url="https://api.example.invalid",
            model="test-vl",
            max_images=max_images,
        )
        self.vision_calls = 0
        self.captured_urls: list[str] = []

    def _run_vision(self, data_urls: list[str]) -> tuple[str, bool]:
        self.vision_calls += 1
        self.captured_urls = list(data_urls)
        return "一张用于测试缓存的蓝色图片。", False


class VisionManagerTests(unittest.TestCase):
    def setUp(self):
        self.root = _TEMP_ROOT / f"case{next(_COUNTER)}"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self.image_path = self.root / "source.png"
        Image.new("RGB", (80, 40), "blue").save(self.image_path)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_onebot_segment_extractors(self):
        message = [
            {"type": "reply", "data": {"id": 123}},
            {"type": "text", "data": {"text": "看看"}},
            {"type": "image", "data": {"file": "qq-file-id", "url": "https://example/image"}},
        ]
        self.assertEqual(extract_reply_id(message), "123")
        self.assertEqual(extract_image_segments(message), [message[2]["data"]])

    def test_collects_and_deduplicates_replied_images(self):
        adapter = QQAdapter.__new__(QQAdapter)
        adapter.get_message = lambda message_id: {
            "message": [
                {"type": "image", "data": {"file": "current"}},
                {"type": "image", "data": {"file": "replied"}},
            ]
        }
        event = {
            "message": [
                {"type": "reply", "data": {"id": "42"}},
                {"type": "image", "data": {"file": "current"}},
            ]
        }

        images = adapter.collect_event_images(event, include_reply=True)

        self.assertEqual([item["file"] for item in images], ["current", "replied"])

    def test_analysis_is_cached_by_image_hash(self):
        manager = FakeVisionManager(self.root)
        adapter = FakeAdapter(str(self.image_path))
        segment = [{"file": "qq-file-id"}]

        first = manager.analyze(segment, adapter)
        second = manager.analyze(segment, adapter)

        self.assertIn("蓝色图片", first.prompt)
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(manager.vision_calls, 1)
        self.assertEqual(adapter.get_image_calls, 2)

    def test_image_is_sent_as_data_url_without_local_services(self):
        manager = FakeVisionManager(self.root)
        adapter = FakeAdapter(str(self.image_path))

        manager.analyze([{"file": "qq-file-id"}], adapter)

        self.assertEqual(len(manager.captured_urls), 1)
        self.assertTrue(manager.captured_urls[0].startswith("data:image/jpeg;base64,"))

    def test_extra_images_are_capped(self):
        manager = FakeVisionManager(self.root, max_images=2)
        adapter = FakeAdapter(str(self.image_path))
        segments = [{"file": "qq-file-id"} for _ in range(4)]

        result = manager.analyze(segments, adapter)

        self.assertEqual(manager.vision_calls, 1)
        self.assertEqual(len(manager.captured_urls), 2)
        self.assertTrue(any("只识别前 2 张" in warning for warning in result.warnings))

    def test_truncated_description_is_warned_and_not_cached(self):
        manager = FakeVisionManager(self.root)
        manager._run_vision = lambda urls: ("图片为", True)
        adapter = FakeAdapter(str(self.image_path))
        segment = [{"file": "qq-file-id"}]

        result = manager.analyze(segment, adapter)

        self.assertTrue(any("截断" in warning for warning in result.warnings))
        # 截断的残句不能进缓存，否则以后一直命中同一份残句。
        self.assertIsNone(manager._get_cached(result.image_hash))
        self.assertTrue(manager.analyze(segment, adapter).cached is False)

    def test_missing_api_key_is_reported(self):
        manager = FakeVisionManager(self.root)
        manager.api_key = ""

        result = manager.analyze([{"file": "qq-file-id"}], FakeAdapter(str(self.image_path)))

        self.assertEqual(result.prompt, "")
        self.assertTrue(any("VISION_API_KEY" in warning for warning in result.warnings))

    def test_status_reports_api_surface(self):
        manager = FakeVisionManager(self.root)

        status = manager.status()

        self.assertEqual(status["model"], "test-vl")
        self.assertEqual(status["api"], "https://api.example.invalid")
        self.assertFalse(status["online"])

    def test_normalize_resizes_large_edge(self):
        manager = FakeVisionManager(self.root)
        manager.max_edge = 128
        stream = BytesIO()
        Image.new("RGB", (640, 320), "white").save(stream, format="PNG")

        normalized, width, height, path = manager._normalize(stream.getvalue(), "resize")

        self.assertEqual((width, height), (128, 64))
        self.assertTrue(normalized.startswith(b"\xff\xd8"))
        self.assertTrue(Path(path).is_file())

    def test_rejects_invalid_image(self):
        manager = FakeVisionManager(self.root)
        with self.assertRaisesRegex(ValueError, "有效图片"):
            manager._normalize(b"not an image", "invalid")

    def test_rejects_loopback_image_url(self):
        with self.assertRaisesRegex(ValueError, "内网"):
            VisionManager._validate_public_url("http://127.0.0.1/private.png")


if __name__ == "__main__":
    unittest.main()
