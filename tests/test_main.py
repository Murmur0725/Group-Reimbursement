import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from app.invoice_to_delivery import (
    DEFAULT_CATEGORY,
    DEFAULT_RECEIVER,
    default_delivery_excel_path,
    generate_delivery_excel,
)
from app.main import interactive_menu, should_start_web
from app.services.cli_batch import process_fapiao


def _create_sample_invoice_pdf(
    path: Path,
    invoice_no: str = "26952000002857384276",
    item_line: str = "*化学试剂*琼脂糖 100g 瓶 2.0 150.00 300.00 13% 39.00",
) -> None:
    """Create a minimal Chinese invoice PDF suitable for invoice_parser."""
    _CJK_FONT = "STSong-Light"
    pdfmetrics.registerFont(UnicodeCIDFont(_CJK_FONT))

    pdf_canvas = canvas.Canvas(str(path))
    pdf_canvas.setFont(_CJK_FONT, 10)
    lines = [
        "电子发票",
        f"发票号码：{invoice_no}",
        "开票日期：2024 年 05 月 20 日",
        "购 名称：南方科技大学",
        "销 名称：深圳实验耗材有限公司 统一社会信用代码",
        "项目名称 规格型号 单位 数量 单价 金额 税率 税额",
        item_line,
        "合 计 300.00 39.00",
    ]
    y = 800
    for line in lines:
        pdf_canvas.drawString(50, y, line)
        y -= 15
    pdf_canvas.save()


class InteractiveMenuTests(unittest.TestCase):
    def test_menu_returns_pdf_for_number_one(self):
        with patch("builtins.input", return_value="1"):
            result = interactive_menu()
        self.assertEqual(result, ["pdf"])

    def test_menu_returns_fapiao_by_name(self):
        with patch("builtins.input", return_value="fapiao"):
            result = interactive_menu()
        self.assertEqual(result, ["fapiao"])

    def test_menu_returns_clear_data_sentinel(self):
        with patch("builtins.input", return_value="clear-data"):
            result = interactive_menu()
        self.assertEqual(result, "__clear_data__")

    def test_menu_returns_web_by_number_seven(self):
        with patch("builtins.input", return_value="7"):
            result = interactive_menu()
        self.assertEqual(result, ["web"])

    def test_menu_returns_none_for_quit(self):
        with patch("builtins.input", return_value="quit"):
            result = interactive_menu()
        self.assertIsNone(result)

    def test_menu_retries_on_invalid_input(self):
        with patch("builtins.input", side_effect=["invalid", "download"]):
            result = interactive_menu()
        self.assertEqual(result, ["download"])

    def test_should_start_web_accepts_aliases(self):
        self.assertTrue(should_start_web(["web"]))
        self.assertTrue(should_start_web(["server"]))
        self.assertTrue(should_start_web(["backend"]))
        self.assertFalse(should_start_web(["pdf"]))


class MainFapiaoTests(unittest.TestCase):
    def test_process_fapiao_saves_pdfs_and_excel_uses_batch_paths_only(self):
        """CLI fapiao saves PDFs; Excel is generated once from those paths, not the whole folder."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            data_dir = base_dir / "data"
            fapiao_dir = data_dir / "fapiao"
            download_dir = base_dir / "downloads"
            fapiao_dir.mkdir(parents=True)
            download_dir.mkdir(parents=True)

            leftover = fapiao_dir / "old_invoice.pdf"
            _create_sample_invoice_pdf(
                leftover,
                invoice_no="26952000000000000001",
                item_line="*化学试剂*旧目录发票 100g 瓶 1.0 10.00 10.00 13% 1.30",
            )

            fake_pdf = download_dir / "sample_invoice.pdf"
            _create_sample_invoice_pdf(fake_pdf)

            settings = MagicMock()
            settings.data_dir = data_dir
            settings.fapiao_dir = fapiao_dir
            settings.notion_token = None

            saved = process_fapiao(
                [{"type": "pdf", "path": fake_pdf}],
                settings,
                "page-id",
            )

            self.assertEqual(len(saved), 1)
            self.assertTrue(any(fapiao_dir.glob("*.pdf")))
            self.assertFalse(any(fapiao_dir.glob("发票发货单整理_*.xlsx")))

            expected_excel = default_delivery_excel_path(fapiao_dir)
            result = generate_delivery_excel(
                fapiao_dir,
                expected_excel,
                pdf_paths=saved,
            )
            self.assertTrue(result.path.exists())
            self.assertEqual(result.item_count, 1)

            workbook = openpyxl.load_workbook(expected_excel)
            worksheet = workbook.active
            names = [row[3] for row in worksheet.iter_rows(min_row=2, values_only=True)]
            self.assertTrue(any("琼脂糖" in str(name) for name in names))
            self.assertFalse(any("旧目录发票" in str(name) for name in names))

            receiver_col = None
            category_col = None
            for idx, cell in enumerate(worksheet[1]):
                if cell.value == "*收货人":
                    receiver_col = idx
                if cell.value == "*产品分类":
                    category_col = idx
            self.assertIsNotNone(receiver_col)
            self.assertIsNotNone(category_col)
            for row in worksheet.iter_rows(min_row=2, values_only=True):
                self.assertEqual(row[receiver_col], DEFAULT_RECEIVER)
                self.assertEqual(row[category_col], DEFAULT_CATEGORY)

    def test_generate_delivery_excel_removes_old_delivery_files(self):
        """When a new delivery-order Excel is generated, old ones are removed."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            data_dir = base_dir / "data"
            fapiao_dir = data_dir / "fapiao"
            download_dir = base_dir / "downloads"
            fapiao_dir.mkdir(parents=True)
            download_dir.mkdir(parents=True)

            fake_pdf = download_dir / "sample_invoice.pdf"
            _create_sample_invoice_pdf(fake_pdf)

            old_excel = fapiao_dir / "发票发货单整理_2026-06-22_11-29-31.xlsx"
            old_csv = fapiao_dir / "发票发货单整理_2026-06-22_11-45-08.csv"
            old_excel.write_bytes(b"fake excel")
            old_csv.write_text("课题号,商品名称\nY01656113,test")

            unrelated = fapiao_dir / "some_notes.txt"
            unrelated.write_text("keep me")

            settings = MagicMock()
            settings.data_dir = data_dir
            settings.fapiao_dir = fapiao_dir
            settings.notion_token = None

            saved = process_fapiao(
                [{"type": "pdf", "path": fake_pdf}],
                settings,
                "page-id",
            )

            self.assertEqual(len(saved), 1)
            self.assertTrue(old_excel.exists())
            self.assertTrue(old_csv.exists())

            generate_delivery_excel(
                fapiao_dir,
                default_delivery_excel_path(fapiao_dir),
                pdf_paths=saved,
            )

            self.assertFalse(old_excel.exists())
            self.assertFalse(old_csv.exists())
            self.assertTrue(unrelated.exists())
            self.assertTrue(any(fapiao_dir.glob("发票发货单整理_*.xlsx")))


if __name__ == "__main__":
    unittest.main()
