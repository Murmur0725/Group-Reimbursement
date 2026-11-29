import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.downloader import download_media, resolve_download_path, sanitize_filename


class DownloaderTests(unittest.TestCase):
    def test_sanitize_filename_keeps_supported_characters(self):
        self.assertEqual(sanitize_filename("发票:/test?.pdf"), "发票test.pdf")

    def test_resolve_download_path_avoids_collisions(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            first_path = resolve_download_path(directory, "64.pdf", "64.pdf")
            first_path.touch()
            second_path = resolve_download_path(directory, "64.pdf", "64.pdf")

        self.assertNotEqual(first_path, second_path)
        self.assertTrue(str(second_path.name).startswith("64.pdf_64"))

    def test_resolve_download_path_truncates_overlong_names(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            long_name = "dzfp_26442000012587581891_" + "广州市黄埔区云汇电子经营商行个体工商户" * 4 + ".pdf"
            path = resolve_download_path(directory, "40799adb-db7b-8056-9021-f94e66b13d8c", long_name)
            # macOS/Linux limit is 255 bytes per path component.
            self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertTrue(path.name.endswith(".pdf"))
            path.write_bytes(b"ok")
            self.assertTrue(path.exists())

    def test_download_media_works_inside_running_event_loop(self):
        async def fake_download(items, directory, max_concurrent=5):
            return [{"path": Path(directory) / "a.pdf", "type": "pdf"}]

        async def caller():
            with tempfile.TemporaryDirectory() as tmp:
                with patch("app.downloader.download_media_async", fake_download):
                    return download_media(
                        [{"url": "https://example.com/a.pdf", "id": "1", "name": "a.pdf"}],
                        tmp,
                    )

        result = asyncio.run(caller())
        self.assertEqual(result[0]["type"], "pdf")


if __name__ == "__main__":
    unittest.main()
