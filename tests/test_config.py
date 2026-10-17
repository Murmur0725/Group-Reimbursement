import os
import unittest
from unittest.mock import patch

from app.config import (
    DEFAULT_INTAKE_SOURCE_STATUS,
    DEFAULT_PDF_SOURCE_STATUS,
    DEFAULT_PDF_TARGET_STATUS,
    load_settings,
)


class ConfigTests(unittest.TestCase):
    def test_load_settings_reads_explicit_statuses(self):
        with patch.dict(
            os.environ,
            {
                "NOTION_TOKEN": "token",
                "NOTION_PAGE_ID": "page-id",
                "PDF_SOURCE_STATUS": "3-打印出来",
                "PDF_TARGET_STATUS": "4-转交学院财务",
                "INTAKE_SOURCE_STATUS": "2-申请入库清单中",
                "STATUS_PROPERTY_NAME": "状态",
                "NUMBER_PROPERTY_NAME": "发票",
                "BUSINESS_NUMBER_PROPERTY_NAME": "业务编号",
                "NAME_PROPERTY_NAME": "名称",
                "FILES_PROPERTY_NAME": "文件和媒体",
            },
            clear=True,
        ):
            settings = load_settings()

        self.assertEqual(settings.notion_token, "token")
        self.assertEqual(settings.notion_page_id, "page-id")
        self.assertEqual(settings.business_number_property_name, "业务编号")
        self.assertEqual(settings.pdf_source_status, "3-打印出来")
        self.assertEqual(settings.pdf_target_status, "4-转交学院财务")
        self.assertEqual(settings.intake_source_status, "2-申请入库清单中")

    def test_load_settings_reads_legacy_status_keys(self):
        with patch.dict(
            os.environ,
            {
                "NOTION_TOKEN": "token",
                "NOTION_PAGE_ID": "page-id",
                "STATUS_TO_PROCESS_PDF": "旧 PDF 源",
                "STATUS_PROCESSED": "旧 PDF 目标",
                "STATUS_TO_PROCESS_FAPIAO": "旧入库源",
            },
            clear=True,
        ):
            settings = load_settings()

        self.assertEqual(settings.pdf_source_status, "旧 PDF 源")
        self.assertEqual(settings.pdf_target_status, "旧 PDF 目标")
        self.assertEqual(settings.intake_source_status, "旧入库源")

    def test_load_settings_falls_back_to_default_statuses(self):
        with patch.dict(
            os.environ,
            {
                "NOTION_TOKEN": "token",
                "NOTION_PAGE_ID": "page-id",
            },
            clear=True,
        ):
            settings = load_settings()

        self.assertEqual(settings.pdf_source_status, DEFAULT_PDF_SOURCE_STATUS)
        self.assertEqual(settings.pdf_target_status, DEFAULT_PDF_TARGET_STATUS)
        self.assertEqual(settings.intake_source_status, DEFAULT_INTAKE_SOURCE_STATUS)

    def test_load_settings_requires_notion_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                load_settings()


if __name__ == "__main__":
    unittest.main()
