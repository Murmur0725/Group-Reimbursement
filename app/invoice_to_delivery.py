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
import re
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
# 货号 is not printed on most invoices.
DEFAULT_ITEM_NO = "无"
# Fallbacks for the required columns that an invoice may leave blank.
DEFAULT_BRAND = "无"
DEFAULT_UNIT = "个"
DEFAULT_SPEC = "无"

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
_REMARK_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def remark_explains_amount(remark: str | None, expected_amount: float) -> bool:
    """Return True when a record 备注 documents the reimbursed amount.

    Example: 备注 ``36.97+9.69+92.96（退了一部分）`` with 报销金额 139.62 means the
    invoice total legitimately differs because part of the order was refunded.
    In that case the 票面/报销 difference is expected and should not be flagged red.
    """
    text = (remark or "").strip()
    if not text:
        return False
    numbers = [float(value) for value in _REMARK_NUMBER_RE.findall(text)]
    if len(numbers) < 2:
        return False
    return abs(sum(numbers) - float(expected_amount)) <= _AMOUNT_CHECK_TOLERANCE


@dataclass
class DeliveryExcelResult:
    path: Path
    item_count: int
    invoice_count: int
    skipped: list[InvoiceParseIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _fill_default(value: str | None, default: str) -> str:
    """Return ``default`` when the invoice left a required cell empty."""
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def item_to_row(
    invoice_no: str | None,
    seller: str | None,
    item: InvoiceItem,
    remark: str = "",
) -> list:
    """Convert one invoice item into a delivery-order row.

    Required columns (品牌 / 包装单位 / 规格) fall back to defaults when the
    invoice does not print them, so the uploaded sheet never has blank cells.
    """
    # Use the tax-inclusive unit price so that 单价 * 数量 == 价税合计.
    unit_price = item.tax_inclusive_unit_price
    return [
        DEFAULT_PROJECT_NO,  # 课题号
        DEFAULT_CATEGORY,  # *产品分类
        DEFAULT_ITEM_NO,  # *货号
        _fill_default(item.name, "无"),  # *商品名称
        DEFAULT_BRAND,  # *品牌
        _fill_default(item.unit, DEFAULT_UNIT),  # *包装单位
        _fill_default(item.spec, DEFAULT_SPEC),  # *规格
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
    amount_checks: (
        Sequence[
            tuple[str, float | None, Sequence[str | os.PathLike]]
            | tuple[str, float | None, Sequence[str | os.PathLike], str | None]
        ]
        | None
    ) = None,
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

    # 备注 from Notion is copied into the 备注 column and used to explain amounts.
    path_notes: dict[str, list[str]] = {}
    path_warnings: dict[str, list[str]] = {
        key: list(values) for key, values in path_remarks.items()
    }

    if amount_checks:
        for check in amount_checks:
            label, expected, check_paths = check[0], check[1], check[2]
            record_remark = (check[3] if len(check) > 3 else "") or ""
            if expected is None:
                continue
            resolved_paths = [Path(path) for path in check_paths]
            if not resolved_paths:
                continue
            keys = [_resolved_key(path) for path in resolved_paths]
            if any(key in skipped_keys or key not in invoices_by_path for key in keys):
                continue
            group = [invoices_by_path[key] for key in keys]
            # Prefer the 价税合计 printed on each invoice: it is authoritative even
            # when a 折扣行 or a wrapped row could not be parsed.
            total = round(
                sum(
                    invoice.total_amount
                    if invoice.total_amount is not None
                    else round(sum(item.total for item in invoice.items), 2)
                    for invoice in group
                ),
                2,
            )
            expected_amount = round(float(expected), 2)
            for key in keys:
                if record_remark.strip():
                    path_notes.setdefault(key, []).append(f"报销备注：{record_remark.strip()}")
            if abs(total - expected_amount) > _AMOUNT_CHECK_TOLERANCE:
                message = (
                    f"{label}：票面价税合计 {total:.2f} 与报销金额 {expected_amount:.2f} 不符"
                )
                if remark_explains_amount(record_remark, expected_amount):
                    # 退款/部分报销的情况备注里已经写明，不再标红，避免误导。
                    note = (
                        f"{label}：票面价税合计 {total:.2f}，报销金额 {expected_amount:.2f}，"
                        "差额已在备注说明"
                    )
                    for key in keys:
                        path_notes.setdefault(key, []).append(note)
                    continue
                warnings.append(message)
                for key in keys:
                    path_warnings.setdefault(key, []).append(message)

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
        row_warning = ""
        if invoice.source_path is not None:
            key = _resolved_key(invoice.source_path)
            remark = "；".join(
                _unique_messages(
                    path_notes.get(key, []) + path_warnings.get(key, [])
                )
            )
            row_warning = "；".join(_unique_messages(path_warnings.get(key, [])))
        for item in invoice.items:
            worksheet.append(item_to_row(invoice.invoice_no, invoice.seller, item, remark))
            item_count += 1
            if row_warning:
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
