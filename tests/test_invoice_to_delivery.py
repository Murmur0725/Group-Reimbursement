import tempfile
import unittest
from pathlib import Path

import openpyxl
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from app.invoice_parser import invoice_check_messages, parse_invoice_files, parse_invoice_text
from app.invoice_to_delivery import ISSUES_SHEET_TITLE, generate_delivery_excel


def _create_invoice_pdf(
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


class InvoiceCheckTests(unittest.TestCase):
    def test_invoice_check_messages_flags_bad_number_and_qty_price(self):
        invoice = parse_invoice_text(
            """
电子发票
发票号码：
开票日期：2024 年 05 月 20 日
购 名称：南方科技大学 销 名称：深圳实验耗材有限公司
项目名称 规格型号 单位 数量 单价 金额 税率 税额
*化学试剂*琼脂糖 100g 瓶 2.0 10.00 100.00 13% 13.00
合 计 100.00 13.00
"""
        )
        messages = invoice_check_messages(invoice)
        self.assertTrue(any("发票号不是20位全电号码" in message for message in messages))
        self.assertTrue(any("数量×单价" in message for message in messages))

    def test_parse_invoice_files_skips_delivery_notes_and_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            delivery_pdf = tmp_path / "page_送货单.pdf"
            junk_pdf = tmp_path / "broken.pdf"
            _create_invoice_pdf(invoice_pdf)
            delivery_pdf.write_bytes(b"%PDF-1.4 not really an invoice")
            junk_pdf.write_bytes(b"not a pdf")

            invoices, issues = parse_invoice_files([invoice_pdf, delivery_pdf, junk_pdf])
            self.assertEqual(len(invoices), 1)
            reasons = {issue.file_name: issue.reason for issue in issues}
            self.assertEqual(reasons[delivery_pdf.name], "非发票 PDF")
            self.assertIn(junk_pdf.name, reasons)
            self.assertIn("解析失败", reasons[junk_pdf.name])


class DeliveryExcelTests(unittest.TestCase):
    def test_generate_delivery_excel_skips_non_batch_and_flags_mismatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            batch_pdf = tmp_path / "batch.pdf"
            leftover_pdf = tmp_path / "leftover.pdf"
            delivery_pdf = tmp_path / "耗材入库清单.pdf"
            _create_invoice_pdf(
                batch_pdf,
                item_line="*化学试剂*琼脂糖 100g 瓶 2.0 10.00 100.00 13% 13.00",
            )
            _create_invoice_pdf(
                leftover_pdf,
                invoice_no="26952000000000000001",
                item_line="*化学试剂*旧目录发票 100g 瓶 1.0 10.00 10.00 13% 1.30",
            )
            delivery_pdf.write_bytes(b"%PDF-1.4 delivery")

            output_path = tmp_path / "发票发货单整理_test.xlsx"
            result = generate_delivery_excel(
                tmp_path,
                output_path,
                pdf_paths=[batch_pdf, delivery_pdf],
                amount_checks=[("试剂", 1.0, [batch_pdf])],
            )

            self.assertEqual(result.item_count, 1)
            self.assertTrue(any("非发票 PDF" in issue.reason for issue in result.skipped))
            self.assertTrue(any("数量×单价" in warning for warning in result.warnings))
            self.assertTrue(any("报销金额" in warning for warning in result.warnings))

            workbook = openpyxl.load_workbook(output_path)
            sheet = workbook["发票发货单"]
            names = [row[3] for row in sheet.iter_rows(min_row=2, values_only=True)]
            self.assertTrue(any("琼脂糖" in str(name) for name in names))
            self.assertFalse(any("旧目录发票" in str(name) for name in names))

            remark = sheet.cell(2, 15).value
            self.assertIn("数量×单价", remark)
            self.assertIn("FFC7CE", str(sheet.cell(2, 1).fill.fgColor.rgb).upper())

            issues_sheet = workbook[ISSUES_SHEET_TITLE]
            issue_text = " ".join(
                " ".join(str(value or "") for value in row)
                for row in issues_sheet.iter_rows(min_row=2, values_only=True)
            )
            self.assertIn("非发票", issue_text)
            self.assertIn("报销金额", issue_text)

    def test_generate_delivery_excel_fills_blank_required_columns(self):
        """品牌 / 包装单位 / 规格 must never be blank in the generated sheet."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            _create_invoice_pdf(
                invoice_pdf,
                # No 规格型号 and no 单位 column: both would otherwise be blank.
                item_line="*光电子器件*价外费用 1 5.94 10.00 13% 1.30",
            )

            output_path = tmp_path / "发票发货单整理_test.xlsx"
            result = generate_delivery_excel(tmp_path, output_path, pdf_paths=[invoice_pdf])

            self.assertEqual(result.item_count, 1)
            sheet = openpyxl.load_workbook(output_path)["发票发货单"]
            headers = [cell.value for cell in sheet[1]]
            row = dict(zip(headers, [cell.value for cell in sheet[2]]))
            self.assertEqual(row["*品牌"], "无")
            self.assertEqual(row["*包装单位"], "个")
            self.assertEqual(row["*规格"], "无")
            self.assertEqual(row["*货号"], "无")
            for column in ("*品牌", "*包装单位", "*规格", "*商品名称"):
                self.assertTrue(str(row[column] or "").strip(), f"{column} should not be blank")

    def test_generate_delivery_excel_accepts_amount_explained_by_remark(self):
        """部分退款时票面金额大于报销金额，备注已写明就不应标红。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            _create_invoice_pdf(invoice_pdf)

            output_path = tmp_path / "发票发货单整理_test.xlsx"
            result = generate_delivery_excel(
                tmp_path,
                output_path,
                pdf_paths=[invoice_pdf],
                amount_checks=[("试剂", 288.0, [invoice_pdf], "200.00+88.00（退了一部分）")],
            )

            self.assertFalse(any("报销金额" in warning for warning in result.warnings))
            worksheet = openpyxl.load_workbook(output_path)["发票发货单"]
            self.assertNotIn("FFC7CE", str(worksheet.cell(2, 1).fill.fgColor.rgb).upper())
            remark = worksheet.cell(2, 15).value
            self.assertIn("报销备注", remark)
            self.assertIn("差额已在备注说明", remark)

    def test_generate_delivery_excel_removes_old_delivery_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            invoice_pdf = tmp_path / "invoice.pdf"
            _create_invoice_pdf(invoice_pdf)

            old_excel = tmp_path / "发票发货单整理_2026-06-22_11-29-31.xlsx"
            old_csv = tmp_path / "发票发货单整理_2026-06-22_11-45-08.csv"
            old_excel.write_bytes(b"fake excel")
            old_csv.write_text("课题号,商品名称\nY01656113,test")
            unrelated = tmp_path / "some_notes.txt"
            unrelated.write_text("keep me")

            output_path = tmp_path / "发票发货单整理_new.xlsx"
            generate_delivery_excel(
                tmp_path,
                output_path,
                pdf_paths=[invoice_pdf],
            )

            self.assertFalse(old_excel.exists())
            self.assertFalse(old_csv.exists())
            self.assertTrue(unrelated.exists())
            self.assertTrue(output_path.exists())


if __name__ == "__main__":
    unittest.main()
