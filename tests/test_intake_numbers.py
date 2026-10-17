import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import openpyxl
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, ReimbursementRecord
from app.invoice_to_delivery import generate_delivery_excel
from app.services.operations import (
    format_invoice_number_value,
    generate_fapiao_delivery_from_records,
    read_invoice_numbers_from_records,
    write_invoice_numbers,
)


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _create_sample_invoice_pdf(path: Path, invoice_no: str = "26952000002857384276") -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf_canvas = canvas.Canvas(str(path))
    pdf_canvas.setFont("STSong-Light", 10)
    pdf_canvas.drawString(50, 800, f"发票号码：{invoice_no}")
    pdf_canvas.save()


def _create_full_invoice_pdf(
    path: Path,
    invoice_no: str = "26952000002857384276",
    item_line: str = "*化学试剂*琼脂糖 100g 瓶 2.0 150.00 300.00 13% 39.00",
) -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf_canvas = canvas.Canvas(str(path))
    pdf_canvas.setFont("STSong-Light", 10)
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


class IntakeInvoiceNumberTests(unittest.TestCase):
    def test_format_joins_unique_invoice_numbers(self):
        self.assertEqual(
            format_invoice_number_value(["26952000002857384276", "26952000002857384276", "26952000000000000001"]),
            "26952000002857384276 / 26952000000000000001",
        )

    def test_write_invoice_numbers_updates_local_record_and_notion(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add(
            ReimbursementRecord(
                notion_page_id="page-1",
                title="试剂",
                status="2-申请入库清单中",
                content_hash="old",
                first_synced_at=now,
                last_synced_at=now,
            )
        )
        session.commit()

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "invoice.pdf"
            _create_sample_invoice_pdf(pdf_path)
            notion = MagicMock()
            settings = SimpleNamespace(
                notion_token="token",
                number_property_name="编号",
            )
            value = write_invoice_numbers(
                "page-1",
                [pdf_path],
                session=session,
                settings=settings,
                notion=notion,
            )

        self.assertEqual(value, "26952000002857384276")
        record = session.get(ReimbursementRecord, 1)
        self.assertEqual(record.number, "26952000002857384276")
        notion.pages.update.assert_called_once()
        payload = notion.pages.update.call_args.kwargs["properties"]["编号"]
        self.assertEqual(payload["rich_text"][0]["text"]["content"], "26952000002857384276")

    def test_generate_fapiao_delivery_writes_invoice_number(self):
        session = _session()
        now = datetime(2026, 9, 13)
        record = ReimbursementRecord(
            notion_page_id="page-1",
            title="试剂",
            status="2-申请入库清单中",
            content_hash="old",
            first_synced_at=now,
            last_synced_at=now,
        )
        session.add(record)
        session.commit()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            _create_sample_invoice_pdf(invoice_pdf)
            settings = SimpleNamespace(
                notion_token="token",
                notion_page_id="db-id",
                number_property_name="编号",
                files_property_name="文件和媒体",
                download_dir=tmp_path / "downloads",
                fapiao_dir=tmp_path / "fapiao",
                output_dir=tmp_path / "output_pdfs",
                data_dir=tmp_path,
            )
            settings.download_dir.mkdir()
            settings.fapiao_dir.mkdir()
            notion = MagicMock()

            with (
                patch("app.services.operations.init_config"),
                patch("app.services.operations.load_settings", return_value=settings),
                patch("app.services.operations.create_client", return_value=notion),
                patch(
                    "app.services.operations._attachments_for_record",
                    return_value=[{"url": "https://example.com/invoice.pdf", "name": "invoice.pdf"}],
                ),
                patch(
                    "app.services.operations.download_media",
                    return_value=[{"type": "pdf", "path": invoice_pdf}],
                ),
            ):
                result = generate_fapiao_delivery_from_records(session, [record])

        self.assertIn("发票号写入编号", result.message)
        self.assertTrue(result.files)
        session.refresh(record)
        self.assertEqual(record.number, "26952000002857384276")

    def test_read_invoice_numbers_writes_number_without_excel(self):
        session = _session()
        now = datetime(2026, 9, 13)
        record = ReimbursementRecord(
            notion_page_id="page-1",
            title="试剂",
            status="2-申请入库清单中",
            content_hash="old",
            first_synced_at=now,
            last_synced_at=now,
        )
        session.add(record)
        session.commit()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            _create_sample_invoice_pdf(invoice_pdf)
            settings = SimpleNamespace(
                notion_token="token",
                notion_page_id="db-id",
                number_property_name="编号",
                files_property_name="文件和媒体",
                download_dir=tmp_path / "downloads",
                fapiao_dir=tmp_path / "fapiao",
                output_dir=tmp_path / "output_pdfs",
                data_dir=tmp_path,
            )
            settings.download_dir.mkdir()
            settings.fapiao_dir.mkdir()
            notion = MagicMock()

            with (
                patch("app.services.operations.init_config"),
                patch("app.services.operations.load_settings", return_value=settings),
                patch("app.services.operations.create_client", return_value=notion),
                patch(
                    "app.services.operations._attachments_for_record",
                    return_value=[{"url": "https://example.com/invoice.pdf", "name": "invoice.pdf"}],
                ),
                patch(
                    "app.services.operations.download_media",
                    return_value=[{"type": "pdf", "path": invoice_pdf}],
                ),
            ):
                result = read_invoice_numbers_from_records(session, [record])

        self.assertEqual(result.title, "读取发票号")
        self.assertEqual(result.files, [])
        self.assertEqual(result.processed_count, 1)
        self.assertIn("写入 1 条编号", result.message)
        session.refresh(record)
        self.assertEqual(record.number, "26952000002857384276")
        notion.pages.update.assert_called()

    def test_generate_fapiao_delivery_builds_one_excel_from_batch_pdfs(self):
        session = _session()
        now = datetime(2026, 9, 13)
        record_a = ReimbursementRecord(
            notion_page_id="page-a",
            title="试剂A",
            status="2-申请入库清单中",
            amount=339.0,
            content_hash="old-a",
            first_synced_at=now,
            last_synced_at=now,
        )
        record_b = ReimbursementRecord(
            notion_page_id="page-b",
            title="试剂B",
            status="2-申请入库清单中",
            amount=1.0,
            content_hash="old-b",
            first_synced_at=now,
            last_synced_at=now,
        )
        session.add_all([record_a, record_b])
        session.commit()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_a = tmp_path / "invoice_a.pdf"
            invoice_b = tmp_path / "invoice_b.pdf"
            _create_full_invoice_pdf(invoice_a, invoice_no="26952000002857384276")
            _create_full_invoice_pdf(
                invoice_b,
                invoice_no="26952000000000000002",
                item_line="*化学试剂*本批第二种 100g 瓶 2.0 150.00 300.00 13% 39.00",
            )
            settings = SimpleNamespace(
                notion_token="token",
                notion_page_id="db-id",
                number_property_name="编号",
                files_property_name="文件和媒体",
                download_dir=tmp_path / "downloads",
                fapiao_dir=tmp_path / "fapiao",
                output_dir=tmp_path / "output_pdfs",
                data_dir=tmp_path,
            )
            settings.download_dir.mkdir()
            settings.fapiao_dir.mkdir()
            leftover = settings.fapiao_dir / "old_invoice.pdf"
            _create_full_invoice_pdf(
                leftover,
                invoice_no="26952000000000000001",
                item_line="*化学试剂*旧目录发票 100g 瓶 1.0 10.00 10.00 13% 1.30",
            )
            notion = MagicMock()

            with (
                patch("app.services.operations.init_config"),
                patch("app.services.operations.load_settings", return_value=settings),
                patch("app.services.operations.create_client", return_value=notion),
                patch(
                    "app.services.operations._attachments_for_record",
                    side_effect=[
                        [{"url": "https://example.com/a.pdf", "name": "invoice_a.pdf"}],
                        [{"url": "https://example.com/b.pdf", "name": "invoice_b.pdf"}],
                    ],
                ),
                patch(
                    "app.services.operations.download_media",
                    side_effect=[
                        [{"type": "pdf", "path": invoice_a}],
                        [{"type": "pdf", "path": invoice_b}],
                    ],
                ),
                patch(
                    "app.invoice_to_delivery.generate_delivery_excel",
                    wraps=generate_delivery_excel,
                ) as mocked_excel,
            ):
                result = generate_fapiao_delivery_from_records(session, [record_a, record_b])

            self.assertEqual(mocked_excel.call_count, 1)
            self.assertTrue(result.files)
            names = []
            workbook = openpyxl.load_workbook(result.files[0].local_path)
            for row in workbook["发票发货单"].iter_rows(min_row=2, values_only=True):
                names.append(str(row[3]))
            self.assertTrue(any("琼脂糖" in name for name in names))
            self.assertTrue(any("本批第二种" in name for name in names))
            self.assertFalse(any("旧目录发票" in name for name in names))
            self.assertTrue(any("报销金额" in note for note in result.notes))
            self.assertIn("核对提示", result.message)


if __name__ == "__main__":
    unittest.main()
