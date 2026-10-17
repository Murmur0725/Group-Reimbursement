"""Generate a delivery-order-style Excel sheet from invoice PDFs.

The output format mirrors ``data/线下发货单_已上传.xls``:

    课题号, *产品分类, *货号, *商品名称, *品牌, *包装单位, *规格,
    *单价, *数量, *供应商名称, *收货人, 收货地址, 使用用途, 发票号, 备注

The project number (课题号) is prefilled as ``Y01656113``.
Other fields not present on the invoice (收货人, 收货地址, 使用用途, 备注)
are left blank so the user can fill them in later.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from app.invoice_parser import (
    InvoiceItem,
    InvoiceParseIssue,
    invoice_check_messages,
    list_pdf_paths,
    parse_invoice_files,
)

logger = logging.getLogger(__name__)

# --- Configurable constants ------------------------------------------------

# Default project number (课题号) used in delivery-order sheets.
DEFAULT_PROJECT_NO = "Y01656113"
# Default product category.
DEFAULT_CATEGORY = "实验耗材"
# Default receiver (收货人).
DEFAULT_RECEIVER = "mirna zordan"

# ---------------------------------------------------------------------------

# Column headers exactly matching the reference delivery-order sheet.
COLUMNS = [
    "课题号",
    "*产品分类",
    "*货号",
    "*商品名称",
    "*品牌",
    "*包装单位",
    "*规格",
    "*单价",
    "*数量",
    "*供应商名称",
    "*收货人",
    "收货地址",
    "使用用途",
    "发票号",
    "备注",
]

ISSUES_COLUMNS = ["文件名", "类型", "说明"]
WARNING_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
WARNING_FONT = Font(color="9C0006")
_AMOUNT_CHECK_TOLERANCE = 0.5
ISSUES_SHEET_TITLE = "未写入或异常"


@dataclass
class DeliveryExcelResult:
    path: Path
    item_count: int
    invoice_count: int
    skipped: list[InvoiceParseIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def item_to_row(
    invoice_no: str | None,
    seller: str | None,
    item: InvoiceItem,
    remark: str = "",
) -> list:
    """Convert one invoice item into a delivery-order row."""
    # Use the tax-inclusive unit price so that 单价 * 数量 == 价税合计.
    unit_price = item.tax_inclusive_unit_price
    return [
        DEFAULT_PROJECT_NO,  # 课题号
        "实验耗材",  # *产品分类
        "无",  # *货号
        item.name,  # *商品名称
        "无",  # *品牌
        item.unit,  # *包装单位
        item.spec,  # *规格
        unit_price,  # *单价
        item.qty,  # *数量
        seller or "",  # *供应商名称
        DEFAULT_RECEIVER,  # *收货人
        "",  # 收货地址
        "",  # 使用用途
        invoice_no or "",  # 发票号
        remark,  # 备注
    ]


def default_delivery_excel_path(pdf_dir: str | os.PathLike) -> Path:
    """Return the default date-and-time-stamped Excel path inside ``pdf_dir``."""
    pdf_dir = Path(pdf_dir)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return pdf_dir / f"发票发货单整理_{timestamp}.xlsx"


# Filename prefix shared by generated delivery-order workbooks.
_DELIVERY_FILENAME_PREFIX = "发票发货单整理_"


def remove_previous_delivery_files(directory: str | os.PathLike) -> int:
    """Remove previously generated delivery-order Excel/CSV files.

    PDF invoices and other unrelated files are left untouched.
    """
    directory = Path(directory)
    removed = 0
    if not directory.exists():
        return removed

    for path in directory.iterdir():
        if not path.is_file():
            continue
        if path.name.startswith(_DELIVERY_FILENAME_PREFIX) and path.suffix.lower() in (
            ".xlsx",
            ".xls",
            ".csv",
        ):
            try:
                path.unlink()
                logger.info("Removed old delivery file: %s", path.name)
                removed += 1
            except Exception as exc:
                logger.warning("Could not remove old delivery file %s: %s", path, exc)
    return removed


def _resolved_key(path: str | os.PathLike) -> str:
    return str(Path(path).resolve())


def _unique_messages(messages: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for message in messages:
        if not message or message in seen:
            continue
        seen.add(message)
        result.append(message)
    return result


def _autosize_worksheet(worksheet) -> None:
    for column_cells in worksheet.columns:
        max_length = 0
        column_letter = get_column_letter(column_cells[0].column)
        for cell in column_cells:
            value = cell.value
            if value is not None:
                max_length = max(max_length, len(str(value)))
        worksheet.column_dimensions[column_letter].width = min(max_length + 2, 60)


def _issue_kind(reason: str) -> str:
    if reason == "非发票 PDF":
        return "非发票 PDF"
    if reason.startswith("未识别"):
        return "未识别到明细"
    return "解析失败"


def generate_delivery_excel(
    pdf_dir: str | os.PathLike,
    output_path: str | os.PathLike,
    *,
    pdf_paths: Sequence[str | os.PathLike] | None = None,
    amount_checks: Sequence[tuple[str, float | None, Sequence[str | os.PathLike]]] | None = None,
) -> DeliveryExcelResult:
    """Parse the given invoice PDFs (or all PDFs in ``pdf_dir``) and write Excel."""
    pdf_dir = Path(pdf_dir)
    output_path = Path(output_path)
    paths = list(pdf_paths) if pdf_paths is not None else list_pdf_paths(pdf_dir)

    invoices, skipped = parse_invoice_files(paths)
    invoices_by_path = {
        _resolved_key(invoice.source_path): invoice
        for invoice in invoices
        if invoice.source_path is not None
    }
    skipped_keys = {_resolved_key(issue.path) for issue in skipped if issue.path is not None}

    path_remarks: dict[str, list[str]] = {}
    warnings: list[str] = []
    for invoice in invoices:
        messages = invoice_check_messages(invoice)
        warnings.extend(messages)
        if messages and invoice.source_path is not None:
            path_remarks.setdefault(_resolved_key(invoice.source_path), []).extend(messages)

    if amount_checks:
        for label, expected, check_paths in amount_checks:
            if expected is None:
                continue
            resolved_paths = [Path(path) for path in check_paths]
            if not resolved_paths:
                continue
            keys = [_resolved_key(path) for path in resolved_paths]
            if any(key in skipped_keys or key not in invoices_by_path for key in keys):
                continue
            group = [invoices_by_path[key] for key in keys]
            total = round(
                sum(item.total for invoice in group for item in invoice.items),
                2,
            )
            expected_amount = round(float(expected), 2)
            if abs(total - expected_amount) > _AMOUNT_CHECK_TOLERANCE:
                message = (
                    f"{label}：票面价税合计 {total:.2f} 与报销金额 {expected_amount:.2f} 不符"
                )
                warnings.append(message)
                for key in keys:
                    path_remarks.setdefault(key, []).append(message)

    warnings = _unique_messages(warnings)

    workbook = Workbook()
    worksheet = workbook.active
    if worksheet is None:
        raise RuntimeError("Failed to create worksheet")
    worksheet.title = "发票发货单"

    worksheet.append(COLUMNS)
    header_font = Font(bold=True)
    for cell in worksheet[1]:
        cell.font = header_font

    item_count = 0
    for invoice in invoices:
        remark = ""
        if invoice.source_path is not None:
            remark = "；".join(_unique_messages(path_remarks.get(_resolved_key(invoice.source_path), [])))
        for item in invoice.items:
            worksheet.append(item_to_row(invoice.invoice_no, invoice.seller, item, remark))
            item_count += 1
            if remark:
                for cell in worksheet[worksheet.max_row]:
                    cell.fill = WARNING_FILL
                    cell.font = WARNING_FONT

    _autosize_worksheet(worksheet)

    if skipped or warnings:
        issues_sheet = workbook.create_sheet(ISSUES_SHEET_TITLE)
        issues_sheet.append(ISSUES_COLUMNS)
        for cell in issues_sheet[1]:
            cell.font = header_font
        for issue in skipped:
            issues_sheet.append([issue.file_name, _issue_kind(issue.reason), issue.reason])
        for warning in warnings:
            issues_sheet.append(["", "核对异常", warning])
        _autosize_worksheet(issues_sheet)

    remove_previous_delivery_files(output_path.parent)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(output_path))
    return DeliveryExcelResult(
        path=output_path,
        item_count=item_count,
        invoice_count=len(invoices),
        skipped=skipped,
        warnings=warnings,
    )


def delivery_main(argv: list[str] | None = None) -> int:
    """CLI entry point for generating a delivery-order Excel from invoice PDFs."""
    if argv is None:
        argv = sys.argv[1:]

    project_root = Path(__file__).resolve().parents[1]
    pdf_dir = project_root / "data" / "fapiao"

    if argv:
        pdf_dir = Path(argv[0])

    output_path = default_delivery_excel_path(pdf_dir)
    if len(argv) >= 2:
        output_path = Path(argv[1])

    if not pdf_dir.exists():
        logger.error("Invoice directory not found: %s", pdf_dir)
        return 1

    try:
        result = generate_delivery_excel(pdf_dir, output_path)
        logger.info(
            "Generated delivery order: %s (%s rows, %s invoices)",
            result.path,
            result.item_count,
            result.invoice_count,
        )
        for issue in result.skipped:
            logger.warning("Skipped %s: %s", issue.file_name, issue.reason)
        for warning in result.warnings:
            logger.warning("Check: %s", warning)
    except Exception as exc:
        logger.error("Failed to generate delivery order: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(delivery_main())
