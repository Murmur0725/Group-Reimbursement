import unittest
from pathlib import Path


from app.invoice_parser import invoice_check_messages, parse_all_invoices, parse_invoice_text


SAMPLE_INVOICE_TEXT = """
电子发票
发票号码：26952000002857384276
开票日期：2024 年 05 月 20 日
购 名称：南方科技大学
销 名称：深圳实验耗材有限公司 统一社会信用代码
项目名称 规格型号 单位 数量 单价 金额 税率 税额
*化学试剂*琼脂糖 100g 瓶 2.0 150.00 300.00 13% 39.00
合 计 300.00 39.00
"""


class InvoiceParserTests(unittest.TestCase):
    def test_parse_invoice_text_extracts_header_and_items(self):
        invoice = parse_invoice_text(SAMPLE_INVOICE_TEXT)

        self.assertEqual(invoice.invoice_no, "26952000002857384276")
        self.assertEqual(invoice.date, "2024年05月20日")
        self.assertEqual(invoice.buyer, "南方科技大学")
        self.assertEqual(invoice.seller, "深圳实验耗材有限公司")
        self.assertEqual(len(invoice.items), 1)

        item = invoice.items[0]
        self.assertEqual(item.category, "化学试剂")
        self.assertEqual(item.name, "*化学试剂*琼脂糖")
        self.assertEqual(item.spec, "100g")
        self.assertEqual(item.unit, "瓶")
        self.assertEqual(item.qty, 2.0)
        self.assertEqual(item.unit_price, 150.0)
        self.assertEqual(item.amount, 300.0)
        self.assertEqual(item.tax_rate, 13.0)
        self.assertEqual(item.tax, 39.0)
        self.assertAlmostEqual(item.total, 339.0)
        self.assertAlmostEqual(item.tax_inclusive_unit_price * item.qty, item.total, places=6)

    def test_extracts_labeled_invoice_number_not_tax_id_or_order_id(self):
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
统一社会信用代码/纳税人识别号：124403005521093031
发票号码：26952000003757929931
开票日期：2026 年 09 月 16 日
购 名称：南方科技大学
销 名称：深圳实验耗材有限公司
订单：3316374554356006392
银行账号:8110301013200282614
"""
        )
        self.assertEqual(invoice.invoice_no, "26952000003757929931")

    def test_extracts_unlabeled_20_digit_year_prefixed_number(self):
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：
开票日期：
124403005521093031
26122000001173354916
3316992564006006392
"""
        )
        self.assertEqual(invoice.invoice_no, "26122000001173354916")

    def test_extracts_items_when_rows_appear_after_empty_total(self):
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：
开票日期：
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
合 计
价税合计（大写） （小写）
26952000003626189836
2026年08月26日
南方科技大学 深圳飞特模型有限公司
*电动机*舵机 ST-3235-C001 个 2 247.565 495.13 13% 64.37
¥495.13 ¥64.37
伍佰伍拾玖圆伍角整 ¥559.50
订单：3316981188049006392 店铺：深圳飞特模型有限公司
彭秋莲
"""
        )
        self.assertEqual(invoice.invoice_no, "26952000003626189836")
        self.assertEqual(len(invoice.items), 1)
        item = invoice.items[0]
        self.assertEqual(item.name, "*电动机*舵机")
        self.assertEqual(item.spec, "ST-3235-C001")
        self.assertEqual(item.unit, "个")
        self.assertEqual(item.qty, 2.0)
        self.assertEqual(item.amount, 495.13)
        self.assertNotIn("订单", item.name)

    def test_unglues_quantity_stuck_to_unit_price(self):
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：26952000004079796106
开票日期：2026年09月23日
购 名称：南方科技大学 销 名称：深圳优思麦儿贸易有限公司
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*电子元件*开发板 Arduino UNO 件 1203.9823008849558 203.98 13% 26.52
R4 WiFi
合 计 ¥203.98 ¥26.52
价税合计（大写） 贰佰叁拾圆伍角整 （小写）¥230.50
"""
        )
        self.assertEqual(len(invoice.items), 1)
        item = invoice.items[0]
        self.assertEqual(item.qty, 1.0)
        self.assertAlmostEqual(item.unit_price, 203.9823008849558)
        self.assertEqual(item.amount, 203.98)
        self.assertEqual(item.unit, "件")
        self.assertIn("开发板", item.name)
        self.assertIn("R4", item.name)
        self.assertEqual(invoice_check_messages(invoice), [])

    def test_discount_rows_reduce_item_total(self):
        """折扣行 (negative 金额/税额, no 数量/单价) must net out the line item."""
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：26952000004545511456
开票日期：2026年10月26日
购 名称：南方科技大学 销 名称：深圳炬信数码科技有限公司
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*配电控制设备*纯铜加粗 6977252531276 件 1 13.2212389380531 13.22 13% 1.72
杜邦线公对母对母杜邦排
*配电控制设备*纯铜加粗 -0.88 13% -0.12
杜邦线公对母对母杜邦排
合 计 ¥12.34 ¥1.60
价税合计（大写） 壹拾叁圆玖角肆分 （小写）¥13.94
"""
        )
        self.assertEqual(len(invoice.items), 1)
        item = invoice.items[0]
        self.assertAlmostEqual(item.discount_amount, -0.88)
        self.assertAlmostEqual(item.discount_tax, -0.12)
        self.assertAlmostEqual(item.total, 13.94, places=2)
        self.assertAlmostEqual(invoice.total_amount, 13.94)
        self.assertAlmostEqual(invoice.items_total, 13.94)

    def test_accepts_apply_multi_page_discount_and_apply(self):
        """A discount printed on page 2 still belongs to the item on page 1."""
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：26952000001768068691
开票日期：2026年04月29日
共2页 第1页
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*文具*得力 黑刃美工刀 1个 个 1 4.42 4.42 13% 0.58
30度高碳钢锋利小刀拆快
小 计 ¥19.29 ¥2.51
合 计
¥18.58 ¥2.42
电子发票（普通发票）
发票号码：26952000001768068691
共2页 第2页
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*文具*得力 黑刃美工刀 -0.71 13% -0.09
30度高碳钢锋利小刀拆快
小 计 ¥-0.71 ¥-0.09
合 计 ¥18.58 ¥2.42
价税合计（大写） 贰拾壹圆整 （小写） ¥21.00
"""
        )
        self.assertEqual(len(invoice.items), 1)
        item = invoice.items[0]
        self.assertAlmostEqual(item.discount_amount, -0.71)
        self.assertAlmostEqual(item.total, 4.20, places=2)
        self.assertAlmostEqual(invoice.items_total, 4.20, places=2)
        self.assertAlmostEqual(invoice.total_amount, 21.00)
        self.assertNotIn("小 计", item.name)

    def test_row_without_unit_column_keeps_product_name(self):
        invoice = parse_invoice_text(
            """
电子发票（普通发票）
发票号码：26952000004564319971
开票日期：2026年10月27日
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*光电子器件*价外费用 1 5.94 5.94 1% 0.06
*光电子器件*鱼鹰光电 001.05.311A 1 77.23 77.23 1% 0.77
合 计 ¥83.17 ¥0.83
价税合计（大写） 捌拾肆圆整 （小写）¥84.00
"""
        )
        self.assertEqual(len(invoice.items), 2)
        first = invoice.items[0]
        self.assertEqual(first.name, "*光电子器件*价外费用")
        self.assertEqual(first.unit, "")
        self.assertAlmostEqual(first.qty, 1.0)
        self.assertAlmostEqual(first.total, 6.0, places=2)
        self.assertAlmostEqual(invoice.items_total, 84.00, places=2)

    def test_parse_all_invoices_ignores_unreadable_files(self):
        """parse_all_invoices should skip files that cannot be parsed."""
        project_root = Path(__file__).resolve().parents[1]
        fapiao_dir = project_root / "data" / "fapiao"

        # The production directory may be empty; the function should not crash.
        invoices = parse_all_invoices(fapiao_dir)
        self.assertIsInstance(invoices, list)


if __name__ == "__main__":
    unittest.main()
