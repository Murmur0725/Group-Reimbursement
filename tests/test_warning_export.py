import tempfile
import unittest
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

import openpyxl
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, ReimbursementAttachment, ReimbursementRecord, ReimbursementStatusEvent
from app.services.warning_export import (
    WARNING_EXPORT_COLUMNS,
    collect_invoice_numbers,
    export_selected_warnings,
    extract_invoice_numbers_from_name,
    invoice_numbers_from_pdf,
    looks_like_pdf_name,
)


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _create_sample_invoice_pdf(path: Path, invoice_no: str = "26952000002857384276") -> None:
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
        "*化学试剂*琼脂糖 100g 瓶 2.0 150.00 300.00 13% 39.00",
        "合 计 300.00 39.00",
    ]
    y = 800
    for line in lines:
        pdf_canvas.drawString(50, y, line)
        y -= 15
    pdf_canvas.save()


def _stale_record(session, notion_page_id, title, status="5-mirna签字", **kwargs):
    now = datetime.now()
    old = date.today() - timedelta(days=20)
    record = ReimbursementRecord(
        notion_page_id=notion_page_id,
        title=title,
        status=status,
        amount=kwargs.get("amount", 40.18),
        applicant=kwargs.get("applicant", "Alice"),
        reimbursed_to=kwargs.get("reimbursed_to", "Bob"),
        remark=kwargs.get("remark", ""),
        number=kwargs.get("number"),
        notion_url=kwargs.get("notion_url"),
        attachment_count=kwargs.get("attachment_count", 1),
        content_hash=notion_page_id,
        first_synced_at=now,
        last_synced_at=now,
    )
    session.add(record)
    session.add(
        ReimbursementStatusEvent(
            notion_page_id=notion_page_id,
            old_status=None,
            new_status=status,
            changed_date=old,
            detected_at=datetime.combine(old, datetime.min.time()),
        )
    )
    return record


class WarningExportTests(unittest.TestCase):
    def test_extracts_invoice_number_from_dzfp_filename(self):
        self.assertEqual(
            extract_invoice_numbers_from_name(
                "dzfp_26122000001100507386_南方科技大学_20260820114402.pdf"
            ),
            ["26122000001100507386"],
        )
        self.assertEqual(
            extract_invoice_numbers_from_name("_26952000002598442756.pdf"),
            ["26952000002598442756"],
        )
        self.assertEqual(extract_invoice_numbers_from_name("发票金额34.90元.pdf"), [])
        self.assertEqual(
            extract_invoice_numbers_from_name("南方科技大学_3316374554356006392.pdf"),
            [],
        )
        self.assertEqual(
            extract_invoice_numbers_from_name(
                "南方科技大学_3316374554356006392_26952000003757929931.pdf"
            ),
            ["26952000003757929931"],
        )

    def test_ignores_order_id_in_invoice_pdf_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "南方科技大学_3316374554356006392.pdf"
            _create_sample_invoice_pdf(pdf_path, "26952000003757929931")
            numbers = invoice_numbers_from_pdf(pdf_path)
        self.assertEqual(numbers, ["26952000003757929931"])

    def test_filters_attachments_by_pdf(self):
        self.assertTrue(looks_like_pdf_name("耗材入库清单 36.71.pdf"))
        self.assertTrue(looks_like_pdf_name("深圳市哆旺贸易有限公司_发票金额44.80元.pdf"))
        self.assertTrue(looks_like_pdf_name("dzfp_26122000001100507386_南方科技大学.pdf"))
        self.assertFalse(looks_like_pdf_name("image.png"))
        self.assertFalse(looks_like_pdf_name("IMG_4635.PNG"))
        self.assertFalse(looks_like_pdf_name("receipt.jpg"))

    def test_collects_invoice_number_from_uploaded_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "发票.pdf"
            _create_sample_invoice_pdf(pdf_path, "26952000002857384276")
            numbers = collect_invoice_numbers([], [pdf_path])
        self.assertEqual(numbers, ["26952000002857384276"])

    def test_export_includes_basic_fields_and_invoice_numbers(self):
        session = _session()
        _stale_record(
            session,
            "page-filename",
            "Arduino扩展板",
            number="A001",
            notion_url="https://notion.so/page-filename",
        )
        _stale_record(session, "page-pdf", "插线板", number="A002")
        _stale_record(
            session,
            "page-early",
            "前期单",
            status="1-发票+购买记录",
            number="A003",
        )
        session.add_all(
            [
                ReimbursementAttachment(
                    notion_page_id="page-filename",
                    file_name="dzfp_26122000001100507386_南方科技大学_20260820114402.pdf",
                    file_type="file",
                ),
                ReimbursementAttachment(
                    notion_page_id="page-filename",
                    file_name="耗材入库清单.pdf",
                    file_type="file",
                ),
                ReimbursementAttachment(
                    notion_page_id="page-pdf",
                    file_name="发票金额44.80元.pdf",
                    file_type="file",
                ),
            ]
        )
        session.commit()

        with tempfile.TemporaryDirectory() as tmp:
            invoice_pdf = Path(tmp) / "发票金额44.80元.pdf"
            _create_sample_invoice_pdf(invoice_pdf, "26952000000000000001")

            def fetch_pdfs(_session, record, _dest_dir):
                if record.notion_page_id == "page-pdf":
                    return [invoice_pdf]
                return []

            exported = export_selected_warnings(
                session,
                ["page-filename", "page-pdf", "page-early", "missing"],
                fetch_pdfs=fetch_pdfs,
            )

        self.assertIsNotNone(exported)
        content, filename = exported
        self.assertTrue(filename.startswith("停滞预警导出_"))
        self.assertTrue(filename.endswith(".xlsx"))

        workbook = openpyxl.load_workbook(BytesIO(content))
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        self.assertEqual(list(rows[0]), WARNING_EXPORT_COLUMNS)
        self.assertEqual(
            [row[0] for row in rows[1:]],
            ["A001", "A002"],
        )
        self.assertEqual(rows[1][1], "Arduino扩展板")
        self.assertEqual(rows[1][10], "26122000001100507386")
        self.assertEqual(rows[2][10], "26952000000000000001")

    def test_export_reports_progress(self):
        session = _session()
        _stale_record(session, "page-a", "第一条", number="A001")
        _stale_record(session, "page-b", "第二条", number="A002")
        session.commit()
        seen = []

        def on_progress(**kwargs):
            seen.append(kwargs)

        exported = export_selected_warnings(
            session,
            ["page-a", "page-b"],
            fetch_pdfs=lambda *_args: [],
            on_progress=on_progress,
        )

        self.assertIsNotNone(exported)
        self.assertGreaterEqual(len(seen), 2)
        self.assertEqual(seen[0]["processed"], 0)
        self.assertEqual(seen[-1]["processed"], 2)
        self.assertEqual(seen[-1]["total"], 2)

    def test_export_returns_none_when_nothing_selected(self):
        session = _session()
        _stale_record(session, "page-1", "卡住的单")
        session.commit()
        self.assertIsNone(export_selected_warnings(session, []))


if __name__ == "__main__":
    unittest.main()
